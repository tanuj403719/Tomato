"""Small calculations with points on the map."""

import math

from app.schemas.common import Location

KM_PER_DEGREE = 111.32


# Goes some way from a point.
def move_location(start: Location, distance_km: float, direction: float) -> Location:
    """Return the point at a distance and direction from another one.

    It is exact enough for distances within a city. There, the ground is almost flat.

    Args:
        start: Where to begin.
        distance_km: How far to go.
        direction: Angle in radians. 0 is north, and a quarter turn (pi / 2) is east.

    Returns:
        A valid point, also near the poles and across the 180th meridian.
    """
    latitude = start.lat + distance_km * math.cos(direction) / KM_PER_DEGREE
    # Lines of longitude move closer together away from the equator, so the
    # same distance covers more degrees.
    km_per_degree = KM_PER_DEGREE * math.cos(math.radians(start.lat))
    longitude = start.lng + distance_km * math.sin(direction) / km_per_degree

    # Stay valid at the poles, and continue at -180 after passing 180.
    return Location(
        lat=max(-90.0, min(90.0, latitude)), lng=(longitude + 180) % 360 - 180
    )
