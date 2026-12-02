-- 🗄️ 0016 — 🌴 focus time: free working hours that come in unbroken blocks of at least
-- DEVPERF_FOCUS_MIN_H (2h). Busy and OOO break a block; tentative and working elsewhere don't.
-- Derived by `ingest.calendar.rebuild_days`; NULL on days derived before this migration until
-- the next `devperf data calendar` re-derives them.
ALTER TABLE calendar_days ADD COLUMN focus_h REAL;
