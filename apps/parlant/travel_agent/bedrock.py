"""Runs Parlant's Claude and embedding calls on Amazon Bedrock.

Parlant 4.0.5 has no Bedrock adapter, so this registers a `bedrock` model
provider that reuses Parlant's own Anthropic generators with the Anthropic
SDK's Bedrock client, and embeds with Titan Text Embeddings V2 instead of
Voyage. No LiteLLM.

Parlant keeps using bare model names (`claude-sonnet-5-5`), which its
per-model checks (adaptive thinking, sampling parameters, cache sizes) and
the cost dashboard expect. The client adds the inference-profile prefix only
on the way out.

Credentials come from the standard AWS chain (env keys, profile, or
`AWS_BEARER_TOKEN_BEDROCK`).

Env:
  AWS_REGION                       Bedrock region (default us-west-2)
  PARLANT_BEDROCK_MODEL_PREFIX     inference-profile prefix (default `us.anthropic.`)
  PARLANT_BEDROCK_EMBEDDING_MODEL  default `amazon.titan-embed-text-v2:0`
  PARLANT_REPLY_EFFORT             write every reply at this effort's model (e.g. `high`
                                   for Sonnet), whatever effort the turn runs at
  PARLANT_SYSTEM_CACHE_SPLIT=1     add a cache breakpoint before the per-guest part of
                                   the system prompt (guest name, variables, rules)
"""

import asyncio
import json
import math
import os
from collections.abc import Mapping
from typing import Any, cast, override

import boto3
import parlant.bin.server as parlant_server
from anthropic import AsyncAnthropicBedrock
from anthropic._models import FinalRequestOptions
from botocore.config import Config
from opentelemetry import trace
from parlant.adapters.nlp.anthropic_service import (
    _ANTHROPIC_MAX_RETRIES,
    _ANTHROPIC_TIMEOUT,
    AnthropicNoJSONError,
    AnthropicReactGenerator,
    RoutedAnthropicSchematicGenerator,
    _anthropic_schematic_default,
)
from parlant.adapters.nlp.common import (
    decorate_schematic_generator,
    parlant_client_headers,
    validate_model_arguments,
    validate_service_tier,
    with_client_identity,
)
from parlant.core.container import Container
from parlant.core.loggers import Logger
from parlant.core.meter import Meter
from parlant.core.nlp.common import UsageInfo
from parlant.core.nlp.embedding import BaseEmbedder, EmbeddingResult
from parlant.core.nlp.generation import SchematicGenerationResult, T
from parlant.core.nlp.model_routing import (
    ModelCapability,
    ModelConfig,
    ModelImplementationRegistry,
)
from parlant.core.nlp.tokenization import EstimatingTokenizer
from parlant.core.tracer import Tracer
from parlant.core.usage_reporter import UsageReporter

from . import guardrails

PROVIDER = "bedrock"
EMBEDDING_TRACER = "travel_agent.embeddings"
DEFAULT_REGION = "us-west-2"
DEFAULT_MODEL_PREFIX = "us.anthropic."
DEFAULT_EMBEDDING_MODEL = "amazon.titan-embed-text-v2:0"
SYSTEM_SPLIT_MARKER = "\n## The user you're interacting with"
MAX_CACHE_BREAKPOINTS = 4
EMBEDDING_DIMENSIONS = 1024
EMBEDDING_CONCURRENCY = 8
_PATCHED = "_travel_agent_bedrock_provider"


def region() -> str:
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or DEFAULT_REGION


def bedrock_model_id(model: str) -> str:
    """The Bedrock inference-profile id for a bare Claude model name."""
    if not model.startswith("claude-"):
        return model
    return os.environ.get("PARLANT_BEDROCK_MODEL_PREFIX", DEFAULT_MODEL_PREFIX) + model


