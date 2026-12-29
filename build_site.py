"""Build the website as plain files from the saved predictions.

Usage: DATABASE_URL=postgresql://localhost/asteroid python build_site.py
"""

import json
import math
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path
from urllib.parse import quote

import psycopg

from constellations import NAMES as CONSTELLATIONS
from ecliptic import Place, between, moon, place
from site_data import (
    Arrival,
    Changes,
    DailyPosition,
    Departure,
    Direction,
    Fetch,
    Move,
    Point,
    daily_positions,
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

MAP_WIDTHS = (340, 500, 740)
MAP_REACH = 25  # Moon distances from Earth to the edge. Every approach passes within 19.5
MAP_RINGS = (5, 10, 15, 20)
ARROW_DAYS = 2
SLIDER_DAYS = 60
SLIDER_STEP = 0.25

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
    return format_distance(moon_distances(au))


def format_distance(value: float) -> str:
    """For a number of Moon distances."""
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


def julian_date(moment: datetime) -> float:
    """The reverse of utc_time."""
    return J2000_JD + (moment + TDB_MINUS_UTC - J2000) / timedelta(days=1)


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
        height = 418 if width < 700 else 478
        left, right, upper, lower = 44, width - 10, 48, height - 34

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
        now_x = x(now)
        if left <= now_x <= right:  # not if the last fetch is older than the whole chart
            parts.append(
                f'<line class="now" x1="{now_x:.1f}" x2="{now_x:.1f}" y1="{upper - 8}" y2="{lower}"/>'
                f'<text x="{now_x:.1f}" y="{upper - 13}" text-anchor="middle">Now</text>'
            )
            all_lines.append((now_x, upper - 8, now_x, lower))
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
    note = "The lines through the dots show the dates and distances each approach could have."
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


@dataclass(frozen=True)
class MapObject:
    """An approach whose place is known well enough to draw. In Moon distances."""

    point: Point
    now: Place
    error_deg: float
    ahead: list[Place]      # from now until ARROW_DAYS later
    passed: bool
    closest: Place | None   # None when its direction then is too uncertain
    track: list[Place]      # from now to the closest moment. Empty once it has passed

    @property
    def on_map(self) -> bool:
        return math.hypot(*self.now[:2]) <= MAP_REACH


def direction_error(position: DailyPosition | Direction) -> float:
    """In degrees. Unknown counts as anywhere in the sky."""
    if position.uncertainty_arcsec is None:
        return 180
    return float(position.uncertainty_arcsec) / 3600


def closest_place(point: Point, direction: Direction | None) -> Place | None:
    if direction is None or direction_error(direction) > MAX_DIRECTION_ERROR_DEG:
        return None
    return place(direction.ra_deg, direction.dec_deg, moon_distances(point.dist_au))


def map_object(
    point: Point, daily: list[DailyPosition], direction: Direction | None, now: datetime
) -> MapObject | float | None:
    """Where to draw an approach. If that is too uncertain, how far off it could be
    in degrees. None if there are no positions for this moment."""
    moments = [float(p.jd) for p in daily]
    places = [place(p.ra_deg, p.dec_deg, moon_distances(p.distance_au)) for p in daily]

    def day_of(jd):
        return next((n for n in range(len(daily) - 1) if moments[n] <= jd <= moments[n + 1]), None)

    def at(jd):
        # Straight lines are close enough: within 0.003 Moon distances when checked.
        day = day_of(jd)
        return between(places[day], places[day + 1], jd - moments[day])

    def path(start, end):
        """The saved places on the way from start to end."""
        return [p for jd, p in zip(moments, places) if start < jd < end]

    today = julian_date(now)
    day = day_of(today)
    if day is None:
        return None
    error = max(direction_error(p) for p in daily[day:day + 2])
    if error > MAX_DIRECTION_ERROR_DEG:
        return error
    here = at(today)
    later = min(today + ARROW_DAYS, moments[-1])
    closest = closest_place(point, direction)
    passed = float(point.jd) < today
    return MapObject(
        point=point,
        now=here,
        error_deg=error,
        ahead=[here, *path(today, later), at(later)],
        passed=passed,
        closest=closest,
        track=[here, *path(today, float(point.jd)), closest] if closest and not passed else [],
    )


def format_height(position: Place) -> str:
    return f"{format_distance(abs(position[2]))} {'above' if position[2] >= 0 else 'below'}"


def free_label_spot(
    px: float, py: float, radius: float, text: str,
    taken: list[tuple[float, float, float, float]], width: float, corners: bool = True,
) -> tuple[float, float, float, float] | None:
    """A box beside a dot for its label, as (left, top, right, bottom).

    None if every box would cover something in taken or leave the drawing. Corners
    are farther from the dot, so without them it is clearer whose label it is.
    """
    long, high, gap = len(text) * 7.6, 14, radius + 4
    beside = [
        (px + gap, py - high / 2),
        (px - gap - long, py - high / 2),
        (px - long / 2, py - gap - high),
        (px - long / 2, py + gap),
    ]
    at_corners = [
        (px + gap * 0.7, py - gap - high / 2),
        (px + gap * 0.7, py + gap - high / 2),
        (px - gap * 0.7 - long, py - gap - high / 2),
        (px - gap * 0.7 - long, py + gap - high / 2),
    ]
    for left, top in beside + at_corners if corners else beside:
        right, bottom = left + long, top + high
        inside = left >= 0 and right <= width and top >= 0 and bottom <= width
        if inside and not any(
            left < x2 and right > x1 and top < y2 and bottom > y1 for x1, y1, x2, y2 in taken
        ):
            return left, top, right, bottom
    return None


def ring_label_spots(
    middle: float, radii: list[float], taken: list[tuple[float, float, float, float]]
) -> list[tuple[float, float]]:
    """One spot on each ring, all in the same direction, where the fewest are covered."""

    def spots(degrees):
        angle = math.radians(degrees)
        return [(middle + r * math.cos(angle), middle + r * math.sin(angle)) for r in radii]

    def covered(degrees):
        return sum(
            x1 < px + 9 and x2 > px - 9 and y1 < py + 9 and y2 > py - 9
            for px, py in spots(degrees)
            for x1, y1, x2, y2 in taken
        )

    return spots(min(range(-90, 270, 10), key=covered))  # straight up if that is free


def map_chart(objects: list[MapObject], highlight: Point, now: datetime) -> str:
    """Looking down on the plane of Earth's orbit, with Earth in the middle."""
    # The highlighted one comes last, on top, but is the first to get its label.
    objects = sorted(objects, key=lambda o: (o.point is highlight, -math.hypot(*o.now[:2])))
    moon_now = tuple(km / KM_PER_MOON_DISTANCE for km in moon(julian_date(now)))
    svgs = []
    for width in MAP_WIDTHS:
        middle = width / 2
        edge = middle - 4
        small = width < 500

        def spot(position):
            scale = edge / MAP_REACH
            return middle + position[0] * scale, middle - position[1] * scale

        def line(places):
            return "M" + "L".join("{:.1f} {:.1f}".format(*spot(p)) for p in places)

        def around(px, py, size):
            return px - size, py - size, px + size, py + size

        parts = [
            f'<clipPath id="map-{width}"><circle cx="{middle}" cy="{middle}" r="{edge}"/></clipPath>',
            f'<circle class="map-edge" cx="{middle}" cy="{middle}" r="{edge}"/>',
        ]
        # Names should not cross the edge.
        taken = [
            around(middle + edge * math.cos(n / 60), middle + edge * math.sin(n / 60), 1)
            for n in range(377)
        ]
        for ring in MAP_RINGS:
            radius = edge * ring / MAP_REACH
            parts.append(
                f'<circle class="map-ring" cx="{middle}" cy="{middle}" r="{radius:.1f}"/>'
            )
        parts.append(
            f'<circle class="map-moon-orbit" cx="{middle}" cy="{middle}" r="{edge / MAP_REACH:.1f}"/>'
        )

        moving, marks, labels = [], [], []
        for item in objects:
            is_highlight = item.point is highlight
            css = " closest" if is_highlight else ""
            css += " below" if item.now[2] < 0 else ""
            css += " passed" if item.passed else ""
            radius = 7 if is_highlight else 4.5 if small else 5.5
            px, py = spot(item.now)
            lines = []
            if item.track:
                lines.append(f'<path class="map-track" d="{line(item.track)}"/>')
            if item.closest and (item.on_map or not item.passed):
                qx, qy = spot(item.closest)
                lines.append(
                    f'<path class="map-cross" d="M{qx - 4:.1f} {qy - 4:.1f}l8 8m0 -8l-8 8"/>'
                )
                taken.append(around(qx, qy, 5))
            if item.on_map:
                (ax, ay), (bx, by) = spot(item.ahead[-2]), spot(item.ahead[-1])
                turn = math.degrees(math.atan2(by - ay, bx - ax))
                lines.append(
                    f'<path class="map-arrow" d="{line(item.ahead)}"/>'
                    f'<path class="map-head" d="M2 0L-7 -4.5L-7 4.5Z"'
                    f' transform="translate({bx:.1f} {by:.1f}) rotate({turn:.0f})"/>'
                )
                mark = f'<circle class="mark" cx="{px:.1f}" cy="{py:.1f}" r="{radius}"/>'
            else:
                angle = math.atan2(py - middle, px - middle)
                px = middle + (edge - 10) * math.cos(angle)
                py = middle + (edge - 10) * math.sin(angle)
                mark = (
                    '<path class="mark" d="M8 0L-5 -6.5L-5 6.5Z"'
                    f' transform="translate({px:.1f} {py:.1f}) rotate({math.degrees(angle):.0f})"/>'
                )
            taken.append(around(px, py, radius + 2))
            if item.on_map or not item.passed:
                labels.append((px, py, radius, name_of(item.point), is_highlight))
            number = item.point.approach_id
            moving.append(f'<g class="map-lines{css}" data-lines="{number}">{"".join(lines)}</g>')
            tip = map_tip(item)
            marks.append(
                f'<a class="pt{css}" href="approach/{number}.html" data-id="{number}"'
                f' data-tip="{escape(tip)}" aria-label="{escape(tip.replace(chr(10), ", "))}">'
                f'<circle class="hit" cx="{px:.1f}" cy="{py:.1f}" r="12"/>{mark}</a>'
            )

        moon_x, moon_y = spot(moon_now)
        taken += [around(middle, middle, 6), around(moon_x, moon_y, 5)]
        ring_spots = ring_label_spots(middle, [edge * r / MAP_REACH for r in MAP_RINGS], taken)
        for ring, (px, py) in zip(MAP_RINGS, ring_spots):
            taken.append(around(px, py, 9))
            parts.append(
                f'<text class="map-name" data-ring x="{px:.1f}" y="{py + 4.5:.1f}"'
                f' text-anchor="middle">{ring}</text>'
            )
        # map.js replaces everything in this group.
        parts.append(f'<g class="map-moving"><g clip-path="url(#map-{width})">{"".join(moving)}</g>')
        parts.append(
            f'<circle class="map-earth" cx="{middle}" cy="{middle}" r="{4 if small else 5}"/>'
            f'<circle class="map-moon" cx="{moon_x:.1f}" cy="{moon_y:.1f}" r="{2.5 if small else 3.5}"/>'
        )
        parts += marks
        for px, py, radius, name, is_highlight in reversed(labels):
            box = free_label_spot(px, py, radius, name, taken, width, corners=not small)
            if box:
                taken.append(box)
                parts.append(
                    f'<text class="map-name{" closest" if is_highlight else ""}"'
                    f' x="{(box[0] + box[2]) / 2:.1f}" y="{box[3] - 3:.1f}"'
                    f' text-anchor="middle">{escape(name)}</text>'
                )
        parts.append("</g>")
        svgs.append(_svg(width, width, "Approaches around Earth, seen from the north", parts))
    return f'<div class="chart map">{"".join(svgs)}</div>'


def map_tip(item: MapObject) -> str:
    point = item.point
    verb = "Was closest" if item.passed else "Closest"
    return "\n".join([
        f"{format_distance(math.hypot(*item.now))} Moon distances away",
        name_of(point),
        f"{format_height(item.now)} the plane",
        f"{verb} on {format_when(point)}, at {format_moon(point.dist_au)}",
    ])


def map_data(
    points: list[Point],
    daily: dict[int, list[DailyPosition]],
    sky: dict[int, Direction],
    fetch: Fetch,
    now: datetime,
) -> dict:
    """What map.js needs to draw the map at any moment the slider can reach.

    Days are counted from the last midnight before now. Places are in Moon distances.
    """
    today = julian_date(now)
    first = math.floor(today - 0.5) + 0.5
    # Later than this, the positions of the first ones to pass can run out.
    end = datetime.combine(fetch.window_end, datetime.min.time(), timezone.utc) + timedelta(days=1)
    left = max(0, min(SLIDER_DAYS, (end - now) / timedelta(days=1)))
    last = math.floor(left / SLIDER_STEP) * SLIDER_STEP
    count = math.ceil(today - first + last) + ARROW_DAYS + 1

    def rounded(position):
        return [round(value, 4) for value in position]

    highlight = closest_of(points, now)
    objects = []
    for point in points:
        by_day = {float(p.jd) - first: p for p in daily.get(point.approach_id, [])}
        days = [
            [
                *rounded(place(p.ra_deg, p.dec_deg, moon_distances(p.distance_au))),
                round(direction_error(p), 4),
            ]
            if (p := by_day.get(n))
            else None
            for n in range(count)
        ]
        closest = closest_place(point, sky.get(point.approach_id))
        objects.append({
            "id": point.approach_id,
            "name": name_of(point),
            "top": point is highlight,
            "days": days,
            "closestDay": round(float(point.jd) - first, 5),
            "closest": rounded(closest) if closest else None,
            "when": format_when(point),
            "at": format_moon(point.dist_au),
            "link": link(point),
            "cell": keep_units(when_cell(point)),
        })
    return {
        "start": round(now.timestamp() * 1000),
        "offset": today - first,
        "last": last,
        "reach": MAP_REACH,
        "arrowDays": ARROW_DAYS,
        "maxError": MAX_DIRECTION_ERROR_DEG,
        "moon": [
            rounded(km / KM_PER_MOON_DISTANCE for km in moon(first + n)) for n in range(count)
        ],
        "objects": objects,
    }


def json_script(name: str, data: dict) -> str:
    text = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("<", "\\u003c")
    return f'<script type="application/json" id="{name}">{text}</script>'


def _svg(width: int, height: int, label: str, parts: list[str]) -> str:
    return (
        f'<svg viewBox="0 0 {width} {height}" role="group" aria-label="{label}">'
        f'{"".join(parts)}</svg>'
    )


# --- Pages ---


def keep_units(cell: str) -> str:
    """Keep a number and its unit on one line."""
    return re.sub(r"(\d) (UTC|km/s|km|m)\b", "\\1&nbsp;\\2", cell)


def table(headings: list[str], rows: list[tuple[str, list[str]]]) -> str:
    """rows holds (CSS class, cells). Cells are HTML and must be escaped already."""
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


# The map used to have its own page, so links to it still have to work.
MOVED = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Asteroid tracker</title>
<meta http-equiv="refresh" content="0; url=index.html">
<link rel="canonical" href="{SITE_URL}">
</head>
<body><p>The map is now on <a href="index.html">the main page</a>.</p></body>
</html>
"""


def stale_notice(fetch: Fetch) -> str:
    fetched = fetch.fetched_at.astimezone(timezone.utc).isoformat()
    return f'<p class="stale" data-fetched="{fetched}" hidden></p>'


def closest_of(points: list[Point], now: datetime) -> Point:
    """The closest approach still ahead, or of all of them if none is."""
    ahead = [p for p in points if utc_time(p.jd) >= now]
    return min(ahead or points, key=lambda p: p.dist_au)


MAP_KEY = [
    ('<circle class="map-earth" cx="12" cy="10" r="5"/>', "Earth"),
    ('<circle class="map-moon-orbit" cx="12" cy="10" r="8"/>'
     '<circle class="map-moon" cx="18" cy="5" r="3.5"/>', "The Moon, and its average distance"),
    ('<circle class="mark" cx="12" cy="10" r="5.5"/>', "Above the plane, to the north"),
    ('<g class="below"><circle class="mark" cx="12" cy="10" r="5.5"/></g>', "Below the plane, to the south"),
    ('<g class="closest"><circle class="mark" cx="12" cy="10" r="7"/></g>', "Closest still to come"),
    ('<g class="map-lines"><path class="map-arrow" d="M1 10H18"/>'
     '<path class="map-head" d="M23 10L14 5.5L14 14.5Z"/></g>',
     f"Where it goes in the next {ARROW_DAYS} days, to scale"),
    ('<g class="map-lines"><path class="map-track" d="M0 10H14"/>'
     '<path class="map-cross" d="M14 6l8 8m0 -8l-8 8"/></g>', "Its closest point, and the way there"),
    ('<g class="passed"><circle class="mark" cx="12" cy="10" r="5.5"/></g>', "Has passed its closest point"),
    ('<path class="mark" d="M20 10L7 3.5L7 16.5Z"/>', f"More than {MAP_REACH} Moon distances out, that way"),
]


def map_section(
    fetch: Fetch,
    points: list[Point],
    daily: dict[int, list[DailyPosition]],
    sky: dict[int, Direction],
    now: datetime,
) -> str:
    """The map of where everything is, with its slider, key and table."""
    placed, uncertain, missing = [], [], []
    for point in points:
        item = map_object(
            point, daily.get(point.approach_id, []), sky.get(point.approach_id), now
        )
        if isinstance(item, MapObject):
            placed.append(item)
        elif item is None:
            missing.append(link(point))
        else:
            off = "anywhere" if item >= 180 else format_error(item)
            uncertain.append(f"{link(point)} ({off})")

    left_out = (
        f'<div id="map-uncertain"{"" if uncertain else " hidden"}><h3>Too uncertain to place</h3>'
        f'<p class="note">Their direction from Earth could be off by more than'
        f" {MAX_DIRECTION_ERROR_DEG}°. How far is in brackets:"
        f' <span id="map-uncertain-list">{", ".join(uncertain)}</span>.</p></div>'
    )
    if missing:
        left_out += (
            f"<h3>No position yet</h3><p class=\"note\">{', '.join(missing)}. The next update"
            " tries again.</p>"
        )
    key = "".join(
        f'<li><svg viewBox="0 0 24 20" width="24" height="20" aria-hidden="true">{symbol}</svg>'
        f"{text}</li>"
        for symbol, text in MAP_KEY
    )
    rows = [
        (
            "passed" if item.passed else "",
            [
                link(item.point),
                format_distance(math.hypot(*item.now)),
                format_height(item.now),
                format_error(item.error_deg),
                when_cell(item.point),
            ],
        )
        for item in sorted(placed, key=lambda o: math.hypot(*o.now))
    ]
    headings = ["Object", "Moon distances", "Above or below", "Direction to within", "Closest"]
    positions = (
        f"""<details id="map-table">
<summary>Every object on the map, nearest first</summary>
<p class="note">These are real distances. On the map, an object far above or below the plane looks
closer to Earth than it is.</p>
{table(headings, rows)}
</details>"""
        if placed
        else ""
    )
    data = map_data(points, daily, sky, fetch, now)
    slider = f"""<div id="map-slider" hidden>
<input type="range" id="map-date" aria-label="Date" min="0" max="{data["last"]:g}" step="{SLIDER_STEP}" value="0">
<div class="map-hint"><p class="note">Drag to see where they will be, as predicted now.</p>
<button type="button" id="map-reset" disabled>Back to now</button></div>
</div>"""
    return f"""<section>
<h2 id="map-title">Where they are now</h2>
<p class="note">Looking down on the plane of Earth's orbit from the north, with Earth
in the middle. The rings are Moon distances from Earth.</p>
<div class="map-layout">
<div>
<div class="map-dates">
<p class="map-shown">Date <strong id="map-when">{format_minute(now)}</strong></p>
<p class="note"><span id="map-count">{len(placed)}</span> of the {len(points)} tracked objects can be placed.</p>
{slider if placed else ""}
</div>
{map_chart(placed, closest_of(points, now), now)}
</div>
<div>
<h3>Key</h3>
<ul class="map-key">{key}</ul>
{left_out}
</div>
</div>
{positions}
</section>
{json_script("map-data", data) + '<script src="map.js"></script>' if placed else ""}"""


def index_page(
    fetch: Fetch,
    points: list[Point],
    changes: Changes | None,
    daily: dict[int, list[DailyPosition]],
    sky: dict[int, Direction],
    now: datetime,
) -> str:
    closest = closest_of(points, now)
    verb = "comes" if utc_time(closest.jd) >= now else "came"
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
{map_section(fetch, points, daily, sky, now)}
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
            "<h2>What changed in the data</h2><p class=\"note\">Only one day is saved so far. "
            "Changes appear here after the next day's fetch.</p>"
        )
    parts = [f"<h2>What changed in the data since {format_day(changes.since)}</h2>"]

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
                "Added to the list", None, ["Object", "Why", "Closest approach"],
                [("", [link(p), ARRIVAL_TEXT[why], format_when(p)]) for p, why in changes.arrived],
            )
        )
    if changes.departed:
        blocks.append(
            _block(
                "Removed from the list", None, ["Object", "Why", "Closest approach"],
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
        daily = daily_positions(conn, fetch)

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".site-", dir=output.parent) as work:
        new = Path(work) / "new"
        shutil.copytree(ASSETS, new)
        (new / MARKER).touch()
        (new / "approach").mkdir()
        (new / "index.html").write_text(index_page(fetch, points, changes, daily, sky, now), "utf-8")
        (new / "map.html").write_text(MOVED, "utf-8")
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
