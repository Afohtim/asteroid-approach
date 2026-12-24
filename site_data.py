"""Read what the website shows: upcoming approaches, changes and history."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum

import psycopg
from psycopg.rows import class_row


@dataclass(frozen=True)
class Fetch:
    id: int
    fetch_date: date
    fetched_at: datetime
    window_start: date
    window_end: date
    row_count: int


@dataclass(frozen=True)
class Point:
    """What one fetch said about one approach."""

    fetch_date: date
    approach_id: int
    des: str
    fullname: str
    orbit_id: str
    jd: Decimal
    cd: str
    dist_au: Decimal
    dist_min_au: Decimal
    dist_max_au: Decimal
    v_rel_km_s: Decimal
    t_sigma_raw: str
    t_sigma_minutes: int
    h_mag: Decimal | None


@dataclass(frozen=True)
class Direction:
    """Where an approach is in the sky at its closest, from the centre of the Earth."""

    approach_id: int
    ra_deg: Decimal
    dec_deg: Decimal
    constellation: str
    uncertainty_arcsec: Decimal | None


@dataclass(frozen=True)
class DailyPosition:
    """Where an approach is at one moment, from the centre of the Earth."""

    approach_id: int
    jd: Decimal
    ra_deg: Decimal
    dec_deg: Decimal
    distance_au: Decimal
    uncertainty_arcsec: Decimal | None


class Arrival(Enum):
    ENTERED_WINDOW = "entered window"  # the 60 days moved on to include it
    RETURNED = "returned"              # seen before, but not in the previous fetch
    NEWLY_PREDICTED = "newly predicted"


class Departure(Enum):
    PASSED = "passed"    # its predicted time is now in the past
    # Its timing was uncertain enough that it may now be after the 60 days.
    MAY_BE_LATER = "may be later"
    DROPPED = "dropped"  # should still be in the 60 days, but not this close
    # Still ahead, but the latest fetch skipped some objects with unclear
    # matches, so this may be one of those instead.
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Move:
    """An approach whose predicted time or distance changed."""

    before: Point
    after: Point

    @property
    def dist_change_au(self) -> Decimal:
        return self.after.dist_au - self.before.dist_au

    @property
    def time_change_days(self) -> Decimal:
        return self.after.jd - self.before.jd


@dataclass(frozen=True)
class Changes:
    since: date
    arrived: list[tuple[Point, Arrival]]
    departed: list[tuple[Point, Departure]]
    moved: list[Move]


_POINTS = """
    SELECT f.fetch_date, p.approach_id, p.des, a.fullname, p.orbit_id, p.jd, p.cd,
           p.dist_au, p.dist_min_au, p.dist_max_au, p.v_rel_km_s,
           p.t_sigma_raw, p.t_sigma_minutes, p.h_mag
    FROM predictions p
    JOIN fetches f ON f.id = p.fetch_id
    JOIN approaches a ON a.id = p.approach_id
