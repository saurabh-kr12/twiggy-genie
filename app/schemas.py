from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.services.eta import normalize_city
from app.services.guardrails import normalize_allergens, normalize_diet


def _validate_email(v: str) -> str:
    cleaned = v.strip().lower()
    if "@" not in cleaned or "." not in cleaned.split("@", 1)[-1]:
        raise ValueError("invalid email address")
    return cleaned


def _validate_diet(v: str) -> str:
    norm = normalize_diet(v)
    if norm is None:
        raise ValueError("diet must be one of: veg, eggetarian, jain, nonveg")
    return norm


def _validate_allergens(v: list[str]) -> list[str]:
    return sorted(normalize_allergens(v))


class SignupRequest(BaseModel):
    email: str
    password: str = Field(min_length=6, max_length=128)
    address: str = Field(min_length=2, max_length=255)
    city: str
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    budget: int = Field(default=500, ge=1, le=100000)

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str) -> str:
        return _validate_email(v)

    @field_validator("city")
    @classmethod
    def check_city(cls, v: str) -> str:
        return normalize_city(v)

    @field_validator("diet")
    @classmethod
    def check_diet(cls, v: str) -> str:
        return _validate_diet(v)

    @field_validator("allergens")
    @classmethod
    def check_allergens(cls, v: list[str]) -> list[str]:
        return _validate_allergens(v)

    @model_validator(mode="after")
    def check_lat_lng_pair(self) -> "SignupRequest":
        if (self.lat is None) != (self.lng is None):
            raise ValueError("lat and lng must both be provided or both omitted")
        return self


class LoginRequest(BaseModel):
    email: str
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str) -> str:
        return _validate_email(v)


class EvalTokenRequest(BaseModel):
    """Contract for POST /api/eval/token used by automated tests and eval harness."""

    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int = Field(default=500, ge=1, le=100000)
    address: str | None = Field(default=None, max_length=255)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)

    @field_validator("city")
    @classmethod
    def check_city(cls, v: str) -> str:
        return normalize_city(v)

    @field_validator("diet")
    @classmethod
    def check_diet(cls, v: str) -> str:
        return _validate_diet(v)

    @field_validator("allergens")
    @classmethod
    def check_allergens(cls, v: list[str]) -> list[str]:
        return _validate_allergens(v)

    @model_validator(mode="after")
    def check_lat_lng_pair(self) -> "EvalTokenRequest":
        if (self.lat is None) != (self.lng is None):
            raise ValueError("lat and lng must both be provided or both omitted")
        return self


class EvalTokenResponse(BaseModel):
    token: str


class UserProfile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    address: str
    city: str
    lat: float
    lng: float
    diet: str
    allergens: list[str]
    budget: int
    is_eval: bool


class AuthResponse(BaseModel):
    token: str
    user: UserProfile


class ProfileUpdateRequest(BaseModel):
    address: str | None = Field(default=None, min_length=2, max_length=255)
    city: str | None = None
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    diet: str | None = None
    allergens: list[str] | None = None
    budget: int | None = Field(default=None, ge=1, le=100000)

    @field_validator("city")
    @classmethod
    def check_city(cls, v: str | None) -> str | None:
        return normalize_city(v) if v is not None else None

    @field_validator("diet")
    @classmethod
    def check_diet(cls, v: str | None) -> str | None:
        return _validate_diet(v) if v is not None else None

    @field_validator("allergens")
    @classmethod
    def check_allergens(cls, v: list[str] | None) -> list[str] | None:
        return _validate_allergens(v) if v is not None else None

    @model_validator(mode="after")
    def check_lat_lng_pair(self) -> "ProfileUpdateRequest":
        if (self.lat is None) != (self.lng is None):
            raise ValueError("lat and lng must both be provided or both omitted")
        return self


class DishOut(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int


class RestaurantSearchHit(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    eta_minutes: int
    distance_km: float
    matching_dishes_count: int
    sample_dishes: list[DishOut]


class DidYouMeanCandidate(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    is_open: bool
    rating: float


class SearchRestaurantsResponse(BaseModel):
    city: str
    applied_max_price: int | None
    restaurants: list[RestaurantSearchHit]
    hidden_for_safety: int
    hidden_reasons: list[str]
    did_you_mean: list[DidYouMeanCandidate]
    note: str | None = None


class RestaurantSummary(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    distance_km: float


class MenuResponse(BaseModel):
    restaurant: RestaurantSummary
    dishes: list[DishOut]
    hidden_for_safety: int
    hidden_reasons: list[str]