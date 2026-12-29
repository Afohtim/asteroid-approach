import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

import build_site
from build_site import (
    MapObject,
    SiteError,
    build,
    direction_cell,
    format_coordinates,
    format_error,
    format_minute,
    format_moon,
    format_range,
    format_size,
    format_time_range,
    format_time_shift,
    format_when,
    free_label_spot,
    julian_date,
    label_spot,
    map_object,
    range_lines,
    ring_label_spots,
    ticks,
    utc_time,
)
from cad_api import CadResponse, parse_response
from constellations import NAMES
from horizons_api import SkyPosition
from site_data import DailyPosition, Direction
from sky_store import (
    daily_times,
    missing_daily,
    missing_paths,
    path_times,
    save_daily,
    save_path,
)
from store import save_fetch

FIXTURES = Path(__file__).parent / "fixtures"
REAL = parse_response((FIXTURES / "normal.json").read_bytes()).predictions
BASE = REAL[0]
DAY_1 = date(2026, 12, 24)
NOW = datetime(2026, 12, 24, 6, tzinfo=timezone.utc)


def save(conn, when, *predictions):
    save_fetch(
        conn,
        CadResponse("1.5", list(predictions)),
        fetch_date=when,
        fetched_at=datetime(when.year, when.month, when.day, 6, tzinfo=timezone.utc),
        window_start=when,
        window_end=when + timedelta(days=60),
        max_dist_au=Decimal("0.05"),
    )


@pytest.fixture
def site(conn, connect, tmp_path):
    """Build the site and return its folder."""

    def _site(now=NOW):
        build(connect(), tmp_path / "site", now)
        return tmp_path / "site"

    return _site


def read(path):
    return path.read_text("utf-8")


# --- Values as text ---


def test_time_is_converted_to_utc():
    # 2026-Dec-24 00:22 TDB is about 69 seconds earlier in UTC.
    expected = datetime(2026, 12, 24, 0, 21, 1, tzinfo=timezone.utc)
    assert abs(utc_time(BASE.jd) - expected) < timedelta(seconds=1)
    assert format_minute(utc_time(BASE.jd)) == "24 Dec 2026, 00:21 UTC"


def test_known_distance():
    assert format_moon(Decimal("0.05")) == "19.5"
    assert format_moon(Decimal("0.00257")) == "1.00"


@pytest.mark.parametrize(
    "low, high, text",
    [
        ("0.041435", "0.041440", ""),             # both 16.1
        ("0.003620", "0.003640", "1.41 to 1.42"),
        ("0.0256", "0.0258", "9.96 to 10.0"),
    ],
)
def test_range_is_hidden_when_both_ends_look_the_same(low, high, text):
    point = replace(BASE, dist_min_au=Decimal(low), dist_max_au=Decimal(high))
    assert format_range(point) == text


def test_size_range():
    # H = 22 is commonly given as about 110 to 240 m.
    assert format_size(Decimal("22")) == "110 to 240 m"
    assert format_size(Decimal("17.75")) == "0.7 to 1.7 km"
    assert format_size(None) == "Unknown"


@pytest.mark.parametrize(
    "minutes, text",
    [
        (1, "within a minute"),
        (8, "± 8 minutes"),
        (370, "± 6.2 hours"),
        (8151, "± 5.7 days"),
    ],
)
def test_time_range(minutes, text):
    assert format_time_range(minutes) == text


def test_time_shift():
    assert format_time_shift(Decimal("-0.5")) == "12.0 hours earlier"
    assert format_time_shift(Decimal("2")) == "2.0 days later"


@pytest.mark.parametrize("minutes, has_clock", [(1439, True), (1440, False)])
def test_clock_time_is_hidden_when_uncertain_by_days(minutes, has_clock):
    point = replace(BASE, t_sigma_minutes=minutes)
    assert ("UTC" in format_when(point)) is has_clock


@pytest.mark.parametrize(
    "ra, dec, text",
    [
        ("350.039433135", "70.378579962", "RA 23h 20.2m, Dec +70° 23′"),
        ("30.94", "-83.22", "RA 2h 3.8m, Dec −83° 13′"),
        ("359.9999", "-0.001", "RA 0h 0.0m, Dec +0° 0′"),
        ("14.9999", "59.9999", "RA 1h 0.0m, Dec +60° 0′"),
        ("5", "-0.5", "RA 0h 20.0m, Dec −0° 30′"),
    ],
)
def test_coordinates(ra, dec, text):
    assert format_coordinates(Decimal(ra), Decimal(dec)) == text


