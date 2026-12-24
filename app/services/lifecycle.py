"""Order lifecycle derived from timestamps. No background worker, no status column.

An order's status is a pure function of (placed_at, eta_minutes, now, sim_speed).
It moves through 5 states in proportion to the order's own ETA, so even a short
order (ETA 11 min) visits every state and reaches DELIVERED exactly at its ETA.
SIM_SPEED multiplies the clock: 1 = real time, 5 = prod default, 60 = fast local demo.
"""
import math
from datetime import datetime, timezone

# (upper bound of progress ratio p, status). p = elapsed_sim_minutes / eta_minutes.
_MILESTONES = [
    (0.10, "PLACED"),
    (0.25, "ACCEPTED"),
    (0.65, "PREPARING"),
    (1.00, "OUT_FOR_DELIVERY"),
]
CANCELLABLE_STATUSES = {"PLACED", "ACCEPTED"}


def _as_utc(dt: datetime) -> datetime:
    """Treat naive datetimes as UTC so subtraction never crashes."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def derive_order_status(
    placed_at: datetime,
    eta_minutes: int,
    cancelled_at: datetime | None = None,
    now: datetime | None = None,
    sim_speed: float = 1.0,
) -> str:
    """Return the order's current status string."""
    if not math.isfinite(sim_speed) or sim_speed <= 0:
        raise ValueError("sim_speed must be a positive finite number")
    if eta_minutes < 0:
        raise ValueError("eta_minutes cannot be negative")

    if cancelled_at is not None:
        return "CANCELLED"  # terminal: always wins

    now = _as_utc(now or datetime.now(timezone.utc))
    elapsed_real_min = (now - _as_utc(placed_at)).total_seconds() / 60.0
    elapsed_sim_min = max(elapsed_real_min, 0.0) * sim_speed  # clamp clock skew to 0

    progress = elapsed_sim_min / max(eta_minutes, 1)  # max() avoids divide-by-zero
    for upper_bound, status in _MILESTONES:
        if progress < upper_bound:
            return status
    return "DELIVERED"


def can_cancel_order(
    placed_at: datetime,
    eta_minutes: int,
    cancelled_at: datetime | None = None,
    now: datetime | None = None,
    sim_speed: float = 1.0,
) -> tuple[bool, str | None]:
    """Cancelling is allowed only while the order is PLACED or ACCEPTED."""
    status = derive_order_status(placed_at, eta_minutes, cancelled_at, now, sim_speed)
    if status in CANCELLABLE_STATUSES:
        return True, None
    return False, f"order can no longer be cancelled (status: {status})"