# Calendar data

This folder holds the official holiday, session and expiry data.

**The 2027 files here are drafts that the owner has not checked**
(`status: draft_awaiting_owner_check`). Do not rely on them for trading. They cover 2027 only, so
any other date is an error.

## To do

- [ ] Owner: check every 2027 holiday and both expiry rules against the circulars, including the
      BSE notice and the August 2025 expiry circulars, which have not been read directly.
- [ ] Check the regular session hours (09:15-15:30). They are an owner choice of 30 December 2026,
      not taken from a circular.
- [ ] Add the Muhurat session of 29 October 2027 to both sessions files when its timings are
      announced. Until then the calendar treats that day as closed.
- [ ] Add the earlier expiry rules and holiday years needed for 2021 to 2026 (data audit, Phase 1).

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
  - {date: <YYYY-MM-DD>, open: "<HH:MM>", close: "<HH:MM>"}
```

A special session on a day replaces the regular hours, even on a holiday or weekend. Sessions
cannot cross midnight. A day outside `covers` is an error, never a normal day.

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
