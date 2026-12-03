"""Admin demo trigger: push a bundled glass-break clip through the real ingest pipeline.

The clip goes through IngestService exactly as a device upload does (clip store, then the SQS
inference queue, then the model worker running the real classifier, then the policy engine,
then the alert and its AI triage). Off unless DEMO_TRIGGERS_ENABLED is true; admins only.
"""

from __future__ import annotations

import io
import wave
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select

from app.alerts.duplicate_detector import DuplicateDetector
from app.core.config import get_settings
from app.core.deps import Claims, get_db, require_role
from app.core.errors import AppError, NotFoundError
from app.core.logging import get_logger
from app.persistence.ingest.service import IngestService
from app.persistence.pg.models import Device
from app.persistence.repositories.alert_repo import AlertRepository

log = get_logger(__name__)
admin_only = require_role("admin")
router = APIRouter(tags=["admin-demo"])

SOUND_TYPE = "glass_break"
CLIP_PATH = Path(__file__).resolve().parents[2] / "demo_assets" / "glass_break.wav"


class GlassBreakTrigger(BaseModel):
    house_id: int | None = None
    device_id: int | None = None


@lru_cache(maxsize=1)
def _clip() -> tuple[bytes, float]:
    data = CLIP_PATH.read_bytes()
    with wave.open(io.BytesIO(data)) as wav:
        duration = wav.getnframes() / float(wav.getframerate())
    return data, round(duration, 3)


def _require_enabled() -> None:
    if not get_settings().demo_triggers_enabled:
        # Hidden, not forbidden: the endpoint does not exist unless the deployment turns it on.
        raise NotFoundError("Demo triggers are disabled")


def _pick_device(db: Any, body: GlassBreakTrigger) -> Device:
    device: Device | None
    if body.device_id is not None:
        device = db.get(Device, body.device_id)
        if device is None or device.removed_at is not None:
            raise NotFoundError("Device not found")
        if body.house_id is not None and device.house_id != body.house_id:
            raise AppError("Device is not in that house", details={"error": "house_mismatch"})
    elif body.house_id is not None:
        device = db.scalars(
            select(Device)
            .where(
                Device.house_id == body.house_id,
                Device.device_type == "audio",
                Device.status == "enabled",
                Device.removed_at.is_(None),
            )
            .order_by(Device.device_id)
        ).first()
        if device is None:
            raise NotFoundError("No enabled audio device in this house")
    else:
        raise AppError("house_id or device_id is required", details={"error": "missing_target"})
    if device.status != "enabled":
        raise AppError("Device is disabled", details={"error": "device_disabled"})
    return device


@router.get("/api/admin/demo")
def demo_status(_: Claims = Depends(admin_only)) -> dict[str, Any]:
    return {"enabled": get_settings().demo_triggers_enabled}


@router.post("/api/admin/demo/glass-break", status_code=202)
def trigger_glass_break(
    body: GlassBreakTrigger,
    request: Request,
    claims: Claims = Depends(admin_only),
    db: Any = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    _require_enabled()
    device = _pick_device(db, body)
    detector = DuplicateDetector(AlertRepository(db))
    recent = detector.find_recent(SOUND_TYPE, int(device.room_id))
    retry_after = 0
    if recent is not None:
        created = recent.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        elapsed = (datetime.now(UTC) - created).total_seconds()
        retry_after = max(1, int(detector.window_seconds - elapsed) + 1)

    clip, duration = _clip()
    # Upload as the device itself, so the ingest scope checks run just as for a real upload.
    device_claims = Claims(
        sub=int(device.device_id),
        type="device",
        device_id=int(device.device_id),
        house_id=int(device.house_id),
    )
    result, _status = IngestService(db).handle(
        claims=device_claims,
        house_id=int(device.house_id),
        device_id=int(device.device_id),
        captured_at=datetime.now(UTC),
        clip_bytes=clip,
        content_type="audio/wav",
        duration_sec=duration,
        correlation_id=getattr(request.state, "correlation_id", None),
        filename="glass_break.wav",
    )
    log.info(
        "demo_glass_break_triggered",
        admin_user_id=claims.user_id,
        device_id=device.device_id,
        event_id=result["event_id"],
        expected_duplicate=recent is not None,
    )
    return {
        "event_id": result["event_id"],
        "house_id": device.house_id,
        "room_id": device.room_id,
        "device_id": device.device_id,
        "sound_type": SOUND_TYPE,
        "duplicate_window_seconds": detector.window_seconds,
        # The policy engine folds a repeat inside the window into the earlier alert.
        "suppressed_as_duplicate": recent is not None,
        "duplicate_of_alert_id": recent.alert_id if recent is not None else None,
        "retry_after_seconds": retry_after,
    }
