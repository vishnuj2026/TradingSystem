"""The journal of raw ticks, and reading it back after a restart (spec 5.5, 5.14, card P2-3).

One append-only file of JSON lines per exchange day and source: `<folder>/<day>/<source>.jsonl`.
So one source can be deleted (decision 51) and the rest still replay. Decimals are text, times
are UTC. `seq` is the order of arrival across the files of a day.

`append` only buffers. A batch is written, and forced to disk, 100 ms after its first record or
at 1,000 records, on the clock's own timer. A crash loses at most the batch not yet written. A
write that fails is a critical fault, after which this journal writes nothing more: the file may
end in half a line, which only a restart deals with.

Every flush is timed. One that takes over 50 ms is counted, and warned of at most once a minute,
and the slowest is kept. A duration is not a time of day, so it comes from `time.perf_counter`.

A last line without a newline is half-written: it is skipped and counted, and cut off before
anything is appended after it. Any other line that cannot be read refuses the whole replay.

`_gaps.jsonl` keeps the times the process was down, so that a second restart knows of the first.

`_stop.jsonl` keeps the times a run stopped cleanly, each written after its last ticks were on disk:
the day was heard until then. A run that crashes leaves none.
"""

from __future__ import annotations

import heapq
import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from trading.core.clock import EXCHANGE_TZ
from trading.core.errors import SafeMessageError
from trading.core.events import Event, TickEvent
from trading.core.interfaces import Clock, Journal, TimerHandle
from trading.core.types import BrokerName, InstrumentId

_BATCH = 1000
BATCH_WAIT = timedelta(milliseconds=100)
_SLOW_FLUSH_SECONDS = 0.05
_SLOW_FLUSH_WARNING_EVERY = timedelta(minutes=1)
_GAPS = "_gaps.jsonl"
_STOP = "_stop.jsonl"
_SOURCE = re.compile(r"[a-z][a-z0-9_-]{0,31}")  # it names a file; never starts with _
_TAIL = 65536  # far longer than any line

_TEXT = ("instrument_id", "source")
_TIMES = ("ts", "recv_ts")
_PRICES = ("price", "bid", "ask")
_COUNTS = ("volume_delta", "cumulative_volume", "bid_qty", "ask_qty", "open_interest")
_OPTIONAL = frozenset({"bid", "ask", "cumulative_volume", "bid_qty", "ask_qty", "open_interest"})
_KEYS = frozenset({"seq", "type", *_TEXT, *_TIMES, *_PRICES, *_COUNTS})

_log = logging.getLogger(__name__)


class JournalError(SafeMessageError):
    """The journal cannot be written or read. Names files and line numbers, never their content."""


