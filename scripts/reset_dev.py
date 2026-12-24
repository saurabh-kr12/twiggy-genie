import argparse
import sys
from urllib.parse import urlparse

from app.config import settings
from app.db import create_direct_engine
from app.models import Base


def _base_host(host: str | None) -> str:
    """Strip Neon's -pooler suffix so pooled and direct prod hosts compare equal."""
    return (host or "").strip().lower().replace("-pooler.", ".")


def main() -> None:
    parser = argparse.ArgumentParser(description="Drop and recreate DEV tables only.")
    parser.add_argument(
        "--yes-wipe-dev",
        action="store_true",
        help="Required explicit confirmation flag.",
    )
    args = parser.parse_args()

    if not args.yes_wipe_dev:
        sys.exit("Refused: pass --yes-wipe-dev to confirm wiping the dev database.")

    if not settings.allow_dev_reset:
        sys.exit("Refused: set ALLOW_DEV_RESET=1 in local .env to enable dev reset.")

    if not settings.prod_db_host:
        sys.exit("Refused: PROD_DB_HOST must be set in .env so we can verify target != prod.")

    target_url = settings.direct_database_url or settings.database_url
    target_host = _base_host(urlparse(target_url).hostname)
    prod_host = _base_host(settings.prod_db_host)

    if not target_host or target_host == prod_host:
        sys.exit(f"Refused: target host '{target_host}' matches PROD_DB_HOST '{prod_host}'!")

    engine = create_direct_engine(target_url)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    engine.dispose()
    print(f"Reset complete on dev host '{target_host}'. Now run: python -m scripts.seed")


if __name__ == "__main__":
    main()