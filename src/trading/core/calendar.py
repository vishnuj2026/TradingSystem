"""Sessions, holidays and expiries computed from versioned data files (spec section 5.2).

Nothing about a real exchange is written here. The files, one per exchange and one per underlying,
are described in config/calendars/README.md. A date, exchange or underlying that the files do not
cover raises CalendarError; missing data is never read as "no holidays".
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from itertools import islice
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from trading.core.clock import EXCHANGE_TZ
from trading.core.errors import SafeMessageError
from trading.core.interfaces import Calendar
from trading.core.models import TradingSession
from trading.core.types import ExpiryRule, SessionKind

_DAY = timedelta(days=1)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_NAMED_RULES = ("weekly_nearest", "weekly_next", "monthly_nearest", "monthly_next_distinct")

Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
Series = Literal["weekly", "monthly"]


class CalendarError(SafeMessageError):
    """The calendar data cannot answer. Messages hold names and covered ranges, never values."""


# --- File format ------------------------------------------------------------------------


def _hhmm(value: object) -> time:
    # YAML reads an unquoted 10:00 as the number 600, so only strings are accepted.
    if isinstance(value, str) and re.fullmatch(r"\d\d:\d\d", value):
        return time.fromisoformat(value)
    raise ValueError("use a quoted HH:MM time")


Day = Annotated[date, Field(strict=True)]
Time = Annotated[time, BeforeValidator(_hhmm)]
Name = Annotated[str, Field(min_length=1)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class _Hours(_Model):
    open: Time
    close: Time

    @model_validator(mode="after")
    def _ordered(self) -> _Hours:
        if self.open >= self.close:
            raise ValueError("open must be before close")
        return self


class _Pause(_Model):
    start: Time = Field(alias="from")
    end: Time = Field(alias="to")

    @model_validator(mode="after")
    def _ordered(self) -> _Pause:
        if self.start >= self.end:
            raise ValueError("pause: from must be before to")
        return self


class _Special(_Hours):
    date: Day
    kind: SessionKind  # required: a special session says what it is
    pause: _Pause | None = None

    @model_validator(mode="after")
    def _pause_inside(self) -> _Special:
        if self.pause and not (self.open < self.pause.start and self.pause.end < self.close):
            raise ValueError("a pause must be inside the session, with trading on both sides")
        return self


class _Covers(_Model):
    start: Day = Field(alias="from")
    end: Day = Field(alias="to")


class _File(_Model):
    version: Name
    fake: bool = False
    # Provenance: optional, not used in any calculation, reported as FileCalendar.provenance.
    status: Name | None = None
    prepared: Day | None = None
    sources: tuple[Name, ...] = ()
    notes: tuple[Name, ...] = ()


class _Sessions(_File):
    kind: Literal["sessions"]
    exchange: Name
    covers: _Covers
    weekend: tuple[Weekday, ...]
    regular: _Hours
    holidays: tuple[Day, ...]  # required: an empty list must be written out
    special_sessions: tuple[_Special, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> _Sessions:
        start, end = self.covers.start, self.covers.end
        if start > end:
            raise ValueError("covers: from is after to")
        for days in (self.holidays, tuple(s.date for s in self.special_sessions)):
            if len(set(days)) != len(days):
                raise ValueError("a date is listed twice")
            if any(not start <= day <= end for day in days):
                raise ValueError("a date is outside covers")
        return self


class _Rule(_Model):
    effective_from: Day
    weekly: Weekday | None = None  # every such weekday
    monthly: Weekday | None = None  # the last such weekday of the month

    @model_validator(mode="after")
    def _not_empty(self) -> _Rule:
        if self.weekly is None and self.monthly is None:
            raise ValueError("a rule needs weekly or monthly")
        return self


class _Expiries(_File):
    kind: Literal["expiry_rules"]
    underlying: Name
    exchange: Name
    rules: tuple[_Rule, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _ordered(self) -> _Expiries:
        previous: _Rule | None = None
        for rule in self.rules:
            if previous and rule.effective_from <= previous.effective_from:
                raise ValueError("effective_from dates must be ascending")
            changed = rule.monthly != (previous.monthly if previous else None)
            if changed and rule.effective_from.day != 1:
                # Otherwise a month could get two monthly expiries, or none.
                raise ValueError("a monthly change must take effect on the first of a month")
            previous = rule
        return self


# --- The calendar -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Provenance:
    """Where one loaded file came from, as the file itself says."""

    file: str
    subject: str  # the exchange or underlying
    version: str
    status: str | None = None
    prepared: date | None = None
    sources: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    covers_from: date | None = None  # sessions files only
    covers_to: date | None = None  # sessions files only; the last day the file answers for


@dataclass(frozen=True, slots=True)
class _Exchange:
    data: _Sessions
    holidays: frozenset[date]
    special: dict[date, _Special]


class FileCalendar(Calendar):
    """Built by load_calendar."""

    def __init__(
        self,
        sessions: Sequence[_Sessions],
        expiries: Sequence[_Expiries],
        provenance: tuple[Provenance, ...],
    ) -> None:
        self.provenance = provenance
        self._exchanges = {
            s.exchange: _Exchange(
                s, frozenset(s.holidays), {x.date: x for x in s.special_sessions}
            )
            for s in sessions
        }
        self._expiries = {e.underlying: e for e in expiries}

    def session(self, exchange: str, day: date) -> TradingSession | None:
        found = self._exchange(exchange, day)

        def moment(at: time) -> datetime:
            return datetime.combine(day, at, EXCHANGE_TZ)

        special = found.special.get(day)
        if special is not None:
            pause = special.pause
            return TradingSession(
                exchange,
                day,
                moment(special.open),
                moment(special.close),
                special.kind,
                None if pause is None else (moment(pause.start), moment(pause.end)),
            )
        if day in found.holidays or _WEEKDAYS[day.weekday()] in found.data.weekend:
            return None
        hours = found.data.regular
        return TradingSession(exchange, day, moment(hours.open), moment(hours.close))

    def is_open(self, exchange: str, ts: datetime) -> bool:
        local = _local(ts)
        session = self.session(exchange, local.date())
        return session is not None and session.window_at(local) is not None

    def trading_days(self, exchange: str, start: date, end: date) -> Sequence[date]:
        self._exchange(exchange, start)
        self._exchange(exchange, end)
        span = (start + i * _DAY for i in range((end - start).days + 1))
        return tuple(day for day in span if self.session(exchange, day))

    def previous_trading_day(self, exchange: str, day: date) -> date:
        return self._step(exchange, day, -_DAY)

    def next_trading_day(self, exchange: str, day: date) -> date:
        return self._step(exchange, day, _DAY)

    def next_expiry(self, underlying: str, rule: ExpiryRule, ts: datetime) -> date:
        local = _local(ts)
        rules = self._expiries.get(underlying)
        if rules is None:
            raise CalendarError(f"no expiry rules for underlying '{underlying}'")
        if local.date() < rules.rules[0].effective_from:
            raise CalendarError(f"{underlying}: no expiry rule is in force yet")
        session = self.session(rules.exchange, local.date())
        # Today still counts until its session closes.
        first = local.date() + _DAY if session and local >= session.close else local.date()

        if isinstance(rule, date) and not isinstance(rule, datetime):
            kinds: tuple[Series, ...] = ("weekly", "monthly")
            if rule >= first and any(
                next(self._series(rules, kind, rule), None) == rule for kind in kinds
            ):
                return rule
            raise CalendarError(f"{underlying}: not an expiry within the covered dates")
        if rule not in _NAMED_RULES:
            raise CalendarError("unknown expiry rule")

        weeklies = tuple(islice(self._series(rules, "weekly", first), 2))
        if rule == "weekly_nearest" or rule == "weekly_next":
            position = 0 if rule == "weekly_nearest" else 1
            if len(weeklies) > position:
                return weeklies[position]
            raise CalendarError(f"{underlying}: no weekly expiry within the covered dates")
        skip = weeklies if rule == "monthly_next_distinct" else ()
        for expiry in self._series(rules, "monthly", first):
            if expiry not in skip:
                return expiry
        raise CalendarError(f"{underlying}: no monthly expiry within the covered dates")

    def _exchange(self, exchange: str, day: date) -> _Exchange:
        found = self._exchanges.get(exchange)
        if found is None:
            raise CalendarError(f"no calendar for exchange '{exchange}'")
        covers = found.data.covers
        if not covers.start <= day <= covers.end:
            span = f"{covers.start}..{covers.end}"
            raise CalendarError(f"{exchange}: date outside the covered range {span}")
        return found

    def _step(self, exchange: str, day: date, step: timedelta) -> date:
        day += step
        while self.session(exchange, day) is None:  # raises on leaving the covered range
            day += step
        return day

    def _series(self, rules: _Expiries, kind: Series, start: date) -> Iterator[date]:
        """Expiry dates on or after start, in order and without repeats, within the data."""
        exchange = self._exchanges[rules.exchange]
        previous: date | None = None
        for nominal in _nominal(rules, kind, start, exchange.data.covers.end):
            expiry = nominal
            # A listed holiday moves the expiry even if it has a special session.
            while expiry in exchange.holidays or not self.session(rules.exchange, expiry):
                expiry -= _DAY
            if expiry >= start and expiry != previous:
                previous = expiry
                yield expiry


def _local(ts: datetime) -> datetime:
    if ts.utcoffset() is None:
        raise ValueError("the timestamp has no timezone")
    return ts.astimezone(EXCHANGE_TZ)


def _rule_on(rules: _Expiries, day: date) -> _Rule | None:
    return next((r for r in reversed(rules.rules) if r.effective_from <= day), None)


def _nominal(rules: _Expiries, kind: Series, start: date, end: date) -> Iterator[date]:
    """Expiry dates before the holiday shift, from start to end."""
    if kind == "weekly":
        day = start
        while day <= end:
            rule = _rule_on(rules, day)
            if rule and rule.weekly == _WEEKDAYS[day.weekday()]:
                yield day
            day += _DAY
        return
    month = start.replace(day=1)
    while month <= end:
        following = (month + 31 * _DAY).replace(day=1)
        rule = _rule_on(rules, month)
        if rule and rule.monthly:
            last = following - _DAY
            day = last - (last.weekday() - _WEEKDAYS.index(rule.monthly)) % 7 * _DAY
            if start <= day <= end:
                yield day
        month = following


# --- Loading ----------------------------------------------------------------------------


class _UniqueKeyLoader(yaml.SafeLoader):
    """A repeated key would otherwise silently replace, for example, the holiday list."""


class _DuplicateKey(Exception):
    pass


def _mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    keys = [key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
    if len(set(keys)) != len(keys):
        raise _DuplicateKey
    return loader.construct_mapping(node)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def load_calendar(directory: Path, *, allow_fake: bool = False) -> FileCalendar:
    """Read every YAML file in the directory. `allow_fake` is for tests only."""
    files = sorted([*directory.glob("*.yaml"), *directory.glob("*.yml")])
    if not files:
        raise CalendarError(f"no calendar files in {directory}")
    sessions: dict[str, _Sessions] = {}
    expiries: dict[str, _Expiries] = {}
    provenance: list[Provenance] = []
    for file in files:
        data = _load_file(file)
        named_fake = file.name.startswith("FAKE_")
        if named_fake and not data.fake:
            raise CalendarError(f"{file.name}: a FAKE_ file must say 'fake: true'")
        if data.fake and not allow_fake:
            raise CalendarError(f"{file.name}: FAKE data is refused")
        if data.fake and not named_fake:
            raise CalendarError(f"{file.name}: a fake file must be named FAKE_*")
        if isinstance(data, _Sessions):
            if data.exchange in sessions:
                raise CalendarError(f"{file.name}: a second sessions file for {data.exchange}")
            sessions[data.exchange] = data
        else:
            if data.underlying in expiries:
                raise CalendarError(f"{file.name}: a second rules file for {data.underlying}")
            expiries[data.underlying] = data
        subject = data.exchange if isinstance(data, _Sessions) else data.underlying
        covers = data.covers if isinstance(data, _Sessions) else None
        provenance.append(
            Provenance(
                file.name,
                subject,
                data.version,
                data.status,
                data.prepared,
                data.sources,
                data.notes,
                covers.start if covers else None,
                covers.end if covers else None,
            )
        )
    for rules in expiries.values():
        if rules.exchange not in sessions:
            raise CalendarError(f"{rules.underlying}: no sessions file for {rules.exchange}")
    return FileCalendar(tuple(sessions.values()), tuple(expiries.values()), tuple(provenance))


def _load_file(file: Path) -> _Sessions | _Expiries:
    # As in core/config.py: raise outside the except blocks, so no exception that quotes the
    # file is chained to ours.
    problem = ""
    data: object = None
    try:
        data = yaml.load(file.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)
    except _DuplicateKey:
        problem = "duplicate key"
    except Exception as error:
        problem = f"not readable YAML ({type(error).__name__})"
    models: dict[object, type[_Sessions] | type[_Expiries]] = {
        "sessions": _Sessions,
        "expiry_rules": _Expiries,
    }
    kind = data.get("kind") if isinstance(data, dict) else None
    model = models.get(kind) if isinstance(kind, str) else None
    if not problem and model is None:
        problem = "kind must be 'sessions' or 'expiry_rules'"
    if not problem and model is not None:
        try:
            return model.model_validate(data)
        except ValidationError as error:
            problem = "; ".join(
                f"{'.'.join(map(str, item['loc'])) or 'file'}: {item['msg']}"
                for item in error.errors(include_input=False, include_url=False)
            )
    raise CalendarError(f"{file.name}: {problem}")
