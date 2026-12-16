"""The four histograms of a first draw, named by its screen. `docs/adr/template/0019`."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final

from app import log
from app.models.client_events import FirstDraw

SCREEN: Final = "app.screen"
"""The attribute of each first-draw histogram that names the screen: the router's route id, as the
browser reported it."""

FIRST_DRAW_DURATION: Final = "app.first_draw.duration"
"""The histogram of how long each first draw took in the browser, in seconds: from the start of
the navigation to the last answer the draw read."""

FIRST_DRAW_DURATION_BUCKETS: Final = (0.1, 0.25, 0.5, 1, 1.5, 2, 3, 5, 8, 13, 20, 30, 60)
"""The bucket boundaries of `FIRST_DRAW_DURATION`, in seconds."""

FIRST_DRAW_REQUESTS: Final = "app.first_draw.requests"
"""The histogram of how many requests each first draw sent."""

FIRST_DRAW_ROUNDS: Final = "app.first_draw.rounds"
"""The histogram of how many rounds each first draw read in."""

FIRST_DRAW_COUNT_BUCKETS: Final = (0, 1, 2, 3, 4, 5, 6, 8, 10, 15, 20)
"""The bucket boundaries of `FIRST_DRAW_REQUESTS` and `FIRST_DRAW_ROUNDS`."""

FIRST_DRAW_SIZE: Final = "app.first_draw.size"
"""The histogram of how many bytes the answers of each first draw held, as the browser received
them."""

FIRST_DRAW_SIZE_BUCKETS: Final = (
    1_000,
    10_000,
    50_000,
    100_000,
    250_000,
    500_000,
    1_000_000,
    2_500_000,
    5_000_000,
    10_000_000,
)
"""The bucket boundaries of `FIRST_DRAW_SIZE`, in bytes."""

SCREENS_AT_MOST: Final = 100
"""The most screens one process names in `SCREEN`. It names each later one `OTHER_SCREEN`."""

OTHER_SCREEN: Final = "other"
"""What `SCREEN` says for a screen past `SCREENS_AT_MOST`."""


class _Screens:
    """The screens one process names in `SCREEN`: the first `SCREENS_AT_MOST` it hears of."""

    def __init__(self) -> None:
        self._named: set[str] = set()
        self._over: bool = False

    def name(self, screen: str) -> str:
        if screen in self._named:
            return screen
        if len(self._named) < SCREENS_AT_MOST:
            self._named.add(screen)
            return screen
        if not self._over:
            self._over = True
            log.screens_over_the_cap(SCREENS_AT_MOST)
        return OTHER_SCREEN


type Record = Callable[[float, Mapping[str, str]], None]
"""What adds one point, with its attributes, to one histogram."""


@dataclass(frozen=True)
class Histograms:
    """What adds a point to each of the four first-draw histograms."""

    duration: Record
    requests: Record
    rounds: Record
    size: Record


def recorder(histograms: Histograms) -> Callable[[FirstDraw], None]:
    """What adds one first draw to `FIRST_DRAW_DURATION`, `FIRST_DRAW_REQUESTS`,
    `FIRST_DRAW_ROUNDS` and `FIRST_DRAW_SIZE`, named by its screen. The first `SCREENS_AT_MOST`
    screens are named; `log.screens_over_the_cap` reports the first screen past them, once."""
    screens = _Screens()

    def record(draw: FirstDraw) -> None:
        named = {SCREEN: screens.name(draw.route)}
        histograms.duration(draw.milliseconds / 1000, named)
        histograms.requests(draw.requests, named)
        histograms.rounds(draw.rounds, named)
        histograms.size(draw.bytes, named)

    return record
