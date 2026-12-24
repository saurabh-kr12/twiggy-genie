import argparse

from app.db import create_direct_engine
from app.models import Base


def init_db(db_url: str | None = None) -> None:
    engine = create_direct_engine(db_url)
    Base.metadata.create_all(bind=engine)
    engine.dispose()
    print("Tables created/verified successfully.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Create Twiggy Genie Postgres tables.")
    parser.add_argument("--db-url", default=None, help="Override DIRECT_DATABASE_URL.")
    args = parser.parse_args()
    init_db(args.db_url)


if __name__ == "__main__":
    main()