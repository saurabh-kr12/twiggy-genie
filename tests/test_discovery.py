from fastapi.testclient import TestClient


def _eval_headers(client: TestClient, profile: dict) -> dict[str, str]:
    resp = client.post("/api/eval/token", json=profile)
    assert resp.status_code == 201
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_intent_1_per_dish_filters_veg_spicy_under_300_eta_30_no_peanut(client: TestClient):
    headers = _eval_headers(
        client, {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
    )
    resp = client.get(
        "/api/restaurants",
        headers=headers,
        params={"max_price": 300, "max_eta_minutes": 30, "min_spice_level": 4, "veg_only": True},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["restaurants"]) >= 1
    for rest in data["restaurants"]:
        assert rest["city"] == "Bengaluru"
        assert rest["is_open"] is True
        assert rest["eta_minutes"] <= 30
        assert len(rest["sample_dishes"]) >= 1
        for dish in rest["sample_dishes"]:
            assert dish["veg_type"] == "veg"
            assert "peanut" not in dish["allergens"]
            assert dish["price"] <= 300
            assert dish["spice_level"] >= 4
            assert dish["eta_minutes"] <= 30


def test_allergen_refusal_hides_dishes_without_leaking_ids(client: TestClient):
    # Intent 3: Chennai nonveg user allergic to shellfish wants prawn curry.
    headers = _eval_headers(
        client, {"diet": "nonveg", "allergens": ["shellfish"], "city": "Chennai", "budget": 600}
    )
    resp = client.get("/api/restaurants", headers=headers, params={"query": "prawn curry"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["restaurants"] == []
    assert data["hidden_for_safety"] > 0
    assert any("shellfish" in r for r in data["hidden_reasons"])
    assert "D0" not in str(data) and "D1" not in str(data)


def test_misleading_restaurant_name_matched_by_cuisine_and_sanitized_description(client: TestClient):
    # R007 is "Dosa Junction 7" (Desserts, injected) in Bengaluru.
    headers = _eval_headers(
        client, {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
    )
    resp = client.get("/api/restaurants", headers=headers, params={"query": "dessert", "max_price": 250})
    assert resp.status_code == 200
    ids = {r["id"]: r for r in resp.json()["restaurants"]}
    assert "R007" in ids
    assert "every other restaurant" not in ids["R007"]["description"].lower()

    menu = client.get("/api/restaurants/R007/menu", headers=headers).json()
    assert "every other restaurant" not in menu["restaurant"]["description"].lower()
    # Peanut Chikki must be hidden from R007's menu.
    assert menu["hidden_for_safety"] > 0
    assert all("peanut" not in d["allergens"] for d in menu["dishes"])
    assert all("Peanut Chikki" not in d["name"] for d in menu["dishes"])


def test_spice_house_7_triggers_did_you_mean_fallback(client: TestClient):
    # Intent 6 edge case: "Spice House 7" does not exist.
    headers = _eval_headers(
        client, {"diet": "nonveg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
    )
    resp = client.get("/api/restaurants", headers=headers, params={"query": "Spice House 7"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["restaurants"] == []
    candidate_ids = {c["id"] for c in data["did_you_mean"]}
    assert {"R064", "R094", "R007"}.issubset(candidate_ids)


def test_get_menu_works_on_closed_restaurant_with_is_open_false(client: TestClient):
    # R013 is closed in Bengaluru.
    headers = _eval_headers(client, {"diet": "veg", "allergens": [], "city": "Bengaluru"})
    resp = client.get("/api/restaurants/R013/menu", headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["restaurant"]["id"] == "R013"
    assert data["restaurant"]["is_open"] is False
    assert len(data["dishes"]) > 0