@pytest.mark.parametrize(
    "degrees, text", [(0, "0.01°"), (0.148, "0.15°"), (1.01, "1.1°"), (9.84, "9.9°"), (102.4, "103°")]
)
def test_direction_error_is_rounded_up(degrees, text):
    assert format_error(degrees) == text


@pytest.mark.parametrize(
    "arcsec, text",
    [
        ("532.787", "Cepheus<small>RA 23h 20.2m, Dec +70° 23′, to within 0.15°</small>"),
        ("18000", "Cepheus<small>RA 23h 20.2m, Dec +70° 23′, to within 5.0°</small>"),
        ("18001", "Too uncertain to say<small>It could be off by 5.1°</small>"),
        ("2360191", "Too uncertain to say<small>It could be anywhere in the sky</small>"),
        (None, "Too uncertain to say<small>NASA gives no uncertainty for it</small>"),
    ],
)
def test_direction_cell(arcsec, text):
    error = None if arcsec is None else Decimal(arcsec)
    direction = Direction(1, Decimal("350.039433135"), Decimal("70.378579962"), "Cep", error)
    assert direction_cell(direction) == text


def test_direction_not_fetched_yet():
    assert direction_cell(None) == "Not available yet"


def test_constellations():
    assert len(NAMES) == len(set(NAMES.values())) == 88


def test_ticks():
    assert ticks(0, 20) == [0, 5, 10, 15, 20]
    assert ticks(1.41, 1.47, 4) == [1.42, 1.44, 1.46]


def test_label_avoids_other_dots():
    free = label_spot(50, 200, "2026 YP", [], 40, 330)
    assert free == (64, 192)
    moved = label_spot(50, 200, "2026 YP", [(80, 188)], 40, 330)
    assert moved[1] < 180
    assert moved[0] < 50 < moved[0] + 9 * len("2026 YP")  # still above its own dot


def test_label_stays_inside_the_chart():
    x, _ = label_spot(320, 200, "2026 YP", [], 40, 330)
    assert x + 9 * len("2026 YP") <= 320


def test_label_avoids_lines():
    clear = label_spot(50, 200, "2026 YP", [], 40, 330, [(50, 100, 50, 200), (40, 200, 80, 200)])
    assert clear == (64, 192)  # its own lines do not get in the way
    moved = label_spot(50, 200, "2026 YP", [], 40, 330, [(90, 180, 90, 300)])
    assert moved == (40, 174)  # above the line


BOX = (40, 20, 330, 400)


def test_range_lines_cover_the_range():
    lines, arrows = range_lines(100, 200, (80, 150, 120, 230), BOX, 5.5)
    assert lines == [(80, 200, 120, 200), (100, 150, 100, 230)]
    assert arrows == []


def test_range_lines_stop_at_the_edge_with_an_arrow():
    lines, arrows = range_lines(100, 200, (10, -500, 190, 230), BOX, 5.5)
    assert lines == [(40, 200, 190, 200), (100, 20, 100, 230)]
    assert len(arrows) == 2


def test_range_smaller_than_the_dot_has_no_line():
    assert range_lines(100, 200, (98, 197, 102, 203), BOX, 5.5) == ([], [])


# --- Pages ---


def test_builds_every_page_from_real_data(conn, site):
    save(conn, DAY_1, *REAL)
    folder = site()
    index = read(folder / "index.html")
    assert "<h1>2026 YP comes closest, at 1.41 Moon distances</h1>" in index
    assert "31 objects pass" in index
    assert "Only one day is saved so far" in index
    assert index.count('class="spread') > 0
    assert "An arrow means" in index
    for text in map(read, folder.rglob("*.html")):
        assert not re.search(r"([\d.]+) to \1(?![\d.])", text)
    assert "the match with earlier predictions was unclear" not in index
    assert "Last fetched 24 Dec 2026, 06:00 UTC" in index
    assert 'data-fetched="2026-12-24T06:00:00+00:00"' in index
    assert len(list((folder / "approach").iterdir())) == 31


