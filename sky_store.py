"""Save the path of each approach across the sky."""

from dataclasses import dataclass
from decimal import Decimal

import psycopg

from horizons_api import SkyPosition

STEP_HOURS = 3
STEPS_EACH_SIDE = 8  # one day


@dataclass(frozen=True)
class MissingPath:
    """A prediction in the latest fetch that has no saved path yet."""

    approach_id: int
    des: str
    orbit_id: str
    closest_jd: Decimal


def path_times(closest_jd: Decimal) -> list[Decimal]:
    """The closest moment, and every 3 hours for a day on either side of it."""
    step = Decimal(STEP_HOURS) / 24
    return [closest_jd + n * step for n in range(-STEPS_EACH_SIDE, STEPS_EACH_SIDE + 1)]


def missing_paths(conn: psycopg.Connection) -> list[MissingPath]:
    """What still has to be requested for the latest fetch, soonest approach first."""
    # Finish the read here. Otherwise it would leave a transaction open, and paths
    # saved afterwards would not be committed one by one.
    with conn.transaction():
        rows = conn.execute(
            """
            SELECT p.approach_id, p.des, p.orbit_id, p.jd
            FROM predictions p
            WHERE p.fetch_id = (SELECT id FROM fetches ORDER BY fetch_date DESC LIMIT 1)
              AND NOT EXISTS (
                SELECT 1 FROM sky_positions s
                WHERE s.approach_id = p.approach_id
                  AND s.orbit_id = p.orbit_id
                  AND s.closest_jd = p.jd
            )
            ORDER BY p.jd, p.approach_id
            """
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
