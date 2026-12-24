"""Read and validate sky positions from the JPL Horizons API.

Docs: https://ssd-api.jpl.nasa.gov/doc/horizons.html

One request covers one object at any number of times. NASA allows only one
request at a time. Send requests with cad_api.fetch.
"""

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

API_URL = "https://ssd.jpl.nasa.gov/api/horizons.api"
API_VERSION = "1.2"

# Position, magnitude, distance, constellation, and uncertainty of the position.
QUANTITIES = "1,9,20,29,38"
JD_STEP = Decimal("1e-9")  # times are sent and returned with nine decimals

TIME = "Date_________JDTT"
RA = "R.A.___(ICRF)"
DEC = "DEC____(ICRF)"
DISTANCE = "delta"
CONSTELLATION = "Cnst"
UNCERTAINTY = "POS_3sigma"
MAGNITUDES = ("APmag", "T-mag")  # asteroids, and comets including their coma

NUMBERED_ASTEROID = re.compile(r"\d+", re.ASCII)
COMET = re.compile(r"\d+[PDI](-[A-Z]+\d*)?|[CPDXAI]/.+", re.ASCII)
COMET_FRAGMENT = re.compile(r".+-[A-Z]+\d*", re.ASCII)


class HorizonsError(Exception):
    """The answer cannot be trusted."""


class ObjectUnavailable(HorizonsError):
    """Horizons is working, but has no matching position for this object now."""


@dataclass(frozen=True)
class SkyPosition:
    """Where an object is, as seen from the centre of the Earth."""

    jd: Decimal  # TT, which is within 2 ms of the TDB used for predictions
    ra_deg: Decimal
    dec_deg: Decimal
    distance_au: Decimal
    constellation: str  # three-letter code, such as Cep
    # Radius around the position, 3-sigma. None if NASA cannot tell.
    uncertainty_arcsec: Decimal | None
    magnitude: Decimal | None


def build_url(des: str, times: list[Decimal]) -> str:
    """times are Julian dates, as in a close-approach prediction's jd.

    Horizons refuses addresses over about 2000 characters, or some 60 times.
    """
    listed = " ".join(_quoted(str(jd)) for jd in _rounded(times))
    return _url(des, {"TLIST": listed, "TLIST_TYPE": "'JD'"})


def build_daily_url(des: str, times: list[Decimal]) -> str:
    """For times that are exactly a day apart. There can be any number of them."""
    ordered = _rounded(times)
    if len(ordered) < 2 or any(b - a != 1 for a, b in zip(ordered, ordered[1:])):
        raise ValueError("the times must be a day apart")
    return _url(des, {
        "START_TIME": _quoted(f"JD{ordered[0]}"),
        "STOP_TIME": _quoted(f"JD{ordered[-1]}"),
        "STEP_SIZE": "'1d'",
    })


def _url(des: str, times: dict[str, str]) -> str:
    params = {
        "format": "json",
        "COMMAND": _quoted(_lookup(des)),
        "OBJ_DATA": "'NO'",
        "MAKE_EPHEM": "'YES'",
        "EPHEM_TYPE": "'OBSERVER'",
        "CENTER": "'500@399'",  # the centre of the Earth
        **times,
        "TIME_TYPE": "'TT'",
        "CAL_FORMAT": "'JD'",
        "QUANTITIES": _quoted(QUANTITIES),
        "ANG_FORMAT": "'DEG'",
        "EXTRA_PREC": "'YES'",
        "CSV_FORMAT": "'YES'",
    }
    return f"{API_URL}?{urlencode(params)}"


def parse_response(
    body: bytes, des: str, orbit_id: str, times: list[Decimal]
) -> list[SkyPosition]:
    """Check the whole answer and convert it, ordered by time.

    The answer must be for this object, these times, and the same orbit as the
    prediction. Otherwise the two would describe different paths.
    """
    try:
        payload = json.loads(body)
    except ValueError as error:
        raise HorizonsError("response is not valid JSON") from error
    if not isinstance(payload, dict):
        raise HorizonsError("response is not a JSON object")

    signature = payload.get("signature")
    version = signature.get("version") if isinstance(signature, dict) else None
    if version != API_VERSION:
        raise HorizonsError(f"expected API version {API_VERSION}, got {version!r}")

    # Failures also arrive as HTTP 200.
    if payload.get("error"):
        raise ObjectUnavailable(f"Horizons reported: {str(payload['error']).strip()}")
    text = payload.get("result")
    if not isinstance(text, str):
        raise HorizonsError("result is missing or not text")
    if "No matches found" in text:
        raise ObjectUnavailable(f"Horizons does not know {des}")
    if "Matching small-bodies" in text:
        raise ObjectUnavailable(f"{des} matches several objects")

    _check_subject(text, des, orbit_id)
    positions = [_parse_row(row) for row in _rows(text)]
    if [position.jd for position in positions] != _rounded(times):
        raise HorizonsError("the answer is for different times than requested")
    return positions


