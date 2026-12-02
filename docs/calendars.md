# Calendars 🌴

Back to the [README](../README.md).

`devperf data calendar` reads the teammates' **free/busy** that your own Outlook for Mac client
already caches locally for the calendars you've added (format and caveats in
[outlook-calendar.md](outlook-calendar.md)). devperf requests nothing from Microsoft's servers
itself. Where an organization grants `Calendars.Read.Shared`, Microsoft Graph `getSchedule` would
be the alternative source ([#2](https://github.com/fredteumer/dev-performance/issues/2)). It stores times
and show-as only: no subjects, locations or attendees. Outlook only fetches calendars you've
added, in month windows around the dates you view, so add everyone's calendar and run it
regularly (the logs rotate). Re-running is safe: a newer fetch of a month replaces that month.
Where Outlook for Mac isn't installed (Linux, or a Mac without it) the default folder doesn't
exist, so it prints a ⚠️ and skips with exit 0, and the daily job carries on. A folder you chose
(`--logs` or `DEVPERF_OUTLOOK_LOGS`) that doesn't exist is still an error.
Your **own** calendar comes from Outlook's sync of it instead: every event from the date Outlook's sync starts at, including
ones made on your phone, with recurring meetings expanded a year ahead. So it needs no Scheduling
Assistant, and new OOO shows up on the next `devperf data calendar`.

Outlook redacts owners to an id it can't be reversed from, so each id is **linked once**. When
you add someone's calendar in Outlook, Outlook fetches it within seconds; `devperf data calendar`
pairs the two and records when each calendar was added. So the flow for a new teammate is: add
their calendar in Outlook, run `devperf data calendar`, then `devperf roster link-calendar HANDLE` (no id
needed: it links the most recently added unlinked calendar). `devperf roster calendars` lists every id
with when it was added, its Outlook working hours and the OOO days nearest today; pass an id to
link any other one. Blocks stay keyed by the id, so linking (or fixing a wrong link) takes effect
for all history straight away.

**Outside tools** can read the `v_calendar` view straight from the database (read-only): one row
per block with `handle, name, token, start_at, end_at` (UTC), `show_as` and `hours`, linked
calendars only. For example:
`sqlite3 -readonly -cmd "PRAGMA query_only=1" ~/.local/share/devperf/devperf.db "SELECT * FROM v_calendar WHERE handle = 'asmith' AND start_at >= date('now')"`.

**Working hours** are the denominator for everything below. Set them per person with
`devperf roster hours HANDLE SCHEDULE`: `09:30-18:30` means Mon–Fri, and days can differ, e.g.
`'mon-thu 08:00-17:00, fri 08:00-12:00'` (unlisted days are off). They're dated history
(`--from`, default the backfill start) and `--clear` drops the override. `devperf roster hours` alone
lists everyone's hours, hours per week and where they come from. Without a schedule, the person's
Outlook working hours apply, else `DEVPERF_WORK_HOURS` (Mon–Fri). Hours are a window and include lunch.

Each working day inside a fetched month becomes a `calendar_days` row: those working hours in
`DEVPERF_WORK_TZ`, with OOO, meeting (busy) and tentative hours inside them. Overlaps count once: OOO
beats busy beats tentative, and tentative counts as free. OOO outside working hours (say a
Friday afternoon for someone who works Friday mornings) doesn't count. The `m_calendar` view adds
`free_h` = work − OOO − meeting per day.

**Focus time** (`focus_h`) is the free time that comes in unbroken blocks of 2 hours or more
(`DEVPERF_FOCUS_MIN_H`): a day with free 8–10 and 11–12:59 has 2h of focus, not 3h59. Busy and OOO
break a block. Tentative doesn't (it counts as free), and neither does working elsewhere: it's
still working time, and an all-day "WFH" marker would otherwise wipe out the day. Blocks stop at
the working-hours edge, so free time from 7:00 to 9:00 for someone who starts at 8 is a 1h block.
Each day is derived on its own, so the evening and next morning never join up. Focus is derived
on import, so after changing `DEVPERF_FOCUS_MIN_H` run `devperf data calendar` again (days from
before migration 0016 show no focus until then).

Calendar OOO lowers 🌴 availability in the rank, weighted by hours: availability = (scheduled −
out) / scheduled hours, so 3 OOO hours of a 9h day count the same in any week. Days with no
calendar data count as fully available, so link everyone.
`devperf report calendar` shows the split per person (with focus hours) and work units per 40
free hours, and `devperf report person` adds it as a 🌴 line.

`devperf data export-calendar HANDLE` writes one person's imported blocks for the next 90 days
(`--from`, `--days`) as CSV, or `--format ics` to import into another calendar (events titled by
show-as, never subjects). It warns about days no fetched window covers. Run `devperf data calendar`
first so it's current.
