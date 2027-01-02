"""Contract tests: they pin the rules that every module relies on."""

from __future__ import annotations

import dataclasses
import inspect
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from trading.core import interfaces
from trading.core.events import BarEvent, OrderIntent, TickEvent
from trading.core.models import (
    InstrumentRecord,
    Session,
    StoredBar,
    TradingSession,
    WriteCounts,
)
from trading.core.types import (
    AtmOffset,
    BarDataset,
    BrokerName,
    InstrumentId,
    InstrumentKind,
    InstrumentSpec,
    Need,
    OptionType,
    SessionKind,
    Side,
    StrategyId,
    Timeframe,
    cash_id,
    feature_key,
    future_id,
    option_id,
)

T0 = datetime(2026, 12, 21, 9, 20, tzinfo=UTC)


def make_tick(**overrides: object) -> TickEvent:
    base: dict[str, object] = dict(
        ts=T0,
        instrument_id=cash_id("NSE", "NIFTY50"),
        price=Decimal("26012.5"),
        volume_delta=0,
        recv_ts=T0,
        source=BrokerName("zerodha"),
    )
    base.update(overrides)
    return TickEvent(**base)  # type: ignore[arg-type]


def test_canonical_ids_are_built_from_structured_fields() -> None:
    assert cash_id("NSE", "RELIANCE") == "NSE:RELIANCE"
    assert future_id("NFO", "NIFTY", date(2026, 12, 29)) == "NFO:NIFTY:FUT:2026-12-29"
    oid = option_id("NFO", "NIFTY", date(2026, 12, 29), Decimal("26000"), OptionType.CE)
    assert oid == "NFO:NIFTY:OPT:2026-12-29:26000:CE"


def test_strike_formatting_is_stable() -> None:
    a = option_id("NFO", "NIFTY", date(2026, 12, 29), Decimal("26000.0"), OptionType.PE)
    b = option_id("NFO", "NIFTY", date(2026, 12, 29), Decimal("26000"), OptionType.PE)
    assert a == b
    frac = option_id("NFO", "XYZ", date(2026, 12, 29), Decimal("102.50"), OptionType.CE)
    assert frac.endswith(":102.5:CE")


def test_feature_key_format() -> None:
    key = feature_key(InstrumentId("NSE:NIFTY50"), Timeframe("5m"), "supertrend(10,3)")
    assert key == "NSE:NIFTY50|5m|supertrend(10,3)"


def test_events_are_immutable() -> None:
    tick = make_tick()
    with pytest.raises(dataclasses.FrozenInstanceError):
        tick.price = Decimal(1)  # type: ignore[misc]


def test_events_require_timezone_aware_timestamps() -> None:
    with pytest.raises(ValueError):
        make_tick(ts=datetime(2026, 12, 21, 9, 20))


def test_bar_event_fields() -> None:
    bar = BarEvent(
        ts=T0,
        instrument_id=cash_id("NSE", "NIFTY50"),
        timeframe=Timeframe("5m"),
        open=Decimal(1),
        high=Decimal(2),
        low=Decimal(1),
        close=Decimal(2),
        volume=10,
        start_ts=T0,
        end_ts=T0,
    )
    assert bar.is_backfill is False


def _spec() -> InstrumentSpec:
    return InstrumentSpec(
        underlying="NIFTY",
        kind=InstrumentKind.OPT,
        opt_type=OptionType.CE,
        expiry_rule="weekly_nearest",
        strike_rule=AtmOffset(0),
    )


def test_intent_needs_exactly_one_target() -> None:
    common: dict[str, object] = dict(
        ts=T0, intent_id="i1", strategy_id=StrategyId("st"), side=Side.BUY, lots=1
    )
    ok_entry = OrderIntent(spec=_spec(), **common)  # type: ignore[arg-type]
    ok_exit = OrderIntent(instrument_id=InstrumentId("NFO:NIFTY:OPT:2026-12-29:26000:CE"), **common)  # type: ignore[arg-type]
    assert ok_entry.spec is not None and ok_exit.instrument_id is not None
    with pytest.raises(ValueError):
        OrderIntent(**common)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        OrderIntent(spec=_spec(), instrument_id=InstrumentId("x"), **common)  # type: ignore[arg-type]


