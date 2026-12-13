import numpy as np
import pytest
from road_motion import paint_x


@pytest.mark.parametrize(
    "left,state", [(0, "na borda"), (100, "visível"), (380, "na borda")]
)
def test_paint_censoring(left, state):
    frame = np.zeros((200, 400, 3), np.uint8)
    frame[100:115, left : left + 20, 0] = 220
    x, actual = paint_x(frame)
    assert actual == state
    assert x == (109.5 if state == "visível" else None)


def test_empty_and_sky_are_not_a_car():
    frame = np.zeros((200, 400, 3), np.uint8)
    frame[:50, :, 0] = 255
    assert paint_x(frame) == (None, "sem sinal")
