from datetime import UTC, datetime

from app.services.scheduler import _utc_datetime


def test_scheduler_normalizes_naive_database_datetime_to_utc():
    value = _utc_datetime(datetime.fromisoformat("2026-10-10T12:00:00"))
    assert value is not None
    assert value.tzinfo == UTC
    assert value.hour == 12


def test_scheduler_preserves_aware_datetime_as_utc():
    value = _utc_datetime(datetime(2026, 10, 10, 20, 0, 0, tzinfo=UTC))
    assert value is not None
    assert value == datetime(2026, 10, 10, 20, 0, 0, tzinfo=UTC)
