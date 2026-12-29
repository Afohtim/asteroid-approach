"""The date slider must draw the same map as build_site.py would on that date.

This runs site_assets/map.js with Node.js, which is already on GitHub's test machines.
Without Node.js the comparison is skipped.
"""

import json
import re
import shutil
import subprocess
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

import build_site
from build_site import closest_of, julian_date, map_section
from cad_api import parse_response
from site_data import DailyPosition, Direction, Fetch, Point

FIXTURES = Path(__file__).parent / "fixtures"
SCRIPT = build_site.ASSETS / "map.js"
NOW = datetime(2026, 12, 24, 9, 28, tzinfo=timezone.utc)
START_JD = Decimal("2461398.5")
MOON_AU = Decimal("0.00256955529")
FETCH = Fetch(1, NOW.date(), NOW, NOW.date(), NOW.date() + timedelta(days=60), 12)

RUN = """
const map = require(process.argv[1]);
const { data, headings, moments } = JSON.parse(require("fs").readFileSync(0, "utf8"));
console.log(JSON.stringify(moments.map(({ days, rings }) => {
  const moment = data.offset + days;
  const items = data.objects.map((object) => map.locate(object, moment, data));
  return {
    maps: Object.entries(rings).map(([width, spots]) =>
      map.draw(items, map.moonPlace(moment, data), +width, spots, data)),
    rows: map.rows(items, headings),
    uncertain: map.uncertain(items),
    when: map.minuteText(data.start + days * 86400000),
  };
})));
"""


def scene():
    """Twelve approaches that come in from all sides, above and below, near and far."""
    base = parse_response((FIXTURES / "normal.json").read_bytes()).predictions[0]
    points, daily, sky = [], {}, {}
    for n in range(12):
        closest = Decimal(str(0.3 + n * 5.3))
        nearest = Decimal(str(1.5 + n * 1.3))
        fields = {k: getattr(base, k) for k in ("cd", "v_rel_km_s", "t_sigma_raw", "t_sigma_minutes", "h_mag", "orbit_id")}
        points.append(Point(
            fetch_date=NOW.date(), approach_id=n + 1, des=f"2026 A{n}", fullname=f"(2026 <A{n}>)",
            jd=START_JD + closest, dist_au=nearest * MOON_AU, dist_min_au=nearest * MOON_AU,
            dist_max_au=nearest * MOON_AU, **fields,
        ))
        ra, dec = Decimal(n * 31 % 360), Decimal((n * 37) % 120 - 60)
        # Two are uncertain far from Earth, and one always is.
        errors = {3: 1500, 7: 1500}.get(n)
        daily[n + 1] = [
            DailyPosition(
                n + 1, START_JD + day, (ra + 4 * day) % 360, dec,
                (nearest + abs(day - closest) * Decimal("1.7")) * MOON_AU,
                None if n == 5 else abs(day - closest) * errors + 100 if errors else Decimal(40),
            )
            for day in range(int(closest) + 62)
        ]
        sky[n + 1] = Direction(
            n + 1, (ra + 4 * closest) % 360, dec, "Psc", Decimal(90_000 if n == 8 else 40)
        )
    return points, daily, sky


def parts(html):
    """The pieces of a page that the slider changes."""
    return {
        "maps": re.findall(r'<g class="map-moving">(.*?)</g></svg>', html, re.S),
        "rows": re.search(r"<tbody>(.*?)</tbody>", html, re.S)[1],
        "uncertain": re.search(r'<span id="map-uncertain-list">(.*?)</span>', html, re.S)[1],
        "when": re.search(r'<strong id="map-when">(.*?)</strong>', html)[1],
    }


def ring_spots(html):
    return {
        width: [
            (float(x), float(y) - 4.5)
            for x, y in re.findall(r'data-ring x="([\d.]+)" y="([\d.]+)"', svg)
        ]
        for width, svg in re.findall(r'<svg viewBox="0 0 (340|500|740) .*?>(.*?)</svg>', html, re.S)
    }


