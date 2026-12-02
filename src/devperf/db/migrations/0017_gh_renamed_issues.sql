-- 📋 Renaming a GitHub repo used to store its issues again under the new name (`gh:<name>#<n>`
-- keys), leaving a duplicate row per issue for every old name. Repo renames are now carried
-- over (repos.follow_rename); this cleans up what earlier pulls left behind.

-- GitHub work items whose key doesn't spell their repo's current name.
CREATE TEMP TABLE _stale AS
SELECT w.id, w.repo_id, w.number, w.fetched_at,
       substr(w.key, 4, instr(w.key, '#') - 4) AS old_name,
       r.full_name AS new_name,
       'gh:' || r.full_name || '#' || w.number AS new_key
FROM work_items w JOIN repos r ON r.id = w.repo_id
WHERE w.source = 'gh' AND w.key != 'gh:' || r.full_name || '#' || w.number;

-- Old names that point at one repo and aren't any repo's current name.
CREATE TEMP TABLE _renamed AS
SELECT old_name, MIN(new_name) AS new_name
FROM _stale
WHERE old_name NOT IN (SELECT full_name FROM repos WHERE source = 'gh')
GROUP BY old_name
HAVING COUNT(DISTINCT repo_id) = 1;

-- 🔀 PR → issue links written under an old name follow it (a link already stored under the
-- new name wins).
UPDATE OR IGNORE pr_links
SET target_key = 'gh:'
    || (SELECT n.new_name FROM _renamed n
        WHERE n.old_name = substr(pr_links.target_key, 4, instr(pr_links.target_key, '#') - 4))
    || substr(target_key, instr(target_key, '#'))
WHERE target_key LIKE 'gh:%#%'
  AND substr(target_key, 4, instr(target_key, '#') - 4) IN (SELECT old_name FROM _renamed);
DELETE FROM pr_links
WHERE target_key LIKE 'gh:%#%'
  AND substr(target_key, 4, instr(target_key, '#') - 4) IN (SELECT old_name FROM _renamed);

-- ⏱️ Watermarks follow too (a mark already set under the new name wins); GitHub marks whose
-- name is no repo's any more are dropped.
INSERT OR IGNORE INTO watermarks (source, scope, entity, value, updated_at)
SELECT w.source, n.new_name, w.entity, w.value, w.updated_at
FROM watermarks w JOIN _renamed n ON n.old_name = w.scope
WHERE w.source = 'gh';
DELETE FROM watermarks
WHERE source = 'gh' AND scope NOT IN (SELECT full_name FROM repos WHERE source = 'gh');

-- 📋 A stale row whose issue is also stored under the current name is a duplicate.
DELETE FROM work_items
WHERE id IN (SELECT s.id FROM _stale s JOIN work_items c ON c.source = 'gh' AND c.key = s.new_key);
-- Of the stale rows left for one issue, keep the most recently fetched…
DELETE FROM work_items
WHERE id IN (
    SELECT s.id FROM _stale s
    WHERE EXISTS (
        SELECT 1 FROM _stale t
        WHERE t.repo_id = s.repo_id AND t.number = s.number
          AND (t.fetched_at > s.fetched_at OR (t.fetched_at = s.fetched_at AND t.id > s.id))
    )
);
-- …and key it by the current name.
UPDATE work_items
SET key = (SELECT s.new_key FROM _stale s WHERE s.id = work_items.id)
WHERE id IN (SELECT id FROM _stale);

-- One row per GitHub issue from here on.
CREATE UNIQUE INDEX ux_work_items_gh_issue ON work_items(repo_id, number) WHERE source = 'gh';

DROP TABLE _stale;
DROP TABLE _renamed;
