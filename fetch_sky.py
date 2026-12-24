"""Fetch where every approach is in the sky, if that is not saved yet.

Each approach has a detailed path around its closest moment, and daily positions
for the map.

Usage: DATABASE_URL=postgresql://localhost/asteroid python fetch_sky.py
"""

import os
import sys

import psycopg

from cad_api import CadApiError
from fetch_daily import fetch_with_retries
from horizons_api import (
    HorizonsError,
    ObjectUnavailable,
    build_daily_url,
    build_url,
    parse_response,
)
from sky_store import (
    daily_times,
    missing_daily,
    missing_paths,
    path_times,
    remove_old_daily,
    save_daily,
    save_path,
)

MAX_BAD_ANSWERS = 3  # more than this means that something is wrong at Horizons


def run(database_url: str) -> str:
    """Request what is missing one at a time, as NASA asks. Returns a summary.

    Each answer is saved as it arrives, so a failure keeps the ones before it, and
    the next run only requests the rest.
    """
    unavailable = set()
    bad = []
    with psycopg.connect(database_url) as conn:
        remove_old_daily(conn)
        paths = [(m, path_times(m.closest_jd), build_url, save_path) for m in missing_paths(conn)]
        daily = [
            (m, daily_times(m.first_day, m.closest_jd), build_daily_url, save_daily)
            for m in missing_daily(conn)
        ]
        saved = {save_path: 0, save_daily: 0}
        for missing, times, url, save in paths + daily:
            if missing.approach_id in unavailable:
                continue  # its path was refused, and this would be too
            body = fetch_with_retries(url(missing.des, times))
            try:
                positions = parse_response(body, missing.des, missing.orbit_id, times)
            except ObjectUnavailable as error:
                print(f"no sky position for {missing.des}: {error}", file=sys.stderr)
                unavailable.add(missing.approach_id)
                continue
            except HorizonsError as error:
                bad.append(f"{missing.des}: {error}")
                if len(bad) == MAX_BAD_ANSWERS:
                    break
                continue
            save(conn, missing, positions)
            saved[save] += 1

    summary = (
        f"sky positions: saved {saved[save_path]} of {len(paths)} missing paths"
        f" and {saved[save_daily]} of {len(daily)} missing daily sets"
    )
    if bad:
        raise HorizonsError(f"{summary}. Bad answers for {'; '.join(bad)}")
    if unavailable:
        summary += f", {len(unavailable)} not available yet"
    return summary if paths or daily else "sky positions: nothing new to fetch"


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
