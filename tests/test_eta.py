import pytest

from app.services.eta import (
    calculate_eta_minutes,
    default_location_for_city,
    haversine_km,
    normalize_city,
)


def test_same_point_is_just_prep_time():
    assert calculate_eta_minutes(12.97, 77.59, 12.97, 77.59, 15) == 15


def test_known_distance_delhi_to_mumbai():
    d = haversine_km(28.6139, 77.2090, 19.0760, 72.8777)
    assert 1100 < d < 1200


def test_five_km_at_25kmph_adds_thirteen_minutes_rounded_up():
    # 0.045 deg latitude = ~5.0038 km -> ~12.009 min travel + 10 prep -> ceil = 23.
    eta = calculate_eta_minutes(0.0, 0.0, 0.045, 0.0, prep_minutes=10)
    assert eta == 23


def test_rounds_up_not_down():
    assert calculate_eta_minutes(0.0, 0.0, 0.0, 0.001, 10) == 11


def test_antipodal_points_do_not_raise_math_domain_error():
    d = haversine_km(0.0, 0.0, 0.0, 180.0)
    assert 20000 < d < 20020


def test_validation():
    with pytest.raises(ValueError):
        calculate_eta_minutes(0, 0, 0, 0, 10, speed_kmph=0)
    with pytest.raises(ValueError):
        calculate_eta_minutes(0, 0, 0, 0, -1)
    with pytest.raises(ValueError):
        calculate_eta_minutes(95, 0, 0, 0, 10)
    with pytest.raises(ValueError):
        calculate_eta_minutes(0, 0, 0, 0, float("nan"))


def test_default_city_location_and_aliases():
    lat, lng = default_location_for_city("  bengaluru ")
    assert 12 < lat < 14 and 77 < lng < 78
    assert normalize_city("Bangalore") == "Bengaluru"
    with pytest.raises(ValueError):
        default_location_for_city("Atlantis")