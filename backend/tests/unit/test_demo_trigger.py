"""Admin demo glass-break trigger and alert-ID search."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings
from app.core.deps import get_db
from app.core.security import create_access_token
from app.main import create_app
from app.persistence.pg.models import Alert, Base, Device, Event, House, Room


class FakeClipStore:
    def __init__(self) -> None:
        self.puts: list[dict[str, Any]] = []

    def put(self, house_id, event_id, data, content_type, captured_at, source_filename=None):  # type: ignore[no-untyped-def]
        self.puts.append(
            {"house_id": house_id, "event_id": event_id, "size": len(data), "name": source_filename}
        )
        return f"clips/{house_id}/evt-{event_id}.wav"

    def delete(self, key: str) -> None:
        return None


class FakeQueue:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def publish_inference_event(self, **kwargs: Any) -> str:
        self.messages.append(kwargs)
        return f"mid-{len(self.messages)}"


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Generator[dict[str, Any], None, None]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine)
    db = TestingSession()
    db.add(House(house_id=4, timezone="UTC", address_line="Cloud Way", postal_code="1"))
    db.add(Room(room_id=7, house_id=4, room_type="living", label="Living"))
    db.add(
        Device(
            device_id=9,
            room_id=7,
            house_id=4,
            device_type="audio",
            serial_no="SN-9",
            api_key_hash="h",
            status="enabled",
        )
    )
    db.commit()
    db.close()

    def _override() -> Generator[Session, None, None]:
        s = TestingSession()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    clips, queue = FakeClipStore(), FakeQueue()
    monkeypatch.setattr("app.persistence.ingest.service.ClipStore", lambda: clips)
    monkeypatch.setattr("app.persistence.ingest.service.QueuePublisher", lambda: queue)
    monkeypatch.setenv("DEMO_TRIGGERS_ENABLED", "true")
    get_settings.cache_clear()
    app = create_app()
    app.dependency_overrides[get_db] = _override
    admin, _ = create_access_token(subject=1, role="admin", house_ids=[])
    owner, _ = create_access_token(subject=2, role="owner", house_ids=[4])
    with TestClient(app) as client:
        yield {
            "client": client,
            "admin": {"Authorization": f"Bearer {admin}"},
            "owner": {"Authorization": f"Bearer {owner}"},
            "clips": clips,
            "queue": queue,
            "session": TestingSession,
            "monkeypatch": monkeypatch,
        }
    app.dependency_overrides.clear()
    get_settings.cache_clear()


def _seed_alert(session_factory: Any, *, age_seconds: int) -> int:
    db = session_factory()
    created = datetime.now(UTC) - timedelta(seconds=age_seconds)
    db.add(Event(event_id=100, device_id=9, house_id=4, captured_at=created, s3_key="k"))
    db.flush()
    alert = Alert(
        event_id=100,
        house_id=4,
        room_id=7,
        device_id=9,
        sound_type="glass_break",
        alert_category="security",
        severity="critical",
        confidence=0.9,
        created_at=created,
    )
    db.add(alert)
    db.commit()
    alert_id = int(alert.alert_id)
    db.close()
    return alert_id


def test_trigger_pushes_clip_through_ingest_as_the_device(env: dict[str, Any]) -> None:
    res = env["client"].post(
        "/api/admin/demo/glass-break", json={"house_id": 4}, headers=env["admin"]
    )
    assert res.status_code == 202, res.text
    body = res.json()
    assert body["device_id"] == 9 and body["room_id"] == 7 and body["house_id"] == 4
    assert body["suppressed_as_duplicate"] is False
    assert body["duplicate_window_seconds"] == 60
    assert env["clips"].puts[0]["name"] == "glass_break.wav"
    assert env["clips"].puts[0]["size"] > 1000
    message = env["queue"].messages[0]
    assert message["event_id"] == body["event_id"]
    assert message["device_id"] == 9 and message["house_id"] == 4
    db = env["session"]()
    event = db.get(Event, body["event_id"])
    assert event is not None and event.processing_state == "queued"
    db.close()


def test_trigger_reports_duplicate_inside_window(env: dict[str, Any]) -> None:
    alert_id = _seed_alert(env["session"], age_seconds=20)
    res = env["client"].post(
        "/api/admin/demo/glass-break", json={"device_id": 9}, headers=env["admin"]
    )
    assert res.status_code == 202, res.text
    body = res.json()
    assert body["suppressed_as_duplicate"] is True
    assert body["duplicate_of_alert_id"] == alert_id
    assert 30 <= body["retry_after_seconds"] <= 41
    # The clip still goes through the pipeline; the policy engine folds it into the alert.
    assert len(env["queue"].messages) == 1


def test_trigger_outside_window_is_not_duplicate(env: dict[str, Any]) -> None:
    _seed_alert(env["session"], age_seconds=120)
    res = env["client"].post(
        "/api/admin/demo/glass-break", json={"house_id": 4}, headers=env["admin"]
    )
    assert res.json()["suppressed_as_duplicate"] is False


def test_trigger_is_admin_only(env: dict[str, Any]) -> None:
    res = env["client"].post(
        "/api/admin/demo/glass-break", json={"house_id": 4}, headers=env["owner"]
    )
    assert res.status_code == 403
    assert env["queue"].messages == []


def test_trigger_hidden_when_flag_off(env: dict[str, Any]) -> None:
    env["monkeypatch"].setenv("DEMO_TRIGGERS_ENABLED", "false")
    get_settings.cache_clear()
    status = env["client"].get("/api/admin/demo", headers=env["admin"])
    assert status.json() == {"enabled": False}
    res = env["client"].post(
        "/api/admin/demo/glass-break", json={"house_id": 4}, headers=env["admin"]
    )
    assert res.status_code == 404
    assert env["queue"].messages == []


def test_trigger_requires_a_target_and_a_real_device(env: dict[str, Any]) -> None:
    client, headers = env["client"], env["admin"]
    assert client.post("/api/admin/demo/glass-break", json={}, headers=headers).status_code == 400
    assert (
        client.post(
            "/api/admin/demo/glass-break", json={"device_id": 999}, headers=headers
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/admin/demo/glass-break", json={"house_id": 1}, headers=headers
        ).status_code
        == 404
    )


def test_status_reports_enabled(env: dict[str, Any]) -> None:
    assert env["client"].get("/api/admin/demo", headers=env["admin"]).json() == {"enabled": True}


@pytest.mark.parametrize(("q", "expected"), [("3", 1), ("#3", 1), ("4", 0), ("abc", 0), ("3 ", 1)])
def test_alert_search_by_id_never_500s(env: dict[str, Any], q: str, expected: int) -> None:
    _seed_alert(env["session"], age_seconds=5)  # alert_id 1
    db = env["session"]()
    db.query(Alert).update({Alert.alert_id: 3})
    db.commit()
    db.close()
    res = env["client"].get("/api/alerts", params={"house_id": 4, "q": q}, headers=env["admin"])
    assert res.status_code == 200, res.text
    assert res.json()["total"] == expected
