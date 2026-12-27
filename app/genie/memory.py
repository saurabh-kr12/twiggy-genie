"""G2: Preference memory derived from the user's past Postgres orders (zero schema changes)."""
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Dish, Order, Restaurant, User
from app.services.guardrails import is_dish_allowed


def build_user_memory(db: Session, user: User, limit: int = 10) -> str | None:
    """Summarize the user's recent non-cancelled orders, filtering out dishes unsafe under current profile."""
    order_col = getattr(Order, "placed_at", None) or getattr(Order, "created_at")
    orders = (
        db.execute(
            select(Order)
            .where(Order.user_id == user.id, Order.cancelled_at.is_(None))
            .order_by(order_col.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    if not orders:
        return None

    # Batch-load live Dish and Restaurant rows referenced by recent orders (avoids N+1 queries).
    dish_ids: set[str] = set()
    rest_ids: set[str] = set()
    for order in orders:
        if order.restaurant_id:
            rest_ids.add(order.restaurant_id)
        items = getattr(order, "items_snapshot", None) or getattr(order, "items", None) or []
        for item in items:
            if isinstance(item, dict) and item.get("dish_id"):
                dish_ids.add(str(item["dish_id"]))

    live_dishes: dict[str, Dish] = {}
    if dish_ids:
        rows = db.execute(select(Dish).where(Dish.id.in_(dish_ids))).scalars().all()
        live_dishes = {d.id: d for d in rows}

    rest_names: dict[str, str] = {}
    if rest_ids:
        rrows = db.execute(select(Restaurant).where(Restaurant.id.in_(rest_ids))).scalars().all()
        rest_names = {r.id: r.name for r in rrows}

    rest_counts: Counter[tuple[str, str]] = Counter()
    dish_counts: Counter[tuple[str, str, str, str]] = Counter()  # (dish_id, name, rest_id, rest_name)
    last_safe_items: list[str] = []
    last_rest_name: str | None = None

    for idx, order in enumerate(orders):
        items = getattr(order, "items_snapshot", None) or getattr(order, "items", None) or []
        rname = rest_names.get(order.restaurant_id, order.restaurant_id)
        order_has_safe = False
        for item in items:
            if not isinstance(item, dict):
                continue
            did = str(item.get("dish_id") or "")
            live = live_dishes.get(did)
            if live is None:
                continue
            ok, _ = is_dish_allowed(user, live)
            if not ok:
                # User may have added a new allergen or changed diet since ordering; fail closed.
                continue
            order_has_safe = True
            dname = str(item.get("name") or live.name)
            dish_counts[(did, dname, order.restaurant_id, rname)] += int(
                item.get("quantity") or 1
            )
            if idx == 0:
                last_safe_items.append(f"{dname} ({did})")
        if order_has_safe:
            rest_counts[(order.restaurant_id, rname)] += 1
            if idx == 0:
                last_rest_name = rname

    if not dish_counts:
        return None

    lines: list[str] = []
    top_rests = [
        f"{rname} ({rid}, {cnt}x)" for (rid, rname), cnt in rest_counts.most_common(2)
    ]
    lines.append(f"- Favorite restaurants: {', '.join(top_rests)}")

    top_dishes = [
        f"{dname} ({did}) from {rname} ({cnt} ordered)"
        for (did, dname, _rid, rname), cnt in dish_counts.most_common(3)
    ]
    lines.append(f"- Usual dishes: {'; '.join(top_dishes)}")

    if last_rest_name and last_safe_items:
        lines.append(f"- Most recent order: {', '.join(last_safe_items[:3])} from {last_rest_name}")

    return "\n".join(lines)