class FileJournal(Journal):
    def __init__(
        self, folder: Path, clock: Clock, *, timer: Callable[[], float] = time.perf_counter
    ) -> None:
        self._elapsed = timer  # seconds, for durations only
        self._folder = folder
        self._clock = clock
        self._pending: list[tuple[Path, bytes]] = []  # never more than _BATCH
        self._timer: TimerHandle | None = None
        self._next_seq: dict[date, int] = {}  # one entry per day written to
        self.failed = False
        self.lost_records = 0
        self.skipped_lines = 0
        self.slow_flushes = 0
        self.slowest_flush_ms = 0
        self._warned_slow_at: datetime | None = None

    # --- Writing ----------------------------------------------------------------------------

    def append(self, event: Event) -> None:
        if not isinstance(event, TickEvent):
            raise TypeError("the journal takes ticks only")
        if self.failed:
            self.lost_records += 1
            return
        if not _SOURCE.fullmatch(event.source):
            raise JournalError("a tick's source cannot name a journal file")
        day = event.ts.astimezone(EXCHANGE_TZ).date()
        seq = self._next_seq.get(day)
        if seq is None:
            seq = 1 + self._last_seq(day)
        self._next_seq[day] = seq + 1
        path = self._folder / day.isoformat() / f"{event.source}.jsonl"
        self._pending.append((path, _line(seq, event)))
        if len(self._pending) >= _BATCH:
            self.flush()
        elif self._timer is None:
            self._timer = self._clock.call_at(
                self._clock.now() + BATCH_WAIT, self._on_timer, critical=True
            )

    def flush(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self.failed or not self._pending:
            return
        batch, self._pending = self._pending, []
        files: dict[Path, list[bytes]] = {}
        for path, line in batch:
            files.setdefault(path, []).append(line)
        started = self._elapsed()
        for path, lines in files.items():
            try:
                _write(path, b"".join(lines))
            except OSError as error:
                self.failed = True
                self.lost_records += len(batch)
                raise JournalError(f"cannot write {path.name}: {type(error).__name__}") from None
        self._timed(self._elapsed() - started)

    def _timed(self, seconds: float) -> None:
        took = round(seconds * 1000)
        self.slowest_flush_ms = max(self.slowest_flush_ms, took)
        if seconds > _SLOW_FLUSH_SECONDS:
            self.slow_flushes += 1
            now, last = self._clock.now(), self._warned_slow_at
            if last is None or now - last >= _SLOW_FLUSH_WARNING_EVERY:
                self._warned_slow_at = now
                _log.warning("a journal flush took %d ms", took)

    def _on_timer(self) -> None:
        self._timer = None
        self.flush()

    def _last_seq(self, day: date) -> int:
        """The day's highest seq. Cuts off half-written lines, ready for appending."""
        try:
            return max((_cut_half_line(path) for path in self._files(day)), default=0)
        except (OSError, JournalError) as error:
            self.failed = True  # once: not again for every tick
            if isinstance(error, JournalError):
                raise
            raise JournalError(f"cannot open the journal: {type(error).__name__}") from None

    # --- Reading ----------------------------------------------------------------------------

    def replay(self, day: date) -> Iterator[Event]:
        """The day's ticks in the order they arrived."""
        self.flush()
        streams = [self._records(path) for path in self._files(day)]
        for _, tick in heapq.merge(*streams, key=lambda record: record[0]):
            yield tick

    def _files(self, day: date) -> list[Path]:
        found = sorted((self._folder / day.isoformat()).glob("*.jsonl"))
        return [path for path in found if path.name not in (_GAPS, _STOP)]

    def _records(self, path: Path) -> Iterator[tuple[int, TickEvent]]:
        for number, line in self._lines(path):
            try:
                record = _decode(line)
                if record[1].source != path.stem:
                    raise ValueError
            except (ValueError, KeyError, TypeError, ArithmeticError):
                raise _damaged(path, number) from None
            yield record

    def _lines(self, path: Path) -> Iterator[tuple[int, bytes]]:
        """The complete lines of a file, numbered from 1."""
        with path.open("rb") as handle:
            for number, line in enumerate(handle, 1):
                if not line.endswith(b"\n"):
                    self.skipped_lines += 1
                    _log.warning("%s: a half-written last line was skipped", path.name)
                    return
                yield number, line

    # --- Times the process was down ---------------------------------------------------------

    def record_gap(self, start: datetime, end: datetime) -> None:
        """Written at once. Filed under the day of `end`, when the process came back."""
        self._note(end, _GAPS, {"from": _utc(start), "to": _utc(end)})

    def gaps(self, day: date) -> list[tuple[datetime, datetime]]:
        return [(a, b) for a, b in self._notes(day, _GAPS, ("from", "to"))]

    # --- Clean stops ------------------------------------------------------------------------

    def mark_clean_stop(self) -> None:
        """Flushes, then notes the time. For the end of a run that lost nothing."""
        self.flush()
        if self.failed:
            raise JournalError("the journal failed: the run cannot be marked as stopped cleanly")
        now = self._clock.now()
        self._note(now, _STOP, {"ts": _utc(now)})

    def clean_stop(self, day: date) -> datetime | None:
        """The latest clean stop of the day, or None."""
        return max((ts for (ts,) in self._notes(day, _STOP, ("ts",))), default=None)

    # --- Notes beside the ticks -------------------------------------------------------------

    def _note(self, filed_at: datetime, name: str, record: dict[str, str]) -> None:
        path = self._folder / filed_at.astimezone(EXCHANGE_TZ).date().isoformat() / name
        try:
            if path.exists():
                _cut_half_line(path, numbered=False)
            _write(path, json.dumps(record).encode() + b"\n")
        except OSError as error:
            raise JournalError(f"cannot write {path.name}: {type(error).__name__}") from None

    def _notes(
        self, day: date, name: str, keys: tuple[str, ...]
    ) -> Iterator[tuple[datetime, ...]]:
        path = self._folder / day.isoformat() / name
        if not path.exists():
            return
        for number, line in self._lines(path):
            try:
                record = json.loads(line)
                yield tuple(_time(record[key]) for key in keys)
            except (ValueError, KeyError, TypeError):
                raise _damaged(path, number) from None


def _damaged(path: Path, number: int) -> JournalError:
    return JournalError(f"{path.name} line {number} is not a journal record")


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _cut_half_line(path: Path, *, numbered: bool = True) -> int:
    """Remove a last line that has no newline. Return the seq of the last line, or 0."""
    with path.open("r+b") as handle:
        size = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, size - _TAIL))
        tail = handle.read()
        end = tail.rfind(b"\n") + 1
        if end == 0 and size > _TAIL:
            raise JournalError(f"{path.name} does not end in journal records")
        if end < len(tail):
            handle.truncate(size - len(tail) + end)
    if end == 0 or not numbered:
        return 0
    try:
        return _whole(json.loads(tail[:end].splitlines()[-1])["seq"])
    except (ValueError, KeyError, TypeError, IndexError):
        raise JournalError(f"the last line of {path.name} is not a journal record") from None


