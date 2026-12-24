from types import SimpleNamespace as NS

import pytest

from app.services.guardrails import is_dish_allowed, normalize_allergens, normalize_diet


def user(diet="veg", allergens=()):
    return NS(diet=diet, allergens=list(allergens))


def dish(veg_type="veg", jain=False, allergens=()):
    return NS(veg_type=veg_type, jain_friendly=jain, allergens=list(allergens))


@pytest.mark.parametrize(
    "u,d,ok",
    [
        (user("veg"), dish("veg"), True),
        (user("veg"), dish("egg"), False),
        (user("veg"), dish("nonveg"), False),
        (user("eggetarian"), dish("egg"), True),
        (user("eggetarian"), dish("nonveg"), False),
        (user("nonveg"), dish("nonveg"), True),
        (user("nonveg"), dish("veg"), True),
        (user("jain"), dish("veg", jain=True), True),
        (user("jain"), dish("veg", jain=False), False),
        (user("jain"), dish("egg", jain=True), False),
    ],
)
def test_diet_rules(u, d, ok):
    assert is_dish_allowed(u, d)[0] is ok


def test_peanut_blocks_peanut_chikki():
    ok, reason = is_dish_allowed(user("veg", ["peanut"]), dish("veg", allergens=["peanut"]))
    assert not ok and "peanut" in reason


def test_allergen_wins_even_when_diet_is_fine():
    ok, reason = is_dish_allowed(user("eggetarian", ["egg"]), dish("egg", allergens=["egg"]))
    assert not ok and "egg" in reason


def test_no_overlap_is_allowed():
    assert is_dish_allowed(user("veg", ["peanut"]), dish("veg", allergens=["gluten"])) == (
        True,
        None,
    )


def test_spelling_variants_and_double_spaces_are_normalised():
    assert normalize_allergens(["Tree  Nut", "Peanuts", "Groundnuts"]) == {"tree_nut", "peanut"}
    assert normalize_diet("Non-Veg") == "nonveg"
    assert normalize_diet("Non-Vegetarian") == "nonveg"
    assert not is_dish_allowed(user("veg", ["Tree  Nut"]), dish("veg", allergens=["tree_nut"]))[0]


def test_ambiguous_nut_and_nuts_block_both_kinds():
    assert not is_dish_allowed(user("veg", ["nuts"]), dish("veg", allergens=["peanut"]))[0]
    assert not is_dish_allowed(user("veg", ["nut"]), dish("veg", allergens=["tree_nut"]))[0]


def test_fail_closed_on_unknown_missing_or_malformed_data():
    assert not is_dish_allowed(user("keto"), dish("veg"))[0]
    assert not is_dish_allowed(user(None), dish("veg"))[0]
    assert not is_dish_allowed(user("veg"), dish("vegan"))[0]
    assert not is_dish_allowed(user("veg"), NS(veg_type="veg", jain_friendly=False, allergens=None))[0]
    # Bare string instead of list must fail closed, never iterate characters.
    assert not is_dish_allowed(
        user("veg", ["peanut"]), NS(veg_type="veg", jain_friendly=False, allergens="peanut")
    )[0]
    assert not is_dish_allowed(
        NS(diet="veg", allergens="peanut"), dish("veg", allergens=["peanut"])
    )[0]
    assert not is_dish_allowed(
        user("veg"), NS(veg_type="veg", jain_friendly=False, allergens=[123])
    )[0]


def test_user_with_no_allergens_field_is_fine():
    assert is_dish_allowed(NS(diet="veg", allergens=None), dish("veg", allergens=["peanut"]))[0]