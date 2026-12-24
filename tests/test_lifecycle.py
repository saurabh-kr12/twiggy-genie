from datetime import datetime, timedelta, timezone
import pytest
from app.services.lifecycle import can_cancel_order, derive_order_status

T0 = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def status_at(minutes, eta=20, speed=1.0, cancelled_at=None):
    return derive_order_status(T0, eta, cancelled_at, now=T0 + timedelta(minutes=minutes), sim_speed=speed)


@pytest.mark.parametrize("minutes,expected", [
    (0, "PLACED"), (1.9, "PLACED"),          # p < 0.10 of ETA 20 -> < 2 min
    (2, "ACCEPTED"), (4.9, "ACCEPTED"),      # < 5 min
    (5, "PREPARING"), (12.9, "PREPARING"),   # < 13 min
    (13, "OUT_FOR_DELIVERY"), (19.9, "OUT_FOR_DELIVERY"),
    (20, "DELIVERED"), (500, "DELIVERED"),
])
def test_milestones_proportional_to_eta(minutes, expected):
    assert status_at(minutes) == expected


def test_short_eta_still_visits_every_state():
    seen = [status_at(m / 10, eta=11) for m in range(0, 120)]
    assert set(seen) == {"PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"}
    assert status_at(11, eta=11) == "DELIVERED"  # delivered exactly at ETA


def test_sim_speed_scales_time():
    assert status_at(1, eta=60, speed=60) == "DELIVERED"  # 1 real min = 60 sim min
    assert status_at(1, eta=60, speed=1) == "PLACED"


def test_cancelled_wins_and_clock_skew_is_safe():
    assert status_at(100, cancelled_at=T0) == "CANCELLED"
    assert status_at(-5) == "PLACED"  # now before placed_at
    assert derive_order_status(T0, 0, now=T0 + timedelta(minutes=1)) == "DELIVERED"  # eta 0 safe
    naive = datetime(2026, 12, 24, 12, 0)
    assert derive_order_status(naive, 20, now=T0) == "PLACED"  # naive treated as UTC


def test_can_cancel_only_early():
    assert can_cancel_order(T0, 20, now=T0 + timedelta(minutes=1)) == (True, None)
    assert can_cancel_order(T0, 20, now=T0 + timedelta(minutes=4)) == (True, None)
    ok, reason = can_cancel_order(T0, 20, now=T0 + timedelta(minutes=6))
    assert not ok and "PREPARING" in reason
    ok, reason = can_cancel_order(T0, 20, cancelled_at=T0, now=T0)
    assert not ok and "CANCELLED" in reason


def test_validation_rejects_bad_speed_or_negative_eta():
    with pytest.raises(ValueError):
        derive_order_status(T0, 20, now=T0, sim_speed=0)
    with pytest.raises(ValueError):
        derive_order_status(T0, 20, now=T0, sim_speed=-1)
    with pytest.raises(ValueError):
        derive_order_status(T0, -5, now=T0, sim_speed=1)