"""Match predictions to approaches and save one day's fetch."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

import psycopg

from cad_api import CadResponse, Prediction

MATCH_WINDOW_DAYS = 10


class StoreError(Exception):
    """The fetch cannot be saved without risking the stored history."""


@dataclass(frozen=True)
class Skipped:
    """A prediction that was not saved, because its match was unclear."""

    prediction: Prediction
    reason: str


@dataclass(frozen=True)
class SavedFetch:
    id: int
    saved: int
    skipped: list[Skipped]


def save_fetch(
    conn: psycopg.Connection,
    response: CadResponse,
    *,
    fetch_date: date,
    fetched_at: datetime,
    window_start: date,
    window_end: date,
    max_dist_au: Decimal,
) -> SavedFetch:
    """Save a day's response, replacing any earlier one for that day.

    Objects with an unclear match are left out and returned as skipped.
    Everything happens in one transaction, so an error leaves the database
    as it was.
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

        # On a rerun, undo the day's earlier save before matching again. Approaches
        # it created are remembered, so that they can keep their IDs.
        reusable = _approaches_only_in(conn, fetch_id)
        conn.execute("DELETE FROM predictions WHERE fetch_id = %s", (fetch_id,))

        known = _latest_times(conn, {p.des for p in response.predictions})
        # Match everything before creating approaches, so that two new
        # approaches by one object are not matched to each other.
        matches, skipped = match_predictions(response.predictions, known)
        if not matches:
            raise StoreError(f"every match for {fetch_date} is unclear, so nothing was saved")
        for prediction, approach_id in matches:
            if approach_id is None:
                approach_id = _take_closest(reusable, prediction)
                if approach_id is None:
                    approach_id = _create_approach(conn, prediction)
                else:
                    _restart_approach(conn, approach_id, prediction)
            _insert_prediction(conn, fetch_id, approach_id, prediction)

        # Remove approaches from the earlier save that are no longer predicted.
        conn.execute(
            """
            DELETE FROM approaches a
            WHERE NOT EXISTS (SELECT 1 FROM predictions p WHERE p.approach_id = a.id)
            """
        )
    return SavedFetch(fetch_id, len(matches), skipped)


def match_predictions(
    predictions: list[Prediction],
    known: dict[str, list[tuple[int, Decimal]]],
) -> tuple[list[tuple[Prediction, int | None]], list[Skipped]]:
    """Pair each prediction with its approach ID, or None if it is new.

    known maps a designation to its approaches as (ID, latest predicted time).
    If any match for an object is unclear, all of its predictions are skipped
    instead of guessing, because one wrong match could make the others wrong.
    """
    matches = []
    unclear = {}
    claimed = set()
    seen = set()
    for prediction in predictions:
        des = prediction.des
        nearby = [
            approach_id
            for approach_id, jd in known.get(des, [])
            if abs(prediction.jd - jd) <= MATCH_WINDOW_DAYS
        ]
        approach_id = nearby[0] if nearby else None
        if len(nearby) > 1:
            ids = " and ".join(map(str, sorted(nearby)))
            unclear.setdefault(des, f"{prediction.cd} could match approaches {ids}")
        elif approach_id in claimed:
            unclear.setdefault(des, f"several predictions match approach {approach_id}")
        elif (des, prediction.jd) in seen:
            unclear.setdefault(des, f"{prediction.cd} is listed more than once")
        if approach_id is not None:
            claimed.add(approach_id)
        seen.add((des, prediction.jd))
        matches.append((prediction, approach_id))
    return (
        [(p, approach_id) for p, approach_id in matches if p.des not in unclear],
        [Skipped(p, unclear[p.des]) for p in predictions if p.des in unclear],
    )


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


def _approaches_only_in(
    conn: psycopg.Connection, fetch_id: int
) -> dict[str, list[tuple[int, Decimal]]]:
    """Approaches with no predictions outside this fetch, in the same form as known."""
    rows = conn.execute(
        """
        SELECT p.des, p.approach_id, p.jd
        FROM predictions p
        WHERE p.fetch_id = %s AND NOT EXISTS (
            SELECT 1 FROM predictions other
            WHERE other.approach_id = p.approach_id AND other.fetch_id <> p.fetch_id
        )
        """,
        (fetch_id,),
    )
    found = defaultdict(list)
    for des, approach_id, jd in rows:
        found[des].append((approach_id, jd))
    return found


def _take_closest(
    reusable: dict[str, list[tuple[int, Decimal]]], prediction: Prediction
) -> int | None:
    """Take the ID this approach had in the day's earlier save, if it had one.

    That save is being replaced, so unlike match_predictions this can simply use
    the closest: no history is attached to these IDs.
    """
    nearby = [
        (abs(prediction.jd - jd), approach_id, jd)
        for approach_id, jd in reusable.get(prediction.des, [])
        if abs(prediction.jd - jd) <= MATCH_WINDOW_DAYS
    ]
    if not nearby:
        return None
    _, approach_id, jd = min(nearby)
    reusable[prediction.des].remove((approach_id, jd))
    return approach_id


def _restart_approach(
    conn: psycopg.Connection, approach_id: int, prediction: Prediction
) -> None:
    conn.execute(
        "UPDATE approaches SET fullname = %s, first_jd = %s WHERE id = %s",
        (prediction.fullname, prediction.jd, approach_id),
    )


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
