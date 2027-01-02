# The golden replay day

Everything here is made up. No file holds broker or exchange data, and the prices, the option
expiry and the strikes are invented. The date, 4 January 2027, is a normal session in the calendar.

- `generate.py` writes `ticks.csv` from a fixed seed, and `expected_bars.csv` from `reference.py`.
- `reference.py` works the bars out on its own, without `trading.hub`.
- `features.py` writes `expected_features.csv` from those bars and `tests/features_reference.py`,
  without the feature library or engine: `... -m tests.golden_replay.day.features`.
- `intents.py` writes `expected_intents.csv` from those features, applying the strategy's rules
  without the strategy: `... -m tests.golden_replay.day.intents`.
- `../test_day.py` replays `ticks.csv` through the engine and compares.

Regenerate from the repository root:

    .venv\Scripts\python.exe -m tests.golden_replay.day.generate

A changed `expected_bars.csv`, `expected_features.csv` or `expected_intents.csv` means the bars,
feature values or intents of a known day changed. Say why in the commit.

Four instruments: NIFTY spot and three options. The awkward cases:

| Case | When | Expected |
|---|---|---|
| Quiet minute | 11:00 | No 1m bar for any instrument |
| Late tick | stamped 10:58:30, arrives 11:00:30 | Counted, in no bar |
| Tick on a boundary | 10:15:00.000 | Opens the 10:15 bar |
| Tick inside the grace | stamped 10:29:59.8, arrives 10:30:00.3 | In the 10:29 bar |
| Outside the session | 09:07, 09:08, 15:30:00, 15:40 | In no bar |