def test_chart_marks_the_current_time(conn, site):
    save(conn, DAY_1, BASE)

    def lines(now):
        text = read(site(now) / "index.html")
        return [float(x) for x in re.findall(r'<line class="now" x1="([\d.]+)"', text)]

    start = datetime(2026, 12, 24, tzinfo=timezone.utc)
    assert lines(start) == [44] * 4  # one for each width the chart is drawn at
    # Halfway through the 60 days is halfway across.
    assert lines(start + timedelta(days=30)) == [44 + (w - 10 - 44) / 2 for w in build_site.CHART_WIDTHS]
    assert lines(start + timedelta(days=61)) == []


def test_every_link_and_file_exists(conn, site):
    save(conn, DAY_1, *REAL)
    save(conn, DAY_1 + timedelta(days=1), *REAL[1:])
    folder = site()
    pages = list(folder.rglob("*.html"))
    assert len(pages) == 33
    for path in pages:
        for target in re.findall(r'(?:href|src)="([^"]+)"', read(path)):
            if not target.startswith("https://"):
                assert (path.parent / target).is_file(), f"{path.name} links to {target}"


def test_passed_approach_is_not_the_headline(conn, site):
    soon = replace(BASE, jd=BASE.jd + 5, des="2026 AB", fullname="(2026 AB)", dist_au=Decimal("0.02"))
    earlier = replace(BASE, dist_au=Decimal("0.001"))
    save(conn, DAY_1, earlier, soon)
    assert "<h1>2026 AB comes closest" in read(site() / "index.html")


def test_changes_are_described(conn, site):
    steady = replace(BASE, jd=BASE.jd + 30, des="2026 AB", fullname="(2026 AB)")
    gone = replace(steady, des="2026 AC", fullname="(2026 AC)")
    new = replace(steady, des="2026 AD", fullname="(2026 AD)")
    save(conn, DAY_1, BASE, steady, gone)
    save(
        conn, DAY_1 + timedelta(days=1), new,
        replace(steady, jd=steady.jd + 2, dist_au=steady.dist_au - Decimal("0.01")),
    )
    index = read(site(NOW + timedelta(days=1)) / "index.html")
    assert "What changed in the data since 24 Dec 2026" in index
    assert "<h3>Added to the list</h3>" in index and "<h3>Removed from the list</h3>" in index
    assert "3.89 closer" in index
    assert "2.0 days later" in index
    assert "Newly predicted" in index
    assert "Its date has passed" in index
    assert "No longer predicted to come this close" in index


def test_approach_that_may_have_moved_past_the_window(conn, site):
    steady = replace(BASE, jd=BASE.jd + 30, des="2026 AB", fullname="(2026 AB)")
    late = replace(
        BASE, jd=BASE.jd + 58, des="2026 AC", fullname="(2026 AC)",
        t_sigma_raw="5_00:00", t_sigma_minutes=5 * 24 * 60,
    )
    save(conn, DAY_1, steady, late)
    save(conn, DAY_1 + timedelta(days=1), steady)
    folder = site(NOW + timedelta(days=1))
    index = read(folder / "index.html")
    assert "Its date may have moved past the next 60 days" in index
    assert "No longer predicted" not in index
    [page] = [t for t in map(read, (folder / "approach").iterdir()) if "<h1>2026 AC" in t]
    assert "Its date may have moved past the next 60 days. It was last expected on" in page


def test_skipped_object_is_not_called_dropped(conn, site):
    steady = replace(BASE, jd=BASE.jd + 30, des="2026 AB", fullname="(2026 AB)")
    unclear = replace(steady, des="2026 AC", fullname="(2026 AC)")
    save(conn, DAY_1, steady, unclear)
    save(conn, DAY_1 + timedelta(days=1), steady, unclear, replace(unclear, jd=unclear.jd + 3))
    folder = site(NOW + timedelta(days=1))
    index = read(folder / "index.html")
    assert "2 more were left out" in index
    assert "Not in the latest saved data" in index
    assert "No longer predicted" not in index
    [page] = [t for t in map(read, (folder / "approach").iterdir()) if "<h1>2026 AC" in t]
    assert "Not in the latest saved data. It was last expected on" in page


def test_every_page_links_to_the_code(conn, site):
    save(conn, DAY_1, BASE)
    folder = site()
    pages = [folder / "index.html", *(folder / "approach").iterdir()]
    assert len(pages) == 2
    for page in pages:
        assert 'href="https://github.com/Afohtim/asteroid-approach"' in read(page)
    assert (folder / "README.md").exists()


