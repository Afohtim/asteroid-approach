"""Build the website as plain files from the saved predictions.

Usage: DATABASE_URL=postgresql://localhost/asteroid python build_site.py
"""

import math
import os
import re
import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path
from urllib.parse import quote

import psycopg

from constellations import NAMES as CONSTELLATIONS
from site_data import (
    Arrival,
    Changes,
    Departure,
    Direction,
    Fetch,
    Move,
    Point,
    departure_reason,
    directions,
    history,
    latest_changes,
    latest_fetches,
    predictions_in,
)

PROJECT = Path(__file__).parent
ASSETS = PROJECT / "site_assets"
SITE_URL = "https://afohtim.github.io/asteroid-site/"  # link previews need full addresses
MARKER = ".asteroid-site"  # shows that a folder was made here and can be replaced

KM_PER_AU = 149_597_870.7
KM_PER_MOON_DISTANCE = 384_400
MOON_DISTANCES_PER_AU = KM_PER_AU / KM_PER_MOON_DISTANCE

# NASA's times are in TDB. UTC has been this far behind since 2017, and stays
# so until another leap second is announced.
TDB_MINUS_UTC = timedelta(seconds=69.184)
J2000_JD = 2451545
J2000 = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)

# Constellations are typically 10 to 40 degrees across, so beyond this even the
# constellation would be a guess.
MAX_DIRECTION_ERROR_DEG = 5
EARTH_RADIUS_KM = 6378.137

# Rocks reflect roughly 5% to 25% of sunlight, which gives a range of sizes.
BRIGHTEST, DARKEST = 0.25, 0.05

CHART_WIDTHS = (340, 500, 740, 1100)  # matches the breakpoints in style.css
SHIFTS_SHOWN = 5

ARRIVAL_TEXT = {
    Arrival.ENTERED_WINDOW: "Now within the next 60 days",
    Arrival.NEWLY_PREDICTED: "Newly predicted",
    Arrival.RETURNED: "Back after being missing",
}
DEPARTURE_TEXT = {
    Departure.PASSED: "Its date has passed",
    Departure.MAY_BE_LATER: "Its date may have moved past the next 60 days",
    Departure.DROPPED: "No longer predicted to come this close",
    Departure.UNKNOWN: "Not in the latest saved data",
}


class SiteError(Exception):
    """The site cannot be built."""


# --- Values as text ---


def moon_distances(au) -> float:
    return float(au) * MOON_DISTANCES_PER_AU


def format_moon(au) -> str:
    value = moon_distances(au)
    return f"{value:.2f}" if abs(value) < 10 else f"{value:.1f}"


def format_range(point: Point) -> str:
    """The distances it could have, or nothing if both ends round to the same number."""
    low, high = format_moon(point.dist_min_au), format_moon(point.dist_max_au)
    return "" if low == high else f"{low} to {high}"


def format_km(au) -> str:
    km = float(au) * KM_PER_AU
    if km >= 1e6:
        return f"{km / 1e6:.2f} million km"
    return f"{round(km, -3):,.0f} km"


def utc_time(jd) -> datetime:
    return J2000 + timedelta(days=float(jd - J2000_JD)) - TDB_MINUS_UTC


