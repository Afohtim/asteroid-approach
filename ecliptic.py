"""Positions around Earth, seen from the north of the plane of Earth's orbit.

A place is (x, y, z), with Earth in the middle. x points to the March equinox, z is
the height above the plane, and seen from the north y is 90 degrees anticlockwise
from x. The plane (the ecliptic) is as it was in 2000, like NASA's coordinates.
"""

from math import cos, radians, sin

TILT = radians(23.4392911)  # between Earth's equator and the plane of its orbit
J2000_JD = 2451545

Place = tuple[float, float, float]


def place(ra_deg, dec_deg, distance) -> Place:
    """From right ascension and declination. The result has the unit of distance."""
    ra, dec, distance = radians(float(ra_deg)), radians(float(dec_deg)), float(distance)
    x = distance * cos(dec) * cos(ra)
    y = distance * cos(dec) * sin(ra)
    z = distance * sin(dec)
    return x, y * cos(TILT) + z * sin(TILT), z * cos(TILT) - y * sin(TILT)


def between(start: Place, end: Place, fraction: float) -> Place:
    """A point on the straight line from start (0) to end (1)."""
    return tuple(a + (b - a) * fraction for a, b in zip(start, end))


def moon(jd: float) -> Place:
    """Where the Moon is, in km. jd is a Julian date in TT.

    These are the largest terms of the usual series for the Moon's orbit. That is
    within half a degree, which is far less than the width of a dot on the map.
    """
    days = jd - J2000_JD

    def wave(angle):
        return sin(radians(angle))

    def swing(angle):
        return cos(radians(angle))

    anomaly = 134.963 + 13.064993 * days       # the Moon's place in its oval orbit
    sun_anomaly = 357.529 + 0.985600 * days    # the same for Earth
    from_sun = 297.850 + 12.190749 * days      # the Moon's angle from the Sun
    from_node = 93.272 + 13.229350 * days      # and from where it crosses the plane

    longitude = (
        218.316 + 13.176396 * days
        + 6.289 * wave(anomaly)
        + 1.274 * wave(2 * from_sun - anomaly)
        + 0.658 * wave(2 * from_sun)
        + 0.214 * wave(2 * anomaly)
        - 0.186 * wave(sun_anomaly)
        - 0.114 * wave(2 * from_node)
        - 0.0000382 * days  # the equinox moves, so go back to where it was in 2000
    )
    latitude = (
        5.128 * wave(from_node)
        + 0.281 * wave(anomaly + from_node)
        + 0.278 * wave(anomaly - from_node)
        + 0.173 * wave(2 * from_sun - from_node)
    )
    distance = (
        385_001
        - 20_905 * swing(anomaly)
        - 3_699 * swing(2 * from_sun - anomaly)
        - 2_956 * swing(2 * from_sun)
        - 570 * swing(2 * anomaly)
    )
    flat = distance * swing(latitude)
    return flat * swing(longitude), flat * wave(longitude), distance * wave(latitude)
