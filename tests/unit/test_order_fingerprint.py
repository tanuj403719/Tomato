"""Tests of order request fingerprints."""

import json
from typing import Any

import pytest

from app.schemas.orders import CreateOrderRequest
from app.services.orders import fingerprint_order

BODY = {
    "restaurant_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "delivery_address": "1 Test Street",
    "delivery_location": {"lat": 28, "lng": 0},
    "total": 500,
}


# Calculates the fingerprint of a request written as JSON.
def fingerprint(body: dict[str, Any]) -> str:
    """Validate a body like the API does and hash it.

    Args:
        body: Request body.
    """
    return fingerprint_order(CreateOrderRequest.model_validate_json(json.dumps(body)))


# Checks that formatting does not matter.
@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"total": 500.0}, id="decimal-point"),
        pytest.param({"total": "500.00"}, id="amount-as-text"),
        pytest.param({"delivery_address": "  1 Test Street "}, id="outer-spaces"),
        pytest.param({"restaurant_id": BODY["restaurant_id"].upper()}, id="upper-case"),
        pytest.param({"delivery_location": {"lng": 0, "lat": 28.0}}, id="field-order"),
        pytest.param({"delivery_location": {"lat": 28, "lng": -0.0}}, id="minus-zero"),
        pytest.param({"unknown_field": 1}, id="unknown-field"),
    ],
)
def test_equivalent_requests_have_one_fingerprint(changes: dict[str, Any]) -> None:
    """The same order written differently is still the same order."""
    assert fingerprint(BODY | changes) == fingerprint(BODY)


# Checks that every meaningful field counts.
@pytest.mark.parametrize(
    "changes",
    [
        {"restaurant_id": "00000000-0000-0000-0000-000000000001"},
        {"delivery_address": "2 Test Street"},
        {"delivery_location": {"lat": 28.0001, "lng": 0}},
        {"delivery_location": {"lat": 28, "lng": 0.0001}},
        {"delivery_location": {"lat": 0, "lng": 28}},
        {"total": 500.01},
    ],
    ids=["restaurant", "address", "latitude", "longitude", "swapped", "total"],
)
def test_different_requests_have_different_fingerprints(
    changes: dict[str, Any],
) -> None:
    """Changing any part of the order changes the fingerprint."""
    assert fingerprint(BODY | changes) != fingerprint(BODY)
