#!/bin/sh
# 🧪 Smoke-test a release binary away from the checkout: help, version, completion, doctor,
# and a database (bundled migrations + views) in a throwaway home.
#   scripts/smoke-binary.sh dist/devperf     (expects the checkout's pyproject.toml version)
set -eu

bin=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
repo=$(cd "$(dirname "$0")/.." && pwd)
want=$(sed -n 's/^version = "\(.*\)"$/\1/p' "$repo/pyproject.toml" | head -1)
migrations=$(ls "$repo"/src/devperf/db/migrations/*.sql | wc -l | tr -d ' ')
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"  # nothing from the checkout is reachable from here

# HOME and XDG point into tmp, so nothing touches the real home or its config.toml; every
# DEVPERF_* setting from the caller is dropped (tests/test_install.py keeps this list complete).
run() {
  env -u DEVPERF_HOME -u DEVPERF_CONFIG -u DEVPERF_DB -u DEVPERF_RAW_DIR -u DEVPERF_ROSTER \
    -u DEVPERF_REPOS_FILE -u DEVPERF_NOTES -u DEVPERF_OUTLOOK_LOGS -u DEVPERF_GH_ORG \
    -u DEVPERF_ADO_ORG_URL -u DEVPERF_BACKFILL_SINCE -u DEVPERF_TRACKING_START \
    -u DEVPERF_DORMANT_DAYS -u DEVPERF_SCORE_SPREAD -u DEVPERF_RATE_PRIOR_N \
    -u DEVPERF_MIN_AVAILABILITY -u DEVPERF_WORK_HOURS -u DEVPERF_WORK_TZ -u DEVPERF_FOCUS_MIN_H \
    -u DEVPERF_VERBOSE -u DEVPERF_ONBOARD_SKIPPED \
    HOME="$tmp" XDG_DATA_HOME="$tmp/xdg" COLUMNS=300 "$@"
}
fail() { echo "❌ $*" >&2; exit 1; }

version=$(run "$bin" --version) || fail "devperf --version failed"
case "$version" in "devperf "*) ;; *) fail "devperf --version printed: $version" ;; esac
[ "$version" = "devperf $want" ] || fail "binary is $version, pyproject.toml says $want"
echo "✅ $version"

run "$bin" -h > help.txt || fail "devperf -h failed"
grep -q "setup" help.txt && grep -q "report" help.txt || fail "devperf -h lists no drawers"
echo "✅ devperf -h"

run "$bin" setup completion --shell zsh > _devperf || fail "devperf setup completion failed"
head -1 _devperf | grep -q "^#compdef devperf" || fail "completion script has no #compdef line"
run "$bin" setup completion --shell bash > devperf.bash || fail "devperf setup completion --shell bash failed"
bash -n devperf.bash || fail "the bash completion script isn't valid bash"
echo "✅ devperf setup completion (zsh, bash)"

# doctor exits 1 when gh/az aren't logged in; it must still run and print its rows.
run "$bin" setup doctor > doctor.txt || true
grep -q "release binary" doctor.txt || fail "setup doctor didn't recognise the binary"
grep "data home" doctor.txt | grep -q "$tmp/xdg/devperf" ||
  fail "data home isn't \$XDG_DATA_HOME/devperf: $(grep 'data home' doctor.txt)"
echo "✅ devperf setup doctor (data home falls back to \$XDG_DATA_HOME/devperf)"

# What install.sh runs after installing. --warn exits 0 whatever is missing, so only a crash (a
# packaging regression install.sh's fallback would hide) fails here.
run "$bin" setup deps --warn --release > deps.txt 2>&1 || { cat deps.txt; fail "devperf setup deps crashed"; }
grep -q "🔧 " deps.txt || { cat deps.txt; fail "devperf setup deps printed no summary"; }
echo "✅ devperf setup deps (the dependency list is bundled)"

run env DEVPERF_HOME="$tmp/home" "$bin" db init > init.txt 2>&1 ||
  { cat init.txt; fail "devperf db init failed"; }
applied=$(grep -c "applied" init.txt || true)
[ "$applied" = "$migrations" ] || { cat init.txt; fail "applied $applied of $migrations migrations"; }
[ -f "$tmp/home/devperf.db" ] || fail "no database at \$DEVPERF_HOME/devperf.db"
# The report reads the m_* views; an empty roster is "no data", a missing view is a traceback.
run env DEVPERF_HOME="$tmp/home" "$bin" report contributions > report.txt 2>&1 || true
grep -q "no data for those filters" report.txt || { cat report.txt; fail "views missing"; }
echo "✅ devperf db init: $applied migrations and the metric views, from inside the binary"
