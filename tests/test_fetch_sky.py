import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from email.message import Message
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

import cad_api
import fetch_daily
import fetch_sky
from cad_api import CadResponse, parse_response
from sky_store import daily_times, path_times
from store import save_fetch

FIXTURES = Path(__file__).parent / "fixtures"
BASE = parse_response((FIXTURES / "normal.json").read_bytes()).predictions[0]
DAY = date(2026, 12, 24)
A, B, C, D = (
    replace(BASE, des=f"2026 A{letter}", jd=BASE.jd + n) for n, letter in enumerate("ABCD")
)


def answer(p, times=None, **changes):
    """The real answer for 2026 YP, rewritten for another prediction."""
    times = times or path_times(p.jd)
    text = (FIXTURES / "horizons/path.json").read_text()
    head, rest = text.split("$$SOE")
    rows, tail = rest.split("$$EOE")
    row = re.sub(r"^\\n *", "", rows).split("\\n")[0].split(",", 1)[1]
    table = "".join(f"\\n{jd:.9f},{row}" for jd in times)
    text = f"{head}$$SOE{table}\\n$$EOE{tail}".replace("2026 YP", p.des)
    text = text.replace("JPL#3}", f"JPL#{changes.get('orbit', p.orbit_id)}}}")
    return text.encode()


def daily(p, day=DAY):
    return answer(p, daily_times(day, p.jd))


def failure(name):
    return (FIXTURES / f"horizons/{name}.json").read_bytes()


class FakeResponse(BytesIO):
    status = 200


def http_error(code):
    return HTTPError("https://example.test", code, "reason", Message(), None)


@pytest.fixture
def horizons(monkeypatch):
    """Make Horizons give these replies in order. Returns what was asked for."""
    monkeypatch.setattr(fetch_daily.time, "sleep", lambda seconds: None)

    def _horizons(*replies):
        remaining = list(replies)
        asked = []

        def urlopen(url, timeout):
            query = parse_qs(urlsplit(url).query)
            des = query["COMMAND"][0].strip("'").removeprefix("DES=").rstrip(";")
            if "STEP_SIZE" in query:
                des += " daily"
            else:
                assert len(query["TLIST"][0].split()) == 17
            asked.append(des)
            reply = remaining.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return FakeResponse(reply)

        monkeypatch.setattr(cad_api, "urlopen", urlopen)
        return asked

    return _horizons


def save(conn, *predictions, day=DAY):
    save_fetch(
        conn,
        CadResponse("1.5", list(predictions)),
        fetch_date=day,
        fetched_at=datetime(day.year, day.month, day.day, 6, tzinfo=timezone.utc),
        window_start=day,
        window_end=day + timedelta(days=60),
        max_dist_au=Decimal("0.05"),
    )


def saved(conn):
    rows = conn.execute(
        "SELECT a.des, count(*) FROM sky_positions s JOIN approaches a ON a.id = s.approach_id"
        " GROUP BY a.des ORDER BY a.des"
    ).fetchall()
    conn.commit()
    return dict(rows)


def saved_daily(conn):
    rows = conn.execute(
        "SELECT DISTINCT a.des, d.orbit_id FROM daily_positions d"
        " JOIN approaches a ON a.id = d.approach_id"
    ).fetchall()
    conn.commit()
    return dict(rows)


def test_fetches_every_missing_path(horizons, conn, database_url):
    save(conn, A, B)
    asked = horizons(answer(A), answer(B), daily(A), daily(B))
    assert fetch_sky.run(database_url) == (
        "sky positions: saved 2 of 2 missing paths and 2 of 2 missing daily sets"
    )
    assert asked == ["2026 AA", "2026 AB", "2026 AA daily", "2026 AB daily"]
    assert saved(conn) == {"2026 AA": 17, "2026 AB": 17}
    assert saved_daily(conn) == {"2026 AA": A.orbit_id, "2026 AB": B.orbit_id}


def test_adds_daily_positions_where_only_paths_are_saved(horizons, conn, database_url):
    save(conn, A)
    horizons(answer(A), daily(A))
    fetch_sky.run(database_url)
    conn.execute("DELETE FROM daily_positions")
    conn.commit()
    asked = horizons(daily(A))
    fetch_sky.run(database_url)
    assert asked == ["2026 AA daily"]


