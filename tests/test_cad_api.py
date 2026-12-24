import json
import socket
from datetime import date
from decimal import Decimal
from email.message import Message
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

import cad_api
from cad_api import CadApiError, build_url, fetch, parse_response, parse_t_sigma

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("a test tried to use the network")

    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)


def load(name):
    return (FIXTURES / name).read_bytes()


def changed_response(**changes):
    """The real response cut to its first row, with some fields changed."""
    payload = json.loads(load("normal.json"))
    row = dict(zip(payload["fields"], payload["data"][0])) | changes
    payload.update(count=1, fields=list(row), data=[list(row.values())])
    return json.dumps(payload).encode()


def test_build_url():
    url = build_url(date(2026, 12, 24), date(2027, 2, 22), Decimal("0.05"))
    assert url.startswith("https://ssd-api.jpl.nasa.gov/cad.api?")
    assert parse_qs(urlsplit(url).query) == {
        "date-min": ["2026-12-24"],
        "date-max": ["2027-02-22"],
        "dist-max": ["0.05"],
        "body": ["Earth"],
        "neo": ["true"],
        "diameter": ["true"],
        "fullname": ["true"],
    }


def test_parses_real_response():
    response = parse_response(load("normal.json"))
    assert response.api_version == "1.5"
    assert len(response.predictions) == 31

    first = response.predictions[0]
    assert first.des == "2026 XJ9"
    assert first.fullname == "(2026 XJ9)"
    assert first.orbit_id == "4"
    assert first.jd == Decimal("2461398.515402245")
    assert first.cd == "2026-Dec-24 00:22"
    assert first.dist_au == Decimal("0.0392756869118233")
    assert first.dist_min_au == Decimal("0.0387990161447737")
    assert first.dist_max_au == Decimal("0.0397523302475337")
    assert first.v_rel_km_s == Decimal("7.47909334390325")
    assert first.v_inf_km_s == Decimal("7.47001716159226")
    assert first.t_sigma_raw == "00:02"
    assert first.t_sigma_minutes == 2
    assert first.h_mag == Decimal("25.432")
    assert first.diameter_km is None
    assert first.diameter_sigma_km is None


def test_parses_known_diameter():
    body = changed_response(diameter="0.34", diameter_sigma="0.04")
    prediction = parse_response(body).predictions[0]
    assert prediction.diameter_km == Decimal("0.34")
    assert prediction.diameter_sigma_km == Decimal("0.04")


def test_missing_h_is_allowed():
    assert parse_response(changed_response(h=None)).predictions[0].h_mag is None


def test_columns_are_read_by_name():
    payload = json.loads(load("normal.json"))
    payload["fields"].reverse()
    for row in payload["data"]:
        row.reverse()
    reordered = parse_response(json.dumps(payload).encode())
    assert reordered == parse_response(load("normal.json"))


def test_empty_result():
    assert parse_response(load("empty.json")).predictions == []


@pytest.mark.parametrize(
    "name, message",
    [
        ("wrong_version.json", "expected API version 1.5, got '2.0'"),
        ("count_mismatch.json", "count says 2 rows, but data has 1"),
    ],
)
def test_rejects_saved_bad_responses(name, message):
    with pytest.raises(CadApiError, match=message):
        parse_response(load(name))


@pytest.mark.parametrize(
    "body, message",
    [
        (b"<html>Down for maintenance</html>", "not valid JSON"),
        (b"[]", "not a JSON object"),
        (b"{}", "expected API version"),
        (b'{"signature": {"version": "1.5"}}', "count is missing"),
        (b'{"signature": {"version": "1.5"}, "count": 3}', "count says 3 rows"),
    ],
)
def test_rejects_malformed_payload(body, message):
    with pytest.raises(CadApiError, match=message):
        parse_response(body)


def test_rejects_missing_field():
    payload = json.loads(load("normal.json"))
    payload["fields"][payload["fields"].index("dist")] = "distance"
    with pytest.raises(CadApiError, match="missing fields: dist$"):
        parse_response(json.dumps(payload).encode())


def test_rejects_short_row():
    payload = json.loads(load("normal.json"))
    payload["data"][1].pop()
    with pytest.raises(CadApiError, match="row 2 does not match"):
        parse_response(json.dumps(payload).encode())


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"dist": None}, "dist is not a number"),
        ({"dist": "near"}, "dist is not a number"),
        ({"jd": "NaN"}, "jd is not a finite number"),
        ({"des": ""}, "des is empty"),
        ({"t_sigma_f": "soon"}, "unknown time uncertainty format"),
    ],
)
def test_rejects_bad_value(changes, message):
    with pytest.raises(CadApiError, match=message):
        parse_response(changed_response(**changes))


@pytest.mark.parametrize(
    "text, minutes",
    [("< 00:01", 1), ("00:02", 2), ("13:02", 782), ("2_09:08", 3428), ("5_15:51", 8151)],
)
def test_parse_t_sigma(text, minutes):
    assert parse_t_sigma(text) == minutes


class FakeResponse(BytesIO):
    status = 200


def test_fetch_returns_body(monkeypatch):
    monkeypatch.setattr(cad_api, "urlopen", lambda url, timeout: FakeResponse(b"body"))
    assert fetch("https://example.test") == b"body"


@pytest.mark.parametrize(
    "error, message",
    [
        (HTTPError("https://example.test", 503, "Service Unavailable", Message(), None), "HTTP 503"),
        (URLError("no route"), "could not reach the API"),
        (TimeoutError("timed out"), "could not reach the API"),
    ],
)
def test_fetch_reports_failures(monkeypatch, error, message):
    def failing(url, timeout):
        raise error

    monkeypatch.setattr(cad_api, "urlopen", failing)
    with pytest.raises(CadApiError, match=message):
        fetch("https://example.test")
