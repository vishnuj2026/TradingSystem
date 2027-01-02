"""The feature engine: warm-up, missing bars and the readiness gate (card P3-4, spec 5.6).

It takes closed bars, updates each needed series once, and publishes one FeatureEvent per bar.

A feature is ready when its series has taken `warmup_bars` bars, or more if the feature needs more
(decision 86). Nothing reaches a strategy through a `gate` until everything it needs is ready.

A hole is a bar that is missing between two bars of a series: the night, a weekend, a holiday, a
pause and a Muhurat or drill day are not holes. Values are computed across a hole, and every
feature of the series gives `bars_since_gap`: 0 on the first bar after a hole (and on the first
bar of all), counting up (decision 87). What to do about it is the strategy's (card P4-1).

The engine keeps the last values of each series and nothing that grows.

If a feature fails, the engine stops for the rest of the run (card P3-5, decision 89): it publishes
no more events, nothing is ready, so no gate lets anything through, and it raises one critical
alert. The hub and the journal are not affected.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import pairwise

from trading.core.clock import EXCHANGE_TZ
from trading.core.events import BarEvent, FeatureEvent, FeatureValue, SystemAlert
from trading.core.interfaces import EventBus
from trading.core.models import TradingSession
from trading.core.types import (
    InstrumentId,
    Need,
    SessionKind,
    Severity,
    Timeframe,
    feature_key,
)
from trading.features.base import FeatureBase, FeatureError
from trading.features.registry import FeatureRegistry

BARS_SINCE_GAP = "bars_since_gap"
_FAILED = "the feature engine failed; no strategy gets features for the rest of the run"
_DAY = timedelta(days=1)
_log = logging.getLogger(__name__)

# The hours an instrument keeps on a day, or None if its exchange is closed.
SessionFor = Callable[[InstrumentId, date], TradingSession | None]
BarsOf = Callable[[InstrumentId, Timeframe, int], Sequence[BarEvent]]
Values = Mapping[str, Mapping[str, FeatureValue]]  # feature_key -> output name -> value
Handler = Callable[[FeatureEvent, Values], None]
Series = tuple[InstrumentId, Timeframe]


@dataclass(slots=True)
class _State:
    features: Sequence[FeatureBase]  # in the order to update them
    keys: Mapping[str, str]  # label -> feature_key
    needed: Mapping[str, int]  # feature_key -> bars before it is ready
    target: int  # bars before the series is ready
    taken: int = 0  # counted up to the target only
    end: datetime | None = None  # of the last bar
    since: int = 0
    held: bool = False  # closed by close_gate, until a bar without a hole
    values: dict[str, Mapping[str, FeatureValue]] = field(default_factory=dict)
    ready: dict[str, bool] = field(default_factory=dict)


class FeatureEngine:
    def __init__(
        self,
        registry: FeatureRegistry,
        bus: EventBus,
        session_for: SessionFor,
        *,
        warmup_bars: int,
        on_failure: Callable[[str], None],
    ) -> None:
        """`on_failure` is called once, with a message for the owner, if a feature fails."""
        self._on_failure = on_failure
        self.failed = False
        self._bus = bus
        self._warmup_bars = warmup_bars
        self._session_for = session_for
        self._states: dict[Series, _State] = {}
        for instrument, timeframe in registry.series:
            features = registry.features(instrument, timeframe)
            keys = {f.label: feature_key(instrument, timeframe, f.label) for f in features}
            needed = {keys[f.label]: max(warmup_bars, f.warmup()) for f in features}
            target = max(needed.values(), default=warmup_bars)
            self._states[instrument, timeframe] = _State(features, keys, needed, target)
        self._gates: list[ReadinessGate] = []
        self._started = False

    @property
    def targets(self) -> Mapping[Series, int]:
        """The bars each series needs before it is ready."""
        return {series: state.target for series, state in self._states.items()}

    def warm_up(self, bars_of: BarsOf, *, today: date) -> None:
        """Take the last closed bars the hub holds, publishing nothing. Before the first bar."""
        if self._started:
            raise RuntimeError("the engine is warmed up before its first bar")
        self._started = True
        short: list[str] = []
        missed: set[date] = set()
        for (instrument, timeframe), state in self._states.items():
            bars = bars_of(instrument, timeframe, state.target)
            for bar in bars:
                missed.update(self._take(state, bar)[1])
            if len(bars) < state.target:
                short.append(f"{instrument} {timeframe}: {len(bars)} of {state.target}")
            if state.end is not None:
                last = state.end.astimezone(EXCHANGE_TZ).date()
                missed.update(self._regular_days(instrument, last, today))
        if short:
            _log.warning("warm-up has fewer bars than needed: %s", "; ".join(short))
        if missed:
            days = ", ".join(d.isoformat() for d in sorted(missed))
            _log.warning("warm-up: %d regular day(s) with no stored bars: %s", len(missed), days)
        for gate in self._gates:
            self._seed(gate)

    def on_bar(self, bar: BarEvent) -> None:
        state = self._states.get((bar.instrument_id, bar.timeframe))
        if state is None or self.failed:
            return
        self._started = True
        try:
            event = self._take(state, bar)[0]
        except Exception:
            self._fail(bar)
            return
        self._bus.publish(event)

    def _fail(self, bar: BarEvent) -> None:
        self.failed = True
        _log.exception(_FAILED)
        self._bus.publish(
            SystemAlert(ts=bar.end_ts, severity=Severity.CRITICAL, message=_FAILED, module=__name__)
        )
        self._on_failure(_FAILED)

    # --- Readiness ------------------------------------------------------------------------------

    def is_ready(self, needs: Iterable[Need]) -> bool:
        """Whether every feature in `needs` has warmed up: its own warm-up and `warmup_bars`.
        What else is computed on the same series does not delay it.
        """
        if self.failed:
            return False
        for need in needs:
            state = self._states.get((need.instrument, need.timeframe))
            if state is None or state.held:
                return False
            if any(label not in state.keys for label in need.features):
                return False
            wanted = [state.needed[state.keys[label]] for label in need.features]
            if state.taken < max(wanted, default=self._warmup_bars):
                return False
        return True

    def close_gate(self) -> None:
        """For after a fault reset (spec 5.6): each series must take one more bar, with no bar
        missing before it, before it counts as ready again.
        """
        for state in self._states.values():
            state.held = True

    def gate(self, needs: Iterable[Need], handler: Handler) -> ReadinessGate:
        """A FeatureEvent subscriber that calls `handler` only once all `needs` are ready."""
        gate = ReadinessGate(self, tuple(needs), handler)
        self._gates.append(gate)
        self._seed(gate)
        return gate

    def _seed(self, gate: ReadinessGate) -> None:
        for series in gate.series:
            state = self._states.get(series)
            if state is not None:
                gate.take(state.values, state.ready)

    # --- One bar --------------------------------------------------------------------------------

    def _take(self, state: _State, bar: BarEvent) -> tuple[FeatureEvent, Sequence[date]]:
        """Update one series. Returns its event, and the regular days the bar jumped over."""
        hole = False
        missed: list[date] = []
        if state.end is not None:
            if bar.end_ts <= state.end:
                raise FeatureError("a bar of a series that is not newer than the last one")
            hole, missed = self._hole(bar.instrument_id, state.end, bar.start_ts)
        state.since = 0 if hole or state.end is None else state.since + 1
        if not hole:
            state.held = False
        raw: dict[str, Mapping[str, FeatureValue]] = {}  # by label: what later features require
        for feature in state.features:
            raw[feature.label] = feature.update(bar, raw)
        state.end = bar.end_ts
        state.taken = min(state.taken + 1, state.target)
        values: dict[str, Mapping[str, FeatureValue]] = {
            state.keys[label]: {**outputs, BARS_SINCE_GAP: state.since}
            for label, outputs in raw.items()
        }
        state.values = values
        state.ready = {key: state.taken >= bars for key, bars in state.needed.items()}
        event = FeatureEvent(ts=bar.end_ts, bar=bar, values=values, ready=dict(state.ready))
        return event, missed

    def _hole(
        self, instrument: InstrumentId, end: datetime, start: datetime
    ) -> tuple[bool, list[date]]:
        """Whether a bar is missing between one that ended at `end` and one starting at `start`."""
        if start == end:
            return False, []
        before = end.astimezone(EXCHANGE_TZ).date()
        day = start.astimezone(EXCHANGE_TZ).date()
        session = self._session_for(instrument, day)
        if session is None:
            return True, []
        if before == day:
            breaks = pairwise(session.windows)
            return not any(end == a[1] and start == b[0] for a, b in breaks), []
        previous = self._session_for(instrument, before)
        missed = self._regular_days(instrument, before, day)
        ended_early = previous is None or end != previous.close
        return ended_early or bool(missed) or start != session.open, missed

    def _regular_days(self, instrument: InstrumentId, after: date, before: date) -> list[date]:
        """The days with a regular session strictly between the two."""
        found = []
        day = after + _DAY
        while day < before:
            session = self._session_for(instrument, day)
            if session is not None and session.kind is SessionKind.REGULAR:
                found.append(day)
            day += _DAY
        return found


class ReadinessGate:
    """Holds a strategy's FeatureEvents back until all it needs is ready. Built by
    `FeatureEngine.gate`.

    It keeps the values of the events delivered to it, not the engine's newest. At 09:20 the 1m
    bar is delivered before the 5m bar, so the handler then gets the 09:15 value of the 5m series,
    in every run (decision 89).
    """

    def __init__(self, engine: FeatureEngine, needs: tuple[Need, ...], handler: Handler) -> None:
        self._engine = engine
        self._needs = needs
        self._handler = handler
        self.series: tuple[Series, ...] = tuple((n.instrument, n.timeframe) for n in needs)
        self._keys = tuple(
            feature_key(n.instrument, n.timeframe, label) for n in needs for label in n.features
        )
        self._values: dict[str, Mapping[str, FeatureValue]] = {}
        self._ready: dict[str, bool] = {}

    def take(self, values: Values, ready: Mapping[str, bool]) -> None:
        for key in self._keys:
            if key in values:
                self._values[key] = values[key]
                self._ready[key] = ready[key]

    def __call__(self, event: FeatureEvent) -> None:
        if (event.bar.instrument_id, event.bar.timeframe) not in self.series:
            return
        self.take(event.values, event.ready)
        if self._engine.is_ready(self._needs) and all(self._ready.get(k) for k in self._keys):
            self._handler(event, dict(self._values))
