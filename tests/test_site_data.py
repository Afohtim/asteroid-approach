from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from cad_api import CadResponse, parse_response
from site_data import (
    Arrival,
    Departure,
    _midnight_jd,
    daily_positions,
    directions,
    history,
    latest_changes,
    latest_fetches,
    predictions_in,
)
from horizons_api import SkyPosition
from sky_store import (
    daily_times,
    missing_daily,
    missing_paths,
    path_times,
    save_daily,
    save_path,
)
from store import save_fetch

FIXTURES = Path(__file__).parent / "fixtures"
REAL = parse_response((FIXTURES / "normal.json").read_bytes())
BASE = REAL.predictions[0]
DAY_1 = date(2026, 12, 24)


def day(number):
    return DAY_1 + timedelta(days=number - 1)


def on(when, des="2026 AA", hours=12, **changes):
    """A prediction for some hours after the start of a day."""
    jd = _midnight_jd(when) + Decimal(hours) / 24
    return replace(BASE, des=des, fullname=f"({des})", jd=jd, **changes)


def save(conn, when, *predictions):
    save_fetch(
        conn,
        CadResponse("1.5", list(predictions)),
        fetch_date=when,
        fetched_at=datetime(when.year, when.month, when.day, 6, tzinfo=timezone.utc),
        window_start=when,
        window_end=when + timedelta(days=60),
        max_dist_au=Decimal("0.05"),
    )


# Stays in every fetch, so that no fetch is empty.
STEADY = on(day(30), des="STEADY")


def test_midnight_matches_the_api():
    # The API gives 2026-Dec-24 00:22 as this Julian date.
    minutes = (BASE.jd - _midnight_jd(DAY_1)) * 24 * 60
    assert round(minutes) == 22


def test_nothing_saved_yet(conn):
    assert latest_fetches(conn) == []
    assert history(conn) == {}
    assert latest_changes(conn) is None


def test_one_fetch_has_no_changes(conn):
    save(conn, day(1), *REAL.predictions)
    assert latest_changes(conn) is None


def test_reads_the_latest_fetch_soonest_first(conn):
    save(conn, day(1), STEADY)
    save(conn, day(2), *reversed(REAL.predictions))
    latest, previous = latest_fetches(conn)
    assert (latest.fetch_date, latest.row_count) == (day(2), 31)
    assert latest.window_end == day(62)
    assert previous.fetch_date == day(1)

    points = predictions_in(conn, latest)
    assert [p.jd for p in points] == sorted(p.jd for p in REAL.predictions)
    first = points[0]
    assert (first.des, first.fullname, first.orbit_id) == ("2026 XJ9", "(2026 XJ9)", "4")
    assert first.dist_au == BASE.dist_au
    assert first.dist_min_au == BASE.dist_min_au
    assert first.dist_max_au == BASE.dist_max_au
    assert first.t_sigma_minutes == 2


def test_history_is_grouped_and_in_order(conn):
    save(conn, day(1), STEADY, on(day(20), dist_au=Decimal("0.01")))
    save(conn, day(2), STEADY, on(day(21), dist_au=Decimal("0.02")))
    save(conn, day(3), STEADY)
    by_name = {points[0].des: points for points in history(conn).values()}
    assert [p.fetch_date for p in by_name["STEADY"]] == [day(1), day(2), day(3)]
    assert [(p.fetch_date, p.dist_au) for p in by_name["2026 AA"]] == [
        (day(1), Decimal("0.01")),
        (day(2), Decimal("0.02")),
    ]


def test_unchanged_predictions_are_not_reported(conn):
    save(conn, day(1), STEADY)
    save(conn, day(2), STEADY)
    changes = latest_changes(conn)
    assert changes.since == day(1)
    assert (changes.arrived, changes.departed, changes.moved) == ([], [], [])


def test_moves_have_signed_changes(conn):
    save(conn, day(1), STEADY, on(day(20), dist_au=Decimal("0.03")))
    save(conn, day(2), STEADY, on(day(18), dist_au=Decimal("0.01")))
    [move] = latest_changes(conn).moved
    assert move.after.des == "2026 AA"
    assert move.dist_change_au == Decimal("-0.02")
    assert move.time_change_days == -2


def test_time_only_change_is_a_move(conn):
    save(conn, day(1), STEADY, on(day(20)))
    save(conn, day(2), STEADY, on(day(20), hours=13))
    [move] = latest_changes(conn).moved
    assert move.dist_change_au == 0
    assert round(move.time_change_days * 24) == 1


@pytest.mark.parametrize(
    "when, hours, reason",
    [
        (day(20), 12, Arrival.NEWLY_PREDICTED),
        (day(60), 23, Arrival.NEWLY_PREDICTED),  # last day of the first window
        (day(61), 0, Arrival.ENTERED_WINDOW),    # the first window ended here
    ],
)
def test_arrival_reason(conn, when, hours, reason):
    save(conn, day(1), STEADY)
    save(conn, day(2), STEADY, on(when, hours=hours))
    [(point, actual)] = latest_changes(conn).arrived
    assert point.des == "2026 AA"
    assert actual is reason