def _lookup(des: str) -> str:
    if NUMBERED_ASTEROID.fullmatch(des):
        return f"{des};"
    if COMET.fullmatch(des):
        # Horizons has a record for each return of a comet, and for its fragments.
        only = "CAP;" if COMET_FRAGMENT.fullmatch(des) else "CAP;NOFRAG;"
        return f"DES={des};{only}"
    return f"DES={des};"


def _quoted(value: str) -> str:
    if "'" in value:
        raise ValueError(f"cannot send a quote mark to Horizons: {value!r}")
    return f"'{value}'"


def _rounded(times: list[Decimal]) -> list[Decimal]:
    if not times:
        raise ValueError("at least one time is needed")
    return sorted(jd.quantize(JD_STEP) for jd in times)


def _check_subject(text: str, des: str, orbit_id: str) -> None:
    target = re.search(r"Target body name: (.+?)\s*\{source: JPL#(\S+)\}", text)
    if not target:
        raise HorizonsError("the answer does not say which object and orbit it is for")
    name, orbit = target.groups()
    if not re.search(rf"(?<!\w){re.escape(des)}(?!\w)", name):
        raise HorizonsError(f"asked for {des}, got {name}")
    if orbit != orbit_id:
        raise ObjectUnavailable(
            f"{des} now has orbit {orbit}, but the prediction used {orbit_id}"
        )
    if not re.search(r"Center-site name: GEOCENTRIC\b", text):
        raise HorizonsError("positions are not from the centre of the Earth")


def _rows(text: str) -> list[dict[str, str]]:
    """The table between the $$SOE and $$EOE markers, read by column name."""
    before, start, rest = text.partition("$$SOE")
    table, end, _ = rest.partition("$$EOE")
    lines = before.strip().splitlines()
    if not start or not end or len(lines) < 2:
        raise HorizonsError("the answer has no table")
    columns = [name.strip() for name in lines[-2].split(",")]  # above a line of stars
    missing = {TIME, RA, DEC, DISTANCE, CONSTELLATION, UNCERTAINTY}.difference(columns)
    if missing:
        raise HorizonsError(f"the table is missing columns: {', '.join(sorted(missing))}")
    rows = []
    for line in table.strip().splitlines():
        values = [value.strip() for value in line.split(",")]
        if len(values) != len(columns):
            raise HorizonsError(f"a row does not match the columns: {line.strip()!r}")
        rows.append(dict(zip(columns, values)))
    return rows


def _parse_row(row: dict[str, str]) -> SkyPosition:
    position = SkyPosition(
        jd=_number(row, TIME),
        ra_deg=_number(row, RA),
        dec_deg=_number(row, DEC),
        distance_au=_number(row, DISTANCE),
        constellation=row[CONSTELLATION],
        uncertainty_arcsec=_optional_number(row, UNCERTAINTY),
        magnitude=next((_optional_number(row, m) for m in MAGNITUDES if m in row), None),
    )
    if not 0 <= position.ra_deg <= 360 or not -90 <= position.dec_deg <= 90:
        raise HorizonsError(f"impossible position: {position.ra_deg}, {position.dec_deg}")
    if position.distance_au <= 0:
        raise HorizonsError(f"impossible distance: {position.distance_au}")
    if position.uncertainty_arcsec is not None and position.uncertainty_arcsec < 0:
        raise HorizonsError(f"impossible uncertainty: {position.uncertainty_arcsec}")
    if not re.fullmatch(r"[A-Z][A-Za-z]{2}", position.constellation):
        raise HorizonsError(f"unknown constellation: {position.constellation!r}")
    return position


def _number(row: dict[str, str], column: str) -> Decimal:
    try:
        number = Decimal(row[column])
    except InvalidOperation:
        raise HorizonsError(f"{column} is not a number: {row[column]!r}") from None
    if not number.is_finite():
        raise HorizonsError(f"{column} is not a finite number: {row[column]!r}")
    return number


def _optional_number(row: dict[str, str], column: str) -> Decimal | None:
    return None if row[column] == "n.a." else _number(row, column)