def format_day(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def format_minute(moment: datetime) -> str:
    moment = (moment + timedelta(seconds=30)).astimezone(timezone.utc)
    return f"{format_day(moment)}, {moment:%H:%M} UTC"


def format_when(point: Point) -> str:
    """The predicted time, without a clock time when that would be a guess."""
    moment = utc_time(point.jd)
    if point.t_sigma_minutes >= 24 * 60:
        return format_day(moment)
    return format_minute(moment)


def format_time_range(minutes: int) -> str:
    if minutes <= 1:
        return "within a minute"
    if minutes < 60:
        return f"± {minutes} minutes"
    if minutes < 24 * 60:
        return f"± {minutes / 60:.1f} hours"
    return f"± {minutes / 60 / 24:.1f} days"


def format_size(h_mag) -> str:
    if h_mag is None:
        return "Unknown"
    small, large = (
        1329 / math.sqrt(reflected) * 10 ** (-float(h_mag) / 5) * 1000
        for reflected in (BRIGHTEST, DARKEST)
    )
    if large >= 1000:
        return f"{small / 1000:.1f} to {large / 1000:.1f} km"
    return f"{two_digits(small)} to {two_digits(large)} m"


def format_coordinates(ra_deg, dec_deg) -> str:
    """Right ascension in hours and minutes, declination in degrees and arcminutes."""
    tenths = round(float(ra_deg) / 15 * 600) % (24 * 600)  # tenths of a minute
    arcminutes = round(abs(float(dec_deg)) * 60)
    sign = "−" if dec_deg < 0 and arcminutes else "+"
    return (
        f"RA {tenths // 600}h {tenths % 600 / 10:.1f}m,"
        f" Dec {sign}{arcminutes // 60}° {arcminutes % 60}′"
    )


def format_error(degrees: float) -> str:
    """Rounded up, so that "within" stays true."""
    if degrees < 1:
        return f"{max(math.ceil(degrees * 100), 1) / 100:.2f}°"
    if degrees < 10:
        return f"{math.ceil(degrees * 10) / 10:.1f}°"
    return f"{math.ceil(degrees)}°"


def two_digits(value: float) -> str:
    if value < 10:
        return f"{value:.1f}"
    return f"{round(value, 1 - math.floor(math.log10(value))):.0f}"


def format_time_shift(days) -> str:
    minutes = abs(float(days)) * 24 * 60
    if minutes < 60:
        amount = f"{minutes:.0f} min"
    elif minutes < 24 * 60:
        amount = f"{minutes / 60:.1f} hours"
    else:
        amount = f"{minutes / 60 / 24:.1f} days"
    return f"{amount} {'later' if days > 0 else 'earlier'}"


def name_of(point: Point) -> str:
    name = point.fullname
    if name.startswith("(") and name.endswith(")"):
        name = name[1:-1]
    return name


# --- Charts ---


def ticks(low: float, high: float, count: int = 5) -> list[float]:
    """Round numbers that cover the range from inside."""
    rough = (high - low) / count
    power = 10 ** math.floor(math.log10(rough))
    step = next(power * m for m in (1, 2, 5, 10) if power * m >= rough)
    first = math.ceil(low / step - 1e-9)
    last = math.floor(high / step + 1e-9)
    return [round(n * step, 10) for n in range(first, last + 1)]


def tick_label(value: float, all_ticks: list[float]) -> str:
    step = all_ticks[1] - all_ticks[0] if len(all_ticks) > 1 else 1
    decimals = max(0, -math.floor(math.log10(step) + 1e-9))
    return f"{value:.{decimals}f}"


def day_ticks(first: date, last: date, count: int) -> list[date]:
    step = max(1, math.ceil((last - first).days / count))
    return [first + timedelta(days=n) for n in range(0, (last - first).days + 1, step)]


def label_spot(
    px: float,
    py: float,
    text: str,
    others: list[tuple[float, float]],
    left: float,
    right: float,
    lines: list[tuple[float, float, float, float]] = [],
) -> tuple[float, float]:
    """Where a dot's label can start without covering another dot or leaving the chart.

    lines holds horizontal and vertical lines to avoid, as (x1, y1, x2, y2).
    """
    width, height = len(text) * 9, 15
    above = max(left, min(right - width, px - width / 2))
    spots = [
        (px + 14, py - 8),
        (px - 14 - width, py - 8),
        *((above, py - rise) for rise in range(26, 100, 12)),
    ]
    inside = [(x, y) for x, y in spots if left <= x and x + width <= right]
    for x, y in inside:
        on_dot = any(
            x - 8 < ox < x + width + 8 and y - height - 4 < oy < y + 10 for ox, oy in others
        )
        on_line = any(
            x1 < x + width + 3 and x2 > x - 3 and y1 < y + 4 and y2 > y - height
            for x1, y1, x2, y2 in lines
        )
        if not on_dot and not on_line:
            return x, y
    return (inside or spots)[0]


def range_lines(
    px: float, py: float, ends: tuple[float, float, float, float],
    box: tuple[float, float, float, float], radius: float,
) -> tuple[list[tuple[float, float, float, float]], list[str]]:
    """Lines through a dot for the dates and distances it could have.

    ends and box are (left, top, right, bottom). Lines stop at the box, with an
    arrow to show that they continue. Lines hidden by the dot are left out.
    Returns the lines, as (x1, y1, x2, y2), and the arrows, as SVG paths.
    """
    x1, y1 = max(ends[0], box[0]), max(ends[1], box[1])
    x2, y2 = min(ends[2], box[2]), min(ends[3], box[3])
    lines, arrows = [], []
    if max(px - x1, x2 - px) > radius + 1:
        lines.append((x1, py, x2, py))
        if ends[0] < box[0]:
            arrows.append(f"M{x1 + 5:.1f} {py - 4:.1f}l-5 4 5 4")
        if ends[2] > box[2]:
            arrows.append(f"M{x2 - 5:.1f} {py - 4:.1f}l5 4 -5 4")
    if max(py - y1, y2 - py) > radius + 1:
        lines.append((px, y1, px, y2))
        if ends[1] < box[1]:
            arrows.append(f"M{px - 4:.1f} {y1 + 5:.1f}l4 -5 4 5")
    return lines, arrows


def sky_chart(points: list[Point], closest: Point, fetch: Fetch, now: datetime) -> str:
    """Every approach by date and distance, with Earth along the bottom."""
    top = max(math.ceil(max(moon_distances(p.dist_au) for p in points) / 5) * 5, 5)
    start = datetime.combine(fetch.window_start, datetime.min.time(), timezone.utc)
    window_days = (fetch.window_end - fetch.window_start).days
    has_arrows = False
    svgs = []
    for width in CHART_WIDTHS:
        height = 400 if width < 700 else 460
        left, right, upper, lower = 44, width - 10, 30, height - 34

        def x(moment):
            days = (moment - start) / timedelta(days=1)
            return left + (right - left) * days / window_days

        def y(distance):
            return lower - (lower - upper) * distance / top

        parts = ['<text x="0" y="12">Distance from Earth, in Moon distances</text>']
        for value in ticks(0, top):
            if value:
                parts.append(
                    f'<line class="grid" x1="{left}" x2="{right}" y1="{y(value):.1f}" y2="{y(value):.1f}"/>'
                )
            parts.append(
                f'<text x="{left - 8}" y="{y(value) + 4:.1f}" text-anchor="end">{f"{value:.0f}" if value else "Earth"}</text>'
            )
        parts.append(
            f'<line class="earth" x1="{left}" x2="{right}" y1="{lower}" y2="{lower}"/>'
            f'<line class="reference" x1="{left}" x2="{right}" y1="{y(1):.1f}" y2="{y(1):.1f}"/>'
            f'<text x="{right}" y="{y(1) - 6:.1f}" text-anchor="end">Moon, 1</text>'
        )
        for day in day_ticks(fetch.window_start, fetch.window_end, 3 if width < 500 else 6):
            position = x(datetime.combine(day, datetime.min.time(), timezone.utc))
            anchor = "end" if position > right - 20 else "middle" if position > left + 20 else "start"
            parts.append(
                f'<text x="{position:.1f}" y="{lower + 22}" text-anchor="{anchor}">{day.day} {day:%b}</text>'
            )
        spots = {
            p.approach_id: (
                max(left, min(right, x(utc_time(p.jd)))), y(moon_distances(p.dist_au))
            )
            for p in points
        }
        dots, all_lines = [], []
        for point in points:
            moment = utc_time(point.jd)
            px, py = spots[point.approach_id]
            is_closest = point is closest
            radius = 8 if is_closest else 5.5
            state = (" closest" if is_closest else "") + (" passed" if moment < now else "")
            css = "pt" + state

            spare = timedelta(minutes=point.t_sigma_minutes)
            ends = (
                x(moment - spare), y(moon_distances(point.dist_max_au)),
                x(moment + spare), y(moon_distances(point.dist_min_au)),
            )
            lines, arrows = range_lines(px, py, ends, (left, upper - 8, right, lower), radius)
            has_arrows = has_arrows or bool(arrows)
            all_lines += lines
            if lines:
                path = [f"M{a:.1f} {b:.1f}L{c:.1f} {d:.1f}" for a, b, c, d in lines] + arrows
                parts.append(f'<path class="spread{state}" d="{"".join(path)}"/>')

            possible = format_range(point)
            when = format_when(point)
            if point.t_sigma_minutes > 1:
                when += f", {format_time_range(point.t_sigma_minutes)}"
            tip = "\n".join([
                f"{format_moon(point.dist_au)} Moon distances",
                *([f"Could be {possible}"] if possible else []),
                name_of(point),
                when,
            ])
            dots.append(
                f'<a class="{css}" href="approach/{point.approach_id}.html"'
                f' data-tip="{escape(tip)}" aria-label="{escape(tip.replace(chr(10), ", "))}">'
                f'<circle class="hit" cx="{px:.1f}" cy="{py:.1f}" r="12"/>'
                f'<circle class="mark" cx="{px:.1f}" cy="{py:.1f}" r="{radius}"/></a>'
            )
        parts += dots  # on top of every line
        closest_spot = spots.pop(closest.approach_id)
        name = name_of(closest)
        text_x, text_y = label_spot(*closest_spot, name, list(spots.values()), left, right, all_lines)
        if closest_spot[1] - text_y > 20:  # above the dot, so join them up
            parts.append(
                f'<line class="leader" x1="{closest_spot[0]:.1f}" x2="{closest_spot[0]:.1f}"'
                f' y1="{closest_spot[1] - 9:.1f}" y2="{text_y + 4:.1f}"/>'
            )
        parts.append(f'<text class="name" x="{text_x:.1f}" y="{text_y:.1f}">{escape(name)}</text>')
        svgs.append(_svg(width, height, "Approaches by date and distance", parts))
    note = "The lines show the dates and distances each approach could have."
    if has_arrows:
        note += " An arrow means the range continues beyond the chart."
    return f'<div class="chart">{"".join(svgs)}</div><p class="chart-note">{note}</p>'


def history_chart(points: list[Point]) -> str:
    """How one approach's predicted distance changed from fetch to fetch."""
    values = [
        tuple(moon_distances(v) for v in (p.dist_min_au, p.dist_au, p.dist_max_au))
        for p in points
    ]
    low, high = min(v[0] for v in values), max(v[2] for v in values)
    # Do not magnify tiny changes until they look dramatic.
    spare = max((high - low) * 0.1, (high * 0.02 - (high - low)) / 2)
    low, high = max(0.0, low - spare), high + spare
    first, last = points[0].fetch_date, points[-1].fetch_date
    svgs = []
    for width in CHART_WIDTHS:
        height = 300
        left, right, upper, lower = 46, width - 14, 30, height - 30

        def x(day):
            return left + (right - left) * (day - first).days / (last - first).days

        def y(distance):
            return lower - (lower - upper) * (distance - low) / (high - low)

        parts = ['<text x="0" y="12">Moon distances</text>']
        levels = ticks(low, high, 4)
        for value in levels:
            parts.append(
                f'<line class="grid" x1="{left}" x2="{right}" y1="{y(value):.1f}" y2="{y(value):.1f}"/>'
                f'<text x="{left - 8}" y="{y(value) + 4:.1f}" text-anchor="end">{tick_label(value, levels)}</text>'
            )
        for day in day_ticks(first, last, 3 if width < 500 else 6):
            anchor = "end" if x(day) > right - 20 else "middle" if x(day) > left + 20 else "start"
            parts.append(
                f'<text x="{x(day):.1f}" y="{lower + 22}" text-anchor="{anchor}">{day.day} {day:%b}</text>'
            )
        xs = [x(p.fetch_date) for p in points]
        upper_edge = [f"{px:.1f},{y(v[2]):.1f}" for px, v in zip(xs, values)]
        lower_edge = [f"{px:.1f},{y(v[0]):.1f}" for px, v in zip(xs, values)]
        line = [f"{px:.1f},{y(v[1]):.1f}" for px, v in zip(xs, values)]
        parts.append(f'<polygon class="range" points="{" ".join(upper_edge + lower_edge[::-1])}"/>')
        parts.append(f'<polyline class="trend" points="{" ".join(line)}"/>')
        for point, px, value in zip(points, xs, values):
            possible = format_range(point)
            tip = "\n".join([
                f"{format_moon(point.dist_au)} Moon distances",
                *([f"Could be {possible}"] if possible else []),
                f"Predicted on {format_day(point.fetch_date)}",
            ])
            parts.append(
                f'<g class="pt" tabindex="0" role="img" data-tip="{escape(tip)}"'
                f' aria-label="{escape(tip.replace(chr(10), ", "))}">'
                f'<circle class="hit" cx="{px:.1f}" cy="{y(value[1]):.1f}" r="12"/>'
                f'<circle class="mark" cx="{px:.1f}" cy="{y(value[1]):.1f}" r="5"/></g>'
            )
        svgs.append(_svg(width, height, "Predicted distance by fetch date", parts))
    return f'<div class="chart">{"".join(svgs)}</div>'


def _svg(width: int, height: int, label: str, parts: list[str]) -> str:
    return (
        f'<svg viewBox="0 0 {width} {height}" role="group" aria-label="{label}">'
        f'{"".join(parts)}</svg>'
    )


# --- Pages ---


def table(headings: list[str], rows: list[tuple[str, list[str]]]) -> str:
    """rows holds (CSS class, cells). Cells are HTML and must be escaped already."""

    def keep_units(cell: str) -> str:
        return re.sub(r"(\d) (UTC|km/s|km|m)\b", "\\1&nbsp;\\2", cell)

    head = "".join(f'<th scope="col">{heading}</th>' for heading in headings)
    body = "".join(
        f'<tr class="{css}">'
        + "".join(f'<td data-l="{h}"><span>{keep_units(c)}</span></td>' for h, c in zip(headings, cells))
        + "</tr>"
        for css, cells in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def link(point: Point) -> str:
    return f'<a href="approach/{point.approach_id}.html">{escape(name_of(point))}</a>'


def when_cell(point: Point) -> str:
    return f"{format_when(point)}<small>{format_time_range(point.t_sigma_minutes)}</small>"


def distance_cell(point: Point) -> str:
    possible = format_range(point)
    return format_moon(point.dist_au) + (f"<small>{possible}</small>" if possible else "")


def page(
    title: str, description: str, body: str, fetch: Fetch, path: str = "", root: str = ""
) -> str:
    """path is the page's own address within the site. root leads back to the main page."""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<meta name="description" content="{escape(description)}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Asteroid tracker">
<meta property="og:title" content="{escape(title)}">
<meta property="og:description" content="{escape(description)}">
<meta property="og:url" content="{SITE_URL}{path}">
<meta property="og:image" content="{SITE_URL}preview.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="Dots at different heights above a line for Earth, under the title Asteroid tracker">
<meta name="twitter:card" content="summary_large_image">
<link rel="stylesheet" href="{root}style.css">
</head>
<body>
{body}
<footer>
<p>Last fetched {format_minute(fetch.fetched_at)}. Predictions come from the
<a href="https://ssd-api.jpl.nasa.gov/doc/cad.html">NASA/JPL close-approach data</a> and
cover near-Earth objects passing within 0.05 au, or {format_moon(0.05)} Moon distances. One Moon
distance is {KM_PER_MOON_DISTANCE:,} km.</p>
<p>Ranges for time, distance and direction are NASA's 3-sigma uncertainty. A distance range is left out
when both ends round to the same number. Sizes are estimates made here from
brightness, assuming the surface reflects 5% to 25% of sunlight.</p>
<p>The <a href="https://github.com/Afohtim/asteroid-approach">code for this site</a> is on GitHub.</p>
</footer>
<script src="{root}page.js"></script>
</body>
</html>
"""


def stale_notice(fetch: Fetch) -> str:
    fetched = fetch.fetched_at.astimezone(timezone.utc).isoformat()
    return f'<p class="stale" data-fetched="{fetched}" hidden></p>'


def index_page(fetch: Fetch, points: list[Point], changes: Changes | None, now: datetime) -> str:
    ahead = [p for p in points if utc_time(p.jd) >= now]
    closest = min(ahead or points, key=lambda p: p.dist_au)
    verb = "comes" if ahead else "came"
    rows = [
        (
            "passed" if utc_time(p.jd) < now else "",
            [when_cell(p), link(p), distance_cell(p), f"{p.v_rel_km_s:.1f} km/s", format_size(p.h_mag)],
        )
        for p in points
    ]
    count = "1 object passes" if len(points) == 1 else f"{len(points)} objects pass"
    left_out = fetch.row_count - len(points)
    left_out_note = (
        f" {left_out} more {'was' if left_out == 1 else 'were'} left out, because"
        " the match with earlier predictions was unclear."
        if left_out
        else ""
    )
    body = f"""<header class="sky">
{stale_notice(fetch)}
<h1>{escape(name_of(closest))} {verb} closest, at {format_moon(closest.dist_au)} Moon distances</h1>
<p>It passes Earth on {format_when(closest)}. In all, {count} within
{format_moon(0.05)} Moon distances between {format_day(fetch.window_start)} and {format_day(fetch.window_end)}.{left_out_note}</p>
{sky_chart(points, closest, fetch, now)}
</header>
<main>
<section class="raised">
{changes_section(changes)}
</section>
<section>
<h2>Every approach, by date</h2>
{table(["Date", "Object", "Moon distances", "Speed", "Estimated size"], rows)}
</section>
</main>"""
    # No names or dates, because apps keep a link's preview long after sharing.
    description = (
        "Asteroids and comets passing close to Earth in the next 60 days,"
        " and how NASA's predictions for them change. Updated daily."
    )
    return page("Asteroid tracker", description, body, fetch)


def changes_section(changes: Changes | None) -> str:
    if changes is None:
        return (
            "<h2>What changed</h2><p class=\"note\">Only one day is saved so far. "
            "Changes appear here after the next day's fetch.</p>"
        )
    parts = [f"<h2>What changed since {format_day(changes.since)}</h2>"]

    # Leave out shifts that would be shown as zero.
    farther = [m for m in changes.moved if abs(moon_distances(m.dist_change_au)) >= 0.01]
    later = [m for m in changes.moved if abs(m.time_change_days) * 24 * 60 >= 1]
    farther.sort(key=lambda m: abs(m.dist_change_au), reverse=True)
    later.sort(key=lambda m: abs(m.time_change_days), reverse=True)
    blocks = []
    if farther:
        blocks.append(
            _block(
                "Biggest changes in distance",
                len(farther),
                ["Object", "Change", "Now"],
                [("", [link(m.after), _distance_shift(m), format_moon(m.after.dist_au)])
                 for m in farther[:SHIFTS_SHOWN]],
            )
        )
    if later:
        blocks.append(
            _block(
                "Biggest changes in time",
                len(later),
                ["Object", "Change", "Now"],
                [("", [link(m.after), format_time_shift(m.time_change_days), format_when(m.after)])
                 for m in later[:SHIFTS_SHOWN]],
            )
        )
    if changes.arrived:
        blocks.append(
            _block(
                "Arrived", None, ["Object", "Why", "Date"],
                [("", [link(p), ARRIVAL_TEXT[why], format_when(p)]) for p, why in changes.arrived],
            )
        )
    if changes.departed:
        blocks.append(
            _block(
                "Left", None, ["Object", "Why", "Date"],
                [("", [link(p), DEPARTURE_TEXT[why], format_when(p)]) for p, why in changes.departed],
            )
        )
    if blocks:
        parts.append(f'<div class="pairs">{"".join(blocks)}</div>')
    else:
        parts.append('<p class="note">Nothing changed noticeably.</p>')
    return "".join(parts)


def _block(title: str, total: int | None, headings: list[str], rows: list) -> str:
    note = ""
    if total is not None and total > len(rows):
        note = f'<p class="note">Top {len(rows)} of {total}</p>'
    return f"<div><h3>{title}</h3>{note}{table(headings, rows)}</div>"


def _distance_shift(move: Move) -> str:
    direction = "farther" if move.dist_change_au > 0 else "closer"
    return f"{format_moon(abs(move.dist_change_au))} {direction}"


def direction_cell(direction: Direction | None) -> str:
    if direction is None:
        return "Not available yet"
    if direction.uncertainty_arcsec is None:
        return "Too uncertain to say<small>NASA gives no uncertainty for it</small>"
    error = float(direction.uncertainty_arcsec) / 3600
    if error >= 180:
        return "Too uncertain to say<small>It could be anywhere in the sky</small>"
    if error > MAX_DIRECTION_ERROR_DEG:
        return f"Too uncertain to say<small>It could be off by {format_error(error)}</small>"
    name = CONSTELLATIONS.get(direction.constellation, direction.constellation)
    where = format_coordinates(direction.ra_deg, direction.dec_deg)
    return f"{escape(name)}<small>{where}, to within {format_error(error)}</small>"


def direction_note(point: Point, direction: Direction | None) -> str:
    """Explain the coordinates, on pages that show them."""
    if "RA " not in direction_cell(direction):
        return ""
    shift = math.degrees(math.asin(min(1, EARTH_RADIUS_KM / (float(point.dist_au) * KM_PER_AU))))
    return (
        '<small class="direction-note">The direction is as seen from the centre of the Earth.'
        f" From where you are, it can look up to {format_error(shift)} different. RA and Dec are"
        " the sky's version of longitude and latitude.</small>"
    )


def approach_page(
    points: list[Point],
    fetch: Fetch,
    now: datetime,
    some_skipped: bool = False,
    direction: Direction | None = None,
) -> str:
    latest = points[-1]
    name = escape(name_of(latest))
    if utc_time(latest.jd) < now:
        status = "Passed Earth on"
    elif latest.fetch_date < fetch.fetch_date:
        reason = DEPARTURE_TEXT[departure_reason(latest, fetch, some_skipped)]
        status = f"{reason}. It was last expected on"
    else:
        status = "Passes Earth on"

    summary = f"{status} {format_when(latest)}, at {format_moon(latest.dist_au)} Moon distances."

    if len(points) > 1:
        trend = f"""<h2>How the predicted distance changed</h2>
<p class="note">The line is the predicted distance on each day it was fetched. The band is the range it could be in.</p>
{history_chart(points)}"""
    else:
        trend = f"""<h2>How the predicted distance changed</h2>
<p class="note">Only one prediction is saved, from {format_day(latest.fetch_date)}. A chart appears once there are two.</p>"""

    rows = [
        ("", [format_day(p.fetch_date), when_cell(p), distance_cell(p), escape(p.orbit_id)])
        for p in reversed(points)
    ]
    possible = format_range(latest)
    distance_range = f"<small>{possible} Moon distances</small>" if possible else ""
    nasa = f"https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html#/?sstr={quote(latest.des)}"
    body = f"""<header class="sky">
<p><a href="../index.html">All approaches</a></p>
{stale_notice(fetch)}
<h1>{name}</h1>
<p>{summary}</p>
</header>
<main>
<section class="raised">
<dl>
<div><dt>Distance</dt><dd>{format_km(latest.dist_au)}{distance_range}</dd></div>
<div><dt>Timing uncertainty</dt><dd>{format_time_range(latest.t_sigma_minutes)}</dd></div>
<div><dt>Speed past Earth</dt><dd>{latest.v_rel_km_s:.1f} km/s</dd></div>
<div><dt>Estimated size</dt><dd>{format_size(latest.h_mag)}</dd></div>
<div class="wide"><dt>Direction in the sky when closest</dt><dd>{direction_cell(direction)}{direction_note(latest, direction)}</dd></div>
</dl>
</section>
<section>
{trend}
</section>
<section class="raised">
<h2>Every saved prediction</h2>
{table(["Fetched", "Predicted date", "Moon distances", "Orbit solution"], rows)}
<p class="note" style="margin-top:20px"><a href="{escape(nasa)}">See {name} in NASA's database</a></p>
</section>
</main>"""
    path = f"approach/{latest.approach_id}.html"
    return page(f"{name_of(latest)} approach", summary, body, fetch, path, root="../")


# --- Building ---


def build(conn: psycopg.Connection, output: Path, now: datetime) -> int:
    """Write the whole site to output, replacing the last one. Returns the page count."""
    if output.exists() and not (output / MARKER).exists():
        raise SiteError(f"{output} was not made by this script, so it will not be replaced")

    # One snapshot, so a fetch running at the same time cannot mix two states.
    conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    conn.read_only = True
    with conn.transaction():
        fetches = latest_fetches(conn, limit=1)
        if not fetches:
            raise SiteError("nothing has been fetched yet")
        fetch = fetches[0]
        points = predictions_in(conn, fetch)
        changes = latest_changes(conn)
        approaches = history(conn)
        sky = directions(conn)

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".site-", dir=output.parent) as work:
        new = Path(work) / "new"
        shutil.copytree(ASSETS, new)
        (new / MARKER).touch()
        (new / "approach").mkdir()
        (new / "index.html").write_text(index_page(fetch, points, changes, now), "utf-8")
        some_skipped = len(points) < fetch.row_count
        for approach_id, saved in approaches.items():
            path = new / "approach" / f"{approach_id}.html"
            text = approach_page(saved, fetch, now, some_skipped, sky.get(approach_id))
            path.write_text(text, "utf-8")
        # The old site is only touched once the new one is complete.
        if output.exists():
            output.rename(Path(work) / "old")
        new.rename(output)
    return len(approaches) + 1


def main() -> int:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("error: DATABASE_URL is not set", file=sys.stderr)
        return 1
    output = Path(os.environ.get("SITE_DIR", PROJECT / "site"))
    try:
        with psycopg.connect(database_url) as conn:
            pages = build(conn, output, datetime.now(timezone.utc))
    except (SiteError, OSError, psycopg.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"built {pages} pages in {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
