"""AI triage agent: Claude on Amazon Bedrock investigates a new alert with read-only tools.

Runs after the alert is stored and notifications are dispatched, so it never delays the alarm.
Claude decides which facts to pull (recent alerts in the house, this sound's false-alarm history,
device health, the classifier's runner-up labels), then files a verdict with `submit_triage`.
The verdict is advice for the operator and the owner; it never changes alert state.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.core.config import get_settings
from app.core.logging import get_logger

log = get_logger(__name__)

MAX_TURNS = 6

SYSTEM_PROMPT = """\
You triage alerts for a smart-home safety platform. Microphones in each room send short audio \
clips to a sound classifier; when a sound (glass breaking, a smoke alarm, a scream, a fall, a \
car crash, a dog barking, and so on) scores above its threshold, an alert is raised and the \
household is notified. Your job is to help the people who receive that alert decide how \
urgently to act.

You get the alert itself. Use the tools to look at the evidence around it: other recent alerts \
in the same house, how often this sound has turned out to be a false alarm, whether the device \
is healthy, and which other labels the classifier considered. Call only the tools that would \
change your judgement; two or three calls is usually enough.

Then call submit_triage exactly once. Base the verdict on the evidence you gathered, and name \
that evidence in your reasons (for example "3 of the last 4 dog-bark alerts here were marked \
false positives" or "a smoke alarm in the kitchen 2 minutes earlier"). When evidence is thin, \
say so and choose "uncertain" rather than guessing. Never recommend dismissing a life-safety \
sound (smoke or CO alarm, scream, fall, crash, gunshot) on statistics alone.

The owner_message goes to the homeowner, who is not technical: one or two calm, plain \
sentences saying what was heard, where, and what to do. Don't mention confidence scores, \
models, thresholds or this triage process in it."""

TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_recent_house_alerts",
        "description": (
            "Other alerts in the same house within the last N hours (newest first, max 25): "
            "sound type, severity, state (false_positive means a person dismissed it), room "
            "and time. Use it to spot corroborating sounds or a run of repeats."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "hours": {"type": "integer", "description": "Look-back window, 1 to 168."}
            },
            "required": ["hours"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "get_sound_history",
        "description": (
            "How alerts for this alert's sound type have been resolved, in this house and "
            "across all houses: totals by state and the false-positive rate."
        ),
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "get_device_health",
        "description": (
            "Status of the microphone that raised the alert: connection, Wi-Fi signal, seconds "
            "since its last heartbeat, and its clip decisions in the last hour (many alerts or "
            "duplicates from one device in an hour can mean a noisy or faulty device)."
        ),
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "get_classifier_output",
        "description": (
            "The sound classifier's top predictions for this clip with their scores, the "
            "threshold it had to beat, and the model name. A close runner-up label or a "
            "score barely over the threshold weakens the alert."
        ),
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "submit_triage",
        "description": "File the final triage verdict. Call exactly once, as the last step.",
        "input_schema": {
            "type": "object",
            "properties": {
                "verdict": {
                    "type": "string",
                    "enum": ["likely_real", "uncertain", "likely_false"],
                },
                "urgency": {"type": "string", "enum": ["immediate", "soon", "routine"]},
                "summary": {
                    "type": "string",
                    "description": "One or two sentences for the operator.",
                },
                "reasons": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "2 to 4 short evidence-based reasons.",
                },
                "recommended_action": {
                    "type": "string",
                    "enum": ["call_emergency_services", "check_now", "monitor", "dismiss"],
                },
                "owner_message": {
                    "type": "string",
                    "description": "Plain-language note for the homeowner.",
                },
            },
            "required": [
                "verdict",
                "urgency",
                "summary",
                "reasons",
                "recommended_action",
                "owner_message",
            ],
            "additionalProperties": False,
        },
        "strict": True,
    },
]


class TriageContext(Protocol):
    def alert_snapshot(self, alert_id: int) -> dict[str, Any] | None: ...
    def recent_house_alerts(
        self, house_id: int, hours: int, exclude_alert_id: int
    ) -> dict[str, Any]: ...
    def sound_history(self, house_id: int, sound_type: str) -> dict[str, Any]: ...
    def device_health(self, device_id: int) -> dict[str, Any] | None: ...
    def classifier_output(self, event_id: int) -> dict[str, Any] | None: ...


class TriageError(RuntimeError):
    pass


@dataclass
class TriageResult:
    verdict: dict[str, Any]
    tool_calls: list[str] = field(default_factory=list)
    model: str = ""
    elapsed_ms: int = 0

    def to_doc(self) -> dict[str, Any]:
        return {
            "status": "complete",
            **self.verdict,
            "tool_calls": self.tool_calls,
            "model": self.model,
            "elapsed_ms": self.elapsed_ms,
        }


def uses_runtime_endpoint(model: str) -> bool:
    """Inference-profile and dated IDs (us.anthropic.claude-haiku-4-5-20251001-v1:0) are served
    by bedrock-runtime; bare `anthropic.claude-*` IDs for Claude 4.7+ by bedrock-mantle."""
    return model.split(".", 1)[0] in {"us", "eu", "apac", "global"} or ":" in model


