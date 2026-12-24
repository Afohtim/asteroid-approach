from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from cad_api import CadResponse, parse_response
from horizons_api import SkyPosition
from sky_store import (
    daily_times,
    missing_daily,
    missing_paths,
    path_times,
    remove_old_daily,
    save_daily,
    save_path,
)
from store import save_fetch

FIXTURES = Path(__file__).parent / "fixtures"
DAY_1 = date(2026, 12, 24)
DAY_2 = DAY_1 + timedelta(days=1)
REAL = parse_response((FIXTURES / "normal.json").read_bytes()).predictions
BASE = REAL[0]
OTHER = replace(BASE, des="2026 AA", jd=BASE.jd + 20)


def save(conn, day, *predictions):
    return save_fetch(
        conn,
        CadResponse("1.5", list(predictions)),
        fetch_date=day,
        fetched_at=datetime(day.year, day.month, day.day, 6, tzinfo=timezone.utc),
        window_start=day,
        window_end=day + timedelta(days=60),
        max_dist_au=Decimal("0.05"),
    )


def made_up_path(closest_jd):
    return made_up(path_times(closest_jd))


def made_up(times):
    return [
        SkyPosition(
            jd=jd,
            ra_deg=Decimal("350.039433135"),
            dec_deg=Decimal("-70.378579962"),
            distance_au=Decimal("0.00363141984376"),
            constellation="Cep",
            uncertainty_arcsec=None,
            magnitude=Decimal("19.723"),
        )
        for jd in times
    ]


def fill(conn):
    """Save a path for everything that is missing one, and return what was missing."""
    missing = missing_paths(conn)
    for path in missing:
        save_path(conn, path, made_up_path(path.closest_jd))
    return [path.des for path in missing]


def count(conn):
    return conn.execute("SELECT count(*) FROM sky_positions").fetchone()[0]


def test_path_times():
    times = path_times(Decimal("2461401.920323138"))
    assert len(times) == 17
    assert times[0] == Decimal("2461400.920323138")
    assert times[8] == Decimal("2461401.920323138")
    assert times[9] - times[8] == Decimal("0.125")
    assert times[-1] == Decimal("2461402.920323138")


def test_nothing_is_missing_before_the_first_fetch(conn):
    assert missing_paths(conn) == []


def test_every_new_approach_needs_a_path(conn, connect):
    save(conn, DAY_1, *REAL)
    assert fill(conn) == [p.des for p in sorted(REAL, key=lambda p: p.jd)]
    assert missing_paths(conn) == []
    assert count(connect()) == 31 * 17  # committed


def test_every_value_is_stored_exactly(conn):
    save(conn, DAY_1, BASE)
    fill(conn)
    row = conn.execute(
        "SELECT orbit_id, closest_jd, jd, ra_deg, dec_deg, distance_au, constellation,"
        " uncertainty_arcsec, magnitude FROM sky_positions ORDER BY jd LIMIT 1"
    ).fetchone()
    assert row == (
        BASE.orbit_id, BASE.jd, BASE.jd - 1, Decimal("350.039433135"), Decimal("-70.378579962"),
        Decimal("0.00363141984376"), "Cep", None, Decimal("19.723"),
    )


def test_unchanged_prediction_is_not_requested_again(conn):
    save(conn, DAY_1, BASE, OTHER)
    fill(conn)
    save(conn, DAY_1, BASE, OTHER)  # rerun
    assert missing_paths(conn) == []
    save(conn, DAY_2, BASE, OTHER)
    assert missing_paths(conn) == []
    assert count(conn) == 2 * 17


@pytest.mark.parametrize("change", [{"orbit_id": "99"}, {"jd": BASE.jd + Decimal("0.01")}])
def test_changed_prediction_gets_a_new_path_and_keeps_the_old(conn, change):
    save(conn, DAY_1, BASE, OTHER)
    fill(conn)
    save(conn, DAY_2, replace(BASE, **change), OTHER)
    assert fill(conn) == [BASE.des]
    assert count(conn) == 3 * 17


def test_only_the_latest_fetch_is_filled(conn):
    save(conn, DAY_1, BASE, OTHER)
    save(conn, DAY_2, OTHER)
    assert [path.des for path in missing_paths(conn)] == ["2026 AA"]


def test_refetch_can_still_remove_an_approach(conn):
    save(conn, DAY_1, BASE, OTHER)
    fill(conn)
    save(conn, DAY_1, OTHER)
    assert conn.execute("SELECT des FROM approaches").fetchall() == [("2026 AA",)]
    assert count(conn) == 17


