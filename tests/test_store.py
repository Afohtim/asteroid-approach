from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from cad_api import CadResponse, parse_response
from store import StoreError, save_fetch

FIXTURES = Path(__file__).parent / "fixtures"
DAY_1 = date(2026, 12, 24)
DAY_2 = DAY_1 + timedelta(days=1)
DAY_3 = DAY_1 + timedelta(days=2)

REAL = parse_response((FIXTURES / "normal.json").read_bytes())
BASE = REAL.predictions[0]


def prediction(days=0, **changes):
    """BASE with its predicted time moved by some days."""
    return replace(BASE, jd=BASE.jd + Decimal(days), **changes)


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


def history(conn):
    """Every prediction as (fetch date, approach ID, predicted time)."""
    return conn.execute(
        """
        SELECT f.fetch_date, p.approach_id, p.jd
        FROM predictions p JOIN fetches f ON f.id = p.fetch_id
        ORDER BY f.fetch_date, p.jd
        """
    ).fetchall()


def count(conn, table):
    query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
    return conn.execute(query).fetchone()[0]


def test_first_save_is_committed(conn, connect):
    save(conn, DAY_1, *REAL.predictions)

    other = connect()
    assert [count(other, t) for t in ("fetches", "approaches", "predictions")] == [1, 31, 31]
    assert other.execute(
        "SELECT fetch_date, fetched_at, window_start, window_end, max_dist_au,"
        " api_version, row_count FROM fetches"
    ).fetchone() == (
        DAY_1, datetime(2026, 12, 24, 6, tzinfo=timezone.utc),
        DAY_1, date(2027, 2, 22), Decimal("0.05"), "1.5", 31,
    )


def test_every_value_is_stored_exactly(conn):
    p = prediction(diameter_km=Decimal("0.34"), diameter_sigma_km=Decimal("0.04"))
    save(conn, DAY_1, p)
    assert conn.execute(
        "SELECT des, orbit_id, jd, cd, dist_au, dist_min_au, dist_max_au, v_rel_km_s,"
        " v_inf_km_s, t_sigma_raw, t_sigma_minutes, h_mag, diameter_km,"
        " diameter_sigma_km FROM predictions"
    ).fetchone() == (
        p.des, p.orbit_id, p.jd, p.cd, p.dist_au, p.dist_min_au, p.dist_max_au,
        p.v_rel_km_s, p.v_inf_km_s, p.t_sigma_raw, p.t_sigma_minutes, p.h_mag,
        p.diameter_km, p.diameter_sigma_km,
    )
    assert conn.execute("SELECT des, fullname, first_jd FROM approaches").fetchone() == (
        p.des, p.fullname, p.jd,
    )


def test_same_day_rerun_adds_nothing(conn):
    first_id = save(conn, DAY_1, *REAL.predictions)
    assert save(conn, DAY_1, *REAL.predictions) == first_id
    assert [count(conn, t) for t in ("fetches", "approaches", "predictions")] == [1, 31, 31]


def test_same_day_rerun_replaces_changed_time(conn):
    save(conn, DAY_1, prediction())
    save(conn, DAY_1, prediction(days=2))
    assert [(day, jd) for day, _, jd in history(conn)] == [(DAY_1, BASE.jd + 2)]
    assert conn.execute("SELECT first_jd FROM approaches").fetchall() == [(BASE.jd + 2,)]


def test_same_day_rerun_removes_dropped_approach(conn):
    save(conn, DAY_1, prediction(), prediction(des="2026 AA"))
    save(conn, DAY_1, prediction())
    assert conn.execute("SELECT des FROM approaches").fetchall() == [(BASE.des,)]
    assert conn.execute("SELECT row_count FROM fetches").fetchone() == (1,)


def test_rerun_keeps_earlier_days(conn):
    save(conn, DAY_1, prediction())
    save(conn, DAY_2, prediction(days=1))
    save(conn, DAY_2, prediction(days=2))
    approach_id = history(conn)[0][1]
    assert history(conn) == [
        (DAY_1, approach_id, BASE.jd),
        (DAY_2, approach_id, BASE.jd + 2),
    ]


