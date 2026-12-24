import json
from math import asin, degrees, dist, hypot
from pathlib import Path

import pytest

from ecliptic import between, moon, place
from horizons_api import DEC, DISTANCE, RA, TIME, _rows

FIXTURES = Path(__file__).parent / "fixtures/horizons"
KM_PER_AU = 149_597_870.7


@pytest.mark.parametrize(
    "ra, dec, expected",
    [
        (0, 0, (1, 0, 0)),              # the Sun at the March equinox
        (90, 23.4392911, (0, 1, 0)),    # and at the June solstice, still in the plane
        (270, 66.5607089, (0, 0, 1)),   # straight up from the plane
        (270, -23.4392911, (0, -1, 0)),
    ],
)
def test_known_directions(ra, dec, expected):
    assert place(ra, dec, 1) == pytest.approx(expected, abs=1e-9)
    assert place(ra, dec, 5) == pytest.approx([5 * n for n in expected], abs=1e-9)


def test_between():
    assert between((0, 0, 0), (2, -4, 8), 0.25) == (0.5, -1, 2)


def test_moon_formula_matches_nasa():
    """Every 11 days for ten years, against positions saved from Horizons."""
    text = json.loads((FIXTURES / "moon.json").read_bytes())["result"]
    assert "Target body name: Moon (301)" in text
    rows = _rows(text)
    assert len(rows) == 333
    for row in rows:
        nasa = place(row[RA], row[DEC], float(row[DISTANCE]) * KM_PER_AU)
        ours = moon(float(row[TIME]))
        assert hypot(*ours) == pytest.approx(hypot(*nasa), rel=0.005)
        gap = dist([n / hypot(*nasa) for n in nasa], [n / hypot(*ours) for n in ours])
        assert degrees(2 * asin(gap / 2)) < 0.5, row[TIME]
