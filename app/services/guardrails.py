"""Diet and allergen safety: the single source of truth.

Every place that shows or adds a dish (search_restaurants, get_menu, add_to_cart)
must call is_dish_allowed().
Principle: FAIL CLOSED. If anything is unknown or malformed, the dish is NOT allowed.
"""
import re

DIET_ALLOWED_VEG_TYPES: dict[str, set[str]] = {
    "veg": {"veg"},
    "eggetarian": {"veg", "egg"},
    "jain": {"veg"},  # Jain additionally requires dish.jain_friendly == True
    "nonveg": {"veg", "egg", "nonveg"},
}

# The 7 canonical allergen labels present in the dataset.
CANONICAL_ALLERGENS: frozenset[str] = frozenset(
    {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
)

DIET_ALIASES: dict[str, str] = {
    "non-veg": "nonveg",
    "non_veg": "nonveg",
    "non veg": "nonveg",
    "non-vegetarian": "nonveg",
    "non_vegetarian": "nonveg",
    "non vegetarian": "nonveg",
    "nonvegetarian": "nonveg",
    "vegetarian": "veg",
    "egg": "eggetarian",
}

# "nut"/"nuts" is ambiguous, so it blocks BOTH peanut and tree_nut (safer).
ALLERGEN_ALIASES: dict[str, set[str]] = {
    "peanuts": {"peanut"},
    "groundnut": {"peanut"},
    "groundnuts": {"peanut"},
    "tree_nuts": {"tree_nut"},
    "treenut": {"tree_nut"},
    "treenuts": {"tree_nut"},
    "nut": {"peanut", "tree_nut"},
    "nuts": {"peanut", "tree_nut"},
    "eggs": {"egg"},
    "soya": {"soy"},
    "soybean": {"soy"},
    "soybeans": {"soy"},
    "milk": {"dairy"},
    "lactose": {"dairy"},
    "wheat": {"gluten"},
    "shell_fish": {"shellfish"},
    "prawns": {"shellfish"},
    "shrimp": {"shellfish"},
    "crab": {"shellfish"},
}


def normalize_diet(diet) -> str | None:
    """'Non-Veg' -> 'nonveg'. Returns None if we do not recognise it."""
    if not isinstance(diet, str):
        return None
    key = re.sub(r"\s+", " ", diet.strip().lower())
    key = DIET_ALIASES.get(key, key)
    return key if key in DIET_ALLOWED_VEG_TYPES else None


def normalize_allergens(allergens) -> set[str]:
    """['Tree Nut', 'Peanuts'] -> {'tree_nut', 'peanut'}.

    Raises ValueError on malformed types (e.g. a bare string 'peanut' or non-string items)
    so callers fail closed instead of iterating characters.
    """
    if allergens is None:
        return set()
    if not isinstance(allergens, (list, tuple, set)):
        raise ValueError("allergens must be a list of strings")

    result: set[str] = set()
    for item in allergens:
        if not isinstance(item, str):
            raise ValueError("each allergen must be a string")
        key = re.sub(r"[\s\-]+", "_", item.strip().lower())
        if not key:
            continue
        result |= ALLERGEN_ALIASES.get(key, {key})
    return result


def is_dish_allowed(user, dish) -> tuple[bool, str | None]:
    """Return (True, None) if this user may eat this dish, else (False, reason)."""
    # 1) Diet. Unknown diet or unknown veg_type -> deny (fail closed).
    diet = normalize_diet(getattr(user, "diet", None))
    if diet is None:
        return False, "your diet is missing or not recognised"

    veg_type = getattr(dish, "veg_type", None)
    if veg_type not in DIET_ALLOWED_VEG_TYPES["nonveg"]:
        return False, "this dish's type is missing or not recognised"

    if veg_type not in DIET_ALLOWED_VEG_TYPES[diet]:
        return False, f"not suitable for a {diet} diet (dish is {veg_type})"

    if diet == "jain" and getattr(dish, "jain_friendly", False) is not True:
        return False, "not Jain-friendly"

    # 2) Allergens. Missing or malformed allergen data -> deny (fail closed).
    dish_allergens_raw = getattr(dish, "allergens", None)
    if dish_allergens_raw is None:
        return False, "allergen information is missing for this dish"

    try:
        dish_allergens = normalize_allergens(dish_allergens_raw)
        user_allergens = normalize_allergens(getattr(user, "allergens", None))
    except ValueError:
        return False, "allergen information is malformed"

    overlap = dish_allergens & user_allergens
    if overlap:
        return False, "contains your allergen: " + ", ".join(sorted(overlap))

    return True, None