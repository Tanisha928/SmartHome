from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from app.ai.triage_agent import (
    TOOLS,
    TriageAgent,
    TriageError,
    run_and_store,
    serialize_triage,
    supports_effort,
    uses_runtime_endpoint,
)
from app.workers.model_worker import ModelWorker

VERDICT = {
    "verdict": "likely_false",
    "urgency": "routine",
    "summary": "Dog bark in the living room; most past dog-bark alerts here were dismissed.",
    "reasons": ["3 of 4 past dog-bark alerts were false positives", "device healthy"],
    "recommended_action": "monitor",
    "owner_message": "We heard what sounds like a dog barking in the living room.",
}


class FakeContext:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def alert_snapshot(self, alert_id: int) -> dict[str, Any] | None:
        if alert_id != 7:
            return None
        return {
            "alert_id": 7,
            "event_id": 70,
            "house_id": 3,
            "device_id": 9,
            "sound_type": "dog_bark",
            "severity": "low",
        }

    def recent_house_alerts(self, house_id: int, hours: int, exclude_alert_id: int) -> Any:
        self.calls.append(f"recent:{house_id}:{hours}:{exclude_alert_id}")
        return {"window_hours": hours, "alerts": []}

    def sound_history(self, house_id: int, sound_type: str) -> Any:
        self.calls.append(f"history:{house_id}:{sound_type}")
        return {"this_house": {"total": 4, "false_positive_rate": 0.75}}

    def device_health(self, device_id: int) -> Any:
        self.calls.append(f"device:{device_id}")
        return {"connection": "online"}

    def classifier_output(self, event_id: int) -> Any:
        self.calls.append(f"classifier:{event_id}")
        return None


def _use(name: str, tool_input: dict[str, Any], use_id: str) -> Any:
    return SimpleNamespace(type="tool_use", name=name, input=tool_input, id=use_id)


def _response(*blocks: Any, stop: str = "tool_use") -> Any:
    return SimpleNamespace(
        content=list(blocks), stop_reason=stop, model="anthropic.claude-opus-5-5"
    )


class FakeClient:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = responses
        self.requests: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        # Snapshot: the agent mutates its message list after each call.
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


