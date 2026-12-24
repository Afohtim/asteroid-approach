"""Save where each approach is in the sky: its path when closest, and once a day."""

import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import psycopg
from psycopg import sql

from horizons_api import SkyPosition

STEP_HOURS = 3
STEPS_EACH_SIDE = 8  # one day

# The map covers 60 days from today. Nothing in the latest fetch has passed yet, so
# this many days after the closest moment is always enough.
DAYS_AFTER_CLOSEST = 60


@dataclass(frozen=True)
class MissingPath:
    """A prediction in the latest fetch that has no saved positions yet."""

    approach_id: int
    des: str
    orbit_id: str
    closest_jd: Decimal
    first_day: date  # the start of the latest fetch's 60 days


def path_times(closest_jd: Decimal) -> list[Decimal]:
    """The closest moment, and every 3 hours for a day on either side of it."""
    step = Decimal(STEP_HOURS) / 24
    return [closest_jd + n * step for n in range(-STEPS_EACH_SIDE, STEPS_EACH_SIDE + 1)]


def daily_times(first_day: date, closest_jd: Decimal) -> list[Decimal]:
    """The start of every day, until DAYS_AFTER_CLOSEST days after the closest moment."""
    start = Decimal(first_day.toordinal()) + Decimal("1721424.5")  # as a Julian date
    days = math.ceil(closest_jd + DAYS_AFTER_CLOSEST - start)
    return [start + n for n in range(days + 1)]


def missing_paths(conn: psycopg.Connection) -> list[MissingPath]:
    """The paths to request for the latest fetch, soonest approach first."""
    return _missing_from(conn, "sky_positions")


def missing_daily(conn: psycopg.Connection) -> list[MissingPath]:
    """The daily positions to request for the latest fetch, soonest approach first."""
    return _missing_from(conn, "daily_positions")


def _missing_from(conn: psycopg.Connection, table: str) -> list[MissingPath]:
    # Finish the read here. Otherwise it would leave a transaction open, and paths
    # saved afterwards would not be committed one by one.
    with conn.transaction():
        rows = conn.execute(
            sql.SQL("""
            SELECT p.approach_id, p.des, p.orbit_id, p.jd, f.window_start
            FROM predictions p
            JOIN (SELECT id, window_start FROM fetches ORDER BY fetch_date DESC LIMIT 1) f
              ON f.id = p.fetch_id
            WHERE NOT EXISTS (
                SELECT 1 FROM {} s
                WHERE s.approach_id = p.approach_id
                  AND s.orbit_id = p.orbit_id
                  AND s.closest_jd = p.jd
            )
            ORDER BY p.jd, p.approach_id
            """).format(sql.Identifier(table))
        ).fetchall()
    return [MissingPath(*row) for row in rows]


def save_path(
    conn: psycopg.Connection, path: MissingPath, positions: list[SkyPosition]
) -> None:
    """Save a whole path, or nothing. Saving the same path again changes nothing."""
    with conn.transaction(), conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO sky_positions (
                approach_id, orbit_id, closest_jd, jd, ra_deg, dec_deg,
                distance_au, constellation, uncertainty_arcsec, magnitude
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            [
                (path.approach_id, path.orbit_id, path.closest_jd, p.jd, p.ra_deg, p.dec_deg,
                 p.distance_au, p.constellation, p.uncertainty_arcsec, p.magnitude)
                for p in positions
            ],
        )


def save_daily(
    conn: psycopg.Connection, path: MissingPath, positions: list[SkyPosition]
) -> None:
    """Replace an approach's daily positions, or change nothing if that fails."""
    with conn.transaction(), conn.cursor() as cursor:
        cursor.execute("DELETE FROM daily_positions WHERE approach_id = %s", (path.approach_id,))
        cursor.executemany(
            """
            INSERT INTO daily_positions (
                approach_id, jd, orbit_id, closest_jd, ra_deg, dec_deg,
                distance_au, uncertainty_arcsec
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (path.approach_id, p.jd, path.orbit_id, path.closest_jd, p.ra_deg, p.dec_deg,
                 p.distance_au, p.uncertainty_arcsec)
                for p in positions
            ],
        )


def remove_old_daily(conn: psycopg.Connection) -> None:
    """Remove the daily positions of approaches that are not in the latest fetch."""
    with conn.transaction():
        conn.execute(
            """
            DELETE FROM daily_positions d
            WHERE NOT EXISTS (
                SELECT 1 FROM predictions p
                WHERE p.approach_id = d.approach_id
                  AND p.fetch_id = (SELECT id FROM fetches ORDER BY fetch_date DESC LIMIT 1)
            )
            """
        )
