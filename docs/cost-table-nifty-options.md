# Cost table for NIFTY options at Zerodha: research, 2 January 2027

Status: **the row from 2026-04-01 is checked against two contract notes (April and October 2026); the rows
before that, including March 2026, are from circulars and public pages only.** For card P5-4. Nothing here is a broker API
fact; it is a table of charges. The March 2026 row itself is from the NSE circular: no note is dated in
March. Exercise STT (an option bought and exercised) has not been checked against any note.

Scope: NSE index options (NIFTY), bought or sold through Zerodha, 1 January 2021 onward.
BSE (SENSEX) options are left out: there is no SENSEX option data yet, and the sources disagree
on the current BSE rate (0.0325% and 0.0355% both appear).

## The table (each row applies from its date until the next row)

Rates are a percentage of the premium value traded (price x units), unless stated.

| From | Exchange transaction charge, both sides | STT, sell side | Source |
|---|---|---|---|
| 2021-01-01 | 0.053% | 0.05% | Zerodha bulletin, 3 April 2023 (old values); NSE circular NSE/FA/56129 of 24 March 2023 (existing rate 53 per lakh) |
| 2023-04-01 | 0.05% (see note 1) | 0.0625% | Zerodha bulletin, 3 April 2023 |
| 2024-10-01 | 0.03503% | 0.1% | Zerodha bulletins, 28 September and 1 October 2024; NSE and BSE circulars of 27 September 2024 |
| 2026-03-01 | 0.03553% | 0.1% | NSE circular NSE/FA/73061 (transaction charge Rs 3,552 plus IPFT Rs 1 per crore); Zerodha charges page |
| 2026-04-01 | 0.03553% | 0.15% | Finance Act changes in Budget 2026-27; NSE circular FATAX73524; Zerodha bulletin 1 April 2026 |

Charges that did not change in the period (each to be confirmed for the early years, note 3):

| Charge | Rule | Source |
|---|---|---|
| Brokerage | Flat Rs 20 per executed order, each side. Also applies to an option that expires, is exercised or is assigned. | zerodha.com/charges |
| SEBI turnover fee | Rs 10 per crore of premium value, each side | zerodha.com/charges; NSE page on SEBI turnover fees |
| Stamp duty | 0.003% of premium value, buy side only | zerodha.com/charges; NSE page on levies |
| GST | 18% on brokerage + SEBI fee + exchange transaction charge | zerodha.com/charges |
| STT on an option bought and exercised (an in-the-money expiry) | 0.125% of intrinsic value to 2026-03-31, 0.15% from 2026-04-01; charged on the buyer | Zerodha bulletin 1 April 2026; NSE circular FATAX73524 |
| IPFT | Included in the exchange transaction charge since the March 2026 circular; Zerodha's pages still list a tiny separate figure (Rs 0.01 per crore). Ignore it. | Zerodha support page on transaction charges |
| Clearing charges | None listed for Zerodha options | zerodha.com/charges |

## Checked against the owner's contract notes

Two contract notes, both after 1 April 2026. Only the totals were used; no client details are
kept here.

| Date | What it showed | Result |
|---|---|---|
| Undated day, April 2026 or later (about Rs 3.0 lakh turnover, 67 orders) | Brokerage 1,340; exchange charge 106.31; STT 223; SEBI 0.30; stamp 5; GST 260.39 | Brokerage, STT 0.15%, stamp duty, SEBI fee and GST all match the table. The exchange charge fits 0.03553% and 0.03503% alike. |
| 2026-10-05 (two buys: 200 x 10.50 and 65 x 16.00, buy value Rs 3,140, no sells) | Brokerage 40; exchange charge 1.12; GST 7.40; no STT; SEBI and stamp round to 0 | Exchange charge: 0.03553% gives 1.12, 0.03503% gives 1.10. **0.03553% is confirmed.** GST 18% of (40 + 1.12) = 7.40 matches. No STT on a buy is confirmed. |

So the row **2026-04-01** is verified. The row **2026-03-01** is not: it has the same exchange charge,
but its STT (0.1%) rests on the circular, because no note is dated in March. Brokerage, SEBI fee, stamp
duty and GST are verified for 2026. The rows before March 2026 are still from circulars only.

Rounding seen on the notes: STT and stamp duty are rounded to whole rupees; the exchange charge,
SEBI fee and GST to paise.

## What a round trip costs (made-up price, for scale)

One lot of 65 units bought and sold at Rs 100 premium (Rs 6,500 each side):

| Period | Total charges | Per unit |
|---|---|---|
| 2021-01 to 2023-03 | Rs 58.79 | 0.90 points |
| 2023-04 to 2024-09 | Rs 59.14 | 0.91 points |
| 2024-10 to 2026-02 | Rs 59.28 | 0.91 points |
| 2026-04 onward | Rs 62.61 | 0.96 points |

Flat brokerage (Rs 40 for the two orders, plus GST on it) is about two thirds of it, so **charges
are nearly the same in every year and depend little on the premium**. Slippage is the larger
unknown: one premium point (one rupee on the option's price per unit) each side is 2 points a round trip, twice the charges.

## Notes and what is not verified

1. **Exchange charge, April 2023 to September 2024.** Zerodha's bulletin of 3 April 2023 says
   0.05%; its bulletin of 1 October 2024 calls the old value 0.0495%. The date of that change was
   not found. Use 0.05% for the whole period: it is the higher, so it errs against the strategy,
   and the difference is Rs 0.5 per lakh of premium.
2. **March 2026.** The 0.03553% figure matches Zerodha's current pages and a summary of the NSE
   circular. The NSE PDF itself was not read in full.
3. **Early years.** The flat Rs 20 brokerage, the Rs 10 per crore SEBI fee and the 0.003% stamp duty
   are from current pages. That they held since 2021 is assumed, not checked. Each is a small
   part of the total.
4. **Rounding.** Checked on two contract notes: STT and stamp duty are rounded to whole rupees, the other
   lines to paise. A note adds up the day's trades before it rounds, so the simulator's per-fill
   rounding can differ from a note by about a rupee.
5. **Another broker or account type** (the NRI account pays Rs 50 per order) is not covered.
6. **Rates after this date** (January 2027) were not searched beyond the pages fetched today.

## For the P5-4 cost file

A versioned file of the rows above, each with its `from` date and source, and a refusal for a date
before the first row. Every rate as a string, not a float. The version label carries the date of
this research.
