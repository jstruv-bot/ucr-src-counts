# ucr-src-counts

Scheduled public collector for UCR Student Recreation Center (SRC) live facility
headcounts from UCR's public GoBoard widget (`recreation.ucr.edu/live-counts`).

- Runs every 30 minutes across SRC operating hours (Pacific time) via GitHub Actions.
- Appends to `counts_snapshots.jsonl` only when counts or timestamps change.
- Contains **only** public facility headcounts and capacities — no user or account data.
