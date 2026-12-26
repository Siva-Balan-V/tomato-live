from decimal import Decimal

import pytest

from app.modules.restaurants.service import to_decimal_coordinate


@pytest.mark.parametrize("axis,limit", [("latitude", 90), ("longitude", 180)])
def test_coordinate_bounds(axis, limit) -> None:
    for sign in (-1, 1):
        boundary = sign * limit
        assert to_decimal_coordinate(boundary, axis=axis) == Decimal(boundary)
        with pytest.raises(ValueError, match=f"{axis} out of range"):
            to_decimal_coordinate(boundary + sign * 0.0000001, axis=axis)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_coordinates_rejected(value) -> None:
    for axis in ("latitude", "longitude"):
        with pytest.raises(ValueError, match="Invalid coordinate"):
            to_decimal_coordinate(value, axis=axis)
