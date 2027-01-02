# P5-4: Simulated broker

Status: **draft approved by the owner, 2 January 2027** (decision 113). Nothing is built.
Needs: P5-1, and **the cost table**: the architect researches it with dates and sources, and this
card waits for it (decision 113). Nothing about rates, slippage or margin is guessed.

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
- Slippage per instrument class, from config; prices rounded to the tick against the order.
- Costs from a versioned table: brokerage, STT, exchange charges, GST, stamp duty, each with the
  date from which it applies and its source. A date the table does not cover is a refusal.
- Rejects: no bar or quote, freeze quantity exceeded, not enough margin, and a client tag longer
  than 20 characters or with anything but letters and digits (decision 113).
- Slippage is run as a grid of values, and every value's result is reported (decision 113).
- Signed positions: a sell may open a short (decision 106). The refusal of short strategies in a
  bar replay is the backtest runner's (P5-8), not here.
- Expiry: an open position at its expiry's close is settled and counted.
- Money is Decimal. No randomness and no clock but the injected one.

Acceptance tests (made-up bars):
- The fill table row by row, both sides, at delay 0 and 1.
- A missing minute, and an order still open at the close.
- Costs match a hand-worked trade; a date before the table refuses.
- Margin and freeze rejections.
- Two runs give the same fills.

Unverified: **every rate in the cost table**, the slippage values, freeze quantities, the margin
model, and the exchange's final settlement price. None is guessed: the tests use made-up values.

Human review: the fill rules and the cost table, since they decide what every result means.

Open, for the owner:
1. **The cost table's rates** with their dates and sources. Gate A needs them checked against
   current charges.
2. The slippage grid's values, per instrument class.
3. Margin: proposed for v1, premium plus costs against a config capital for a buy; no model for a
   short, and the report says margin was not checked for it.
4. Settlement at expiry: proposed, intrinsic value from the stored spot at the close, counted and
   labelled. The exchange's rule is not verified.
5. Bars of a contract resolved during the day: the replay delivers a new subscription only from
   the next day (decision 80). See card P5-8.

Done when: pytest, ruff and mypy are clean, and the summary lists anything needing human review.
