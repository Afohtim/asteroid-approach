import json
import socket
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from horizons_api import (
    HorizonsError,
    ObjectUnavailable,
    build_daily_url,
    build_url,
    parse_response,
)

FIXTURES = Path(__file__).parent / "fixtures/horizons"
CLOSEST = Decimal("2461401.920323138")  # 2026 YP
PATH_TIMES = [CLOSEST + Decimal(hours) / 24 for hours in range(-24, 25, 6)]
ONE_TIME = [Decimal("2461419")]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("a test tried to use the network")

    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)


def load(name):
    return (FIXTURES / name).read_bytes()


def parse_path(body):
    return parse_response(body, "2026 YP", "3", PATH_TIMES)


def changed_path(*replacements):
    """The real answer for 2026 YP with some text changed."""
    payload = json.loads(load("path.json"))
    for old, new in replacements:
        assert old in payload["result"]
        payload["result"] = payload["result"].replace(old, new, 1)
    return json.dumps(payload).encode()


def query(des, times=ONE_TIME):
    return {key: value[0] for key, value in parse_qs(urlsplit(build_url(des, times)).query).items()}


# --- Requests ---


def test_build_url():
    assert build_url("2026 YP", ONE_TIME).startswith("https://ssd.jpl.nasa.gov/api/horizons.api?")
    sent = query("2026 YP", [CLOSEST, CLOSEST - 1])
    assert sent["COMMAND"] == "'DES=2026 YP;'"
    assert sent["CENTER"] == "'500@399'"
    assert sent["TIME_TYPE"] == "'TT'"
    assert sent["TLIST"] == "'2461400.920323138' '2461401.920323138'"


@pytest.mark.parametrize(
    "des, lookup",
    [
        ("2026 YP", "DES=2026 YP;"),
        ("6344 P-L", "DES=6344 P-L;"),
        ("893859", "893859;"),
        ("73P", "DES=73P;CAP;NOFRAG;"),
        ("73P-B", "DES=73P-B;CAP;"),
        ("C/2020 F3", "DES=C/2020 F3;CAP;NOFRAG;"),
    ],
)
def test_lookup_depends_on_the_kind_of_object(des, lookup):
    assert query(des)["COMMAND"] == f"'{lookup}'"


def test_unsafe_or_empty_requests_are_refused():
    with pytest.raises(ValueError, match="quote mark"):
        build_url("2026 YP' x", ONE_TIME)
    with pytest.raises(ValueError, match="at least one time"):
        build_url("2026 YP", [])


def test_build_daily_url():
    days = [Decimal("2461398.5") + n for n in range(121)]
    url = build_daily_url("2026 YP", days)
    assert len(url) < 1000  # Horizons refuses addresses over about 2000
    sent = {key: value[0] for key, value in parse_qs(urlsplit(url).query).items()}
    assert sent["COMMAND"] == "'DES=2026 YP;'"
    assert sent["START_TIME"] == "'JD2461398.500000000'"
    assert sent["STOP_TIME"] == "'JD2461518.500000000'"
    assert sent["STEP_SIZE"] == "'1d'"
    assert sent["TIME_TYPE"] == "'TT'"
    assert "TLIST" not in sent


@pytest.mark.parametrize("offsets", [[0], [0, 2], [0, Decimal("0.5")], [0, 1, 1]])
def test_daily_url_needs_whole_days(offsets):
    with pytest.raises(ValueError, match="a day apart"):
        build_daily_url("2026 YP", [Decimal("2461398.5") + n for n in offsets])


# --- Real answers ---


def test_parses_daily_positions():
    days = [Decimal("2461398.5") + n for n in range(5)]
    positions = parse_response(load("daily.json"), "2026 YP", "3", days)
    assert [p.constellation for p in positions] == ["Ari", "Per", "Per", "Cas", "Cep"]
    assert positions[0].distance_au == Decimal("0.00557607506745")
    with pytest.raises(HorizonsError, match="different times"):
        parse_response(load("daily.json"), "2026 YP", "3", days[:4])


