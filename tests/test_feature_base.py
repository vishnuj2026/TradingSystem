"""The feature contract and its shared base (card P3-1)."""

from __future__ import annotations

from collections.abc import Mapping

from trading.core.events import BarEvent, FeatureValue
from trading.core.interfaces import Feature


class _Plain(Feature):
    name = "plain"

    def warmup(self) -> int:
        return 1

    def update(
        self, bar: BarEvent, deps: Mapping[str, Mapping[str, FeatureValue]]
    ) -> Mapping[str, FeatureValue]:
        return {}

    @property
    def is_ready(self) -> bool:
        return False


class _BuiltOn(_Plain):
    def __init__(self, period: int) -> None:
        self._period = period

    @property
    def requires(self) -> tuple[str, ...]:
        return (f"atr({self._period})",)


def test_requires_is_read_from_the_instance() -> None:
    assert _Plain().requires == ()
    assert _BuiltOn(10).requires == ("atr(10)",)
    assert _BuiltOn(7).requires == ("atr(7)",)
    assert isinstance(Feature.__dict__["requires"], property)
