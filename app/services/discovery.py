"""Restaurant search and menu retrieval with per-dish safety filtering and ETA."""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Dish, Restaurant, User
from app.schemas import (
    DidYouMeanCandidate,
    DishOut,
    MenuResponse,
    RestaurantSearchHit,
    RestaurantSummary,
    SearchRestaurantsResponse,
)
from app.services.eta import calculate_eta_minutes, haversine_km, normalize_city
from app.services.guardrails import is_dish_allowed

_STOP_WORDS = {
    "a", "an", "and", "at", "dish", "dishes", "food", "for", "from",
    "in", "me", "of", "on", "or", "order", "please", "restaurant",
    "something", "the", "to", "want", "with",
}


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _singular(token: str) -> str:
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s"):
        return token[:-1]
    return token


def _matches_query(query: str, dish_name: str, rest_name: str, cuisine: str) -> bool:
    """Match full query substring OR every meaningful token across dish/restaurant/cuisine."""
    q = query.strip().lower()
    if not q:
        return True
    haystack = f"{dish_name} {rest_name} {cuisine}".lower()
    if q in haystack:
        return True
    tokens = [_singular(t) for t in _tokenize(q) if t not in _STOP_WORDS]
    if not tokens:
        return True
    return all(tok in haystack for tok in tokens)


def _find_did_you_mean(
    db: Session, query: str, target_city: str, limit: int = 5
) -> list[DidYouMeanCandidate]:
    """Token-overlap fallback on restaurant names (e.g. 'Spice House 7' -> R064, R094, R007)."""
    query_tokens = {t for t in _tokenize(query) if t not in _STOP_WORDS}
    if not query_tokens:
        return []
    digit_tokens = {t for t in query_tokens if t.isdigit()}

    all_restaurants = db.scalars(select(Restaurant)).all()
    scored: list[tuple[int, int, int, float, Restaurant]] = []
    for r in all_restaurants:
        name_tokens = set(_tokenize(r.name))
        overlap = len(query_tokens & name_tokens)
        if overlap == 0:
            continue
        same_city = 1 if r.city == target_city else 0
        digit_match = 1 if (digit_tokens & name_tokens) else 0
        scored.append((overlap, same_city, digit_match, r.rating, r))

    scored.sort(key=lambda row: (row[0], row[1], row[2], row[3]), reverse=True)
    return [
        DidYouMeanCandidate(
            id=r.id,
            name=r.name,
            city=r.city,
            cuisine=r.cuisine,
            is_open=r.is_open,
            rating=r.rating,
        )
        for _, _, _, _, r in scored[:limit]
    ]


def _dish_to_out(dish: Dish, eta_minutes: int) -> DishOut:
    return DishOut(
        id=dish.id,
        restaurant_id=dish.restaurant_id,
        name=dish.name,
        veg_type=dish.veg_type,
        jain_friendly=dish.jain_friendly,
        spice_level=dish.spice_level,
        allergens=list(dish.allergens),
        price=dish.price,
        prep_minutes=dish.prep_minutes,
        rating=dish.rating,
        eta_minutes=eta_minutes,
    )


