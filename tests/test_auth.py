from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuthToken, User


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_signup_login_logout_and_token_is_hashed(client: TestClient, db_session: Session):
    signup_resp = client.post(
        "/api/auth/signup",
        json={
            "email": "Saurabh@Example.com",
            "password": "secret-password",
            "address": "Indiranagar",
            "city": "bengaluru",
            "diet": "Vegetarian",
            "allergens": ["Peanuts"],
            "budget": 450,
        },
    )
    assert signup_resp.status_code == 201
    body = signup_resp.json()
    token = body["token"]
    assert token.startswith("twg_")
    assert body["user"]["email"] == "saurabh@example.com"
    assert body["user"]["city"] == "Bengaluru"
    assert body["user"]["diet"] == "veg"
    assert body["user"]["allergens"] == ["peanut"]

    # Raw token must NEVER be stored in Postgres; only its SHA-256 hash.
    token_row = db_session.scalar(select(AuthToken).where(AuthToken.user_id == body["user"]["id"]))
    assert token_row is not None
    assert token_row.token_hash != token
    assert len(token_row.token_hash) == 64

    # Password must be Argon2id-hashed, never plaintext.
    user_row = db_session.get(User, body["user"]["id"])
    assert user_row is not None and user_row.password_hash.startswith("$argon2id$")

    # Duplicate email returns 409.
    dup_resp = client.post(
        "/api/auth/signup",
        json={
            "email": "saurabh@example.com",
            "password": "other-password",
            "address": "MG Road",
            "city": "Bengaluru",
        },
    )
    assert dup_resp.status_code == 409

    # Login with wrong password -> 401; right password -> 200 with a fresh token.
    bad_login = client.post(
        "/api/auth/login", json={"email": "saurabh@example.com", "password": "wrong"}
    )
    assert bad_login.status_code == 401
    good_login = client.post(
        "/api/auth/login", json={"email": "saurabh@example.com", "password": "secret-password"}
    )
    assert good_login.status_code == 200
    login_token = good_login.json()["token"]
    assert login_token != token

    # Logout revokes only that token.
    assert client.post("/api/auth/logout", headers=_auth_header(token)).status_code == 200
    assert client.get("/api/profile", headers=_auth_header(token)).status_code == 401
    assert client.get("/api/profile", headers=_auth_header(login_token)).status_code == 200


def test_eval_token_contract_and_per_user_isolation(client: TestClient):
    t1 = client.post(
        "/api/eval/token",
        json={"diet": "jain", "allergens": ["gluten"], "city": "Mumbai", "budget": 400},
    )
    t2 = client.post(
        "/api/eval/token",
        json={"diet": "nonveg", "allergens": [], "city": "Chennai"},  # omitted budget defaults 500
    )
    assert t1.status_code == 201 and t2.status_code == 201
    tok1, tok2 = t1.json()["token"], t2.json()["token"]
    assert tok1 != tok2

    p1 = client.get("/api/profile", headers=_auth_header(tok1)).json()
    p2 = client.get("/api/profile", headers=_auth_header(tok2)).json()
    assert p1["id"] != p2["id"]
    assert p1["diet"] == "jain" and p1["city"] == "Mumbai" and p1["budget"] == 400
    assert p2["diet"] == "nonveg" and p2["city"] == "Chennai" and p2["budget"] == 500

    # Updating user 1's city shifts their coordinates and never affects user 2.
    patch_resp = client.patch(
        "/api/profile",
        headers=_auth_header(tok1),
        json={"city": "Delhi", "budget": 700},
    )
    assert patch_resp.status_code == 200
    updated = patch_resp.json()
    assert updated["city"] == "Delhi" and 28 < updated["lat"] < 29 and updated["budget"] == 700

    p2_after = client.get("/api/profile", headers=_auth_header(tok2)).json()
    assert p2_after["city"] == "Chennai" and p2_after["budget"] == 500


def test_missing_or_garbage_token_rejected(client: TestClient):
    assert client.get("/api/profile").status_code == 401
    assert client.get("/api/profile", headers=_auth_header("twg_fake")).status_code == 401