def test_saving_twice_adds_nothing(conn):
    save(conn, DAY_1, BASE)
    [path] = missing_paths(conn)
    for _ in range(2):
        save_path(conn, path, made_up_path(path.closest_jd))
    assert count(conn) == 17


def test_failed_save_leaves_nothing_behind(conn):
    save(conn, DAY_1, BASE)
    [path] = missing_paths(conn)
    positions = made_up_path(path.closest_jd)
    positions[-1] = replace(positions[-1], dec_deg=Decimal("91"))
    with pytest.raises(psycopg.errors.CheckViolation):
        save_path(conn, path, positions)
    assert count(conn) == 0
    assert missing_paths(conn) == [path]


# --- Daily positions ---


def fill_daily(conn):
    missing = missing_daily(conn)
    for path in missing:
        save_daily(conn, path, made_up(daily_times(path.first_day, path.closest_jd)))
    return [path.des for path in missing]


def daily(conn):
    """The orbit, first time and number of days saved for each object."""
    return conn.execute(
        "SELECT a.des, d.orbit_id, min(d.jd), count(*) FROM daily_positions d"
        " JOIN approaches a ON a.id = d.approach_id GROUP BY 1, 2 ORDER BY min(d.closest_jd)"
    ).fetchall()


def test_daily_times():
    times = daily_times(DAY_1, Decimal("2461401.920323138"))
    assert times[0] == Decimal("2461398.5")  # the start of 24 December
    assert times[1] - times[0] == 1
    assert times[-1] == Decimal("2461462.5")  # the first midnight 60 days after closest
    # Whatever day the map is built before the closest moment, 60 days are covered.
    assert times[-1] >= Decimal("2461401.5") + 60


def test_daily_positions_are_saved_and_committed(conn, connect):
    save(conn, DAY_1, *REAL)
    assert len(fill_daily(conn)) == 31
    assert missing_daily(conn) == []
    assert len(daily(connect())) == 31
    row = conn.execute(
        "SELECT orbit_id, closest_jd, jd, ra_deg, dec_deg, distance_au, uncertainty_arcsec"
        " FROM daily_positions ORDER BY closest_jd, jd LIMIT 1"
    ).fetchone()
    first = min(REAL, key=lambda p: p.jd)
    assert row == (
        first.orbit_id, first.jd, Decimal("2461398.5"), Decimal("350.039433135"),
        Decimal("-70.378579962"), Decimal("0.00363141984376"), None,
    )


def test_unchanged_daily_positions_are_not_requested_again(conn):
    save(conn, DAY_1, BASE, OTHER)
    fill_daily(conn)
    before = daily(conn)
    save(conn, DAY_2, BASE, OTHER)
    remove_old_daily(conn)
    assert missing_daily(conn) == []
    assert daily(conn) == before


@pytest.mark.parametrize("change", [{"orbit_id": "99"}, {"jd": OTHER.jd - Decimal("0.01")}])
def test_changed_prediction_replaces_its_daily_positions(conn, change):
    save(conn, DAY_1, BASE, OTHER)
    fill_daily(conn)
    [first, second] = daily(conn)
    newer = replace(OTHER, **change)
    save(conn, DAY_2, BASE, newer)
    assert fill_daily(conn) == ["2026 AA"]
    # One day fewer, because it now starts on the second day.
    assert daily(conn) == [first, ("2026 AA", newer.orbit_id, second[2] + 1, second[3] - 1)]


def test_daily_positions_go_when_an_approach_leaves(conn):
    save(conn, DAY_1, BASE, OTHER)
    fill(conn)
    fill_daily(conn)
    save(conn, DAY_2, OTHER)
    remove_old_daily(conn)
    assert [row[0] for row in daily(conn)] == ["2026 AA"]
    assert count(conn) == 2 * 17  # the detailed paths stay


def test_failed_daily_save_keeps_the_old_positions(conn):
    save(conn, DAY_1, BASE)
    fill_daily(conn)
    before = daily(conn)
    save(conn, DAY_2, replace(BASE, orbit_id="99"))
    [path] = missing_daily(conn)
    positions = made_up(daily_times(path.first_day, path.closest_jd))
    positions[-1] = replace(positions[-1], dec_deg=Decimal("91"))
    with pytest.raises(psycopg.errors.CheckViolation):
        save_daily(conn, path, positions)
    assert daily(conn) == before