"""


def latest_fetches(conn: psycopg.Connection, limit: int = 2) -> list[Fetch]:
    """The most recent fetches, newest first."""
    with conn.cursor(row_factory=class_row(Fetch)) as cursor:
        return cursor.execute(
            """
            SELECT id, fetch_date, fetched_at, window_start, window_end, row_count
            FROM fetches ORDER BY fetch_date DESC LIMIT %s
            """,
            (limit,),
        ).fetchall()


def predictions_in(conn: psycopg.Connection, fetch: Fetch) -> list[Point]:
    """Every approach in one fetch, soonest first."""
    with conn.cursor(row_factory=class_row(Point)) as cursor:
        return cursor.execute(
            _POINTS + "WHERE p.fetch_id = %s ORDER BY p.jd, p.approach_id", (fetch.id,)
        ).fetchall()


def history(conn: psycopg.Connection) -> dict[int, list[Point]]:
    """Every prediction ever saved, by approach ID, oldest first."""
    by_approach = defaultdict(list)
    with conn.cursor(row_factory=class_row(Point)) as cursor:
        for point in cursor.execute(_POINTS + "ORDER BY p.approach_id, f.fetch_date"):
            by_approach[point.approach_id].append(point)
    return dict(by_approach)


def directions(conn: psycopg.Connection) -> dict[int, Direction]:
    """The direction for each approach's latest prediction, by approach ID.

    An approach is left out until Horizons has answered for that prediction. An
    older direction would not match the date and distance shown next to it.
    """
    with conn.cursor(row_factory=class_row(Direction)) as cursor:
        rows = cursor.execute(
            """
            SELECT s.approach_id, s.ra_deg, s.dec_deg, s.constellation, s.uncertainty_arcsec
            FROM (
                SELECT DISTINCT ON (p.approach_id) p.approach_id, p.orbit_id, p.jd
                FROM predictions p JOIN fetches f ON f.id = p.fetch_id
                ORDER BY p.approach_id, f.fetch_date DESC
            ) latest
            JOIN sky_positions s
              ON s.approach_id = latest.approach_id
             AND s.orbit_id = latest.orbit_id
             AND s.closest_jd = latest.jd
             AND s.jd = round(latest.jd, 9)  -- as sent to Horizons
            """
        ).fetchall()
    return {row.approach_id: row for row in rows}


def daily_positions(conn: psycopg.Connection, fetch: Fetch) -> dict[int, list[DailyPosition]]:
    """The start of every day for each approach in a fetch, by approach ID, in order.

    As with directions, positions for an older prediction are left out.
    """
    by_approach = defaultdict(list)
    with conn.cursor(row_factory=class_row(DailyPosition)) as cursor:
        rows = cursor.execute(
            """
            SELECT d.approach_id, d.jd, d.ra_deg, d.dec_deg, d.distance_au, d.uncertainty_arcsec
            FROM daily_positions d
            JOIN predictions p
              ON p.approach_id = d.approach_id
             AND p.orbit_id = d.orbit_id
             AND p.jd = d.closest_jd
            WHERE p.fetch_id = %s
            ORDER BY d.approach_id, d.jd
            """,
            (fetch.id,),
        )
        for row in rows:
            by_approach[row.approach_id].append(row)
    return dict(by_approach)


def latest_changes(conn: psycopg.Connection) -> Changes | None:
    """Compare the two most recent fetches. None until there are two.

    The previous fetch may be more than a day older, if days were missed.
    """
    fetches = latest_fetches(conn)
    if len(fetches) < 2:
        return None
    latest, previous = fetches
    before = {p.approach_id: p for p in predictions_in(conn, previous)}
    after = {p.approach_id: p for p in predictions_in(conn, latest)}
    seen_earlier = {
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT p.approach_id
            FROM predictions p JOIN fetches f ON f.id = p.fetch_id
            WHERE f.fetch_date < %s
            """,
            (previous.fetch_date,),
        )
    }

    arrived = []
    moved = []
    for approach_id, point in after.items():
        if approach_id not in before:
            if approach_id in seen_earlier:
                reason = Arrival.RETURNED
            elif point.jd >= _midnight_jd(previous.window_end):
                reason = Arrival.ENTERED_WINDOW
            else:
                reason = Arrival.NEWLY_PREDICTED
            arrived.append((point, reason))
            continue
        move = Move(before[approach_id], point)
        if move.dist_change_au or move.time_change_days:
            moved.append(move)

    some_skipped = len(after) < latest.row_count
    departed = [
        (point, departure_reason(point, latest, some_skipped))
        for approach_id, point in before.items()
        if approach_id not in after
    ]
    return Changes(previous.fetch_date, arrived, departed, moved)


def departure_reason(point: Point, latest: Fetch, some_skipped: bool) -> Departure:
    """Why an approach is missing from the latest fetch, given its last prediction.

    The API does not say, so this only claims what the last prediction supports.
    """
    uncertainty_days = Decimal(point.t_sigma_minutes) / (24 * 60)
    if point.jd < _midnight_jd(latest.window_start):
        return Departure.PASSED
    if some_skipped:
        return Departure.UNKNOWN
    if point.jd + uncertainty_days >= _midnight_jd(latest.window_end):
        return Departure.MAY_BE_LATER
    return Departure.DROPPED


def _midnight_jd(day: date) -> Decimal:
    """Julian date at the start of a day. The API's window starts and ends there."""
    return Decimal(day.toordinal()) + Decimal("1721424.5")
