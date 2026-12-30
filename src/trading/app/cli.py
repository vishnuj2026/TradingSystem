"""Command line: `python -m trading --config <file>`.

Exit code 0: the run finished or was stopped. 1: it failed or was killed. 2: it did not start.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from trading.app.engine import RunStatus, build_engine
from trading.core.config import load_config
from trading.core.errors import SafeMessageError
from trading.core.log_setup import configure_logging

_log = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="trading")
    parser.add_argument("--config", type=Path, required=True, help="run configuration file")
    parser.add_argument(
        "--confirm-live",
        action="store_true",
        help="required, with a live config, to start live trading",
    )
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        engine = build_engine(config, confirm_live=args.confirm_live)
    except SafeMessageError as error:
        print(f"cannot start: {error}", file=sys.stderr)
        return 2

    configure_logging(
        run_id=engine.run_id, mode=config.mode, clock=engine.clock, log_file=engine.log_file
    )
    try:
        engine.start()
    except Exception:
        _log.critical("the run failed", exc_info=True)
    _log.info("run ended", extra={"status": engine.status})
    return 0 if engine.status in (RunStatus.FINISHED, RunStatus.STOPPED) else 1
