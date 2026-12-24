"""Delivery ETA = prep time + distance-based travel time."""
import math

EARTH_RADIUS_KM = 6371.0088
AVG_SPEED_KMPH = 25.0  # assumption: average city rider speed

# Default delivery point per city when the user has no lat/lng (approximate city centres).
CITY_CENTERS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}

_CITY_LOOKUP: dict[str, str] = {
    **{name.lower(): name for name in CITY_CENTERS},
    "bangalore": "Bengaluru",
    "bombay": "Mumbai",
    "new delhi": "Delhi",
    "madras": "Chennai",
    "poona": "Pune",
}


def normalize_city(city: str) -> str:
    """Return canonical city name ('bengaluru'/'Bangalore' -> 'Bengaluru')."""
    if not isinstance(city, str):
        raise ValueError(f"unknown city: {city!r}")
    key = " ".join(city.strip().lower().split())
    canonical = _CITY_LOOKUP.get(key)
    if canonical is None:
        raise ValueError(f"unknown city: {city!r}")
    return canonical


def _validate_coords(lat: float, lng: float) -> None:
    if not (math.isfinite(lat) and math.isfinite(lng)):
        raise ValueError("coordinates must be finite numbers")
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        raise ValueError(f"coordinates out of range: ({lat}, {lng})")


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two lat/lng points, in kilometres."""
    _validate_coords(lat1, lng1)
    _validate_coords(lat2, lng2)
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    # Clamp to [0, 1] so floating-point noise at antipodal points never causes math domain error.
    a = min(1.0, max(0.0, a))
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def calculate_eta_minutes(
    rest_lat: float,
    rest_lng: float,
    user_lat: float,
    user_lng: float,
    prep_minutes: float,
    speed_kmph: float = AVG_SPEED_KMPH,
) -> int:
    """ETA in whole minutes: prep + travel, rounded UP (never promise less than the truth)."""
    if not math.isfinite(speed_kmph) or speed_kmph <= 0:
        raise ValueError("speed_kmph must be a positive finite number")
    if not math.isfinite(prep_minutes) or prep_minutes < 0:
        raise ValueError("prep_minutes must be a non-negative finite number")
    distance_km = haversine_km(rest_lat, rest_lng, user_lat, user_lng)
    travel_minutes = distance_km / speed_kmph * 60
    # round(..., 6) first so float noise like 15.0000000001 does not become 16.
    return math.ceil(round(prep_minutes + travel_minutes, 6))


def default_location_for_city(city: str) -> tuple[float, float]:
    """Delivery point to use when the user has no coordinates of their own."""
    return CITY_CENTERS[normalize_city(city)]