def test_returned_approach(conn):
    save(conn, day(1), STEADY, on(day(20)))
    save(conn, day(2), STEADY)
    save(conn, day(3), STEADY, on(day(20)))
    [(_, reason)] = latest_changes(conn).arrived
    assert reason is Arrival.RETURNED


@pytest.mark.parametrize(
    "when, hours, reason",
    [
        (day(1), 23, Departure.PASSED),
        (day(2), 0, Departure.DROPPED),  # the second window starts here
        (day(20), 12, Departure.DROPPED),
    ],
)
def test_departure_reason(conn, when, hours, reason):
    save(conn, day(1), STEADY, on(when, hours=hours))
    save(conn, day(2), STEADY)
    [(point, actual)] = latest_changes(conn).departed
    assert point.des == "2026 AA"
    assert actual is reason


def test_missed_days_compare_with_the_last_saved_fetch(conn):
    save(conn, day(1), STEADY, on(day(3)))
    save(conn, day(5), STEADY)
    changes = latest_changes(conn)
    assert changes.since == day(1)
    assert [reason for _, reason in changes.departed] == [Departure.PASSED]


def test_departure_is_unknown_if_the_latest_fetch_skipped_something(conn):
    twice = on(day(30), des="TWICE")
    save(conn, day(1), STEADY, on(day(1)), on(day(20), des="2026 AB"))
    save(conn, day(2), STEADY, twice, twice)
    reasons = {point.des: reason for point, reason in latest_changes(conn).departed}
    assert reasons == {"2026 AA": Departure.PASSED, "2026 AB": Departure.UNKNOWN}


@pytest.mark.parametrize(
    "uncertainty_minutes, reason",
    [
        (36 * 60, Departure.MAY_BE_LATER),  # could reach the end of the window
        (36 * 60 - 1, Departure.DROPPED),   # a minute short of it
    ],
)
def test_departure_near_the_end_of_the_window(conn, uncertainty_minutes, reason):
    # The second window ends at the start of day 62, a day and a half later.
    late = on(day(60), t_sigma_minutes=uncertainty_minutes)
    save(conn, day(1), STEADY, late)
    save(conn, day(2), STEADY)
    [(_, actual)] = latest_changes(conn).departed
    assert actual is reason


def save_paths(conn, ra):
    """Save a path for everything missing one. Only the closest moment has this RA."""
    for path in missing_paths(conn):
        positions = [
            SkyPosition(
                jd=round(jd, 9), ra_deg=Decimal(ra if jd == path.closest_jd else 0),
                dec_deg=Decimal(10), distance_au=Decimal("0.01"), constellation="Cep",
                uncertainty_arcsec=Decimal(5), magnitude=None,
            )
            for jd in path_times(path.closest_jd)
        ]
        save_path(conn, path, positions)


def test_direction_is_for_the_closest_moment(conn):
    save(conn, day(1), STEADY)
    save_paths(conn, 40)
    [direction] = directions(conn).values()
    assert (direction.ra_deg, direction.constellation) == (40, "Cep")


def test_direction_follows_the_latest_prediction(conn):
    save(conn, day(1), STEADY)
    save_paths(conn, 40)
    save(conn, day(2), replace(STEADY, orbit_id="99"))
    assert directions(conn) == {}  # the old one no longer matches
    save_paths(conn, 50)
    assert [d.ra_deg for d in directions(conn).values()] == [50]


def test_direction_is_kept_after_an_approach_leaves(conn):
    save(conn, day(1), STEADY, on(day(1)))
    save_paths(conn, 40)
    save(conn, day(2), STEADY)
    assert len(directions(conn)) == 2


def test_direction_with_extra_decimals_in_the_time(conn):
    save(conn, day(1), replace(STEADY, jd=STEADY.jd + Decimal("0.00000000012345")))
    save_paths(conn, 40)
    assert len(directions(conn)) == 1


def test_daily_positions_are_in_order_and_match_the_prediction(conn):
    save(conn, day(1), STEADY, on(day(5)))
    for path in missing_daily(conn):
        save_daily(conn, path, [
            SkyPosition(jd, Decimal(1), Decimal(2), Decimal("0.03"), "Cep", None, None)
            for jd in daily_times(path.first_day, path.closest_jd)[::-1]
        ])
    [latest] = latest_fetches(conn, limit=1)
    found = daily_positions(conn, latest)
    assert len(found) == 2
    for rows in found.values():
        assert [r.jd for r in rows] == sorted(r.jd for r in rows)
        assert rows[0].jd == _midnight_jd(day(1))

    # The saved positions are for the old orbit, so they are not used for the new one.
    save(conn, day(2), replace(STEADY, orbit_id="99"), on(day(5)))
    [latest] = latest_fetches(conn, limit=1)
    assert len(daily_positions(conn, latest)) == 1
