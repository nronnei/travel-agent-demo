"""Bedrock Guardrails as Parlant's moderation service, on input and output.

Parlant checks each guest message (`moderation.customer`) before the turn
starts and each drafted reply (`moderation.agent`) before it's sent; this
service answers both with Bedrock's ApplyGuardrail.

What each check can do in Parlant 4.0.5:
- A flagged guest message is still stored and still reaches the model: the
  flag is only a label. `block_flagged_messages` stops the turn and sends a
  fixed reply instead.
- A flagged reply is regenerated, but only in blocking output. Streamed
  replies are delivered without the check.
- Masking (ANONYMIZED) can't change the stored text, so it counts as not
  flagged.

Env: PARLANT_BEDROCK_GUARDRAIL_ID turns it on; PARLANT_BEDROCK_GUARDRAIL_VERSION
(default DRAFT).
"""

import asyncio
import logging
import os
from collections.abc import Mapping
from functools import cache
from typing import Any

import boto3
import parlant.sdk as p
from opentelemetry import trace
from parlant.core.engines.compass.hooks import CompassHookResult
from parlant.core.nlp.moderation import (
    AgentModerationContext,
    CustomerModerationContext,
    ModerationCheck,
    ModerationService,
    ModerationTag,
)
from parlant.core.sessions import StatusEventData

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer("travel_agent.guardrails")

GUARDRAIL_ID_ENV = "PARLANT_BEDROCK_GUARDRAIL_ID"
PII_REPLY = (
    "Sorry, I can't help with that message. Please don't share card, passport or "
    "other ID numbers here, and let me know how I can help with your trip."
)
REFUSAL_REPLY = "Sorry, I can't help with that. I'm happy to keep planning your trip, though."
_REFUSAL_TAGS = {"jailbreak", "violence", "hate", "sexual", "harassment"}

_TAGS: dict[str, ModerationTag] = {
    "PROMPT_ATTACK": "jailbreak",
    "VIOLENCE": "violence",
    "HATE": "hate",
    "SEXUAL": "sexual",
    "INSULTS": "harassment",
    "MISCONDUCT": "illicit",
}


def guardrail_id() -> str | None:
    return os.environ.get(GUARDRAIL_ID_ENV) or None


@cache
def _client() -> Any:
    from .bedrock import region

    return boto3.client("bedrock-runtime", region_name=region())


def blocked_policies(response: Mapping[str, Any]) -> list[str]:
    """The policy types that BLOCKED, e.g. PROMPT_ATTACK or US_PASSPORT_NUMBER."""
    hits: list[str] = []
    for a in response.get("assessments", []):
        for f in a.get("contentPolicy", {}).get("filters", []):
            if f.get("action") == "BLOCKED":
                hits.append(f["type"])
        for t in a.get("topicPolicy", {}).get("topics", []):
            if t.get("action") == "BLOCKED":
                hits.append(f"topic:{t['name']}")
        sensitive = a.get("sensitiveInformationPolicy", {})
        for e in [*sensitive.get("piiEntities", []), *sensitive.get("regexes", [])]:
            if e.get("action") == "BLOCKED":
                hits.append(e.get("type") or e.get("name"))
    return hits


class BedrockGuardrailModeration(ModerationService):
    def __init__(self, guardrail: str, version: str) -> None:
        self.guardrail = guardrail
        self.version = version

    async def _check(self, text: str, source: str) -> ModerationCheck:
        with _tracer.start_as_current_span(f"guardrail {source.lower()}") as span:
            try:
                response = await asyncio.to_thread(
                    _client().apply_guardrail,
                    guardrailIdentifier=self.guardrail,
                    guardrailVersion=self.version,
                    source=source,
                    content=[{"text": {"text": text}}],
                )
            except Exception as err:  # noqa: BLE001 -- fail open, like Parlant's own moderation
                logger.warning("guardrail check failed: %s", type(err).__name__)
                span.set_attribute("guardrail.error", type(err).__name__)
                return ModerationCheck(flagged=False, tags=[])
            hits = blocked_policies(response)
            span.set_attributes(
                {
                    "guardrail.action": response.get("action", ""),
                    "guardrail.blocked": ",".join(hits),
                }
            )
        tags = sorted({_TAGS[h] for h in hits if h in _TAGS})
        return ModerationCheck(flagged=bool(hits), tags=tags)

    async def moderate_customer(self, context: CustomerModerationContext) -> ModerationCheck:
        return await self._check(context.message, "INPUT")

    async def moderate_agent(self, context: AgentModerationContext) -> ModerationCheck:
        return await self._check(context.message, "OUTPUT")


async def moderation_service(model: str, raw_args: Mapping[str, Any]) -> BedrockGuardrailModeration:
    """Registered as the bedrock provider's moderation model; `model` is the guardrail id."""
    return BedrockGuardrailModeration(
        model, os.environ.get("PARLANT_BEDROCK_GUARDRAIL_VERSION", "DRAFT")
    )


def model_routes() -> dict[str, p.ModelConfig]:
    """Routes for `p.Server(models=...)`; empty when no guardrail is set."""
    if not (gid := guardrail_id()):
        return {}
    config = p.ModelConfig(f"bedrock:{gid}")
    return {"moderation.customer": config, "moderation.agent": config}


async def block_flagged_messages(
    context: Any, payload: Any, exc: Exception | None
) -> CompassHookResult:
    """`on_acknowledging`: answers a flagged guest message with a fixed reply.

    Bailing skips the engine's closing `ready` status, so this sends it too;
    without it the client keeps waiting for the turn to end.
    """
    event = context.interaction.last_customer_message_event
    if not event or not event.data.get("flagged"):
        return CompassHookResult.CALL_NEXT
    tags = set(event.data.get("groups") or [])
    reply = REFUSAL_REPLY if tags & _REFUSAL_TAGS else PII_REPLY
    emitter = context.session_event_emitter
    trace_id = context.tracer.trace_id
    await emitter.emit_message_event(trace_id=trace_id, data=reply)
    await emitter.emit_status_event(
        trace_id=trace_id, data=StatusEventData(status="ready", data={"stage": "completed"})
    )
    return CompassHookResult.BAIL


def install_hooks(container: Any) -> None:
    if guardrail_id():
        container[p.CompassHooks].on_acknowledging.append(block_flagged_messages)
