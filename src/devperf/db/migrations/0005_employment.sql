-- 🗄️ 0005 — 👥 employment type (fte · contractor · intern) as part of the dated role history,
-- so a contractor → FTE conversion closes one period and opens the next like a promotion.

ALTER TABLE person_role ADD COLUMN employment TEXT;