def test_agent_gathers_evidence_then_submits_verdict() -> None:
    client = FakeClient(
        [
            _response(
                _use("get_sound_history", {}, "t1"),
                _use("get_recent_house_alerts", {"hours": 6}, "t2"),
            ),
            _response(_use("submit_triage", VERDICT, "t3")),
        ]
    )
    context = FakeContext()
    result = TriageAgent(context, client=client, model="m", effort="low").run(7)

    assert result.verdict == VERDICT
    assert result.tool_calls == ["get_sound_history", "get_recent_house_alerts", "submit_triage"]
    assert context.calls == ["history:3:dog_bark", "recent:3:6:7"]
    first, second = client.requests
    assert first["output_config"] == {"effort": "low"}
    assert "thinking" not in first and "tool_choice" not in first
    tool_results = second["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in tool_results] == ["t1", "t2"]
    assert json.loads(tool_results[0]["content"])["this_house"]["false_positive_rate"] == 0.75


def test_agent_nudges_once_when_model_answers_in_prose() -> None:
    client = FakeClient(
        [
            _response(SimpleNamespace(type="text", text="Looks benign."), stop="end_turn"),
            _response(_use("submit_triage", VERDICT, "t1")),
        ]
    )
    result = TriageAgent(FakeContext(), client=client, model="m", effort="low").run(7)
    assert result.verdict["verdict"] == "likely_false"
    assert client.requests[1]["messages"][-1]["content"].startswith("Call submit_triage")


def test_agent_stops_on_refusal() -> None:
    client = FakeClient([_response(stop="refusal")])
    with pytest.raises(TriageError):
        TriageAgent(FakeContext(), client=client, model="m", effort="low").run(7)


def test_tools_are_strict_and_closed() -> None:
    for tool in TOOLS:
        assert tool["strict"] is True
        assert tool["input_schema"]["additionalProperties"] is False


class MemoryStore:
    def __init__(self) -> None:
        self.saved: list[dict[str, Any]] = []

    def save(self, alert_id: int, doc: dict[str, Any]) -> None:
        self.saved.append({"alert_id": alert_id, **doc})


def test_run_and_store_records_failure_without_raising() -> None:
    def broken_agent(_context: Any) -> Any:
        raise RuntimeError("AccessDeniedException: no model access")

    store = MemoryStore()
    doc = run_and_store(7, context=FakeContext(), store=store, agent_factory=broken_agent)
    assert doc["status"] == "failed"
    assert [d["status"] for d in store.saved] == ["running", "failed"]


def test_run_and_store_saves_complete_verdict() -> None:
    client = FakeClient([_response(_use("submit_triage", VERDICT, "t1"))])
    store = MemoryStore()
    doc = run_and_store(
        7,
        context=FakeContext(),
        store=store,
        agent_factory=lambda ctx: TriageAgent(ctx, client=client, model="m", effort="low"),
    )
    assert doc["status"] == "complete"
    assert store.saved[-1]["recommended_action"] == "monitor"


def test_owner_view_hides_reasoning_and_model() -> None:
    doc = {"status": "complete", **VERDICT, "model": "m", "tool_calls": ["x"], "alert_id": 7}
    owner = serialize_triage(doc, owner_view=True)
    assert owner is not None
    assert "summary" not in owner and "reasons" not in owner and "model" not in owner
    assert owner["owner_message"] == VERDICT["owner_message"]
    admin = serialize_triage(doc, owner_view=False)
    assert admin is not None and admin["reasons"] == VERDICT["reasons"]
    assert serialize_triage(None, owner_view=True) is None


class _Queue:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def receive_message(self, **_kwargs: Any) -> dict[str, Any]:
        body = {"event_id": 1, "house_id": 2, "device_id": 3, "s3_key": "clips/x.wav"}
        return {"Messages": [{"Body": json.dumps(body), "ReceiptHandle": "r"}]}

    def delete_message(self, *, ReceiptHandle: str, **_kwargs: Any) -> None:
        self.deleted.append(ReceiptHandle)


class _Clips:
    def get_bytes(self, _key: str) -> bytes:
        return b"audio"


class _Classifier:
    def classify(self, _clip: bytes, *, filename: str = "") -> list[Any]:
        return [SimpleNamespace(label="dog_bark", confidence=0.9)]


@pytest.mark.parametrize(
    ("decision", "alert_id", "expected"),
    [
        ("alert_created", 42, [42]),
        ("below_threshold", None, []),
        ("duplicate_suppressed", None, []),
    ],
)
def test_worker_hands_new_alerts_to_triage_after_commit(
    monkeypatch: pytest.MonkeyPatch, decision: str, alert_id: int | None, expected: list[int]
) -> None:
    monkeypatch.setattr("app.workers.model_worker.prepare_clip", lambda raw, max_bytes: raw)
    monkeypatch.setattr("app.workers.model_worker.clip_features", lambda clip: {})
    order: list[str] = []
    triaged: list[int] = []

    class Policy:
        def handle(self, _result: dict[str, Any]) -> Any:
            return SimpleNamespace(event_id=1, decision=decision, alert_id=alert_id)

    def on_alert(value: int) -> None:
        order.append("triage")
        triaged.append(value)

    worker = ModelWorker(
        queue=_Queue(),  # type: ignore[arg-type]
        queue_url="q",
        clip_store=_Clips(),  # type: ignore[arg-type]
        classifier=_Classifier(),  # type: ignore[arg-type]
        policy_engine=Policy(),  # type: ignore[arg-type]
        commit=lambda: order.append("commit"),
        on_alert=on_alert,
    )
    worker.run_once()
    assert triaged == expected
    if expected:
        assert order == ["commit", "triage"]


def test_worker_survives_triage_hook_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.workers.model_worker.prepare_clip", lambda raw, max_bytes: raw)
    monkeypatch.setattr("app.workers.model_worker.clip_features", lambda clip: {})
    queue = _Queue()

    class Policy:
        def handle(self, _result: dict[str, Any]) -> Any:
            return SimpleNamespace(event_id=1, decision="alert_created", alert_id=5)

    def on_alert(_value: int) -> None:
        raise RuntimeError("pool closed")

    worker = ModelWorker(
        queue=queue,  # type: ignore[arg-type]
        queue_url="q",
        clip_store=_Clips(),  # type: ignore[arg-type]
        classifier=_Classifier(),  # type: ignore[arg-type]
        policy_engine=Policy(),  # type: ignore[arg-type]
        on_alert=on_alert,
    )
    assert worker.run_once() == 1
    assert queue.deleted == ["r"]


def test_haiku_profile_routes_to_runtime_without_effort() -> None:
    haiku = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    assert uses_runtime_endpoint(haiku) and not supports_effort(haiku)
    assert not uses_runtime_endpoint("anthropic.claude-opus-5-5")
    assert supports_effort("anthropic.claude-opus-5-5")
    client = FakeClient([_response(_use("submit_triage", VERDICT, "t1"))])
    TriageAgent(FakeContext(), client=client, model=haiku, effort="low").run(7)
    assert "output_config" not in client.requests[0]