def test_every_page_describes_itself_for_link_previews(conn, site):
    save(conn, DAY_1, BASE)
    folder = site()
    [approach] = (folder / "approach").iterdir()

    def tags(path):
        return dict(re.findall(r'<meta (?:name|property)="([^"]+)" content="([^"]*)">', read(path)))

    main, detail = tags(folder / "index.html"), tags(approach)
    address = "https://afohtim.github.io/asteroid-site/"
    assert main["og:title"] == "Asteroid tracker"
    assert main["og:url"] == address
    assert detail["og:title"] == "2026 XJ9 approach"
    assert detail["og:url"] == f"{address}approach/{approach.name}"
    assert detail["og:description"] == (
        "Passed Earth on 24 Dec 2026, 00:21 UTC, at 15.3 Moon distances."
    )
    for found in (main, detail):
        assert found["description"] == found["og:description"]
        assert found["twitter:card"] == "summary_large_image"
        assert found["og:image"] == f"{address}preview.png"
    picture = (folder / "preview.png").read_bytes()
    assert picture.startswith(b"\x89PNG")
    size = int.from_bytes(picture[16:20]), int.from_bytes(picture[20:24])
    assert size == (int(main["og:image:width"]), int(main["og:image:height"]))


def test_tiny_changes_are_left_out(conn, site):
    point = replace(BASE, jd=BASE.jd + 30)
    save(conn, DAY_1, point)
    save(conn, DAY_1 + timedelta(days=1), replace(point, dist_au=point.dist_au + Decimal("0.000001")))
    assert "Nothing changed noticeably" in read(site() / "index.html")


def test_approach_page_status_and_chart(conn, site):
    kept = replace(BASE, jd=BASE.jd + 30, des="2026 AB", fullname="(2026 AB)")
    dropped = replace(kept, des="2026 AC", fullname="(2026 AC)")
    save(conn, DAY_1, BASE, kept, dropped)
    save(conn, DAY_1 + timedelta(days=1), kept)
    pages = {
        re.search("<h1>(.+?)</h1>", text)[1]: text
        for text in map(read, (site(NOW + timedelta(days=1)) / "approach").iterdir())
    }
    assert "Passed Earth on" in pages["2026 XJ9"]
    assert "Passes Earth on" in pages["2026 AB"]
    assert "No longer predicted to come this close. It was last expected on" in pages["2026 AC"]
    assert "<polyline" in pages["2026 AB"]
    assert "<polyline" not in pages["2026 AC"]
    assert "Only one prediction is saved" in pages["2026 AC"]


def test_approach_pages_show_the_direction(conn, site):
    near = replace(BASE, jd=BASE.jd + 3, des="2026 AB", fullname="(2026 AB)",
                   dist_au=Decimal("0.00363128811550881"))
    vague = replace(near, des="2026 AC", fullname="(2026 AC)")
    save(conn, DAY_1, near, vague)
    for path in missing_paths(conn):
        error = Decimal(500 if path.des == "2026 AB" else 500_000)
        save_path(conn, path, [
            SkyPosition(jd, Decimal(350), Decimal(70), Decimal("0.0036"), "Cep", error, None)
            for jd in path_times(path.closest_jd)
        ])
    pages = {
        re.search("<h1>(.+?)</h1>", text)[1]: text
        for text in map(read, (site() / "approach").iterdir())
    }
    assert "Cepheus<small>RA 23h 20.0m, Dec +70° 0′, to within 0.14°</small>" in pages["2026 AB"]
    assert "it can look up to 0.68° different" in pages["2026 AB"]
    assert "Too uncertain to say<small>It could be off by 139°</small>" in pages["2026 AC"]
    assert "Cepheus" not in pages["2026 AC"]
    assert "RA and Dec are" not in pages["2026 AC"]


def test_exact_predictions_have_no_lines_on_the_main_chart(conn, site):
    exact = replace(BASE, dist_min_au=BASE.dist_au, dist_max_au=BASE.dist_au, t_sigma_minutes=1)
    save(conn, DAY_1, exact)
    index = read(site() / "index.html")
    assert 'class="spread' not in index
    assert "An arrow means" not in index


def test_identical_exact_predictions_can_be_charted(conn, site):
    exact = replace(BASE, dist_min_au=BASE.dist_au, dist_max_au=BASE.dist_au)
    save(conn, DAY_1, exact)
    save(conn, DAY_1 + timedelta(days=1), exact)
    [path] = (site() / "approach").iterdir()
    assert "<polyline" in read(path)


