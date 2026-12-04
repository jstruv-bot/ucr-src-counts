# ucr-src-counts

Scheduled public collector for UCR Student Recreation Center (SRC) live facility
headcounts from UCR's public GoBoard widget (`recreation.ucr.edu/live-counts`).

- Collects every 15 minutes via GitHub Actions: each run loops for ~5.5 hours, then
  starts the next run itself (GitHub's cron is only a watchdog, since it skips ticks).
- Appends to `counts_snapshots.jsonl` only when counts or timestamps change.
- Contains **only** public facility headcounts and capacities — no user or account data.
