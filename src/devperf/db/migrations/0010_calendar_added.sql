-- 🗄️ 0010 — 🌴 when you added each calendar in Outlook (AddSharedCalendarBySmtp, paired with the
-- GetSchedule fetches that follow it), so `devperf roster link-calendar HANDLE` can pick the newest one.
ALTER TABLE calendar_owners ADD COLUMN added_at TEXT;