def test_rerun_without_approach_keeps_its_earlier_history(conn):
    save(conn, DAY_1, prediction())
    save(conn, DAY_2, prediction(days=1))
    save(conn, DAY_2, prediction(des="2026 AA"))
    rows = conn.execute(
        "SELECT f.fetch_date, p.jd FROM predictions p JOIN fetches f ON f.id = p.fetch_id"
        " WHERE p.des = %s", (BASE.des,)
    ).fetchall()
    assert rows == [(DAY_1, BASE.jd)]


def test_matching_follows_the_latest_time(conn):
    # Day 3 is 16 days from the first prediction but 8 from the latest.
    save(conn, DAY_1, prediction())
    save(conn, DAY_2, prediction(days=8))
    save(conn, DAY_3, prediction(days=16))
    assert len({approach_id for _, approach_id, _ in history(conn)}) == 1


@pytest.mark.parametrize(
    "shift, approaches", [("10", 1), ("-10", 1), ("10.001", 2), ("-10.001", 2)]
)
def test_match_window_edge(conn, shift, approaches):
    save(conn, DAY_1, prediction())
    save(conn, DAY_2, prediction(days=shift))
    assert count(conn, "approaches") == approaches


def test_other_object_at_same_time_is_separate(conn):
    save(conn, DAY_1, prediction())
    save(conn, DAY_2, prediction(des="2026 AA"))
    assert count(conn, "approaches") == 2


def test_two_approaches_by_one_object_stay_separate(conn):
    save(conn, DAY_1, prediction(), prediction(days=23))
    save(conn, DAY_2, prediction(days=1), prediction(days=24))
    first, second = [approach_id for _, approach_id, _ in history(conn)[:2]]
    assert first != second
    assert history(conn)[2:] == [
        (DAY_2, first, BASE.jd + 1),
        (DAY_2, second, BASE.jd + 24),
    ]


def test_prediction_near_two_approaches_saves_nothing(conn):
    save(conn, DAY_1, prediction(), prediction(days=15))
    before = history(conn)
    with pytest.raises(StoreError, match="could match approaches"):
        save(conn, DAY_2, prediction(des="2026 AA"), prediction(days=7))
    assert history(conn) == before
    assert count(conn, "fetches") == 1


def test_two_predictions_near_one_approach_saves_nothing(conn):
    save(conn, DAY_1, prediction())
    before = history(conn)
    with pytest.raises(StoreError, match="several predictions"):
        save(conn, DAY_2, prediction(days=-3), prediction(days=3))
    assert history(conn) == before
    assert count(conn, "fetches") == 1


def test_failed_rerun_restores_the_earlier_save(conn):
    save(conn, DAY_1, prediction())
    before = history(conn)
    invalid = prediction(des="2026 AA", t_sigma_minutes=-1)
    with pytest.raises(psycopg.errors.CheckViolation):
        save(conn, DAY_1, prediction(days=1), invalid)
    assert history(conn) == before
    assert count(conn, "approaches") == 1


def test_refuses_an_empty_first_fetch(conn):
    with pytest.raises(StoreError, match="empty result"):
        save(conn, DAY_1)
    assert count(conn, "fetches") == 0


def test_empty_rerun_keeps_the_earlier_save(conn):
    save(conn, DAY_1, prediction())
    before = history(conn)
    with pytest.raises(StoreError, match="empty result"):
        save(conn, DAY_1)
    assert history(conn) == before
    assert conn.execute("SELECT row_count FROM fetches").fetchall() == [(1,)]


def test_refuses_a_day_older_than_the_latest(conn):
    save(conn, DAY_2, prediction())
    with pytest.raises(StoreError, match="2026-12-25 is already saved"):
        save(conn, DAY_1, prediction())
    assert count(conn, "fetches") == 1