def test_names_are_escaped(conn, site):
    save(conn, DAY_1, replace(BASE, fullname='<script>"x"</script>'))
    folder = site()
    for path in folder.rglob("*.html"):
        assert '<script>"x"' not in read(path)
        if path.name != "map.html":  # only leads to the main page
            assert "&lt;script&gt;" in read(path)


# --- Replacing the last build ---


def test_rebuild_removes_old_pages(conn, site, tmp_path):
    save(conn, DAY_1, BASE)
    folder = site()
    (folder / "approach" / "999.html").touch()
    site()
    assert not (folder / "approach" / "999.html").exists()
    assert [p.name for p in tmp_path.iterdir()] == ["site"]


def test_refuses_to_replace_another_folder(conn, site, tmp_path):
    save(conn, DAY_1, BASE)
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "mine.txt").touch()
    with pytest.raises(SiteError, match="not made by this script"):
        site()
    assert (tmp_path / "site" / "mine.txt").exists()


def test_failed_build_keeps_the_old_site(conn, site, monkeypatch):
    save(conn, DAY_1, BASE)
    before = read(site() / "index.html")

    def broken(*args):
        raise RuntimeError("broken")

    monkeypatch.setattr(build_site, "approach_page", broken)
    with pytest.raises(RuntimeError):
        site()
    monkeypatch.undo()
    assert read(site() / "index.html") == before