class BedrockClaudeClient(AsyncAnthropicBedrock):
    """The SDK's Bedrock client, taking Parlant's requests as they are.

    Adds the inference-profile prefix to bare model names, and drops
    `service_tier`, whose Anthropic values (`standard_only`, `auto`) Bedrock
    rejects with a 400.
    """

    @override
    async def _prepare_options(self, options: FinalRequestOptions) -> FinalRequestOptions:
        data = options.json_data
        if isinstance(data, dict):
            data = {key: value for key, value in data.items() if key != "service_tier"}
            if isinstance(data.get("model"), str):
                data["model"] = bedrock_model_id(data["model"])
            if os.environ.get("PARLANT_SYSTEM_CACHE_SPLIT") == "1":
                data = split_system_for_cache(data)
            options = options.model_copy(update={"json_data": data})
        return await super()._prepare_options(options)


def _count_breakpoints(value: Any) -> int:
    if isinstance(value, dict):
        return ("cache_control" in value) + sum(_count_breakpoints(v) for v in value.values())
    if isinstance(value, list):
        return sum(_count_breakpoints(v) for v in value)
    return 0


def split_system_for_cache(data: dict[str, Any]) -> dict[str, Any]:
    """Caches the fixed start of the system prompt on its own.

    Parlant sends the system prompt as one cached block, but its end changes
    from turn to turn (the guest brief and the matched rules), so a change
    there also misses the fixed start. This splits the block where the
    per-guest part begins and puts a breakpoint on the fixed start.
    """
    system = data.get("system")
    if not isinstance(system, list) or not system:
        return data
    first = system[0]
    text = first.get("text") if isinstance(first, dict) else None
    if not isinstance(text, str) or SYSTEM_SPLIT_MARKER not in text:
        return data
    if _count_breakpoints(data) >= MAX_CACHE_BREAKPOINTS:
        return data
    head, tail = text.split(SYSTEM_SPLIT_MARKER, 1)
    fixed = {"type": "text", "text": head, "cache_control": {"type": "ephemeral"}}
    rest = {**first, "text": SYSTEM_SPLIT_MARKER + tail}
    return {**data, "system": [fixed, rest, *system[1:]]}


def claude_client() -> BedrockClaudeClient:
    return with_client_identity(
        BedrockClaudeClient(
            aws_region=region(),
            default_headers=parlant_client_headers(),
            timeout=_ANTHROPIC_TIMEOUT,
            max_retries=_ANTHROPIC_MAX_RETRIES,
        )
    )


class CharEstimatingTokenizer(EstimatingTokenizer):
    """About four characters a token. Bedrock has no token-counting endpoint."""

    @override
    async def estimate_token_count(self, prompt: str) -> int:
        return math.ceil(len(prompt) / 4)


class BedrockSchematicGenerator(RoutedAnthropicSchematicGenerator[T]):
    """Parlant's Anthropic structured-output generator, on the Bedrock client.

    The parent builds its own Anthropic API client from `api_key`; it is
    replaced before any request, so the placeholder key is never sent.
    """

    def __init__(self, *, client: BedrockClaudeClient, **kwargs: Any) -> None:
        super().__init__(api_key="unused-on-bedrock", provider_name=PROVIDER, **kwargs)
        self._client = client
        self._estimating_tokenizer = CharEstimatingTokenizer()

    @property
    @override
    def id(self) -> str:
        return f"{PROVIDER}/{self.model_name}"

    @property
    @override
    def tokenizer(self) -> EstimatingTokenizer:
        return self._estimating_tokenizer

    @override
    async def _do_generate(
        self,
        prompt: Any,
        hints: Mapping[str, Any] = {},
    ) -> SchematicGenerationResult[T]:
        """Drops the JSON schema for this generator when a schema call returns no JSON.

        Since 2026-12-07 Sonnet 5.5 on Bedrock refuses some of Parlant's start-up
        rule-indexing prompts (stop reason `refusal`, no output) when a schema is
        attached, and answers the same prompt without one. Parlant already parses
        free-text JSON for models that reject schemas, so this uses that path.
        """
        try:
            return await super()._do_generate(prompt, hints)
        except AnthropicNoJSONError:
            if self._structured_outputs_supported is False:
                raise
            self.logger.warning(
                f"{self.model_name} returned no JSON for {self.schema.__name__} with a "
                "schema; retrying, and continuing, without one."
            )
            self._structured_outputs_supported = False
            return await super()._do_generate(prompt, hints)


