from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta


def utc_now() -> datetime:
    return datetime.now(UTC)


def isoformat(dt: datetime | None = None) -> str:
    return (dt or utc_now()).isoformat().replace("+00:00", "Z")


def epoch_seconds(dt: datetime | None = None) -> int:
    return int((dt or utc_now()).timestamp())


def ttl_seconds(days: int = 0, hours: int = 0, minutes: int = 0, seconds: int = 0) -> int:
    return epoch_seconds(
        utc_now() + timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
    )


def sortable_id(now: datetime | None = None) -> str:
    timestamp_ms = int((now or utc_now()).timestamp() * 1000)
    random_part = secrets.token_hex(8)
    return f"{timestamp_ms:013d}-{random_part}"


def scheduler_at(minutes_from_now: int) -> str:
    when = utc_now() + timedelta(minutes=minutes_from_now)
    return when.strftime("at(%Y-%m-%dT%H:%M:%S)")


def scheduler_at_seconds(seconds_from_now: int) -> str:
    when = utc_now() + timedelta(seconds=seconds_from_now)
    return when.strftime("at(%Y-%m-%dT%H:%M:%S)")
