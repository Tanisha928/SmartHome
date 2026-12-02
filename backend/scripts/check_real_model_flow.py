"""One-shot local S3 -> SQS -> real model -> PostgreSQL integration check.

Run inside the backend container after migrations, with a glass-break WAV at
/tmp/glass_break.wav. Leaves one test house/device/event/alert for inspection.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pymongo import MongoClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.deps import Claims
from app.persistence.ingest.service import IngestService
from app.persistence.pg.models import Alert, Event, Room
from app.persistence.pg.session import SessionLocal
from app.persistence.repositories.device_repo import DeviceRepository
from app.persistence.repositories.house_repo import HouseRepository


def main() -> None:
    marker = uuid4().hex[:12]
    db = SessionLocal()
    try:
        house = HouseRepository(db).create(
            address_line=f"Model flow {marker}", postal_code="00000", timezone="UTC"
        )
        room = Room(house_id=house.house_id, room_type="living", label="Test room")
        db.add(room)
        db.flush()
        device = DeviceRepository(db).create(
            room_id=room.room_id,
            house_id=house.house_id,
            device_type="audio",
            serial_no=f"MODEL-FLOW-{marker}",
            api_key_hash="integration-test-only",
        )
        db.commit()
        house_id, device_id = house.house_id, device.device_id
        body, status = IngestService(db).handle(
            claims=Claims(type="device", sub=device_id, device_id=device_id, house_id=house_id),
            house_id=house_id,
            device_id=device_id,
            captured_at=datetime.now(UTC),
            clip_bytes=Path("/tmp/glass_break.wav").read_bytes(),
            content_type="audio/wav",
            duration_sec=1.0,
            correlation_id=f"model-flow-{marker}",
            filename="glass_break.wav",
        )
        db.commit()
        assert status == 202, (status, body)
        event_id = body["event_id"]
        for _ in range(60):
            db.expire_all()
            event = db.get(Event, event_id)
            alert = db.scalar(select(Alert).where(Alert.event_id == event_id))
            if alert is not None:
                assert event is not None and event.decision == "alert_created"
                assert alert.sound_type == "glass_break"
                settings = get_settings()
                log = MongoClient(settings.mongo_url)[settings.mongo_db].inference_logs.find_one(
                    {"event_id": event_id}
                )
                assert log is not None and log["policy"]["decision"] == "alert_created"
                assert log["model"]["name"] == "accident-audio-crnn", log["model"]
                print(f"PASS event={event_id} alert={alert.alert_id} house={house_id}")
                return
            if event is not None and event.processing_state == "failed":
                raise RuntimeError(f"Model worker failed for event {event_id}")
            time.sleep(2)
        raise TimeoutError(f"No alert created for event {event_id}; inspect model-worker logs")
    finally:
        db.close()


if __name__ == "__main__":
    main()