class BedrockReactGenerator(AnthropicReactGenerator):
    """Parlant's Anthropic reply generator, on the Bedrock client."""

    @property
    @override
    def id(self) -> str:
        return f"{PROVIDER}/{self.model}"


class TitanEmbedder(BaseEmbedder):
    """Titan Text Embeddings V2: one text per request, 1024 normalized dimensions."""

    def __init__(
        self,
        *,
        model_name: str,
        logger: Logger,
        tracer: Tracer,
        meter: Meter,
        usage_reporter: UsageReporter | None = None,
        client: Any = None,
    ) -> None:
        super().__init__(logger, tracer, meter, model_name, usage_reporter, provider_name=PROVIDER)
        self._client = client or boto3.client(
            "bedrock-runtime",
            region_name=region(),
            config=Config(retries={"mode": "adaptive", "max_attempts": 8}),
        )
        self._tokenizer = CharEstimatingTokenizer()
        self._limit = asyncio.Semaphore(EMBEDDING_CONCURRENCY)

    @property
    @override
    def id(self) -> str:
        return f"{PROVIDER}/{self.model_name}"

    @property
    @override
    def max_tokens(self) -> int:
        return 8192

    @property
    @override
    def dimensions(self) -> int:
        return EMBEDDING_DIMENSIONS

    @property
    @override
    def tokenizer(self) -> EstimatingTokenizer:
        return self._tokenizer

    def _embed_one(self, text: str) -> tuple[list[float], int]:
        response = self._client.invoke_model(
            modelId=self.model_name,
            contentType="application/json",
            accept="application/json",
            body=json.dumps(
                {"inputText": text, "dimensions": EMBEDDING_DIMENSIONS, "normalize": True}
            ),
        )
        payload = json.loads(response["body"].read())
        return payload["embedding"], int(payload.get("inputTextTokenCount", 0))

    async def _embed_limited(self, text: str) -> tuple[list[float], int]:
        async with self._limit:
            return await asyncio.to_thread(self._embed_one, text)

    @override
    async def do_embed(
        self,
        texts: list[str],
        hints: Mapping[str, Any] = {},
    ) -> EmbeddingResult:
        results = await asyncio.gather(*(self._embed_limited(text) for text in texts))
        self._record_usage(sum(tokens for _, tokens in results), len(texts))
        return EmbeddingResult(
            vectors=[vector for vector, _ in results],
            usage=UsageInfo(
                input_tokens=sum(tokens for _, tokens in results),
                output_tokens=0,
                requests=len(texts),
            ),
        )

    def _record_usage(self, input_tokens: int, texts: int) -> None:
        """One GenAI span per batch, so the collector's token rule counts Titan like Claude."""
        tracer = trace.get_tracer(EMBEDDING_TRACER)
        with tracer.start_as_current_span(f"embeddings {self.model_name}") as span:
            span.set_attributes(
                {
                    "gen_ai.operation.name": "embeddings",
                    "gen_ai.provider.name": "aws.bedrock",
                    "gen_ai.request.model": self.model_name,
                    "gen_ai.response.model": self.model_name,
                    "gen_ai.usage.input_tokens": input_tokens,
                    "gen_ai.usage.output_tokens": 0,
                    "gen_ai.usage.cache_read.input_tokens": 0,
                    "gen_ai.usage.cache_write.input_tokens": 0,
                    "travel_agent.embeddings.texts": texts,
                }
            )


