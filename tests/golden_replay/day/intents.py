"""The intents of the made-up day, worked out without the strategy (card P4-2).

Reads the expected features of the 5m index series and applies the strategy's rules by hand, with
a flat book: nothing fills, so there are entries only. This module must not import
trading.features or trading.strategies.

    .venv\\Scripts\\python.exe -m tests.golden_replay.day.intents
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, time
from pathlib import Path

from tests.golden_replay.day import features, generate, reference

TIMEFRAME = "5m"
CUTOFF = time(13, 30)  # early, so that the day has a flip past it
BARS_AFTER_GAP = 2
COLUMNS = ("end_ts", "intent_id", "side", "lots")


def expected_intents(rows: Iterable[reference.Row]) -> list[reference.Row]:
    """From the expected features, as `features.expected_features` gives them."""
    out: list[reference.Row] = []
    for row in sorted(rows, key=lambda r: r[:3]):
        named = dict(zip(features.COLUMNS, row, strict=True))
        if (named["instrument_id"], named["timeframe"]) != (generate.SPOT, TIMEFRAME):
            continue
        end = datetime.fromisoformat(named["end_ts"])
        if (
            named["ready"][-1] != "1"  # the supertrend's digit
            or named["flipped"] != "1"
            or end.time() > CUTOFF
            or int(named["bars_since_gap"]) < BARS_AFTER_GAP
        ):
            continue
        option = "CE" if named["trend"] == "1" else "PE"
        intent_id = (
            f"trend|{end.astimezone(UTC).isoformat()}|entry|"
            f"BUY,NIFTY,OPT,{option},weekly_nearest,atm:0"
        )
        out.append((named["end_ts"], intent_id, "BUY", "1"))
    return out


def intents_csv(rows: Iterable[reference.Row]) -> bytes:
    lines = [reference.MADE_UP, ",".join(COLUMNS)]
    # An intent id holds commas, so it is quoted.
    lines += [f'{end},"{intent_id}",{side},{lots}' for end, intent_id, side, lots in rows]
    return ("\n".join(lines) + "\n").encode("ascii")


def expected_csv(folder: Path) -> bytes:
    text = (folder / "expected_features.csv").read_text(encoding="ascii")
    rows = [tuple(line.split(",")) for line in text.splitlines()[2:]]  # no field has a comma
    return intents_csv(expected_intents(rows))


def main() -> None:
    folder = Path(__file__).parent
    (folder / "expected_intents.csv").write_bytes(expected_csv(folder))


if __name__ == "__main__":
    main()
