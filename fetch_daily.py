"""Fetch the next 60 days of Earth close approaches and save them.

Usage: DATABASE_URL=postgresql://localhost/asteroid python fetch_daily.py
"""

import os
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import psycopg

from cad_api import CadApiError, CadApiUnavailable, build_url, fetch, parse_response
from store import StoreError, save_fetch

WINDOW_DAYS = 60
MAX_DIST_AU = Decimal("0.05")
RETRY_WAITS_SECONDS = (5, 15)  # two waits, so three attempts


def fetch_with_retries(url: str) -> bytes:
    for wait in RETRY_WAITS_SECONDS:
        try:
            return fetch(url)
        except CadApiUnavailable as error:
            print(f"{error}; trying again in {wait} s", file=sys.stderr)
            time.sleep(wait)
    return fetch(url)


def run(database_url: str, now: datetime) -> str:
    """Fetch and save the day that contains now (in UTC). Returns a summary."""
    today = now.astimezone(timezone.utc).date()
    window_end = today + timedelta(days=WINDOW_DAYS)

    body = fetch_with_retries(build_url(today, window_end, MAX_DIST_AU))
    fetched_at = datetime.now(timezone.utc)
    response = parse_response(body)

    with psycopg.connect(database_url) as conn:
        result = save_fetch(
            conn,
            response,
            fetch_date=today,
            fetched_at=fetched_at,
            window_start=today,
            window_end=window_end,
            max_dist_au=MAX_DIST_AU,
        )

    # Skipped predictions are not in the database, so log enough to add them later.
    for skipped in result.skipped:
        p = skipped.prediction
        print(
            f"skipped {p.des}: {skipped.reason} (predicted {p.cd} TDB, jd {p.jd},"
            f" distance {p.dist_au} au, orbit {p.orbit_id})",
            file=sys.stderr,
        )
    summary = f"{today}: saved {result.saved} predictions up to {window_end}"
    if result.skipped:
        summary += f", skipped {len(result.skipped)} with unclear matches"
    return summary


def main() -> int:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("error: DATABASE_URL is not set", file=sys.stderr)
        return 1
    try:
        print(run(database_url, datetime.now(timezone.utc)))
    except (CadApiError, StoreError, psycopg.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