def _utc(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat()


def _time(text: Any) -> datetime:
    ts = datetime.fromisoformat(text)
    if ts.tzinfo is None:
        raise ValueError
    return ts.astimezone(EXCHANGE_TZ)


def _whole(value: Any) -> int:
    if type(value) is not int:
        raise TypeError
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError
    return value


def _line(seq: int, tick: TickEvent) -> bytes:
    record: dict[str, Any] = {"seq": seq, "type": "tick"}
    for name in (*_TEXT, *_COUNTS):
        record[name] = getattr(tick, name)
    for name in _TIMES:
        record[name] = _utc(getattr(tick, name))
    for name in _PRICES:
        price: Decimal | None = getattr(tick, name)
        record[name] = None if price is None else str(price)
    return json.dumps(record, separators=(",", ":")).encode() + b"\n"


def _decode(line: bytes) -> tuple[int, TickEvent]:
    record = json.loads(line)
    if not isinstance(record, dict) or record.keys() != _KEYS or record["type"] != "tick":
        raise ValueError

    def value(name: str) -> Any:
        found = record[name]
        if found is None and name not in _OPTIONAL:
            raise ValueError
        return found

    def count(name: str) -> int | None:
        found = value(name)
        return None if found is None else _whole(found)

    def price(name: str) -> Decimal | None:
        found = value(name)
        return None if found is None else Decimal(_text(found))

    traded = price("price")
    volume = count("volume_delta")
    assert traded is not None and volume is not None  # neither is optional
    tick = TickEvent(
        ts=_time(value("ts")),
        instrument_id=InstrumentId(_text(value("instrument_id"))),
        price=traded,
        volume_delta=volume,
        cumulative_volume=count("cumulative_volume"),
        bid=price("bid"),
        ask=price("ask"),
        bid_qty=count("bid_qty"),
        ask_qty=count("ask_qty"),
        open_interest=count("open_interest"),
        recv_ts=_time(value("recv_ts")),
        source=BrokerName(_text(value("source"))),
    )
    return _whole(record["seq"]), tick
