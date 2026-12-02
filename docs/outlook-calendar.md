# Outlook calendar cache (free/busy) 🌴

When you add a colleague's calendar in **new Outlook for Mac**, Outlook fetches their free/busy
with your own sign-in, at the permission they already share with you, and keeps a copy in its
local service logs. `devperf data calendar` reads that local copy. devperf itself requests nothing
from Microsoft's servers, holds no Microsoft token, and only ever sees calendars you've added in
Outlook. It keeps times and show-as, never subjects, locations or attendees.

Where an organization grants an app the `Calendars.Read.Shared` permission, Microsoft Graph
`getSchedule` is the alternative: no Outlook client, no linking calendars to people by hand, any OS
and any date range ([#2](https://github.com/fredteumer/dev-performance/issues/2), not built yet).

The rest of this page is the format reference. Findings come from controlled tests (Nov 2026).
This isn't a documented Microsoft format, so re-verify after Outlook updates.

## Where it lives

```
~/Library/Group Containers/UBF8T346G9.Office/Outlook/Outlook 15 Profiles/Main Identity/Osa/
  OutlookServiceApiLogs_<YYYY-MM-DD-HH>_<id>/       one folder per Outlook launch
    osa{<launch ts>}_<seq>_dc03_<channel>.<Command>.<requestId>.<req|res>.xmlgz
```

- Each service call is a **gzipped XML pair** (`req` + `res`) sharing `<requestId>`. `<seq>` orders
  calls within a folder.
- Free/busy comes from `GetSchedule` (`sync.` or `fetch.` channel). Related commands:
  `AddSharedCalendarBySmtp` (calendar added) and `GetCalendarInfo` (calendar list).
- Older folders stay for at least a week. Retention isn't verified, so import regularly.
- Reading the folder needs macOS permission for the calling app: Full Disk Access, or "access data
  from other apps". Over SSH it worked without extra grants.
- Not used: `HxStore.hxd` (proprietary binary cache) and legacy `Outlook.sqlite` (no calendar rows).

## When Outlook fetches

Adding or viewing someone's calendar makes Outlook call `GetSchedule` in **one-month windows**
around the viewed date. One add fetched Jul 2026 → Oct 2027 (16 calls). Earlier months probably need
navigating back in the calendar (untested). Only calendars you've added show up.

## Format

Request (one attendee per call):

```xml
<GetSchedule>
  <StartTime>2026-11-01T00:00:00.000Z</StartTime>
  <EndTime>2026-12-01T00:00:00.000Z</EndTime>
  <ShouldReturnFWHView>0</ShouldReturnFWHView>
  <Attendees>pii:XXXXXXXXXXXXXXXX</Attendees>
  <ShouldReturnDetailedView>1</ShouldReturnDetailedView>
</GetSchedule>
```

Response (`<StatusCode>Success</StatusCode>` in the envelope):

```xml
<GetSchedule><FreeBusyResponses>
  <MergedFreeBusy />
  <SmtpAddress>pii:XXXXXXXXXXXXXXXX;ud</SmtpAddress>   <!-- owner id -->
  <CalendarEvents>
    <StartTime>2026-11-19T19:00:00.000Z</StartTime>     <!-- UTC -->
    <EndTime>2026-11-19T22:00:00.000Z</EndTime>
    <TimeZone>pii:XXXXXXXXXXXXXXXX</TimeZone>
    <EventLocation /><EventSubject />                  <!-- empty at free/busy permission -->
    <BusyType>Oof (3)</BusyType>
  </CalendarEvents>
  …
</FreeBusyResponses></GetSchedule>
```

- `BusyType` is one of `Free (0)` · `Tentative (1)` · `Busy (2)` · `Oof (3)`. The Exchange enum also
  has `WorkingElsewhere (4)`, not seen yet.
- All-day blocks run from local midnight to midnight (e.g. `05:00Z` → `05:00Z` in EST) and can
  span several days.
- Blocks **overlap**: a busy block can run into an OOO one. Union the time with a precedence
  (OOO > Busy > Tentative > Free) before summing hours.
- Subjects and locations were empty on all 571 events seen. Store only times and `BusyType`
  anyway.
- A response for a month **replaces** what we know for that owner and window, which covers events
  that were deleted or moved.

## Owner ids (`pii:` tokens)

- In its logs, Outlook redacts emails, names and time zones to `pii:<16 hex>`. Addresses get a
  `;ud` suffix.
- **Stable:** the same address gives the same token across log folders and Outlook restarts.
- **Not reproducible:** it isn't a plain MD5/SHA hash of the email, and is probably salted per
  install. A token can't be computed from a roster email.
- **Per field:** a person's `AddSharedCalendarBySmtp` token differs from their `GetSchedule`
  token. Only the `<SmtpAddress>` token in a `GetSchedule` response identifies a calendar.
- So each token is **linked to a person once, by naming them**. Which token belongs to the
  calendar you just added can be worked out from timing: each successful
  `AddSharedCalendarBySmtp` response (its `ReceiveTime`) is followed within ~5 s by 16–20
  `GetSchedule` fetches of the added person's token. `devperf data calendar` takes the token fetched
  most in the 20 s after each add and stores it as `calendar_owners.added_at`; then
  `devperf roster link-calendar HANDLE` links the newest unlinked one. Tokens only ever looked up
  for meetings (never added) have no add time. One of the tokens is your own calendar.

## Your own calendar (`SyncAppointmentHeader`) 🗓️

Outlook keeps **your own** calendar current with a delta sync on the `sync` channel.
`devperf data calendar` reads it, so your calendar doesn't depend on the Scheduling Assistant and
includes events created on any device.

- Request: `<Username>pii:<your token>;ud</Username>` (the same token as your `GetSchedule`
  calendar) and `SyncAppointmentHeader/StartTime` (a fixed date). There's no end date: everything
  from that start on is synced. Most calls carry a `DeltaToken`; a few without one are full
  re-syncs, paged with `SkipToken`.
- Response: `SyncAppointmentHeader` holds `AppointmentHeader` items that are new or changed, and
  `DeletedAppointmentId` (an `ImmId`) for each deleted or declined item.
- `AppointmentHeader/ViewItem`: `ImmId`, `StartTime`/`EndTime` (UTC), `StartTimeZoneId` (Windows
  name, e.g. `W. Europe Standard Time`), `IsAllDay`, `FreeBusyStatus` (same values as `BusyType`),
  `IsCancelled`, `CalendarItemType` (`Single (0)` / `RecurringMaster (3)`), and `Pattern` for a
  series. `Title`, `Location`, `BodyPreview` and the organizer are `pii:` redacted; we don't read them.
- All-day items are floating dates sent as midnight `Z` (`2026-11-26T00:00Z` → `2026-11-28T00:00Z`
  is Nov 26–27 local).
- `Pattern`: `PatternType` (`Daily (0)`, `Weekly (1)`, `AbsoluteMonthly (2)`, `RelativeMonthly (3)`),
  `StartDate`/`EndDate` (local dates), `Interval`, `NumberOfOccurrences`, `FirstDayOfWeek`,
  `WeekIndex` (1–4, 5 = last) and `DaysOfWeek` as a **bitmask**: Sunday 1, Monday 2, Tuesday 4,
  Wednesday 8, Thursday 16, Friday 32, Saturday 64 (`20 (20)` = Tue + Thu, `62` = Mon–Fri).
- Per series, next to `ViewItem`:
  - `ExceptionalOccurrenceOriginalStartDates_Substrate`: UTC start of each occurrence that was
    changed. The series pattern no longer produces it.
  - `CancelledOccurrenceStartDates_Substrate`: UTC start of each cancelled occurrence.
  - `ExceptionalOccurrence`: the changed occurrence's new times, show-as and `IsCancelled`. Its
    `ImmId` embeds the **original date** as .NET ticks in hex chars 12–28
    (`…08DF48F4B7A28000…` → 2026-11-23).
  - ⚠️ A newer version of a series lists every exception's original start but only re-sends the
    `ExceptionalOccurrence` bodies that changed. Keep earlier bodies (by original date) while
    their date is still listed, or moved occurrences disappear.

`calendar_events` keeps the newest version of each item (and deletions). `ingest.calendar.rebuild_synced`
expands it into `calendar_blocks` from `sync_since` to a year ahead, replacing any `GetSchedule`
blocks for that calendar. Checked against `GetSchedule` for Nov 13 – Dec 4: every difference was
a change made after that fetch (moved, cancelled, deleted or new meetings).
