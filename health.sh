#!/usr/bin/env bash
# Usage: health.sh [extra problem text]
# Opens (or keeps) one "Collector alert" issue assigned to the repo owner while the
# collector is unhealthy, and closes it once it recovers. Needs GH_TOKEN with issues: write.
set -u
TITLE="Collector alert: SRC counts collection needs attention"
OWNER="${GITHUB_REPOSITORY%%/*}"
problems=()
[ -n "${1:-}" ] && problems+=("$1")

recent=$(tail -n 8 collector.log 2>/dev/null)
if [ "$(printf '%s\n' "$recent" | grep -c 'ERROR\|SKIP')" -ge 8 ]; then
  problems+=("The last 8 collection attempts (2 hours) all failed. Latest log lines:"$'\n```\n'"$recent"$'\n```')
fi

last=$(tail -n 1 counts_snapshots.jsonl 2>/dev/null | python3 -c 'import json,sys; print(json.loads(sys.stdin.read())["fetchedAt"])' 2>/dev/null)
if [ -n "$last" ]; then
  age_days=$(( ( $(date +%s) - $(date -d "$last" +%s) ) / 86400 ))
  if [ "$age_days" -ge 7 ]; then
    problems+=("No new snapshot for $age_days days (last: $last). Fine if the SRC is closed (e.g. winter break); otherwise UCR may have changed or stopped updating the GoBoard feed.")
  fi
fi

open=$(gh issue list --repo "$GITHUB_REPOSITORY" --state open --limit 50 --json number,title \
  --jq "[.[] | select(.title == \"$TITLE\")][0].number // empty")
run_url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"

if [ ${#problems[@]} -gt 0 ]; then
  if [ -z "$open" ]; then
    body="@$OWNER the SRC counts collector reported a problem ($run_url):"
    for p in "${problems[@]}"; do body+=$'\n\n- '"$p"; done
    body+=$'\n\nThis issue closes itself when collection recovers.'
    gh issue create --repo "$GITHUB_REPOSITORY" --title "$TITLE" --assignee "$OWNER" --body "$body" >/dev/null
    echo "health: opened alert issue"
  fi
  exit 1
elif [ -n "$open" ]; then
  gh issue close "$open" --repo "$GITHUB_REPOSITORY" --comment "Recovered: collection is healthy again ($run_url)." >/dev/null
  echo "health: closed alert issue #$open"
fi
exit 0