def react_model_resolver(route: str, qualifiers: Mapping[str, str]) -> ModelConfig:
    """Parlant's Anthropic effort split: Haiku up to medium, Sonnet at high, Opus at max.

    `PARLANT_REPLY_EFFORT` pins the reply model, so a turn can run at a lower
    effort (fewer rule-matching calls) and still reply with Sonnet.
    """
    effort = os.environ.get("PARLANT_REPLY_EFFORT", "").strip().lower() or qualifiers.get("effort")
    model, reasoning = {
        "min": ("claude-haiku-5-5", "minimal"),
        "low": ("claude-haiku-5-5", "low"),
        "medium": ("claude-haiku-5-5", "medium"),
        "high": ("claude-sonnet-5-5", "high"),
        "max": ("claude-opus-5-5", "high"),
    }.get(effort or "", ("claude-haiku-5-5", "low"))
    return ModelConfig(f"{PROVIDER}:{model}", reasoning=reasoning)


def register_bedrock_models(registry: ModelImplementationRegistry, container: Container) -> None:
    logger = container[Logger]
    tracer = container[Tracer]
    meter = container[Meter]
    usage = container[UsageReporter]
    client = claude_client()

    async def schematic(
        model: str, schema: type[Any], raw_args: Mapping[str, Any]
    ) -> BedrockSchematicGenerator[Any]:
        validate_model_arguments(PROVIDER, raw_args, set())
        generator = BedrockSchematicGenerator[schema](  # type: ignore[valid-type]
            client=client,
            model_name=model,
            logger=logger,
            tracer=tracer,
            meter=meter,
            usage_reporter=usage,
        )
        return cast(BedrockSchematicGenerator[Any], decorate_schematic_generator(generator, tracer))

    async def react(model: str, raw_args: Mapping[str, Any]) -> BedrockReactGenerator:
        args = validate_model_arguments(PROVIDER, raw_args, {"max_tokens", "service_tier"})
        if "service_tier" in args:
            args["service_tier"] = validate_service_tier(PROVIDER, args["service_tier"])
        return BedrockReactGenerator(
            model=model,
            logger=logger,
            usage_reporter=usage,
            client=client,
            provider_name=PROVIDER,
            **args,
        )

    async def embedding(model: str, raw_args: Mapping[str, Any]) -> TitanEmbedder:
        validate_model_arguments(PROVIDER, raw_args, set())
        return TitanEmbedder(
            model_name=model, logger=logger, tracer=tracer, meter=meter, usage_reporter=usage
        )

    async def tokenizer(model: str, raw_args: Mapping[str, Any]) -> CharEstimatingTokenizer:
        return CharEstimatingTokenizer()

    registry.register_schematic(PROVIDER, schematic, default=_anthropic_schematic_default)
    registry.register(PROVIDER, ModelCapability.REACT, react, default=react_model_resolver)
    registry.register(
        PROVIDER,
        ModelCapability.EMBEDDING,
        embedding,
        default=os.environ.get("PARLANT_BEDROCK_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL),
    )
    registry.register(PROVIDER, ModelCapability.TOKENIZER, tokenizer, default="claude-haiku-5-5")
    registry.register(PROVIDER, ModelCapability.MODERATION, guardrails.moderation_service)


def install() -> None:
    """Makes `bedrock` a model provider Parlant can route to. Idempotent.

    Parlant builds its model registry after `configure_container` hooks run, so
    this wraps the function that fills the registry with provider loaders.
    """
    if getattr(parlant_server, _PATCHED, False):
        return
    register_loaders = parlant_server.register_model_implementation_loaders

    def with_bedrock(registry: ModelImplementationRegistry, container: Container) -> None:
        register_loaders(registry, container)
        registry.register_provider_loader(
            PROVIDER, lambda: register_bedrock_models(registry, container)
        )

    parlant_server.register_model_implementation_loaders = with_bedrock
    setattr(parlant_server, _PATCHED, True)
