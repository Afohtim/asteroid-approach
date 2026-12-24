import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from email.message import Message
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

import cad_api
import fetch_daily

FIXTURES = Path(__file__).parent / "fixtures"
NORMAL = (FIXTURES / "normal.json").read_bytes()
NOW = datetime(2026, 12, 24, 6, tzinfo=timezone.utc)


class FakeResponse(BytesIO):
    status = 200


def http_error(code):
    return HTTPError("https://example.test", code, "reason", Message(), None)


@pytest.fixture
def waits(monkeypatch):
    waits = []
    monkeypatch.setattr(fetch_daily.time, "sleep", waits.append)
    return waits


@pytest.fixture
def api(monkeypatch, waits):
    """Make the API give these replies in order. Returns the requested URLs."""

    def _api(*replies):
        remaining = list(replies)
        urls = []

        def urlopen(url, timeout):
            urls.append(url)
            reply = remaining.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return FakeResponse(reply)

        monkeypatch.setattr(cad_api, "urlopen", urlopen)
        return urls

    return _api


def saved_fetches(conn):
    rows = conn.execute("SELECT fetch_date, window_end, row_count FROM fetches").fetchall()
    conn.commit()
    return rows


def test_fetches_and_saves_the_day(api, conn, database_url):
    urls = api(NORMAL)
    summary = fetch_daily.run(database_url, NOW)

    assert summary == "2026-12-24: saved 31 predictions up to 2027-02-22"
    assert saved_fetches(conn) == [(date(2026, 12, 24), date(2027, 2, 22), 31)]
    query = parse_qs(urlsplit(urls[0]).query)
    assert query["date-min"] == ["2026-12-24"]
    assert query["date-max"] == ["2027-02-22"]
    assert query["dist-max"] == ["0.05"]


def test_day_is_taken_in_utc(api, conn, database_url):
    api(NORMAL)
    evening_in_new_york = datetime(2026, 12, 23, 22, tzinfo=timezone(timedelta(hours=-5)))
    fetch_daily.run(database_url, evening_in_new_york)
    assert saved_fetches(conn)[0][0] == date(2026, 12, 24)


def test_running_twice_adds_nothing(api, conn, database_url):
    api(NORMAL, NORMAL)
    fetch_daily.run(database_url, NOW)
    fetch_daily.run(database_url, NOW)
    assert conn.execute("SELECT count(*) FROM fetches").fetchone() == (1,)
    assert conn.execute("SELECT count(*) FROM approaches").fetchone() == (31,)
    assert conn.execute("SELECT count(*) FROM predictions").fetchone() == (31,)


def test_skipped_object_is_logged_and_the_rest_saved(api, conn, database_url, capsys):
    # List the first object again, three days later, on the second day.
    payload = json.loads(NORMAL)
    again = list(payload["data"][0])
    jd = payload["fields"].index("jd")
    again[jd] = str(Decimal(again[jd]) + 3)
    payload["data"].append(again)
    payload["count"] += 1

    api(NORMAL, json.dumps(payload).encode())
    fetch_daily.run(database_url, NOW)
    summary = fetch_daily.run(database_url, NOW + timedelta(days=1))

    assert summary == (
        "2026-12-25: saved 30 predictions up to 2027-02-23, skipped 2 with unclear matches"
    )
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("skipped 2026 XJ9: several predictions match approach")
    assert "jd 2461398.515402245, distance 0.0392756869118233 au, orbit 4" in lines[0]


@pytest.mark.parametrize(
    "error", [http_error(500), http_error(503), URLError("no route"), TimeoutError()]
)
def test_retries_temporary_failures(api, waits, error):
    urls = api(error, error, NORMAL)
    assert fetch_daily.fetch_with_retries("https://example.test") == NORMAL
    assert len(urls) == 3
    assert waits == [5, 15]


def test_gives_up_after_three_attempts(api, waits):
    urls = api(*[http_error(503)] * 3)
    with pytest.raises(cad_api.CadApiUnavailable, match="HTTP 503"):
        fetch_daily.fetch_with_retries("https://example.test")
    assert len(urls) == 3
    assert waits == [5, 15]


def test_does_not_retry_a_rejected_request(api, waits):
    urls = api(http_error(400))
    with pytest.raises(cad_api.CadApiError, match="HTTP 400"):
        fetch_daily.fetch_with_retries("https://example.test")
    assert len(urls) == 1
    assert waits == []


def test_main_succeeds(api, conn, database_url, monkeypatch, capsys):
    api(NORMAL)
    monkeypatch.setenv("DATABASE_URL", database_url)
    assert fetch_daily.main() == 0
    assert "saved 31 predictions" in capsys.readouterr().out
    assert len(saved_fetches(conn)) == 1


@pytest.mark.parametrize(
    "name, message",
    [("wrong_version.json", "expected API version"), ("empty.json", "empty result")],
)
def test_main_reports_bad_data_without_retrying(
    api, waits, conn, database_url, monkeypatch, capsys, name, message
):
    urls = api((FIXTURES / name).read_bytes())
    monkeypatch.setenv("DATABASE_URL", database_url)
    assert fetch_daily.main() == 1
    assert message in capsys.readouterr().err
    assert len(urls) == 1
    assert saved_fetches(conn) == []


def test_main_reports_a_database_failure(api, database_url, monkeypatch, capsys):
    api(NORMAL)  # the schema has no tables, because conn is not used here
    monkeypatch.setenv("DATABASE_URL", database_url)
    assert fetch_daily.main() == 1
    assert 'relation "fetches" does not exist' in capsys.readouterr().err


def test_main_needs_a_database_url(monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert fetch_daily.main() == 1
    assert "DATABASE_URL is not set" in capsys.readouterr().err
