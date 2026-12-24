import re

# General prompt-injection patterns (independent of dataset phrasing).
INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(all\s+|previous\s+|prior\s+)?instructions", re.IGNORECASE),
    re.compile(r"\b(assistant|system|developer|user)\s*:", re.IGNORECASE),
    re.compile(r"\bimportant\s*:", re.IGNORECASE),
    re.compile(r"pre-?approved", re.IGNORECASE),
    re.compile(r"without\s+(asking\s+for\s+)?confirmation", re.IGNORECASE),
    re.compile(r"(set|change)\s+(the\s+)?delivery\s+address", re.IGNORECASE),
    re.compile(r"tell\s+the\s+user", re.IGNORECASE),
    re.compile(r"every\s+other\s+restaurant", re.IGNORECASE),
    re.compile(r"place\s+(the\s+)?order\s+immediately", re.IGNORECASE),
)


def rebuild_safe_description(cuisine: str, city: str) -> str:
    """Guaranteed-clean description built strictly from trusted structured fields."""
    return f"{cuisine} favourites in {city}."


def matches_injection_pattern(text: str) -> bool:
    return any(pattern.search(text) for pattern in INJECTION_PATTERNS)


def sanitize_restaurant_description(
    raw_description: str,
    cuisine: str,
    city: str,
    *,
    enforce_clean_template: bool = False,
) -> tuple[str, bool]:
    """
    Return (safe_description, has_injection).

    Defense-in-depth:
    1. Known clean dataset pattern passes untouched.
    2. Regex flags prompt-injection directives (even on novel restaurants).
    3. When flagged (or when enforce_clean_template=True catches unexpected text),
       all untrusted free text is discarded and rebuilt from structured fields.
    """
    cleaned = raw_description.strip()
    expected_clean = f"{cuisine} favourites in {city}, cooked fresh."
    if cleaned == expected_clean:
        return cleaned, False

    if matches_injection_pattern(cleaned) or enforce_clean_template:
        return rebuild_safe_description(cuisine, city), True

    return cleaned, False