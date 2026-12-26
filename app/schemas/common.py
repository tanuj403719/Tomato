"""Formats used by several endpoints."""

from typing import Annotated

from pydantic import BaseModel, Field

# strict=True accepts only JSON numbers. Without it, true would count as 1.
Latitude = Annotated[float, Field(strict=True, ge=-90, le=90, allow_inf_nan=False)]
Longitude = Annotated[float, Field(strict=True, ge=-180, le=180, allow_inf_nan=False)]


# Describes a point on the map.
class Location(BaseModel):
    """Coordinates in degrees."""

    lat: Latitude
    lng: Longitude


# Describes the response to a rejected request.
class ErrorResponse(BaseModel):
    """Explanation of a rejected request."""

    detail: str
