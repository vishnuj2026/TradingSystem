# Calendar data

This folder holds the official holiday, session and expiry data.

**Only part of this data has been checked.** The files cover 2021-01-01 to 2027-12-31.

| File | Checked by the owner |
|---|---|
| `sessions-NSE.yaml` | 2027 against the circulars, 30 December 2026. 2021 to 2026 against 1-minute index history, 1 January 2027 (not against the circulars). The 2026 holidays, the 2024-01-22 holiday and the 2021 to 2023 Muhurat sessions confirmed, 2 January 2027 (circulars not read). |
| `expiry-NIFTY.yaml` | 2027 only, 30 December 2026. 2021 to 2026 not checked. |
| `sessions-BSE.yaml` | 2021 to 2026 sessions against 1-minute SENSEX history, 2 January 2027. The holidays are copied from NSE; nothing is checked against BSE notices. |
| `expiry-SENSEX.yaml` | No. It starts on 2025-09-01; earlier dates raise an error. |

The regular session hours (09:15-15:30) are an owner choice of 30 December 2026 in every year, not
taken from a circular.

## To do

- [x] Add NSE sessions and NIFTY expiry rules for 2021 to 2026.
- [ ] Owner: check 2021 to 2026 for NSE and NIFTY against the circulars.
- [ ] Check BSE separately, against BSE's own notices, for every year. Check the SENSEX expiry
      rule too.
- [ ] Check the regular session hours.
- [x] Add the NSE and BSE special sessions of 2021 to 2026.
- [ ] Add the 2027 Muhurat session (timings not announced). Until then the calendar treats it as
      closed.
- [x] Owner: confirmed the 2026 NSE holidays, the 2024-01-22 holiday and the 2021 to 2023 Muhurat
      sessions (2021-11-04, 2022-10-24, 2023-11-12), 2 January 2027. Circulars not read.
- [ ] Cross-check the weekend special sessions against the option data: any weekend date with
      rows that has no session here is a missed special session.
- [ ] Add SENSEX expiry history (rules before 2025-09-01).

Never invent, guess or copy from memory a holiday, a session time or an expiry rule. Take each
one from an official NSE or BSE circular and have a second person check it. Test data is FAKE,
is kept in `tests/fixtures/calendars/`, and must never be copied here.

Every `*.yaml` or `*.yml` file directly in the folder is loaded (subfolders are not). Values in
`<>` below are placeholders.

## Provenance keys (optional, either kind of file)

```yaml
status: draft_awaiting_owner_check   # remove or change only once the owner has checked the file
prepared: <YYYY-MM-DD>
sources: ["<circular or page>"]
notes: ["<anything the reader must know>"]
```

They change no calculation. The loaded calendar reports them as `provenance`.

## Sessions: one file per exchange

```yaml
# Source: <circular number and date>
kind: sessions
version: "<any label; change it on every edit>"
exchange: <NSE or BSE>
covers: {from: <YYYY-MM-DD>, to: <YYYY-MM-DD>}
weekend: [saturday, sunday]
regular: {open: "<HH:MM>", close: "<HH:MM>"}   # IST, quoted
holidays:                                       # required; write [] if there are none
  - <YYYY-MM-DD>
special_sessions:                               # optional; weekends allowed
  - {date: <YYYY-MM-DD>, kind: <regular, muhurat or dr_drill>, open: "<HH:MM>", close: "<HH:MM>"}
  - {date: <YYYY-MM-DD>, kind: <kind>, open: "<HH:MM>", close: "<HH:MM>",
     pause: {from: "<HH:MM>", to: "<HH:MM>"}}     # optional; two windows of trading
```

A special session on a day replaces the regular hours, even on a holiday or weekend. There is one
entry per date, and `kind` is required. A `pause` lies inside `open` and `close`: nothing trades from
its `from` up to its `to`, and bars align to each window's own open. Normal days are `regular` and
have no pause. Sessions cannot cross midnight. A day outside `covers` is an error, never a normal day.

## Expiry rules: one file per underlying

```yaml
# Source: <circular number and date>
kind: expiry_rules
version: "<label>"
underlying: <name>
exchange: <NSE or BSE>          # this is the underlying to exchange mapping
rules:                          # ascending; each applies from effective_from
  - {effective_from: <YYYY-MM-DD>, weekly: <weekday>, monthly: <weekday>}
```

- `weekly`: every such weekday. `monthly`: the last such weekday of the month. Either may be
  left out, not both.
- A rule applies to expiry dates on or after `effective_from`, judged before the holiday shift.
  A change to `monthly` must take effect on the first of a month.
- An expiry that falls on a listed holiday, or on a day with no session, moves to the previous
  day that has a session and is not a listed holiday.
- One-off changes to a single expiry cannot be written yet. Ask for the format to be extended.
