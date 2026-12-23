import pytest

from app.core.exceptions import InvalidRequestError
from app.modules.riders.location_store import normalize_coordinates
from app.modules.riders.service import _ensure_capacity


def test_capacity_bounds() -> None:
    assert _ensure_capacity(1) == 1
    assert _ensure_capacity(2) == 2
    assert _ensure_capacity(20) == 20
    for bad in [0, -1, 21, 999]:
        with pytest.raises(InvalidRequestError):
            _ensure_capacity(bad)
    with pytest.raises(InvalidRequestError):
        _ensure_capacity(True)  # type: ignore[arg-type]


def test_coordinate_validation() -> None:
    assert normalize_coordinates(11.0168, 76.9558) == (11.0168, 76.9558)
    assert normalize_coordinates(-85.05112878, 180.0)[0] == -85.05112878

    bad = [
        (91.0, 0.0),
        (-91.0, 0.0),
        (0.0, 181.0),
        (0.0, -181.0),
        (85.1, 0.0),  # outside Redis GEO latitude support
        (-85.1, 0.0),
        (float("nan"), 0.0),
        (0.0, float("inf")),
        (0.0, float("-inf")),
    ]
    for lat, lng in bad:
        with pytest.raises(InvalidRequestError):
            normalize_coordinates(lat, lng)

    with pytest.raises(InvalidRequestError):
        normalize_coordinates(True, 1.0)  # type: ignore[arg-type]
    with pytest.raises(InvalidRequestError):
        normalize_coordinates(1.0, False)  # type: ignore[arg-type]
