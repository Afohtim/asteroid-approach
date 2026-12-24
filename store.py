"""Match predictions to approaches and save one day's fetch."""

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

import psycopg

from cad_api import CadResponse, Prediction

MATCH_WINDOW_DAYS = 10


class StoreError(Exception):
    """The fetch cannot be saved without risking the stored history."""


def save_fetch(
    conn: psycopg.Connection,
    response: CadResponse,
    *,
    fetch_date: date,
    fetched_at: datetime,
    window_start: date,
    window_end: date,
    max_dist_au: Decimal,
) -> int:
    """Save a day's response, replacing any earlier one for that day.

    Everything happens in one transaction, so an error leaves the database
    as it was. Returns the fetch ID.
    """
    # A normal window has about 30 approaches, so an empty result is more
    # likely a fault at the API, and saving it could wipe a good fetch.
    if not response.predictions:
        raise StoreError(f"refusing to save an empty result for {fetch_date}")

    with conn.transaction():
        # Make a second run started at the same time wait for this one.
        conn.execute("LOCK TABLE fetches IN SHARE ROW EXCLUSIVE MODE")
        _check_not_older_than_latest(conn, fetch_date)

        fetch_id = conn.execute(
            """
            INSERT INTO fetches (fetch_date, fetched_at, window_start, window_end,
                                 max_dist_au, api_version, row_count)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (fetch_date) DO UPDATE SET
                fetched_at = EXCLUDED.fetched_at,
                window_start = EXCLUDED.window_start,
                window_end = EXCLUDED.window_end,
                max_dist_au = EXCLUDED.max_dist_au,
                api_version = EXCLUDED.api_version,
                row_count = EXCLUDED.row_count
            RETURNING id
            """,
            (fetch_date, fetched_at, window_start, window_end, max_dist_au,
             response.api_version, len(response.predictions)),
        ).fetchone()[0]

        # On a rerun, undo the day's earlier save before matching again.
        conn.execute("DELETE FROM predictions WHERE fetch_id = %s", (fetch_id,))
        conn.execute(
            """
            DELETE FROM approaches a
            WHERE NOT EXISTS (SELECT 1 FROM predictions p WHERE p.approach_id = a.id)
            """
        )

        known = _latest_times(conn, {p.des for p in response.predictions})
        # Match everything before creating approaches, so that two new
        # approaches by one object are not matched to each other.
        matches = match_predictions(response.predictions, known)
        for prediction, approach_id in zip(response.predictions, matches):
            if approach_id is None:
                approach_id = _create_approach(conn, prediction)
            _insert_prediction(conn, fetch_id, approach_id, prediction)
    return fetch_id


def match_predictions(
    predictions: list[Prediction],
    known: dict[str, list[tuple[int, Decimal]]],
) -> list[int | None]:
    """Return the approach ID for each prediction, or None if it is new.

    known maps a designation to its approaches as (ID, latest predicted time).
    Raises StoreError instead of guessing when a match is ambiguous.
    """
    matches = []
    claimed = set()
    for prediction in predictions:
        nearby = [
            approach_id
            for approach_id, jd in known.get(prediction.des, [])
            if abs(prediction.jd - jd) <= MATCH_WINDOW_DAYS
        ]
        if len(nearby) > 1:
            raise StoreError(
                f"{prediction.des} at {prediction.cd} could match approaches {nearby}"
            )
        approach_id = nearby[0] if nearby else None
        if approach_id in claimed:
            raise StoreError(
                f"several predictions for {prediction.des} match approach {approach_id}"
            )
        if approach_id is not None:
            claimed.add(approach_id)
        matches.append(approach_id)
    return matches


def _check_not_older_than_latest(conn: psycopg.Connection, fetch_date: date) -> None:
    # Matching uses the latest saved times, so days must be saved in order.
    latest = conn.execute("SELECT max(fetch_date) FROM fetches").fetchone()[0]
    if latest is not None and fetch_date < latest:
        raise StoreError(f"cannot save {fetch_date}: {latest} is already saved")


def _latest_times(
    conn: psycopg.Connection, designations: set[str]
) -> dict[str, list[tuple[int, Decimal]]]:
    rows = conn.execute(
        """
        SELECT DISTINCT ON (a.id) a.des, a.id, p.jd
        FROM approaches a
        JOIN predictions p ON p.approach_id = a.id
        JOIN fetches f ON f.id = p.fetch_id
        WHERE a.des = ANY(%s)
        ORDER BY a.id, f.fetch_date DESC
        """,
        (list(designations),),
    )
    known = defaultdict(list)
    for des, approach_id, jd in rows:
        known[des].append((approach_id, jd))
    return known


def _create_approach(conn: psycopg.Connection, prediction: Prediction) -> int:
    return conn.execute(
        "INSERT INTO approaches (des, fullname, first_jd) VALUES (%s, %s, %s) RETURNING id",
        (prediction.des, prediction.fullname, prediction.jd),
    ).fetchone()[0]


def _insert_prediction(
    conn: psycopg.Connection, fetch_id: int, approach_id: int, p: Prediction
) -> None:
    conn.execute(
        """
        INSERT INTO predictions (
            fetch_id, approach_id, des, orbit_id, jd, cd,
            dist_au, dist_min_au, dist_max_au, v_rel_km_s, v_inf_km_s,
            t_sigma_raw, t_sigma_minutes, h_mag, diameter_km, diameter_sigma_km
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            fetch_id, approach_id, p.des, p.orbit_id, p.jd, p.cd,
            p.dist_au, p.dist_min_au, p.dist_max_au, p.v_rel_km_s, p.v_inf_km_s,
            p.t_sigma_raw, p.t_sigma_minutes, p.h_mag, p.diameter_km, p.diameter_sigma_km,
        ),
    )
