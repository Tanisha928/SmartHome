"""Read-only context for the AI triage agent, and storage for its verdicts (Mongo alert_triage).

The agent never touches a session or collection directly: every fact it can see comes from a
method here, so its view of the house is the same scoped data the dashboard shows.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.persistence.mongo.client import get_db as get_mongo_db
from app.persistence.mongo.client import inference_logs
from app.persistence.pg.models import Alert, Device, Event, House, Room


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class TriageStore:
    """One triage document per alert, overwritten on re-run."""

    @staticmethod
    def _coll() -> Any:
        return get_mongo_db()["alert_triage"]

    def save(self, alert_id: int, doc: dict[str, Any]) -> None:
        payload = {**doc, "alert_id": alert_id, "updated_at": datetime.now(UTC)}
        self._coll().replace_one({"alert_id": alert_id}, payload, upsert=True)

    def get(self, alert_id: int) -> dict[str, Any] | None:
        doc: dict[str, Any] | None = self._coll().find_one({"alert_id": alert_id}, {"_id": 0})
        if doc and isinstance(doc.get("updated_at"), datetime):
            doc["updated_at"] = _iso(doc["updated_at"])
        return doc


class TriageContextRepository:
    """Facts about one alert's surroundings. All methods return JSON-safe dicts."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def alert_snapshot(self, alert_id: int) -> dict[str, Any] | None:
        row = self.db.execute(
            select(Alert, Room, Device, House)
            .join(Room, Room.room_id == Alert.room_id)
            .join(Device, Device.device_id == Alert.device_id)
            .join(House, House.house_id == Alert.house_id)
            .where(Alert.alert_id == alert_id)
        ).first()
        if row is None:
            return None
        alert, room, device, house = row
        try:
            tz = ZoneInfo(house.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            tz = ZoneInfo("UTC")
        local = _aware(alert.created_at).astimezone(tz)
        return {
            "alert_id": alert.alert_id,
            "event_id": alert.event_id,
            "house_id": alert.house_id,
            "device_id": alert.device_id,
            "sound_type": alert.sound_type,
            "category": alert.alert_category,
            "severity": alert.severity,
            "confidence": float(alert.confidence) if alert.confidence is not None else None,
            "state": alert.state,
            "suppressed_repeats": alert.suppressed_count,
            "created_at": _iso(alert.created_at),
            "local_time": local.strftime("%A %H:%M"),
            "house_timezone": house.timezone,
            "city": house.city,
            "room": {"label": room.label, "type": room.room_type},
            "device_label": device.label,
        }

    def recent_house_alerts(
        self, house_id: int, hours: int, exclude_alert_id: int
    ) -> dict[str, Any]:
        hours = min(max(1, hours), 168)
        cutoff = datetime.now(UTC) - timedelta(hours=hours)
        rows = self.db.execute(
            select(Alert, Room.label)
            .join(Room, Room.room_id == Alert.room_id)
            .where(
                Alert.house_id == house_id,
                Alert.created_at >= cutoff,
                Alert.alert_id != exclude_alert_id,
            )
            .order_by(Alert.created_at.desc())
            .limit(25)
        ).all()
        return {
            "window_hours": hours,
            "alerts": [
                {
                    "alert_id": alert.alert_id,
                    "sound_type": alert.sound_type,
                    "severity": alert.severity,
                    "state": alert.state,
                    "room": room_label,
                    "created_at": _iso(alert.created_at),
                }
                for alert, room_label in rows
            ],
        }

    def sound_history(self, house_id: int, sound_type: str) -> dict[str, Any]:
        def _counts(*where: Any) -> dict[str, int]:
            rows = self.db.execute(
                select(Alert.state, func.count()).where(*where).group_by(Alert.state)
            ).all()
            return {str(state): int(count) for state, count in rows}

        house = _counts(Alert.house_id == house_id, Alert.sound_type == sound_type)
        fleet = _counts(Alert.sound_type == sound_type)

        def _summary(counts: dict[str, int]) -> dict[str, Any]:
            total = sum(counts.values())
            false_positive = counts.get("false_positive", 0)
            return {
                "total": total,
                "by_state": counts,
                "false_positive_rate": round(false_positive / total, 3) if total else None,
            }

        return {
            "sound_type": sound_type,
            "this_house": _summary(house),
            "all_houses": _summary(fleet),
        }

    def device_health(self, device_id: int) -> dict[str, Any] | None:
        device = self.db.get(Device, device_id)
        if device is None:
            return None
        cutoff = datetime.now(UTC) - timedelta(hours=1)
        decisions = self.db.execute(
            select(Event.decision, func.count())
            .where(Event.device_id == device_id, Event.received_at >= cutoff)
            .group_by(Event.decision)
        ).all()
        heartbeat_age = None
        if device.last_heartbeat is not None:
            heartbeat_age = int((datetime.now(UTC) - _aware(device.last_heartbeat)).total_seconds())
        return {
            "device_id": device.device_id,
            "label": device.label,
            "type": device.device_type,
            "status": device.status,
            "connection": device.conn_state,
            "wifi_rssi": device.wifi_rssi,
            "seconds_since_heartbeat": heartbeat_age,
            "events_last_hour": {str(k or "pending"): int(v) for k, v in decisions},
        }

    def classifier_output(self, event_id: int) -> dict[str, Any] | None:
        doc = inference_logs().find_one(
            {"event_id": event_id}, {"_id": 0, "predictions": 1, "model": 1, "policy": 1}
        )
        if not doc:
            return None
        predictions = sorted(
            doc.get("predictions") or [], key=lambda p: -float(p.get("confidence", 0))
        )[:5]
        return {
            "top_predictions": predictions,
            "threshold": (doc.get("policy") or {}).get("threshold"),
            "model": (doc.get("model") or {}).get("name"),
        }