def test_daily_positions_of_a_departed_approach_are_removed(horizons, conn, database_url):
    save(conn, A, B)
    horizons(answer(A), answer(B), daily(A), daily(B))
    fetch_sky.run(database_url)
    save(conn, B, day=DAY + timedelta(days=1))
    horizons()
    assert fetch_sky.run(database_url) == "sky positions: nothing new to fetch"
    assert saved_daily(conn) == {"2026 AB": B.orbit_id}


def test_second_run_asks_for_nothing(horizons, conn, database_url):
    save(conn, A)
    horizons(answer(A), daily(A))
    fetch_sky.run(database_url)
    asked = horizons()
    assert fetch_sky.run(database_url) == "sky positions: nothing new to fetch"
    assert asked == []


def test_only_a_changed_prediction_is_requested(horizons, conn, database_url):
    save(conn, A, B)
    horizons(answer(A), answer(B), daily(A), daily(B))
    fetch_sky.run(database_url)
    newer = replace(B, orbit_id="99")
    next_day = DAY + timedelta(days=1)
    save(conn, A, newer, day=next_day)
    asked = horizons(answer(newer), daily(newer, next_day))
    fetch_sky.run(database_url)
    assert asked == ["2026 AB", "2026 AB daily"]
    assert saved(conn) == {"2026 AA": 17, "2026 AB": 34}
    assert saved_daily(conn) == {"2026 AA": A.orbit_id, "2026 AB": "99"}


@pytest.mark.parametrize(
    "reply", [failure("no_match"), failure("several_matches"), failure("error"), answer(A, orbit="5")]
)
def test_unavailable_object_is_logged_and_tried_again(horizons, conn, database_url, capsys, reply):
    save(conn, A, B)
    asked = horizons(reply, answer(B), daily(B))
    summary = fetch_sky.run(database_url)
    assert summary == (
        "sky positions: saved 1 of 2 missing paths and 1 of 2 missing daily sets,"
        " 1 not available yet"
    )
    assert asked == ["2026 AA", "2026 AB", "2026 AB daily"]
    assert "no sky position for 2026 AA:" in capsys.readouterr().err
    asked = horizons(answer(A), daily(A))
    fetch_sky.run(database_url)
    assert asked == ["2026 AA", "2026 AA daily"]


def test_one_bad_answer_does_not_stop_the_others(horizons, conn, database_url, monkeypatch, capsys):
    save(conn, A, B)
    horizons(b"<html>", answer(B), daily(A), daily(B))
    monkeypatch.setenv("DATABASE_URL", database_url)
    assert fetch_sky.main() == 1
    assert (
        "saved 1 of 2 missing paths and 2 of 2 missing daily sets."
        " Bad answers for 2026 AA: response is not valid JSON"
    ) in capsys.readouterr().err
    assert saved(conn) == {"2026 AB": 17}


def test_stops_asking_after_several_bad_answers(horizons, conn, database_url):
    save(conn, A, B, C, D)
    asked = horizons(*[b"<html>"] * 3)
    with pytest.raises(fetch_sky.HorizonsError):
        fetch_sky.run(database_url)
    assert len(asked) == 3


def test_outage_keeps_what_was_saved(horizons, conn, database_url, monkeypatch, capsys):
    save(conn, A, B, C)
    asked = horizons(answer(A), *[http_error(503)] * 3)
    monkeypatch.setenv("DATABASE_URL", database_url)
    assert fetch_sky.main() == 1
    assert "HTTP 503" in capsys.readouterr().err
    assert asked == ["2026 AA"] + ["2026 AB"] * 3
    assert saved(conn) == {"2026 AA": 17}


def test_main_reports_missing_tables_and_address(database_url, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", database_url)
    assert fetch_sky.main() == 1
    assert "does not exist" in capsys.readouterr().err
    monkeypatch.delenv("DATABASE_URL")
    assert fetch_sky.main() == 1
    assert "DATABASE_URL is not set" in capsys.readouterr().err