def supports_effort(model: str) -> bool:
    return "haiku-4-5" not in model


def build_client() -> Any:
    """Claude on Bedrock, credentials from the default AWS chain (the instance role).

    With TRIAGE_FALLBACK_MODEL set, the refusal-fallback middleware retries a refused request on
    that model, since Bedrock has no server-side `fallbacks`.
    """
    from anthropic import AnthropicBedrock, AnthropicBedrockMantle, BetaRefusalFallbackMiddleware

    settings = get_settings()
    middleware = (
        [BetaRefusalFallbackMiddleware([{"model": settings.triage_fallback_model}])]
        if settings.triage_fallback_model
        else None
    )
    client_cls = (
        AnthropicBedrock if uses_runtime_endpoint(settings.triage_model) else AnthropicBedrockMantle
    )
    return client_cls(
        aws_region=settings.triage_region or settings.aws_region,
        max_retries=2,
        timeout=60.0,
        middleware=middleware,
    )


class TriageAgent:
    def __init__(
        self,
        context: TriageContext,
        *,
        client: Any | None = None,
        client_factory: Callable[[], Any] = build_client,
        model: str | None = None,
        effort: str | None = None,
    ) -> None:
        settings = get_settings()
        self.context = context
        self._client = client
        self._client_factory = client_factory
        self.model = model or settings.triage_model
        self.effort = effort or settings.triage_effort

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = self._client_factory()
        return self._client

    def _run_tool(self, name: str, args: dict[str, Any], alert: dict[str, Any]) -> Any:
        if name == "get_recent_house_alerts":
            return self.context.recent_house_alerts(
                int(alert["house_id"]), int(args.get("hours", 24)), int(alert["alert_id"])
            )
        if name == "get_sound_history":
            return self.context.sound_history(int(alert["house_id"]), str(alert["sound_type"]))
        if name == "get_device_health":
            return self.context.device_health(int(alert["device_id"]))
        if name == "get_classifier_output":
            return self.context.classifier_output(int(alert["event_id"]))
        raise TriageError(f"unknown tool {name}")

    def run(self, alert_id: int) -> TriageResult:
        alert = self.context.alert_snapshot(alert_id)
        if alert is None:
            raise TriageError(f"alert {alert_id} not found")
        started = time.perf_counter()
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": "Triage this new alert:\n" + json.dumps(alert, indent=2),
            }
        ]
        tool_calls: list[str] = []
        nudged = False
        for _ in range(MAX_TURNS):
            extra: dict[str, Any] = {}
            if self.effort and supports_effort(self.model):
                extra["output_config"] = {"effort": self.effort}
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=8000,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=messages,
                **extra,
            )
            if response.stop_reason == "refusal":
                raise TriageError("model declined to triage this alert")
            messages.append({"role": "assistant", "content": response.content})
            uses = [block for block in response.content if block.type == "tool_use"]
            for use in uses:
                if use.name == "submit_triage":
                    tool_calls.append("submit_triage")
                    return TriageResult(
                        verdict=dict(use.input),
                        tool_calls=tool_calls,
                        model=str(getattr(response, "model", self.model)),
                        elapsed_ms=int((time.perf_counter() - started) * 1000),
                    )
            if response.stop_reason == "max_tokens":
                raise TriageError("ran out of output tokens before a verdict")
            if not uses:
                if nudged:
                    raise TriageError("model ended without calling submit_triage")
                nudged = True
                messages.append(
                    {"role": "user", "content": "Call submit_triage now with your verdict."}
                )
                continue
            results = []
            for use in uses:
                tool_calls.append(use.name)
                try:
                    output: Any = self._run_tool(use.name, dict(use.input), alert)
                    content, is_error = json.dumps(output, default=str), False
                except TriageError as exc:
                    content, is_error = str(exc), True
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": use.id,
                        "content": content,
                        "is_error": is_error,
                    }
                )
            messages.append({"role": "user", "content": results})
        raise TriageError(f"no verdict after {MAX_TURNS} turns")


def run_and_store(
    alert_id: int,
    *,
    context: TriageContext,
    store: Any,
    agent_factory: Callable[[TriageContext], TriageAgent] = TriageAgent,
) -> dict[str, Any]:
    """Triage one alert and persist the outcome; failures are stored, never raised."""
    store.save(alert_id, {"status": "running"})
    try:
        doc = agent_factory(context).run(alert_id).to_doc()
    except Exception as exc:  # Bedrock down, no model access, refusal: the alert still stands
        log.warning("triage_failed", alert_id=alert_id, error=str(exc))
        doc = {"status": "failed", "error": str(exc)[:300]}
    store.save(alert_id, doc)
    log.info("triage_done", alert_id=alert_id, status=doc["status"])
    return doc


OWNER_FIELDS = ("status", "verdict", "urgency", "recommended_action", "owner_message", "updated_at")


def serialize_triage(doc: dict[str, Any] | None, *, owner_view: bool) -> dict[str, Any] | None:
    """Admins see the full reasoning; owners see only the plain-language advice."""
    if doc is None:
        return None
    if owner_view:
        return {key: doc[key] for key in OWNER_FIELDS if key in doc}
    return {key: value for key, value in doc.items() if key != "alert_id"}