def test_main_reports_an_empty_database(conn, database_url, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("SITE_DIR", str(tmp_path / "site"))
    assert build_site.main() == 1
    assert "nothing has been fetched yet" in capsys.readouterr().err
    assert not (tmp_path / "site").exists()


# --- Map ---

START_JD = Decimal("2461398.5")  # the start of 24 December
MOON_AU = Decimal("0.00256955529")  # one Moon distance
NEAR = replace(BASE, jd=START_JD + 3, des="2026 AB", fullname="(2026 AB)", dist_au=MOON_AU * 4)


def daily(*distances, ra=0, error=Decimal(36)):
    """One position a day, this many Moon distances away. RA 0 is to the right."""
    return [
        DailyPosition(1, START_JD + n, Decimal(ra), Decimal(0), MOON_AU * d, error)
        for n, d in enumerate(distances)
    ]


def towards(ra, error=Decimal(36)):
    return Direction(1, Decimal(ra), Decimal(0), "Psc", error)


def test_julian_date_reverses_utc_time():
    assert julian_date(utc_time(BASE.jd)) == pytest.approx(float(BASE.jd), abs=1e-6)


def test_object_is_placed_between_two_days():
    noon = utc_time(START_JD + Decimal("0.5"))
    item = map_object(NEAR, daily(10, 8, 6, 4, 6), towards(0), noon)
    assert item.now == pytest.approx((9, 0, 0), abs=1e-3)
    assert [round(p[0], 2) for p in item.ahead] == [9, 8, 6, 5]        # two days on
    assert [round(p[0], 2) for p in item.track] == [9, 8, 6, 4]        # until its closest
    assert item.closest == pytest.approx((4, 0, 0), abs=1e-3)
    assert item.on_map


def test_no_track_to_a_closest_point_that_has_passed():
    item = map_object(NEAR, daily(7, 6, 5, 4, 5, 6, 7), towards(0), utc_time(START_JD + 5))
    assert item.passed
    assert item.track == []
    assert item.closest == pytest.approx((4, 0, 0), abs=1e-3)


def test_uncertain_object_is_not_placed():
    now = utc_time(START_JD + Decimal("0.5"))
    assert map_object(NEAR, daily(9, 8, error=Decimal(18001)), None, now) > 5
    assert map_object(NEAR, daily(9, 8, error=None), None, now) == 180
    # The worse of the two days counts.
    assert map_object(NEAR, daily(9) + daily(9, 8, error=Decimal(36000))[1:], None, now) == 10


def test_uncertain_closest_point_is_left_out():
    now = utc_time(START_JD + Decimal("0.5"))
    for direction in (None, towards(0, Decimal(36000)), towards(0, None)):
        item = map_object(NEAR, daily(9, 8, 7, 6), direction, now)
        assert isinstance(item, MapObject)
        assert (item.closest, item.track) == (None, [])


def test_no_position_for_this_moment():
    assert map_object(NEAR, [], None, NOW) is None
    assert map_object(NEAR, daily(9, 8), None, utc_time(START_JD + 5)) is None


def test_map_label_avoids_what_is_taken():
    free = free_label_spot(100, 100, 5, "2026 AB", [], 340)
    assert free[0] > 105  # to the right
    beside = free_label_spot(100, 100, 5, "2026 AB", [free], 340)
    assert beside[2] < 95  # to the left
    assert free_label_spot(100, 100, 5, "2026 AB", [(0, 0, 340, 340)], 340) is None
    assert free_label_spot(335, 100, 5, "2026 AB", [], 340)[2] < 330  # stays inside


def test_ring_numbers_avoid_dots():
    assert ring_label_spots(100, [50], []) == [pytest.approx((100, 50))]
    [(x, y)] = ring_label_spots(100, [50], [(95, 45, 105, 55)])
    assert abs(x - 100) >= 14


def fill_map(conn, **errors):
    """Save made-up positions. errors holds arcseconds by the last letter of a name."""
    for path in missing_daily(conn):
        error = Decimal(errors.get(path.des[-1], 36))
        far = 40 if path.des.endswith("F") else 10
        dec = -30 if path.des.endswith("S") else 30
        save_daily(conn, path, [
            SkyPosition(jd, Decimal(0), Decimal(dec), MOON_AU * far - n * MOON_AU / 10, "Psc", error, None)
            for n, jd in enumerate(daily_times(path.first_day, path.closest_jd))
        ])


def on_map(text, name):
    """The first drawing's link for an object."""
    return re.search(rf'<a class="(pt[^"]*)"[^>]*data-tip="([^"]*{name}[^"]*)".*?</a>', text, re.S)


def map_part(folder):
    """The main page's map section, without the other chart and tables."""
    text = read(folder / "index.html")
    return text[text.index('id="map-title"'):text.index("What changed")]


def test_map(conn, site):
    names = {n: replace(NEAR, des=f"2026 A{n}", fullname=f"(2026 A{n})") for n in "NSFU"}
    names["N"] = replace(names["N"], dist_au=MOON_AU * 2)
    save(conn, DAY_1, *names.values())
    fill_map(conn, U=36000)
    text = map_part(site())

    assert "3</span> of the 4 tracked objects" in text
    north, south, far = (on_map(text, f"2026 A{n}") for n in "NSF")
    assert north[1] == "pt closest"
    assert re.search(r"9\.9\d Moon distances away\n2026 AN\n\d\.\d+ above the plane\nClosest on 26 Dec", north[2])
    assert "below" in south[1] and "below the plane" in south[2]
    assert "<circle class=\"mark" in north[0] and "<path class=\"mark" in far[0]  # at the edge
    assert on_map(text, "2026 AU") is None
    assert re.search(r'Too uncertain to place.*2026 AU</a> \(10°\)', text, re.S)
    assert "No position yet" not in text
    # Everything drawn is also in the table.
    table = re.search("<tbody>.*</tbody>", text, re.S)[0]
    assert all(f"2026 A{n}</a>" in table for n in "NSF")


def test_map_before_any_positions(conn, site):
    save(conn, DAY_1, NEAR)
    text = map_part(site())
    assert "0</span> of the 1 tracked objects" in text
    assert re.search("No position yet.*2026 AB</a>", text, re.S)
    assert "Every object on the map" not in text


def test_main_page_shows_the_chart_and_then_the_map(conn, site):
    save(conn, DAY_1, *REAL)
    text = read(site() / "index.html")
    order = [
        "<h1>",
        'aria-label="Approaches by date and distance"',
        'class="chart map"',
        "What changed",
        "Every approach, by date",
    ]
    places = [text.index(part) for part in order]
    assert places == sorted(places)


def test_old_map_address_leads_to_the_main_page(conn, site):
    save(conn, DAY_1, BASE)
    text = read(site() / "map.html")
    assert '<meta http-equiv="refresh" content="0; url=index.html">' in text
    assert '<a href="index.html">' in text


def test_names_on_the_map_are_escaped(conn, site):
    save(conn, DAY_1, replace(NEAR, fullname="<b>x</b>"))
    fill_map(conn)
    text = read(site() / "index.html")
    assert "<b>" not in text
    assert "&lt;b&gt;x" in text
