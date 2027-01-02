"""Clear the kill switch and a kept reduce-only (cards P5-2 and P5-3, decision 116).

Run it with the run stopped: a running engine does not read the switch again. It prints the record,
asks for a typed confirmation, and keeps who cleared it and why in the same database.

    python -m trading.tools.clear_kill_switch --db PATH --mode paper --by NAME --reason TEXT

`--run-id` names the run whose switch it is, where a database keeps one for each run, as a
backtest's does.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from trading.core.clock import EXCHANGE_TZ, RealClock
from trading.core.interfaces import Clock
from trading.core.types import Mode
from trading.storage.sqlite import SqliteFillStore, StorageError

_log = logging.getLogger(__name__)

CONFIRMATION = "CLEAR"
_MOST = 500  # characters of a name or a reason


class Terminal(Protocol):
    def interactive(self) -> bool: ...

    def show(self, line: str) -> None: ...

    def ask(self, prompt: str) -> str: ...


class ConsoleTerminal:
    def interactive(self) -> bool:
        return sys.stdin.isatty()

    def show(self, line: str) -> None:
        print(line, flush=True)

    def ask(self, prompt: str) -> str:
        return input(prompt)


def _text(value: str) -> str:
    text = value.strip()
    if not text or len(text) > _MOST:
        raise argparse.ArgumentTypeError(f"must have 1 to {_MOST} characters")
    return text


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Clear the kill switch. Stop the run first.")
    parser.add_argument("--db", type=Path, required=True, help="the run's fill database")
    parser.add_argument("--mode", type=Mode, choices=tuple(Mode), required=True)
    parser.add_argument("--run-id", help="the run, in a database that keeps a switch for each")
    parser.add_argument("--by", type=_text, required=True, help="who clears it")
    parser.add_argument("--reason", type=_text, required=True, help="why")
    return parser


def run(argv: Sequence[str], *, terminal: Terminal, clock: Clock) -> int:
    """0 when cleared, 1 when left as it was, 2 when it cannot be done."""
    try:
        args = _parser().parse_args(argv)
    except SystemExit as stop:
        return 0 if stop.code == 0 else 2
    if not args.db.is_file():
        terminal.show("error: there is no database at that path")
        return 2
    per_run = args.run_id is not None
    store = SqliteFillStore(args.db, args.mode, args.run_id or "", per_run=per_run)
    of = f"mode {args.mode.value}" + (f", run {args.run_id}" if per_run else "")
    try:
        record = store.kill_record()
        reduce_only = store.reduce_only_reason()
        if record is None and reduce_only is None:
            terminal.show(f"the kill switch is off for {of}; nothing changed")
            return 1
        if record is not None:
            on_since = record.ts.astimezone(EXCHANGE_TZ)
            terminal.show(f"the kill switch is on for {of}")
            terminal.show(f"  since: {on_since:%Y-%m-%d %H:%M:%S} IST")
            terminal.show(f"  triggered by: {record.triggered_by}")
            terminal.show(f"  reason: {record.reason}")
        if reduce_only is not None:
            terminal.show(f"only orders that reduce pass for {of}")
            terminal.show(f"  reason: {reduce_only}")
        terminal.show("Check the positions and open orders first. The run must be stopped.")
        if not terminal.interactive():
            terminal.show("error: the confirmation has to be typed in a terminal")
            return 2
        if terminal.ask(f"type {CONFIRMATION} to clear it: ") != CONFIRMATION:
            terminal.show("not cleared")
            return 1
        if not store.clear_kill_recorded(args.by, args.reason, clock.now()):
            terminal.show("the kill switch was already off; nothing changed")
            return 1
    except StorageError as error:
        terminal.show(f"error: {error}")
        return 2
    _log.warning("kill switch cleared by %s", args.by)
    terminal.show("cleared")
    return 0


def main() -> int:
    async def go() -> int:
        clock = RealClock(
            asyncio.get_running_loop(),
            report=lambda source, error, at: _log.error("a timer failed", exc_info=error),
            faulted=lambda: False,
            on_reporter_failed=lambda: None,
        )
        return run(sys.argv[1:], terminal=ConsoleTerminal(), clock=clock)

    try:
        return asyncio.run(go())
    except (KeyboardInterrupt, EOFError) as error:
        print(f"error: {type(error).__name__}; not cleared")
        return 2


if __name__ == "__main__":
    sys.exit(main())
