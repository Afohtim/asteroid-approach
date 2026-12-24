"""Fetch the path across the sky of every approach that does not have one yet.

Usage: DATABASE_URL=postgresql://localhost/asteroid python fetch_sky.py
"""

import os
import sys

import psycopg

from cad_api import CadApiError
from fetch_daily import fetch_with_retries
from horizons_api import HorizonsError, ObjectUnavailable, build_url, parse_response
from sky_store import missing_paths, path_times, save_path

MAX_BAD_ANSWERS = 3  # more than this means that something is wrong at Horizons


def run(database_url: str) -> str:
    """Request the missing paths one at a time, as NASA asks. Returns a summary.

    Each path is saved as it arrives, so a failure keeps the ones before it, and
    the next run only requests the rest.
    """
    saved = unavailable = 0
    bad = []
    with psycopg.connect(database_url) as conn:
        missing = missing_paths(conn)
        for path in missing:
            times = path_times(path.closest_jd)
            body = fetch_with_retries(build_url(path.des, times))
            try:
                positions = parse_response(body, path.des, path.orbit_id, times)
            except ObjectUnavailable as error:
                print(f"no sky position for {path.des}: {error}", file=sys.stderr)
                unavailable += 1
                continue
            except HorizonsError as error:
                bad.append(f"{path.des}: {error}")
                if len(bad) == MAX_BAD_ANSWERS:
                    break
                continue
            save_path(conn, path, positions)
            saved += 1

    summary = f"sky positions: saved {saved} of {len(missing)} missing paths"
    if bad:
        raise HorizonsError(f"{summary}. Bad answers for {'; '.join(bad)}")
    if unavailable:
        summary += f", {unavailable} not available yet"
    return summary if missing else "sky positions: nothing new to fetch"


def main() -> int:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("error: DATABASE_URL is not set", file=sys.stderr)
        return 1
    try:
        print(run(database_url))
    except (CadApiError, HorizonsError, psycopg.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
