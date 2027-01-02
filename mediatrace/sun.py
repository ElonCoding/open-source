"""Sun position (NOAA equations). Error is well under one degree for modern dates."""

import math
from datetime import datetime, timedelta, timezone

HORIZON = -0.833  # refraction plus half the sun's width


def position(when: datetime, lat: float, lon: float) -> tuple[float, float]:
    """Return (elevation, azimuth clockwise from north) in degrees."""
    utc = when.astimezone(timezone.utc)
    julian = utc.timestamp() / 86400 + 2440587.5
    t = (julian - 2451545) / 36525
    mean_long = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360
    anomaly = math.radians(357.52911 + t * (35999.05029 - 0.0001537 * t))
    eccentricity = 0.016708634 - t * 0.000042037
    centre = (math.sin(anomaly) * (1.914602 - 0.004817 * t) + math.sin(2 * anomaly) * 0.019993 + math.sin(3 * anomaly) * 0.000289)
    node = math.radians(125.04 - 1934.136 * t)
    apparent = math.radians(mean_long + centre - 0.00569 - 0.00478 * math.sin(node))
    tilt = math.radians(23.439291 - 0.0130042 * t + 0.00256 * math.cos(node))
    declination = math.asin(math.sin(tilt) * math.sin(apparent))
    y, long_rad = math.tan(tilt / 2) ** 2, math.radians(mean_long)
    equation = 4 * math.degrees(
        y * math.sin(2 * long_rad) - 2 * eccentricity * math.sin(anomaly)
        + 4 * eccentricity * y * math.sin(anomaly) * math.cos(2 * long_rad)
        - 0.5 * y * y * math.sin(4 * long_rad) - 1.25 * eccentricity ** 2 * math.sin(2 * anomaly))
    minutes = utc.hour * 60 + utc.minute + utc.second / 60
    hour_angle = math.radians((minutes + equation + 4 * lon) / 4 - 180)
    phi = math.radians(lat)
    sine = math.sin(phi) * math.sin(declination) + math.cos(phi) * math.cos(declination) * math.cos(hour_angle)
    elevation = math.degrees(math.asin(max(-1, min(1, sine))))
    azimuth = math.degrees(math.atan2(
        math.sin(hour_angle), math.cos(hour_angle) * math.sin(phi) - math.tan(declination) * math.cos(phi))) + 180
    return elevation, azimuth % 360


def _local_day(day: datetime) -> list[datetime]:
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    return [start + timedelta(minutes=m) for m in range(0, 1440, 2)]


def day_range(day: datetime, lat: float, lon: float) -> tuple[float, float]:
    """Lowest and highest sun elevation during that local day."""
    heights = [position(moment, lat, lon)[0] for moment in _local_day(day)]
    return min(heights), max(heights)


def range_around(when: datetime, hours: float, lat: float, lon: float) -> tuple[float, float]:
    """Lowest and highest elevation within some hours of a moment."""
    steps = round(hours * 4)
    heights = [position(when + timedelta(minutes=15 * step), lat, lon)[0] for step in range(-steps, steps + 1)]
    return min(heights), max(heights)


def shadow_elevation(height: float, length: float) -> float:
    """Sun elevation from an upright object and its shadow on level ground."""
    if not (math.isfinite(height) and math.isfinite(length)) or height <= 0 or length <= 0:
        raise ValueError("height and shadow length must be positive")
    return math.degrees(math.atan2(height, length))


def times_for_elevation(day: datetime, lat: float, lon: float, elevation: float, tolerance: float = 2.0) -> list[tuple[datetime, datetime]]:
    """Time windows on that local day when the sun stood at the given height."""
    windows: list[tuple[datetime, datetime]] = []
    for moment in _local_day(day):
        if abs(position(moment, lat, lon)[0] - elevation) > tolerance:
            continue
        if windows and moment - windows[-1][1] <= timedelta(minutes=2):
            windows = [*windows[:-1], (windows[-1][0], moment)]
        else:
            windows = [*windows, (moment, moment)]
    return windows
