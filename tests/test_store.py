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
    first = save(conn, DAY_1, *REAL.predictions)
    assert (first.saved, first.skipped) == (31, [])
    assert save(conn, DAY_1, *REAL.predictions) == first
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


def ids_by_time(conn):
    return dict(conn.execute("SELECT first_jd, id FROM approaches").fetchall())


def test_same_day_rerun_keeps_every_id(conn):
    save(conn, DAY_1, *REAL.predictions)
    before = conn.execute("SELECT id, des, first_jd FROM approaches ORDER BY id").fetchall()
    save(conn, DAY_1, *reversed(REAL.predictions))
    assert conn.execute("SELECT id, des, first_jd FROM approaches ORDER BY id").fetchall() == before


def test_rerun_keeps_the_id_when_the_time_changes(conn):
    save(conn, DAY_1, prediction())
    [before] = ids_by_time(conn).values()
    save(conn, DAY_1, prediction(days=10))
    assert ids_by_time(conn) == {BASE.jd + 10: before}


def test_rerun_with_a_far_away_time_gets_a_new_id(conn):
    save(conn, DAY_1, prediction())
    [before] = ids_by_time(conn).values()
    save(conn, DAY_1, prediction(days=11))
    [after] = ids_by_time(conn).values()
    assert after != before


def test_rerun_keeps_ids_apart_for_one_object(conn):
    save(conn, DAY_1, prediction(), prediction(days=23))
    before = ids_by_time(conn)
    save(conn, DAY_1, prediction(days=1), prediction(days=24))
    assert ids_by_time(conn) == {
        BASE.jd + 1: before[BASE.jd],
        BASE.jd + 24: before[BASE.jd + 23],
    }


def test_rerun_is_not_blocked_by_the_save_it_replaces(conn):
    # Both earlier approaches are within 10 days, but neither has any history.
    save(conn, DAY_1, prediction(), prediction(days=15))
    before = ids_by_time(conn)
    save(conn, DAY_1, prediction(days=7))
    assert ids_by_time(conn) == {BASE.jd + 7: before[BASE.jd]}


def test_rerun_prefers_an_approach_with_history(conn):
    # On day 2 the time jumps, creating a second approach. The rerun corrects it.
    save(conn, DAY_1, prediction())
    [original] = ids_by_time(conn).values()
    save(conn, DAY_2, prediction(days=12))
    save(conn, DAY_2, prediction(days=9))
    assert [(day, i) for day, i, _ in history(conn)] == [(DAY_1, original), (DAY_2, original)]
    assert count(conn, "approaches") == 1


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


def test_object_near_two_approaches_is_skipped(conn):
    save(conn, DAY_1, prediction(), prediction(days=15))
    result = save(conn, DAY_2, prediction(des="2026 AA"), prediction(days=7))
    assert result.saved == 1
    [skipped] = result.skipped
    assert skipped.prediction == prediction(days=7)
    assert "could match approaches" in skipped.reason
    assert conn.execute(
        "SELECT des FROM predictions WHERE fetch_id = %s", (result.id,)
    ).fetchall() == [("2026 AA",)]
    assert conn.execute(
        "SELECT row_count FROM fetches WHERE id = %s", (result.id,)
    ).fetchone() == (2,)


def test_two_predictions_near_one_approach_are_both_skipped(conn):
    save(conn, DAY_1, prediction())
    before = history(conn)
    result = save(
        conn, DAY_2, prediction(days=-3), prediction(des="2026 AA"), prediction(days=3)
    )
    assert [s.prediction.jd for s in result.skipped] == [BASE.jd - 3, BASE.jd + 3]
    assert "several predictions match" in result.skipped[0].reason
    assert history(conn)[:1] == before
    assert result.saved == 1


def test_every_prediction_of_an_unclear_object_is_skipped(conn):
    # The one at 40 days would match on its own, but the object is unclear.
    save(conn, DAY_1, prediction(), prediction(days=15), prediction(days=40))
    result = save(conn, DAY_2, prediction(des="2026 AA"), prediction(days=7), prediction(days=40))
    assert len(result.skipped) == 2
    assert result.saved == 1


def test_object_listed_twice_at_one_time_is_skipped(conn):
    result = save(conn, DAY_1, prediction(), prediction(), prediction(des="2026 AA"))
    assert len(result.skipped) == 2
    assert "more than once" in result.skipped[0].reason
    assert conn.execute("SELECT des FROM approaches").fetchall() == [("2026 AA",)]


def test_skipped_object_is_matched_again_once_clear(conn):
    save(conn, DAY_1, prediction(), prediction(days=15), prediction(des="2026 AA"))
    [first] = conn.execute(
        "SELECT id FROM approaches WHERE des = %s AND first_jd = %s", (BASE.des, BASE.jd)
    ).fetchone()
    save(conn, DAY_2, prediction(days=7), prediction(des="2026 AA"))
    result = save(conn, DAY_3, prediction(days=1), prediction(des="2026 AA"))
    assert result.skipped == []
    assert (DAY_3, first, BASE.jd + 1) in history(conn)


def test_rerun_can_skip_an_object(conn):
    save(conn, DAY_1, prediction(), prediction(days=15))
    save(conn, DAY_2, prediction(days=1), prediction(des="2026 AA"))
    result = save(conn, DAY_2, prediction(days=7), prediction(des="2026 AA"))
    assert len(result.skipped) == 1
    assert len(history(conn)) == 3  # two from day 1, and 2026 AA


def test_nothing_is_saved_if_every_match_is_unclear(conn):
    save(conn, DAY_1, prediction(), prediction(days=15))
    before = history(conn)
    with pytest.raises(StoreError, match="every match"):
        save(conn, DAY_2, prediction(days=7))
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