def test_option_spec_requires_all_rules() -> None:
    with pytest.raises(ValueError):
        InstrumentSpec(underlying="NIFTY", kind=InstrumentKind.OPT)


def test_session_secrets_are_not_in_repr() -> None:
    s = Session(
        broker=BrokerName("zerodha"),
        expires_at=T0,
        access_token="super-secret-token",
        headers={"Authorization": "token abc"},
    )
    assert "super-secret-token" not in repr(s)
    assert "token abc" not in repr(s)


def test_strategy_is_abstract_and_defaults_are_safe() -> None:
    with pytest.raises(TypeError):
        interfaces.Strategy()  # type: ignore[abstract]

    class Noop(interfaces.Strategy):
        id = StrategyId("noop")
        needs = (Need(InstrumentId("NSE:NIFTY50"), Timeframe("5m")),)

        def on_bar(self, bar, features, ctx):  # type: ignore[no-untyped-def]
            return ()

    s = Noop()
    assert s.on_tick(make_tick(), None) == ()  # type: ignore[arg-type]
    assert s.on_resume(None) is None  # type: ignore[arg-type, func-returns-value]


def test_context_tells_a_strategy_the_option_type_of_an_instrument() -> None:
    signature = inspect.signature(interfaces.Context.option_type)
    assert list(signature.parameters) == ["self", "instrument_id"]
    assert signature.return_annotation == "OptionType | None"


def test_all_interfaces_import_and_are_declared() -> None:
    for name in (
        "Clock", "TimerHandle", "Calendar", "EventBus", "InstrumentMaster", "SessionManager",
        "FeedAdapter",
        "Journal", "Feature", "Strategy", "ContractResolver", "RiskEngine", "Broker",
        "QuoteSource", "MarketDataView", "GreeksProvider", "PortfolioView", "Context",
        "SecretsProvider", "SecretNotFound", "InstrumentStore",
    ):
        assert hasattr(interfaces, name), name


def test_event_bus_subscribe_has_a_keyword_only_critical_flag() -> None:
    critical = inspect.signature(interfaces.EventBus.subscribe).parameters["critical"]
    assert critical.kind is inspect.Parameter.KEYWORD_ONLY
    assert critical.default is False


def test_clock_call_at_returns_a_cancellable_handle() -> None:
    signature = inspect.signature(interfaces.Clock.call_at)
    critical = signature.parameters["critical"]
    assert critical.kind is inspect.Parameter.KEYWORD_ONLY
    assert critical.default is False
    assert signature.return_annotation == "TimerHandle"
    assert inspect.isabstract(interfaces.TimerHandle)
    assert "cancel" in interfaces.TimerHandle.__abstractmethods__


def test_secrets_provider_returns_a_named_value() -> None:
    signature = inspect.signature(interfaces.SecretsProvider.get)
    assert list(signature.parameters) == ["self", "name"]
    assert signature.return_annotation == "str"
    assert "get" in interfaces.SecretsProvider.__abstractmethods__
    assert issubclass(interfaces.SecretNotFound, Exception)


def test_calendar_declares_sessions_and_trading_day_steps() -> None:
    for name in ("session", "previous_trading_day", "next_trading_day"):
        assert name in interfaces.Calendar.__abstractmethods__


def test_instrument_store_loads_by_snapshot_and_underlyings() -> None:
    load = inspect.signature(interfaces.InstrumentStore.load)
    assert list(load.parameters) == ["self", "snapshot_id", "underlyings"]
    assert load.return_annotation == "InstrumentSnapshot"
    save = inspect.signature(interfaces.InstrumentStore.save)
    assert list(save.parameters) == ["self", "records", "taken_at"]
    assert save.return_annotation == "str"
    assert {"load", "save"} <= interfaces.InstrumentStore.__abstractmethods__


