"""Fetch and validate close approaches from the JPL SBDB Close Approach Data API.

Docs: https://ssd-api.jpl.nasa.gov/doc/cad.html
"""

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

API_URL = "https://ssd-api.jpl.nasa.gov/cad.api"
API_VERSION = "1.5"
TIMEOUT_SECONDS = 30

REQUIRED_FIELDS = {
    "des", "orbit_id", "jd", "cd", "dist", "dist_min", "dist_max",
    "v_rel", "v_inf", "t_sigma_f", "h", "diameter", "diameter_sigma", "fullname",
}

T_SIGMA_PATTERN = re.compile(r"(?:< )?(?:(\d+)_)?(\d{1,2}):(\d{2})", re.ASCII)


class CadApiError(Exception):
    """The API could not be reached, or its response cannot be trusted."""


class CadApiUnavailable(CadApiError):
    """A failure that may go away, so the request is worth repeating."""


@dataclass(frozen=True)
class Prediction:
    des: str
    fullname: str
    orbit_id: str
    jd: Decimal
    cd: str
    dist_au: Decimal
    dist_min_au: Decimal
    dist_max_au: Decimal
    v_rel_km_s: Decimal
    v_inf_km_s: Decimal
    t_sigma_raw: str
    t_sigma_minutes: int
    h_mag: Decimal | None
    diameter_km: Decimal | None
    diameter_sigma_km: Decimal | None


@dataclass(frozen=True)
class CadResponse:
    api_version: str
    predictions: list[Prediction]


def build_url(window_start: date, window_end: date, max_dist_au: Decimal) -> str:
    params = {
        "date-min": window_start.isoformat(),
        "date-max": window_end.isoformat(),
        "dist-max": str(max_dist_au),
        "body": "Earth",
        "neo": "true",
        "diameter": "true",
        "fullname": "true",
    }
    return f"{API_URL}?{urlencode(params)}"


def fetch(url: str) -> bytes:
    """Return the raw response body, or raise CadApiError."""
    try:
        with urlopen(url, timeout=TIMEOUT_SECONDS) as response:
            if response.status != 200:
                raise CadApiError(f"API returned HTTP {response.status}")
            return response.read()
    except HTTPError as error:
        kind = CadApiUnavailable if error.code in (500, 503) else CadApiError
        raise kind(f"API returned HTTP {error.code}: {error.reason}") from error
    except (OSError, HTTPException) as error:
        raise CadApiUnavailable(f"could not reach the API: {error}") from error


def parse_response(body: bytes) -> CadResponse:
    """Check the whole response and convert it. One bad row rejects everything."""
    try:
        payload = json.loads(body, parse_float=Decimal)
    except ValueError as error:
        raise CadApiError("response is not valid JSON") from error
    if not isinstance(payload, dict):
        raise CadApiError("response is not a JSON object")

    signature = payload.get("signature")
    version = signature.get("version") if isinstance(signature, dict) else None
    if version != API_VERSION:
        raise CadApiError(f"expected API version {API_VERSION}, got {version!r}")

    count = payload.get("count")
    if type(count) is not int:
        raise CadApiError(f"count is missing or not a whole number: {count!r}")

    # An empty result has a count of 0 and no "fields" or "data".
    rows = payload.get("data", [])
    if not isinstance(rows, list):
        raise CadApiError("data is not a list")
    if len(rows) != count:
        raise CadApiError(f"count says {count} rows, but data has {len(rows)}")
    if not rows:
        return CadResponse(version, [])

    fields = payload.get("fields")
    if not isinstance(fields, list):
        raise CadApiError("fields is missing or not a list")
    missing = REQUIRED_FIELDS.difference(fields)
    if missing:
        raise CadApiError(f"response is missing fields: {', '.join(sorted(missing))}")

    predictions = []
    for number, row in enumerate(rows, start=1):
        if not isinstance(row, list) or len(row) != len(fields):
            raise CadApiError(f"row {number} does not match the field list")
        try:
            predictions.append(_parse_row(dict(zip(fields, row))))
        except ValueError as error:
            raise CadApiError(f"row {number} ({row[0]}): {error}") from error
    return CadResponse(version, predictions)


def parse_t_sigma(text: str) -> int:
    """Convert '13:02', '2_09:08' or '< 00:01' to minutes.

    '< 00:01' becomes 1, the upper bound.
    """
    match = T_SIGMA_PATTERN.fullmatch(text)
    if not match:
        raise ValueError(f"unknown time uncertainty format: {text!r}")
    days, hours, minutes = (int(part or 0) for part in match.groups())
    return days * 24 * 60 + hours * 60 + minutes


def _parse_row(row: dict) -> Prediction:
    t_sigma_raw = _text(row, "t_sigma_f")
    return Prediction(
        des=_text(row, "des"),
        fullname=_text(row, "fullname"),
        orbit_id=_text(row, "orbit_id"),
        jd=_number(row, "jd"),
        cd=_text(row, "cd"),
        dist_au=_number(row, "dist"),
        dist_min_au=_number(row, "dist_min"),
        dist_max_au=_number(row, "dist_max"),
        v_rel_km_s=_number(row, "v_rel"),
        v_inf_km_s=_number(row, "v_inf"),
        t_sigma_raw=t_sigma_raw,
        t_sigma_minutes=parse_t_sigma(t_sigma_raw),
        h_mag=_optional_number(row, "h"),
        diameter_km=_optional_number(row, "diameter"),
        diameter_sigma_km=_optional_number(row, "diameter_sigma"),
    )


def _text(row: dict, field: str) -> str:
    value = row[field]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is empty or not text: {value!r}")
    return value.strip()  # fullname is padded with spaces


def _number(row: dict, field: str) -> Decimal:
    value = row[field]
    try:
        number = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field} is not a number: {value!r}") from None
    if not number.is_finite():
        raise ValueError(f"{field} is not a finite number: {value!r}")
    return number


def _optional_number(row: dict, field: str) -> Decimal | None:
    return None if row[field] is None else _number(row, field)