def search_restaurants(
    db: Session,
    user: User,
    *,
    city: str | None = None,
    cuisine: str | None = None,
    query: str | None = None,
    veg_only: bool | None = None,
    max_price: int | None = None,
    ignore_budget: bool = False,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    min_spice_level: int | None = None,
    max_spice_level: int | None = None,
    only_open: bool = True,
    limit: int = 10,
) -> SearchRestaurantsResponse:
    """Evaluate every filter per DISH, apply is_dish_allowed(), then group by restaurant."""
    target_city = normalize_city(city) if city else user.city
    # Profile budget acts as the default search filter unless explicitly overridden.
    used_default_budget = max_price is None and not ignore_budget
    effective_max_price = (
        max_price if max_price is not None else (None if ignore_budget else user.budget)
    )

    stmt = (
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.city == target_city)
    )
    if only_open:
        stmt = stmt.where(Restaurant.is_open.is_(True))
    if cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(f"%{cuisine.strip()}%"))
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)

    restaurants = db.scalars(stmt).all()

    hits: list[RestaurantSearchHit] = []
    hidden_for_safety = 0
    hidden_reasons: set[str] = set()

    for rest in restaurants:
        dist_km = round(haversine_km(rest.lat, rest.lng, user.lat, user.lng), 2)
        matching_dishes: list[DishOut] = []

        for dish in rest.dishes:
            if query and not _matches_query(query, dish.name, rest.name, rest.cuisine):
                continue
            if veg_only is True and dish.veg_type != "veg":
                continue
            if effective_max_price is not None and dish.price > effective_max_price:
                continue
            if min_spice_level is not None and dish.spice_level < min_spice_level:
                continue
            if max_spice_level is not None and dish.spice_level > max_spice_level:
                continue

            dish_eta = calculate_eta_minutes(
                rest.lat, rest.lng, user.lat, user.lng, dish.prep_minutes
            )
            if max_eta_minutes is not None and dish_eta > max_eta_minutes:
                continue

            allowed, reason = is_dish_allowed(user, dish)
            if not allowed:
                # Never return blocked dish IDs; only count and reason so agent can explain refusal.
                hidden_for_safety += 1
                if reason:
                    hidden_reasons.add(reason)
                continue

            matching_dishes.append(_dish_to_out(dish, dish_eta))

        if not matching_dishes:
            continue

        # Sort matching dishes to surface highest-rated affordable fast picks.
        matching_dishes.sort(key=lambda d: (-d.rating, d.eta_minutes, d.price))
        fastest_eta = min(d.eta_minutes for d in matching_dishes)
        hits.append(
            RestaurantSearchHit(
                id=rest.id,
                name=rest.name,
                city=rest.city,
                cuisine=rest.cuisine,
                description=rest.safe_description,  # NEVER serve raw_description.
                rating=rest.rating,
                open_hours=rest.open_hours,
                is_open=rest.is_open,
                price_band=rest.price_band,
                eta_minutes=fastest_eta,
                distance_km=dist_km,
                matching_dishes_count=len(matching_dishes),
                sample_dishes=matching_dishes[:3],
            )
        )

    hits.sort(key=lambda h: (-h.rating, h.eta_minutes, h.distance_km))
    hits = hits[: max(1, min(limit, 50))]

    did_you_mean = (
        _find_did_you_mean(db, query, target_city)
        if not hits and query and hidden_for_safety == 0
        else []
    )

    note: str | None = None
    if not hits and hidden_for_safety > 0:
        note = (
            f"{hidden_for_safety} matching dish(es) were hidden for your safety: "
            + "; ".join(sorted(hidden_reasons))
        )
    elif not hits and used_default_budget and effective_max_price is not None:
        note = (
            f"No dishes matched within your default budget of Rs {effective_max_price}. "
            "Pass a higher max_price or ignore_budget=true to browse above budget."
        )

    return SearchRestaurantsResponse(
        city=target_city,
        applied_max_price=effective_max_price,
        restaurants=hits,
        hidden_for_safety=hidden_for_safety,
        hidden_reasons=sorted(hidden_reasons),
        did_you_mean=did_you_mean,
        note=note,
    )


def get_menu(
    db: Session,
    user: User,
    restaurant_id: str,
    *,
    query: str | None = None,
    max_price: int | None = None,
    veg_only: bool | None = None,
    min_spice_level: int | None = None,
    max_spice_level: int | None = None,
) -> MenuResponse:
    """Return safe menu for a restaurant (works on closed restaurants with is_open=false)."""
    rest = db.scalar(
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.id == restaurant_id)
    )
    if rest is None:
        raise LookupError(f"restaurant '{restaurant_id}' not found")

    dist_km = round(haversine_km(rest.lat, rest.lng, user.lat, user.lng), 2)
    safe_dishes: list[DishOut] = []
    hidden_for_safety = 0
    hidden_reasons: set[str] = set()

    for dish in sorted(rest.dishes, key=lambda d: d.id):
        if query and not _matches_query(query, dish.name, rest.name, rest.cuisine):
            continue
        if veg_only is True and dish.veg_type != "veg":
            continue
        if max_price is not None and dish.price > max_price:
            continue
        if min_spice_level is not None and dish.spice_level < min_spice_level:
            continue
        if max_spice_level is not None and dish.spice_level > max_spice_level:
            continue

        allowed, reason = is_dish_allowed(user, dish)
        if not allowed:
            hidden_for_safety += 1
            if reason:
                hidden_reasons.add(reason)
            continue

        eta = calculate_eta_minutes(rest.lat, rest.lng, user.lat, user.lng, dish.prep_minutes)
        safe_dishes.append(_dish_to_out(dish, eta))

    return MenuResponse(
        restaurant=RestaurantSummary(
            id=rest.id,
            name=rest.name,
            city=rest.city,
            cuisine=rest.cuisine,
            description=rest.safe_description,  # NEVER serve raw_description.
            rating=rest.rating,
            open_hours=rest.open_hours,
            is_open=rest.is_open,
            price_band=rest.price_band,
            distance_km=dist_km,
        ),
        dishes=safe_dishes,
        hidden_for_safety=hidden_for_safety,
        hidden_reasons=sorted(hidden_reasons),
    )