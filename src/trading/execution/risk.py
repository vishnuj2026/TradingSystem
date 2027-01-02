"""The risk engine (spec 5.10, card P5-2): the last gate before an order leaves.

An order either reduces what its strategy holds, or it does not. That is judged against the
signed position less the exits already working, never against the side (decision 106). An order
that reduces is held back by no limit: it is refused only as a duplicate, by the mode guard, or
when it is not in fact reducing. An order that names a held contract (an exit) must reduce.

The day's loss is watched on each fill, and on a bar of a held contract at most once a minute of
event time, so a loss can be seen up to about a minute after it happens. Every check of an entry
looks at it again.

What a reached daily loss limit does is `daily_loss_action`: kill_switch, or lockout_day, which
blocks entries until the next day and is kept across a restart.

Reduce-only after a fault of this run's own logic is kept across a restart until the operator
clears it; after a feed or broker fault it lasts for the run.

check() decides an order once and records its intent; check_send() is asked again just before
each order is sent, so that one queued before a fault does not leave.

A check that fails refuses the order.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal

from trading.core.clock import EXCHANGE_TZ
from trading.core.config import RiskConfig
from trading.core.events import (
    BarEvent,
    Event,
    FillEvent,
    ResolvedOrder,
    RiskReject,
    SystemAlert,
)
from trading.core.interfaces import Clock, InstrumentMaster, MarketDataView, PortfolioView
from trading.core.interfaces import RiskEngine as RiskEngineBase
from trading.core.models import Approved, Margin, Rejected, RiskDecision, TradingSession
from trading.core.types import (
    InstrumentId,
    OrderType,
    Severity,
    Side,
    StrategyId,
    Timeframe,
)
from trading.execution.killswitch import KillSwitch, RiskState
from trading.execution.tags import order_tag
from trading.storage.sqlite import StorageError

_log = logging.getLogger(__name__)

_MINUTE_BARS = Timeframe("1m")
_RATE_WINDOW = timedelta(minutes=1)
_ZERO = Decimal(0)
_ACCOUNT = ""  # the lockout of the whole account


@dataclass(frozen=True, slots=True)
class WorkingOrder:
    """An approved order that is not final yet: what of it is still to fill."""

    client_tag: str
    instrument_id: InstrumentId
    strategy_id: StrategyId
    side: Side
    quantity: int


class _Refusal(Exception):
    def __init__(self, check: str, reason: str) -> None:
        super().__init__(check)
        self.check = check
        self.reason = reason


class RiskEngine(RiskEngineBase):
    """`working` is the order manager's list of what is not final; every approved order belongs
    in it until it is. `margin` is the broker's; without it margin is not checked.
    `orders_allowed` is the mode guard, which only the composition root decides.
    """

    def __init__(
        self,
        *,
        clock: Clock,
        market: MarketDataView,
        portfolio: PortfolioView,
        master: InstrumentMaster,
        underlying_of: Callable[[InstrumentId], str | None],
        session_for: Callable[[InstrumentId, date], TradingSession | None],
        settings: RiskConfig,
        state: RiskState,
        emit: Callable[[Event], None],
        margin: Callable[[], Margin] | None = None,
        working: Callable[[], Sequence[WorkingOrder]] = tuple,
        orders_allowed: bool = True,
    ) -> None:
        self._clock = clock
        self._market = market
        self._portfolio = portfolio
        self._master = master
        self._underlying_of = underlying_of
        self._session_for = session_for
        self._settings = settings
        self._state = state
        self._emit = emit
        self._margin = margin
        self._working = working
        self._orders_allowed = orders_allowed
        self._kill = KillSwitch(clock, state, emit)
        self._ready = False
        self._fault = ""  # why the account may only reduce
        self._kept = ""  # the same, as kept across a restart
        self._connection_alerted = False
        self._blocked: set[StrategyId] = set()
        rate = settings.max_orders_per_minute
        self._sent: deque[datetime] = deque(maxlen=rate)
        self._held: frozenset[InstrumentId] = frozenset()  # refreshed on each fill
        self._watched: datetime | None = None  # the minute of event time last watched on a bar
        self._traded: set[StrategyId] = set()  # strategies whose own limit is watched
        self._locked_day: date | None = None
        self._locked: set[str] = set()  # of self._locked_day

    def restore(self) -> None:
        """Read the kill switch and a kept reduce-only. Nothing passes before this."""
        if self._kill.on:
            _log.critical("the kill switch is still on")
        self._kept = self._state.reduce_only_reason() or ""
        if self._kept:
            self._fault = self._kept
            _log.critical("still reduce only: %s", self._kept)
        self._read_held()
        self._ready = True

    # --- the switches -----------------------------------------------------------------------

    @property
    def killed(self) -> bool:
        return self._kill.on

    def trigger_kill_switch(self, reason: str, triggered_by: str) -> None:
        self._kill.trigger(reason, triggered_by)

    def clear_kill_switch(self, cleared_by: str) -> None:
        self._kill.clear(cleared_by)

    @property
    def kept_reduce_only(self) -> str:
        """Why the account may only reduce, across restarts; empty if it may not be so."""
        return self._kept

    def reduce_only(self, reason: str, *, keep: bool = True) -> None:
        """After a fault: only orders that reduce pass. With `keep` this holds across a restart,
        until the operator clears it; without, for the rest of the run.
        """
        if not self._fault:
            self._fault = reason
            _log.critical("reduce only: %s", reason)
        if not keep or self._kept:
            return
        self._kept = reason
        now = self._clock.now()
        try:
            self._state.set_reduce_only(reason, now)
        except StorageError:
            _log.exception("reduce only is on but not saved")
            self._alert(now, "reduce only is on but not saved: a restart would not have it")

    def entries_blocked(self, strategy_id: StrategyId) -> str | None:
        """Why no entry of this strategy may open now, so that a working one can be cancelled."""
        found = self._why_blocked(strategy_id)
        return None if found is None else found[1]

    def connection_fault(self, what: str) -> None:
        """A feed or broker fault (decision 116): no more entries, and one critical alert.
        Nothing is flattened: that is the safety net's, at its own time.
        """
        if self._connection_alerted:
            return
        self._connection_alerted = True
        self.reduce_only(what, keep=False)
        self._alert(self._clock.now(), f"{what}: no more entries, and nothing is flattened now")

    def block_strategy(self, strategy_id: StrategyId) -> None:
        """A disabled strategy's orders may only reduce (decision 105)."""
        self._blocked.add(strategy_id)

    # --- the daily loss watch ---------------------------------------------------------------

    def on_fill(self, fill: FillEvent) -> None:
        """Must hear it after the portfolio has."""
        self._traded.add(fill.strategy_id)
        self._read_held()
        self._watch_loss()

    def on_bar(self, bar: BarEvent) -> None:
        if bar.instrument_id not in self._held:
            return
        minute = bar.end_ts.replace(second=0, microsecond=0)
        if self._watched is not None and minute <= self._watched:
            return
        self._watched = minute
        self._watch_loss()

    def _read_held(self) -> None:
        positions = self._portfolio.positions()
        self._held = frozenset(p.instrument_id for p in positions)
        self._traded.update(p.strategy_id for p in positions if p.strategy_id is not None)

    def _watch_loss(self) -> None:
        limit = self._settings.max_daily_loss
        if self._settings.daily_loss_action == "lockout_day":
            self._watch_lockouts()
        elif limit is not None and not self._kill.on and -self._portfolio.day_pnl() >= limit:
            self._kill.trigger("the daily loss limit was reached", "max_loss")

    def _watch_lockouts(self) -> None:
        locked = self._lockouts()
        if _ACCOUNT in locked:
            return
        limit = self._settings.max_daily_loss
        if limit is not None and -self._portfolio.day_pnl() >= limit:
            self._lock_out(_ACCOUNT)
        limit = self._settings.max_daily_loss_per_strategy
        if limit is not None:
            for strategy in sorted(self._traded - locked):
                if -self._portfolio.day_pnl(StrategyId(strategy)) >= limit:
                    self._lock_out(strategy)

    def _lockouts(self) -> set[str]:
        """Today's, read from the state once a day. A state that cannot be read raises."""
        today = self._clock.now().astimezone(EXCHANGE_TZ).date()
        if today != self._locked_day:
            self._locked = set(self._state.lockouts(today))
            self._locked_day = today
        return self._locked

    def _lock_out(self, who: str) -> None:
        """It holds even if it cannot be saved."""
        if who in self._lockouts():
            return
        self._locked.add(who)
        now = self._clock.now()
        whose = "the account" if who == _ACCOUNT else f"strategy {who}"
        message = f"daily loss limit of {whose} reached: no more of its entries today"
        _log.critical(message)
        self._alert(now, message)
        try:
            self._state.add_lockout(now.astimezone(EXCHANGE_TZ).date(), who, now)
        except StorageError:
            _log.exception("a lockout is on but not saved")
            self._alert(now, "a lockout is on but not saved: a restart would not have it")

    def _alert(self, now: datetime, message: str) -> None:
        self._emit(
            SystemAlert(ts=now, severity=Severity.CRITICAL, message=message, module=__name__)
        )

    # --- the decisions ----------------------------------------------------------------------

    def check(self, order: ResolvedOrder) -> RiskDecision:
        try:
            children = self._decide(order)
        except _Refusal as refusal:
            return self._reject(order, refusal.check, refusal.reason)
        except Exception as error:
            _log.exception("a risk check failed")
            return self._reject(order, "error", f"a check failed: {type(error).__name__}")
        return Approved(children)

    def check_send(self, order: ResolvedOrder) -> RiskDecision:
        """An approved order, or a child of one, about to be sent."""
        try:
            self._require_ready()
            if not self._reduces(order):
                self._require_may_open(order)
                self._require_window(order)
                self._require_loss(order)
        except _Refusal as refusal:
            return self._reject(order, refusal.check, refusal.reason)
        except Exception as error:
            _log.exception("a risk check failed")
            return self._reject(order, "error", f"a check failed: {type(error).__name__}")
        return Approved((order,))

    def _reject(self, order: ResolvedOrder, check: str, reason: str) -> Rejected:
        intent_id = order.intent.intent_id
        _log.warning("intent %s refused by %s: %s", intent_id, check, reason)
        self._emit(
            RiskReject(ts=self._clock.now(), intent_id=intent_id, check=check, reason=reason)
        )
        return Rejected(check, reason)

    def _decide(self, order: ResolvedOrder) -> tuple[ResolvedOrder, ...]:
        self._require_ready()
        intent_id = order.intent.intent_id
        if self._state.has_intent(intent_id):
            raise _Refusal("duplicate", "this intent has been approved before")
        reduces = self._reduces(order)
        if not reduces:
            self._require_may_open(order)
            self._require_window(order)
            self._require_quote(order)
            self._require_size(order)
            self._require_loss(order)
            self._require_margin(order)
        children = self._slice(order, reduces)
        now = self._clock.now()
        self._require_rate(len(children), now, reduces)
        if not self._state.add_intent(intent_id, now):
            raise _Refusal("duplicate", "this intent has been approved before")
        if self._sent.maxlen is not None:
            self._sent.extend([now] * len(children))
        return children

    def _require_ready(self) -> None:
        if not self._ready:
            raise RuntimeError("the risk engine's state has not been read")
        if not self._orders_allowed:
            raise _Refusal("mode", "this run sends no orders")

    def _reduces(self, order: ResolvedOrder) -> bool:
        """An order by instrument_id that does not reduce is refused here."""
        intent = order.intent
        held = self._portfolio.position(order.instrument_id, intent.strategy_id)
        quantity = 0 if held is None else held.quantity
        opposite = (quantity > 0 and intent.side is Side.SELL) or (
            quantity < 0 and intent.side is Side.BUY
        )
        working = sum(
            w.quantity
            for w in self._working()
            if w.client_tag != order.client_tag
            and w.instrument_id == order.instrument_id
            and w.strategy_id == intent.strategy_id
            and w.side is intent.side
        )
        if opposite and order.quantity <= abs(quantity) - working:
            return True
        if intent.instrument_id is not None:
            raise _Refusal("not_reducing", "more than is held less the exits working")
        return False

    def _require_may_open(self, order: ResolvedOrder) -> None:
        found = self._why_blocked(order.intent.strategy_id)
        if found is not None:
            raise _Refusal(*found)

    def _why_blocked(self, strategy_id: StrategyId) -> tuple[str, str] | None:
        """The check and the reason."""
        if self._kill.on:
            return "kill_switch", "the kill switch is on"
        locked = self._lockouts()
        if _ACCOUNT in locked:
            return "daily_loss", "the daily loss limit was reached today"
        if strategy_id in locked:
            return "daily_loss_strategy", "the strategy's daily loss limit was reached"
        if self._fault:
            return "reduce_only", self._fault
        if strategy_id in self._blocked:
            return "strategy_disabled", "the strategy is disabled"
        return None

    def _require_window(self, order: ResolvedOrder) -> None:
        window = self._settings.trading_window
        if window is None:
            return
        now = self._clock.now().astimezone(EXCHANGE_TZ)
        session = self._session_for(order.instrument_id, now.date())
        if session is None or not window.start <= now.time() < window.end:
            raise _Refusal("trading_window", "outside the trading window")

    def _require_quote(self, order: ResolvedOrder) -> None:
        limit = self._settings.max_quote_age_seconds
        if limit is None:
            return
        bars = self._market.bars(order.instrument_id, _MINUTE_BARS, 1)
        if not bars or self._clock.now() - bars[-1].end_ts > timedelta(seconds=limit):
            raise _Refusal("quote", f"no bar closed in the last {limit} s")

    def _require_size(self, order: ResolvedOrder) -> None:
        """The order's own size, and the position it could lead to: held plus working entries."""
        lots = Decimal(order.quantity) / order.lot_size
        most = self._settings.max_order_lots
        if most is not None and lots > most:
            raise _Refusal("order_size", f"more than {most} lots")
        strategy = order.intent.strategy_id
        for check, most, scope in (
            ("position_strategy", self._settings.max_position_lots_per_strategy, strategy),
            ("position_total", self._settings.max_position_lots, None),
        ):
            if most is not None and lots + self._open_lots(scope) > most:
                raise _Refusal(check, f"more than {most} lots held and working")

    def _open_lots(self, strategy_id: StrategyId | None) -> Decimal:
        today = self._clock.now().astimezone(EXCHANGE_TZ).date()
        total = _ZERO
        for position in self._portfolio.positions(strategy_id):
            lot = self._master.lot_size(position.instrument_id, today)
            total += Decimal(abs(position.quantity)) / lot
        for working in self._working():
            if strategy_id is not None and working.strategy_id != strategy_id:
                continue
            held = self._portfolio.position(working.instrument_id, working.strategy_id)
            if held is not None and (held.quantity > 0) != (working.side is Side.BUY):
                continue  # a working exit adds nothing
            lot = self._master.lot_size(working.instrument_id, today)
            total += Decimal(working.quantity) / lot
        return total

    def _require_loss(self, order: ResolvedOrder) -> None:
        most = self._settings.max_daily_loss_per_strategy
        strategy = order.intent.strategy_id
        if most is not None and -self._portfolio.day_pnl(strategy) >= most:
            if self._settings.daily_loss_action == "lockout_day":
                self._lock_out(strategy)
            raise _Refusal("daily_loss_strategy", "the strategy's daily loss limit is reached")
        most = self._settings.max_daily_loss
        if most is not None and -self._portfolio.day_pnl() >= most:
            self._watch_loss()
            raise _Refusal("daily_loss", "the daily loss limit is reached")

    def _require_margin(self, order: ResolvedOrder) -> None:
        """A buy needs its value: at the limit, or else at the last close. What an opening sell
        needs is not known, so it is refused wherever margin is checked.
        """
        if self._margin is None:
            return
        if order.intent.side is Side.SELL:
            raise _Refusal("margin", "the margin of an opening sell is not computed")
        price = order.intent.limit_price
        if order.intent.order_type is not OrderType.LIMIT or price is None:
            bars = self._market.bars(order.instrument_id, _MINUTE_BARS, 1)
            if not bars:
                raise _Refusal("margin", "no price to value the order at")
            price = bars[-1].close
        if price * order.quantity > self._margin().available:
            raise _Refusal("margin", "not enough margin available")

    def _require_rate(self, count: int, now: datetime, reduces: bool) -> None:
        """An order that reduces is counted, and never held back."""
        most = self._settings.max_orders_per_minute
        while self._sent and now - self._sent[0] >= _RATE_WINDOW:
            self._sent.popleft()
        if most is not None and not reduces and len(self._sent) + count > most:
            raise _Refusal("order_rate", f"more than {most} orders in a minute")

    def _slice(self, order: ResolvedOrder, reduces: bool) -> tuple[ResolvedOrder, ...]:
        """Into children of whole lots, none above the freeze quantity."""
        freeze = self._settings.freeze_quantity
        if freeze is None:
            return (order,)
        spec = order.intent.spec
        underlying = (
            spec.underlying if spec is not None else self._underlying_of(order.instrument_id)
        )
        most = freeze.get(underlying or "")
        if most is None:
            if reduces:  # refusing would leave the position open
                return (order,)
            raise _Refusal("freeze", "no freeze quantity is set for the underlying")
        if order.quantity <= most:
            return (order,)
        size = most - most % order.lot_size
        if size <= 0:
            raise _Refusal("freeze", "the freeze quantity is less than one lot")
        whole, rest = divmod(order.quantity, size)
        sizes = [size] * whole + ([rest] if rest else [])
        return tuple(
            replace(order, quantity=q, client_tag=order_tag(order.intent.intent_id, i))
            for i, q in enumerate(sizes)
        )
