"""Regressions found in the Dec 1 end-to-end run against a live stack."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pydantic import BaseModel, ValidationError

from app.alerts.api import _serialize_detail
from app.core.config import get_settings
from app.core.emails import ContactEmail
from app.persistence.jobs.retention_job import _iso_z
from app.persistence.s3.clip_store import ClipStore


class _EmailModel(BaseModel):
    email: ContactEmail


def test_contact_email_accepts_seeded_local_domain() -> None:
    # EmailStr rejected *@smarthome.local, so admins could not link a house to a demo owner.
    assert _EmailModel(email="owner1@SmartHome.Local").email == "owner1@smarthome.local"


@pytest.mark.parametrize(
    "bad", ["no-at-sign", "a@b", "a..b@example.com", "@example.com", "a@-x.com"]
)
def test_contact_email_rejects_malformed(bad: str) -> None:
    with pytest.raises(ValidationError):
        _EmailModel(email=bad)


def test_iso_z_never_double_suffixes() -> None:
    assert _iso_z(datetime(2026, 12, 2, 3, 0, tzinfo=UTC)) == "2026-12-02T03:00:00Z"
    assert _iso_z(datetime(2026, 12, 2, 3, 0)) == "2026-12-02T03:00:00Z"


def _alert() -> SimpleNamespace:
    return SimpleNamespace(
        alert_id=1,
        event_id=2,
        house_id=3,
        room_id=4,
        device_id=5,
        alert_category="security",
        sound_type="glass_break",
        confidence=0.97,
        severity="high",
        state="new",
        suppressed_count=0,
        version=1,
        created_at=None,
        updated_at=None,
    )


def test_alert_detail_includes_signed_clip_url() -> None:
    bundle = {"alert": _alert(), "history": [], "deliveries": [], "clip_key": "clips/3/evt-2.wav"}
    with (
        patch.object(ClipStore, "__init__", return_value=None),
        patch.object(ClipStore, "signed_url", return_value="https://signed/evt-2.wav"),
    ):
        payload = _serialize_detail(bundle, owner_view=True)
    assert payload["clip_url"] == "https://signed/evt-2.wav"
    assert "confidence" not in payload


def test_alert_detail_without_clip_has_null_url() -> None:
    bundle = {"alert": _alert(), "history": [], "deliveries": [], "clip_key": None}
    assert _serialize_detail(bundle, owner_view=False)["clip_url"] is None


def test_signed_url_uses_browser_facing_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://localstack:4566")
    monkeypatch.setenv("S3_PUBLIC_ENDPOINT_URL", "http://localhost:4566")
    get_settings.cache_clear()
    try:
        url = ClipStore().signed_url("clips/1/evt-1.wav")
    finally:
        get_settings.cache_clear()
    assert url.startswith("http://localhost:4566/")


def test_db_session_commits_before_response() -> None:
    # With FastAPI's default "request" scope the session commits *after* the response is sent:
    # a 201 could reach the client before the row exists (POST /api/houses then POST /api/rooms
    # raced into a foreign-key error) and commit failures were reported as success.
    import re
    from pathlib import Path

    app_dir = Path(__file__).resolve().parents[2] / "app"
    offenders = [
        f"{path.relative_to(app_dir)}:{n}"
        for path in app_dir.rglob("*.py")
        for n, line in enumerate(path.read_text().splitlines(), 1)
        if re.search(r"Depends\(get_db\b", line) and 'scope="function"' not in line
    ]
    assert offenders == []


def test_aws_clients_use_instance_role_without_static_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    # On EC2 no keys are configured: clients must not be handed placeholder "test" keys,
    # which would override the instance role and fail every S3/SQS/SNS call.
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    get_settings.cache_clear()
    try:
        assert get_settings().aws_static_credentials == {}
    finally:
        get_settings.cache_clear()


def test_aws_clients_use_static_keys_for_localstack(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    get_settings.cache_clear()
    try:
        assert get_settings().aws_static_credentials == {
            "aws_access_key_id": "test",
            "aws_secret_access_key": "test",
        }
    finally:
        get_settings.cache_clear()
