import argparse
import json
from pathlib import Path

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db import create_direct_engine
from app.models import Dish, Restaurant
from app.sanitizer import sanitize_restaurant_description

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
BATCH_SIZE = 500


def seed_database(data_dir: Path = DEFAULT_DATA_DIR, db_url: str | None = None) -> tuple[int, int, int]:
    restaurants_raw = json.loads((data_dir / "restaurants.json").read_text(encoding="utf-8"))
    dishes_raw = json.loads((data_dir / "dishes.json").read_text(encoding="utf-8"))

    restaurant_rows: list[dict] = []
    flagged_count = 0
    for r in restaurants_raw:
        safe_desc, has_inj = sanitize_restaurant_description(
            r["description"], r["cuisine"], r["city"], enforce_clean_template=True
        )
        if has_inj:
            flagged_count += 1
        restaurant_rows.append(
            {
                "id": r["id"],
                "name": r["name"],
                "city": r["city"],
                "cuisine": r["cuisine"],
                "raw_description": r["description"],
                "safe_description": safe_desc,
                "has_injection": has_inj,
                "lat": r["lat"],
                "lng": r["lng"],
                "rating": r["rating"],
                "open_hours": r["open_hours"],
                "is_open": r["is_open"],
                "price_band": r["price_band"],
            }
        )

    engine = create_direct_engine(db_url)
    with Session(engine) as session:
        # Upsert restaurants in one batch; safe to re-run without touching users/orders.
        r_stmt = pg_insert(Restaurant).values(restaurant_rows)
        r_stmt = r_stmt.on_conflict_do_update(
            index_elements=[Restaurant.id],
            set_={
                col: r_stmt.excluded[col]
                for col in restaurant_rows[0].keys()
                if col != "id"
            },
        )
        session.execute(r_stmt)

        # Upsert 3,000 dishes in chunks of 500 to stay well below Postgres param limits.
        for i in range(0, len(dishes_raw), BATCH_SIZE):
            chunk = dishes_raw[i : i + BATCH_SIZE]
            d_stmt = pg_insert(Dish).values(chunk)
            d_stmt = d_stmt.on_conflict_do_update(
                index_elements=[Dish.id],
                set_={col: d_stmt.excluded[col] for col in chunk[0].keys() if col != "id"},
            )
            session.execute(d_stmt)

        session.commit()

    engine.dispose()
    return len(restaurant_rows), len(dishes_raw), flagged_count


def main() -> None:
    parser = argparse.ArgumentParser(description="Idempotently seed restaurants and dishes.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--db-url", default=None, help="Override DIRECT_DATABASE_URL.")
    args = parser.parse_args()
    n_rest, n_dish, n_inj = seed_database(args.data_dir, args.db_url)
    print(f"Seeded {n_rest} restaurants ({n_inj} injections sanitized) and {n_dish} dishes.")


if __name__ == "__main__":
    main()