def page_data(html):
    return json.loads(re.search(r'id="map-data">(.*?)</script>', html, re.S)[1])


def assert_same(ours, expected, where):
    """The same text, with numbers that may differ by rounding."""
    number = r"-?\d+(?:\.\d+)?"
    assert re.sub(number, "#", ours) == re.sub(number, "#", expected), where
    for a, b in zip(re.findall(number, ours), re.findall(number, expected)):
        gap = abs(float(a) - float(b))
        assert min(gap, abs(gap - 360)) <= 1.01 if gap > 300 else gap <= 0.2 or (
            "." not in a and gap <= 1
        ), f"{where}: {a} is not {b}"


def compare(points, daily, sky, fetch, now, days, monkeypatch):
    """Check the script against Python on each of these days after now."""
    first = map_section(fetch, points, daily, sky, now)
    top = closest_of(points, now)  # stays the same while the slider moves
    monkeypatch.setattr(build_site, "closest_of", lambda points, now: top)
    pages = [map_section(fetch, points, daily, sky, now + timedelta(days=d)) for d in days]
    job = {
        "data": page_data(first),
        "headings": re.findall(r'<th scope="col">(.*?)</th>', first),
        "moments": [{"days": d, "rings": ring_spots(p)} for d, p in zip(days, pages)],
    }
    result = subprocess.run(
        [shutil.which("node"), "-e", RUN, str(SCRIPT)],
        input=json.dumps(job), capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    for day, html, ours in zip(days, pages, json.loads(result.stdout)):
        expected = parts(html)
        assert ours["when"] == expected["when"]
        assert len(ours["maps"]) == len(expected["maps"]) == 3
        for name in ("rows", "uncertain"):
            assert_same(ours[name], expected[name], f"{name} on day {day}")
        for n, pair in enumerate(zip(ours["maps"], expected["maps"])):
            assert_same(*pair, f"map {n} on day {day}")
    return pages


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_slider_draws_what_python_would(monkeypatch):
    pages = compare(*scene(), FETCH, NOW, [0, 0.25, 3, 10.5, 24.75, 41, 60], monkeypatch)
    # The scene really changes, and covers every kind of mark.
    counts = {re.search(r'id="map-count">(\d+)<', page)[1] for page in pages}
    assert len(counts) > 1
    everything = "".join("".join(parts(page)["maps"]) for page in pages)
    for css in ("map-track", "map-cross", "map-arrow", "below", "passed", "closest", 'd="M8 0L'):
        assert css in everything


def test_page_carries_the_data_for_the_whole_slider():
    points, daily, sky = scene()
    html = map_section(FETCH, points, daily, sky, NOW)
    data = page_data(html)
    assert 'max="60" step="0.25"' in html
    assert data["last"] == 60
    assert data["offset"] == pytest.approx(julian_date(NOW) - float(START_JD))
    assert len(data["moon"]) >= data["offset"] + 60 + 1
    for item in data["objects"]:
        assert all(item["days"][:int(data["offset"] + 60) + 2])
    assert "<A1>" not in html  # names cannot end the script


def test_slider_stops_where_the_saved_days_end():
    points, daily, sky = scene()
    html = map_section(FETCH, points, daily, sky, NOW + timedelta(days=1.5))
    assert page_data(html)["last"] == 59


def test_text_at_the_top_does_not_change_with_the_slider():
    # Otherwise it can wrap differently, and move the map while someone drags.
    html = map_section(FETCH, *scene(), NOW)
    above = html.split('<div class="map-dates">')[0]
    assert re.findall('id="(.*?)"', above) == ["map-title"]


def test_slider_is_hidden_until_the_script_runs():
    html = map_section(FETCH, *scene(), NOW)
    assert '<div id="map-slider" hidden>' in html
    assert '<script src="map.js"></script>' in html