def test_parses_a_path():
    positions = parse_path(load("path.json"))
    assert len(positions) == 9
    middle = positions[4]
    assert middle.jd == CLOSEST
    assert middle.ra_deg == Decimal("350.039433135")
    assert middle.dec_deg == Decimal("70.378579962")
    assert middle.distance_au == Decimal("0.00363141984376")
    assert middle.constellation == "Cep"
    assert middle.uncertainty_arcsec == Decimal("532.787")
    assert middle.magnitude == Decimal("19.723")
    assert min(positions, key=lambda p: p.distance_au) is middle
    assert [p.constellation for p in positions] == ["Cas"] * 3 + ["Cep"] * 4 + ["Dra"] * 2


def test_times_can_be_given_in_any_order():
    body = load("path.json")
    assert parse_response(body, "2026 YP", "3", PATH_TIMES[::-1]) == parse_path(body)


@pytest.mark.parametrize(
    "name, des, orbit, times, magnitude",
    [
        ("numbered.json", "893859", "24", [Decimal("2461451.3")], "16.393"),
        ("uncertain.json", "2014 BP", "6", ONE_TIME, "19.193"),
        ("comet.json", "73P", "K222/31", ONE_TIME, "20.730"),
    ],
)
def test_parses_other_kinds_of_object(name, des, orbit, times, magnitude):
    [position] = parse_response(load(name), des, orbit, times)
    assert position.magnitude == Decimal(magnitude)


def test_huge_uncertainty_is_kept():
    [position] = parse_response(load("uncertain.json"), "2014 BP", "6", ONE_TIME)
    assert position.uncertainty_arcsec / 3600 > 360


def test_unknown_uncertainty_and_magnitude():
    body = changed_path((" 19.723,", " n.a.,"), ("532.787,", "n.a.,"))
    middle = parse_path(body)[4]
    assert middle.magnitude is None
    assert middle.uncertainty_arcsec is None


# --- Answers that must be refused ---


@pytest.mark.parametrize(
    "name, message",
    [
        ("no_match.json", "does not know 2026 YP"),
        ("several_matches.json", "matches several objects"),
        ("error.json", "Horizons reported: No ephemeris for target"),
    ],
)
def test_reports_real_failures(name, message):
    with pytest.raises(ObjectUnavailable, match=message):
        parse_path(load(name))


@pytest.mark.parametrize(
    "body, message",
    [
        (b"<html>Down for maintenance</html>", "not valid JSON"),
        (b"[]", "not a JSON object"),
        (b"{}", "expected API version 1.2, got None"),
        (b'{"signature": {"version": "2.0"}}', "got '2.0'"),
        (b'{"signature": {"version": "1.2"}}', "result is missing"),
        (b'{"signature": {"version": "1.2"}, "result": ""}', "which object and orbit"),
    ],
)
def test_rejects_malformed_payload(body, message):
    with pytest.raises(HorizonsError, match=message):
        parse_path(body)


def test_rejects_another_object():
    with pytest.raises(HorizonsError, match=r"asked for 2026 Y, got \(2026 YP\)"):
        parse_response(load("path.json"), "2026 Y", "3", PATH_TIMES)


def test_rejects_another_orbit():
    with pytest.raises(ObjectUnavailable, match="now has orbit 3, but the prediction used 2"):
        parse_response(load("path.json"), "2026 YP", "2", PATH_TIMES)


def test_rejects_other_times():
    with pytest.raises(HorizonsError, match="different times"):
        parse_response(load("path.json"), "2026 YP", "3", PATH_TIMES[:-1])


@pytest.mark.parametrize(
    "old, new, message",
    [
        ("GEOCENTRIC", "Greenwich", "not from the centre of the Earth"),
        ("$$EOE", "", "no table"),
        ("POS_3sigma", "POS_1sigma", "missing columns: POS_3sigma"),
        (" 70.378579962,", "", "does not match the columns"),
        (" 70.378579962,", " north,", "not a number"),
        (" 70.378579962,", " NaN,", "not a finite number"),
        (" 70.378579962,", " 99.0,", "impossible position"),
        ("0.00363141984376,", "0.0,", "impossible distance"),
        ("532.787,", "-1,", "impossible uncertainty"),
        (" Cep,", " ,", "unknown constellation"),
    ],
)
def test_rejects_damaged_answers(old, new, message):
    with pytest.raises(HorizonsError, match=message):
        parse_path(changed_path((old, new)))
