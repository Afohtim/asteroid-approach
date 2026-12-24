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


class Arrival(Enum):
    ENTERED_WINDOW = "entered window"  # the 60 days moved on to include it
    RETURNED = "returned"              # seen before, but not in the previous fetch
    NEWLY_PREDICTED = "newly predicted"


class Departure(Enum):
    PASSED = "passed"    # its predicted time is now in the past
    DROPPED = "dropped"  # still ahead, but no longer predicted within the limits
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

    still_ahead = Departure.UNKNOWN if len(after) < latest.row_count else Departure.DROPPED
    departed = [
        (
            point,
            Departure.PASSED if point.jd < _midnight_jd(latest.window_start) else still_ahead,
        )
        for approach_id, point in before.items()
        if approach_id not in after
    ]
    return Changes(previous.fetch_date, arrived, departed, moved)


def _midnight_jd(day: date) -> Decimal:
    """Julian date at the start of a day. The API's window starts and ends there."""
    return Decimal(day.toordinal()) + Decimal("1721424.5")