def test_instrument_master_maps_as_of_a_date_and_answers_tick_size() -> None:
    from_broker = inspect.signature(interfaces.InstrumentMaster.from_broker)
    assert list(from_broker.parameters) == ["self", "broker", "token_or_symbol", "as_of"]
    assert from_broker.return_annotation == "InstrumentId | None"
    tick_size = inspect.signature(interfaces.InstrumentMaster.tick_size)
    assert list(tick_size.parameters) == ["self", "instrument_id", "on"]
    assert tick_size.return_annotation == "Decimal"
    assert "tick_size" in interfaces.InstrumentMaster.__abstractmethods__
    assert issubclass(interfaces.InstrumentError, Exception)


# --- The market data transport (P1-5) ----------------------------------------------------


def test_the_transport_offers_named_data_calls_only() -> None:
    assert interfaces.MarketDataTransport.__abstractmethods__ == {
        "instruments", "quotes", "candles", "open_stream",
    }
    assert interfaces.MarketStream.__abstractmethods__ == {
        "subscribe", "unsubscribe", "set_mode", "frames", "close",
    }
    interval = inspect.signature(interfaces.MarketDataTransport.candles).parameters["interval"]
    assert interval.annotation == "CandleInterval"
    assert [i.value for i in interfaces.CandleInterval] == [
        "minute", "3minute", "5minute", "10minute", "15minute", "30minute", "60minute", "day",
    ]
    assert [k.value for k in interfaces.QuoteKind] == ["full", "ohlc", "ltp"]
    assert [m.value for m in interfaces.StreamMode] == ["ltp", "quote", "full"]
    for error in ("RequestRefused", "SessionRejected", "RateLimited"):
        assert issubclass(getattr(interfaces, error), interfaces.TransportError)


def test_the_market_data_store_has_the_approved_methods() -> None:
    wanted = {
        "write_bars": ["dataset", "trade_date", "bars", "instruments", "allow_shrink"],
        "write_ticks": ["trade_date", "ticks", "instruments", "allow_shrink"],
        "read_bars": ["dataset", "trade_date", "instrument_ids", "timeframe"],
        "read_ticks": ["trade_date", "instrument_ids"],
        "trade_dates": ["dataset"],
        "purge_source": ["source"],
    }
    assert interfaces.MarketDataStore.__abstractmethods__ == frozenset(wanted)
    for name, parameters in wanted.items():
        method = getattr(interfaces.MarketDataStore, name)
        assert list(inspect.signature(method).parameters)[1:] == parameters, name
    for name in ("write_bars", "write_ticks"):  # shrinking is never the default
        allow = inspect.signature(getattr(interfaces.MarketDataStore, name)).parameters
        assert allow["allow_shrink"].default is False
        assert allow["allow_shrink"].kind is inspect.Parameter.KEYWORD_ONLY
    assert [f.name for f in dataclasses.fields(WriteCounts)] == ["replaced", "written"]


def test_a_trading_session_has_a_kind_and_an_optional_pause() -> None:
    assert [k.value for k in SessionKind] == ["regular", "muhurat", "dr_drill"]
    fields = dataclasses.fields(TradingSession)
    assert [f.name for f in fields] == ["exchange", "day", "open", "close", "kind", "pause"]
    assert [f.default for f in fields[4:]] == [SessionKind.REGULAR, None]


def test_a_record_is_not_synthesised_unless_it_says_so() -> None:
    last = dataclasses.fields(InstrumentRecord)[-1]
    assert (last.name, last.default) == ("synthesised", False)


def test_stored_bars_name_their_dataset_and_are_immutable() -> None:
    assert [d.value for d in BarDataset] == ["built", "broker_history", "option_history"]
    bar = BarEvent(
        ts=T0,
        instrument_id=cash_id("NSE", "NIFTY50"),
        timeframe=Timeframe("1m"),
        open=Decimal(1),
        high=Decimal(1),
        low=Decimal(1),
        close=Decimal(1),
        volume=0,
        start_ts=T0 - timedelta(minutes=1),
        end_ts=T0,
        source=BrokerName("zerodha"),
    )
    stored = StoredBar(bar, frozenset({BrokerName("zerodha")}))
    with pytest.raises(dataclasses.FrozenInstanceError):
        stored.bar = bar  # type: ignore[misc]
