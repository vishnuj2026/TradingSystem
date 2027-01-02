# P5-4: Simulated broker

Status: **draft approved by the owner, 2 January 2027** (decision 113). **Built as a draft (46ce035), approved as a draft with changes.**
Needs: P5-1, and the cost table: `docs/cost-table-nifty-options.md` (decision 115). Nothing
about rates, slippage or margin is guessed.

Goal: fill orders as pessimistically as the data allows, with costs, and the same way every run.

Read first: CLAUDE.md; docs/design-spec.md 5.12 and 8; interfaces.py (Broker, MarketDataView);
decisions 80, 88, 99, 104 and 106; card P5-8 (the fill table, which this card carries out).

Files to create or change: src/trading/execution/brokers/simulated.py, brokers/costs.py,
config/costs.yaml, core/config.py, app/engine.py, tests/test_simulated_broker.py,
tests/test_costs.py.

Do not change: contract files.

Requirements:
- The `Broker` interface, answering with BrokerOrderAck, OrderUpdate and FillEvent.
- Fills as the table of card P5-8 (decision 88): never on the signal bar; MARKET at the next 1m
  open with slippage; LIMIT on trade-through; STOP refused; `fill_delay_bars`; unfilled at the
  session close is cancelled.
- Slippage per instrument class, from config, in **premium points** (points of the option's price,
  not of the index; decision 116); prices rounded to the tick against the order.
- **Costs** (decision 115): `config/costs.yaml`, made from `docs/cost-table-nifty-options.md`.
  One row per date, each with its from-date, its source and whether it is verified; rates are
  strings. A date before the first row is a refusal. Rows from 2026-03-01 are verified against
  two contract notes (April and October 2026; the March 2026 row itself rests on the NSE circular
  only); earlier rows are from circulars only and stay labelled unverified.
  Brokerage, STT, exchange charge, SEBI fee, GST, stamp duty. STT and stamp duty are rounded to
  whole rupees, the other lines to paise, as on the contract notes.
- Rejects: no bar or quote, freeze quantity exceeded, not enough margin, and a client tag longer
  than 20 characters or with anything but letters and digits (decision 113).
- Slippage is run as a grid, 0.5, 1 and 2 premium points per side, and every value's result is
  reported (decisions 113, 115 and 116). The values are assumptions, and are labelled so.
- **Lot size** (decision 115): an M5 backtest trades a fixed 65 units a lot for every expiry,
  labelled a research assumption, unless the owner decides otherwise.
- Signed positions: a sell may open a short (decision 106). The refusal of short strategies in a
  bar replay is the backtest runner's (P5-8), not here.
- Expiry: an open position at its expiry's close is settled and counted.
- Money is Decimal. No randomness and no clock but the injected one.
- **An entry waits only so long for a fill** (decision 114): a config value, proposed 2 minutes,
  counted from the end of the signal bar on the injected clock. Beyond it the order is cancelled
  and counted as a skipped entry. Exits are not affected. The value is chosen at P5-8.

## Settlement at expiry is not a fill (decision 114)

A settlement may be at price 0, and the book refuses a fill at a price that is not above zero.
That refusal stays. Settlement has its own path:

- A **settle step**, run after the close of the contract's expiry day: working orders of the
  contract are cancelled first, then the portfolio is told to settle it: instrument id, price,
  fees and time. A price of zero is taken; a negative one is refused.
- It closes every holding of the contract, for every strategy and broker: realised PnL is
  (price - average) x signed units, less the fees. A contract that nothing holds changes nothing.
- It is **not a FillEvent**: there is no order, no `on_fill` and no event contract change. A
  strategy sees it as a position that is gone.
- It is stored as its own record, with the scope of the fills (card P5-5), and a restart applies
  fills and settlements in time order. Settling twice changes nothing.
- The composition root runs it in a backtest. In paper and live the broker settles, and
  reconciliation, which has its own card, brings that in.
- **Price** (decision 115): intrinsic value from the stored spot. It approximates the exchange's
  closing value, and the report says so.
- **Charges** (decision 115): an option bought and exercised (intrinsic value above zero) pays STT
  on its intrinsic value, 0.125% to 2026-03-31 and 0.15% from 2026-04-01, and brokerage. GST
  applies to the brokerage. A short holding pays no exercise STT. The cost table says brokerage
  also applies to an option that only expires, so a settlement at 0 pays it too.
- The report counts and labels settlements (card P5-6).

This adds to the files: portfolio/positions.py, portfolio/pnl.py, storage/sqlite.py,
tests/test_portfolio.py, tests/test_storage.py.

Acceptance tests (made-up bars):
- The fill table row by row, both sides, at delay 0 and 1.
- A missing minute, and an order still open at the close.
- Costs match a hand-worked trade; a date before the table refuses.
- Margin and freeze rejections.
- Two runs give the same fills.
- An entry with no fill within the wait is cancelled and counted; one filled at its last minute
  is not; an exit still waits.
- A settlement at 0 and above 0 closes long and short holdings with the hand-worked PnL; a
  negative price is refused; a restart gives the same result; settling twice changes nothing.

Unverified: **the rates before 2026-03-01**, the slippage values, freeze quantities, the margin
model, and the exchange's final settlement price. None is guessed: the tests use made-up values.

Human review: the fill rules, the settle step and the cost table, since they decide what every result means.

Open, for the owner:
1. (Answered by decision 115: the cost table.)
2. (Answered by decisions 115 and 116: slippage 0.5, 1 and 2 premium points.)
3. Margin: proposed for v1, premium plus costs against a config capital for a buy; no model for a
   short, and the report says margin was not checked for it.
4. (Answered by decision 115: intrinsic value from the stored spot.)
5. Bars of a contract resolved during the day: the replay delivers a new subscription only from
   the next day (decision 80). See card P5-8.

## As built (draft)

Choices made in building, each open to change at review:

- The signal bar ends at the intent's `ts`. The first bar that can fill starts at or after that,
  and not before the minute the order was placed in.
- One fill an order, for the whole quantity: there is no volume model.
- A LIMIT order fills at the limit, or at the open if better, with no slippage. STOP and
  STOP_LIMIT are refused.
- Only NSE index options are accepted (exchange NFO): the cost table covers nothing else.
- Freeze quantity (units per underlying) and capital are config values the owner supplies. Margin
  is checked at placement for the opening part of a buy only; a short is not checked.
- Costs are rounded fill by fill. A contract note rounds a day's total, so the two can differ by a
  rupee or so. Exercise STT has not been checked against a note.
- The settle step fails the run if the held contract has no spot bar of its expiry day, as when a
  run is restarted after that day. A spot bar before the close is used, with a warning.
- A run that ends before the close of the expiry day settles nothing.
- The broker nets a contract across strategies and the portfolio does not, so with two strategies
  on opposite sides of one contract their settlement fees can differ. v1 runs one.
- Not built: replacing slippage by a quoted spread (a bar's last bid and ask are those at its end,
  which the next open does not have, and the stored data has none).
- Nothing turns a ResolvedOrder into an order yet (P5-2, P5-3). The slippage grid is run by P5-8,
  which also has to subscribe a contract's bars before an order, or it is refused for no price.
- The fills database has schema 103 (the settlement table). A database of schema 102 is refused;
  nothing has placed an order, so none holds real fills.

Done when: pytest, ruff and mypy are clean, and the summary lists anything needing human review.
