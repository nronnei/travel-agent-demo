import io
import json

import httpx2
import parlant.bin.server as parlant_server
import pytest
from anthropic._models import FinalRequestOptions
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from parlant.core.common import DefaultBaseModel
from parlant.core.loggers import Logger
from parlant.core.meter import Meter, NullCounter
from parlant.core.nlp.model_routing import ModelCapability
from parlant.core.tracer import Tracer
from parlant.core.usage_reporter import UsageReporter

from travel_agent import bedrock, guardrails


@pytest.fixture(autouse=True)
def no_provider_keys(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    monkeypatch.delenv("PARLANT_BEDROCK_MODEL_PREFIX", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("AWS_REGION", "us-west-2")


def test_bare_claude_names_get_the_inference_profile_prefix(monkeypatch):
    assert bedrock.bedrock_model_id("claude-sonnet-5-5") == "us.anthropic.claude-sonnet-5-5"
    assert (
        bedrock.bedrock_model_id("us.anthropic.claude-haiku-5-5") == "us.anthropic.claude-haiku-5-5"
    )
    monkeypatch.setenv("PARLANT_BEDROCK_MODEL_PREFIX", "global.anthropic.")
    assert bedrock.bedrock_model_id("claude-haiku-5-5") == "global.anthropic.claude-haiku-5-5"


async def test_client_sends_parlants_requests_to_the_bedrock_model_path():
    client = bedrock.claude_client()
    options = FinalRequestOptions(
        method="post",
        url="/v1/messages",
        json_data={
            "model": "claude-haiku-5-5",
            "max_tokens": 1,
            "messages": [],
            "stream": True,
            "service_tier": "standard_only",
        },
        headers={"anthropic-beta": "thinking-binding-controls-2026-08-01"},
    )
    prepared = await client._prepare_options(options)
    assert prepared.url == "/model/us.anthropic.claude-haiku-5-5/invoke-with-response-stream"
    assert prepared.json_data["anthropic_beta"] == ["thinking-binding-controls-2026-08-01"]
    assert "model" not in prepared.json_data
    assert "service_tier" not in prepared.json_data
    assert str(client.base_url).startswith("https://bedrock-runtime.us-west-2.amazonaws.com")


async def test_client_signs_requests_with_aws_credentials():
    client = bedrock.claude_client()
    request = httpx2.Request(
        "POST", "https://bedrock-runtime.us-west-2.amazonaws.com/model/x/invoke", content=b"{}"
    )
    await client._prepare_request(request)
    assert request.headers["Authorization"].startswith("AWS4-HMAC-SHA256")


def test_effort_split_matches_parlants_anthropic_defaults():
    def model(effort):
        return bedrock.react_model_resolver("reply", {"effort": effort} if effort else {}).model

    assert model("medium") == "bedrock:claude-haiku-5-5"
    assert model("high") == "bedrock:claude-sonnet-5-5"
    assert model("max") == "bedrock:claude-opus-5-5"
    assert model(None) == "bedrock:claude-haiku-5-5"


def test_reply_effort_pins_the_reply_model(monkeypatch):
    monkeypatch.setenv("PARLANT_REPLY_EFFORT", "high")
    config = bedrock.react_model_resolver("reply", {"effort": "low"})
    assert config.model == "bedrock:claude-sonnet-5-5"


def test_system_prompt_splits_before_the_per_guest_part():
    cached = {"type": "ephemeral"}
    system = "Fixed rules." + bedrock.SYSTEM_SPLIT_MARKER + " Sam.\nguest_brief: {...}"
    data = {"system": [{"type": "text", "text": system, "cache_control": cached}], "messages": []}
    split = bedrock.split_system_for_cache(data)["system"]
    assert split[0] == {"type": "text", "text": "Fixed rules.", "cache_control": cached}
    assert split[1]["text"].startswith(bedrock.SYSTEM_SPLIT_MARKER)
    assert split[1]["cache_control"] == cached


def test_system_split_leaves_requests_it_cannot_split():
    plain = {"system": "no blocks", "messages": []}
    assert bedrock.split_system_for_cache(plain) is plain
    full = {
        "system": [{"type": "text", "text": "a" + bedrock.SYSTEM_SPLIT_MARKER + "b"}],
        "messages": [{"content": [{"cache_control": {}}] * 4}],
    }
    assert bedrock.split_system_for_cache(full) is full


class FakeBedrockRuntime:
    def __init__(self):
        self.calls = []

    def invoke_model(self, **kwargs):
        self.calls.append(kwargs)
        body = json.loads(kwargs["body"])
        vector = [float(len(body["inputText"]))] * body["dimensions"]
        payload = {"embedding": vector, "inputTextTokenCount": len(body["inputText"])}
        return {"body": io.BytesIO(json.dumps(payload).encode())}


async def test_titan_embedder_embeds_each_text_in_order(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(bedrock.trace, "get_tracer", provider.get_tracer)
    runtime = FakeBedrockRuntime()
    embedder = bedrock.TitanEmbedder(
        model_name=bedrock.DEFAULT_EMBEDDING_MODEL,
        logger=None,
        tracer=None,
        meter=_Meter(),
        client=runtime,
    )
    result = await embedder.do_embed(["a", "bbb"])
    assert [v[0] for v in result.vectors] == [1.0, 3.0]
    assert len(result.vectors[0]) == 1024
    assert result.usage.input_tokens == 4
    assert {c["modelId"] for c in runtime.calls} == {"amazon.titan-embed-text-v2:0"}
    assert json.loads(runtime.calls[0]["body"])["normalize"] is True
    assert embedder.id == "bedrock/amazon.titan-embed-text-v2:0"
    (span,) = exporter.get_finished_spans()
    assert span.instrumentation_scope.name == "travel_agent.embeddings"
    assert span.attributes["gen_ai.usage.input_tokens"] == 4
    assert span.attributes["gen_ai.response.model"] == "amazon.titan-embed-text-v2:0"
    assert span.attributes["gen_ai.usage.cache_read.input_tokens"] == 0


def test_install_adds_bedrock_next_to_parlants_providers():
    bedrock.install()
    bedrock.install()
    recorder = _LoaderRecorder()
    parlant_server.register_model_implementation_loaders(recorder, object())
    assert recorder.providers.count("bedrock") == 1
    assert "anthropic" in recorder.providers


async def test_registered_models_run_on_the_bedrock_client():
    registry = _ModelRecorder()
    container = {Logger: None, Tracer: None, Meter: _Meter(), UsageReporter: None}
    bedrock.register_bedrock_models(registry, container)

    schematic = await registry.schematic("claude-haiku-5-5", _Answer, {})
    assert isinstance(schematic._client, bedrock.BedrockClaudeClient)
    assert isinstance(schematic.tokenizer, bedrock.CharEstimatingTokenizer)
    assert schematic.id == "bedrock/claude-haiku-5-5"

    react = await registry.factories[ModelCapability.REACT]("claude-sonnet-5-5", {})
    assert react._client is schematic._client
    assert react.id == "bedrock/claude-sonnet-5-5"

    embedder = await registry.factories[ModelCapability.EMBEDDING](
        bedrock.DEFAULT_EMBEDDING_MODEL, {}
    )
    assert isinstance(embedder, bedrock.TitanEmbedder)
    assert registry.defaults[ModelCapability.EMBEDDING] == "amazon.titan-embed-text-v2:0"

    moderation = await registry.factories[ModelCapability.MODERATION]("gr-123", {})
    assert isinstance(moderation, guardrails.BedrockGuardrailModeration)
    assert moderation.guardrail == "gr-123"
    assert registry.defaults[ModelCapability.MODERATION] is None


class _Answer(DefaultBaseModel):
    text: str


class _ModelRecorder:
    def __init__(self):
        self.factories = {}
        self.defaults = {}

    def register_schematic(self, provider, factory, default):
        assert provider == "bedrock"
        self.schematic = factory

    def register(self, provider, capability, factory, default=None):
        assert provider == "bedrock"
        self.factories[capability] = factory
        self.defaults[capability] = default


class _LoaderRecorder:
    def __init__(self):
        self.providers = []

    def register_provider_loader(self, provider, loader):
        self.providers.append(provider)


class _Meter:
    def create_duration_histogram(self, **kwargs):
        return None


class _SchemaRefusingMessages:
    def __init__(self):
        self.requests = []

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        if "format" in kwargs.get("output_config", {}):
            return _Response("refusal", "")
        return _Response("end_turn", '{"text": "hi"}')


class _Response:
    def __init__(self, stop_reason, text):
        self.stop_reason = stop_reason
        self.content = [_TextBlock(text)] if text else []
        self.usage = _Usage()


class _TextBlock:
    type = "text"

    def __init__(self, text):
        self.text = text


class _Usage:
    input_tokens = 10
    output_tokens = 5
    cache_read_input_tokens = 0
    cache_creation_input_tokens = 0


class _Client:
    def __init__(self):
        self.messages = _SchemaRefusingMessages()


class _Logger:
    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class _CountingMeter(_Meter):
    def create_counter(self, **kwargs):
        return NullCounter()


async def test_schematic_generator_drops_the_schema_when_a_schema_call_is_refused():
    client = _Client()
    generator = bedrock.BedrockSchematicGenerator[_Answer](
        client=client,
        model_name="claude-sonnet-5-5",
        logger=_Logger(),
        tracer=None,
        meter=_CountingMeter(),
        usage_reporter=None,
    )

    first = await generator._do_generate("Say hi as JSON.")
    second = await generator._do_generate("Say hi as JSON.")

    assert first.content.text == "hi"
    assert second.content.text == "hi"
    formats = ["format" in r.get("output_config", {}) for r in client.messages.requests]
    assert formats == [True, False, False]
