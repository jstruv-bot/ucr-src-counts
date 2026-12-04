#!/usr/bin/env python3
"""Collect UCR SRC GoBoard snapshots locally and aggregate busy-hours baselines.

Runs quietly from Task Scheduler (or manually via `just counts-collect`) to build
a local JSONL dataset in data/counts_snapshots.jsonl without touching the Android
app's battery or network footprint.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone, tzinfo
import json
from pathlib import Path
import re
import sys
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

GOBOARD_URL = (
    "https://goboardapi.azurewebsites.net/api/FacilityCount/GetCountsByAccount"
    "?AccountAPIKey=593db611-499b-418e-8082-7263a32860d5"
)


class _UsPacificTz(tzinfo):
    """Pure-stdlib America/Los_Angeles fallback when Windows lacks tzdata."""

    def _is_dst(self, dt: datetime) -> bool:
        y = dt.year
        # 2nd Sunday in March at 02:00 local standard time
        mar1 = datetime(y, 3, 1)
        dst_start = mar1 + timedelta(days=(6 - mar1.weekday()) % 7 + 7, hours=2)
        # 1st Sunday in November at 01:00 standard time (02:00 wall clock)
        nov1 = datetime(y, 11, 1)
        dst_end = nov1 + timedelta(days=(6 - nov1.weekday()) % 7, hours=1)
        naive = dt.replace(tzinfo=None)
        return dst_start <= naive < dst_end

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(hours=-8)
        return timedelta(hours=-7 if self._is_dst(dt) else -8)

    def dst(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(0)
        return timedelta(hours=1 if self._is_dst(dt) else 0)

    def tzname(self, dt: datetime | None) -> str:
        if dt is None:
            return "PST"
        return "PDT" if self._is_dst(dt) else "PST"


def _load_pacific_tz() -> tzinfo:
    try:
        return ZoneInfo("America/Los_Angeles")
    except ZoneInfoNotFoundError:
        return _UsPacificTz()


PACIFIC = _load_pacific_tz()
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_FILE = REPO_ROOT / "data" / "counts_snapshots.jsonl"
DEFAULT_LOG_FILE = REPO_ROOT / "data" / "collector.log"

OVERVIEW_CATEGORIES = ("Weights", "Cardio", "Climbing", "Pool")
POOL_PATTERN = re.compile(r"\b(pool|spa)\b", re.IGNORECASE)
POOL_SURROUNDS_PATTERN = re.compile(r"\b(deck|lawn|grass)\b", re.IGNORECASE)
WEIGHTS_PATTERN = re.compile(
    r"\b(weight room|power training|functional training|jungle gym|boxing rig)\b",
    re.IGNORECASE,
)
CARDIO_PATTERN = re.compile(
    r"\b(cardio|treadmills?|stair\w*|ellipticals?|bikes?)\b",
    re.IGNORECASE,
)
CLIMBING_PATTERN = re.compile(r"\bthe rock\b", re.IGNORECASE)

MAX_AGE_FOR_RECORDING = timedelta(hours=12)
MAX_FUTURE_SKEW = timedelta(hours=1)


def parse_timestamp(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            return dt.astimezone(PACIFIC).replace(tzinfo=None)
        return dt
    except ValueError:
        return None


def category_for(name: str) -> str | None:
    if POOL_PATTERN.search(name) and not POOL_SURROUNDS_PATTERN.search(name):
        return "Pool"
    if WEIGHTS_PATTERN.search(name):
        return "Weights"
    if CARDIO_PATTERN.search(name):
        return "Cardio"
    if CLIMBING_PATTERN.search(name):
        return "Climbing"
    return None


def parse_areas(raw_items: list[dict]) -> list[dict]:
    areas = []
    for obj in raw_items:
        if not isinstance(obj, dict):
            continue
        name = (obj.get("LocationName") or "").strip()
        if not name:
            continue
        facility = (obj.get("FacilityName") or "").strip()
        count = max(0, int(obj.get("LastCount") or 0))
        capacity = max(0, int(obj.get("TotalCapacity") or 0))
        closed = bool(obj.get("IsClosed", False))
        updated_raw = (obj.get("LastUpdatedDateAndTime") or "").strip()
        areas.append(
            {
                "f": facility,
                "n": name,
                "c": count,
                "cap": capacity,
                "u": updated_raw,
                "x": closed,
            }
        )
    return areas


def overview_categories(areas: list[dict]) -> list[dict]:
    grouped: dict[str, list[dict]] = {cat: [] for cat in OVERVIEW_CATEGORIES}
    for a in areas:
        cat = category_for(a["n"])
        if cat is not None:
            grouped[cat].append(a)

    # Match LiveCounts.kt: pool counted once, from the freshest facility listing (Aquatics on tie).
    pool = grouped["Pool"]
    if pool:
        by_fac: dict[str, list[dict]] = defaultdict(list)
        for a in pool:
            by_fac[a["f"]].append(a)

        def fac_key(item: tuple[str, list[dict]]) -> tuple[datetime, bool]:
            fac, items = item
            times = [t for t in (parse_timestamp(x["u"]) for x in items) if t is not None]
            newest = max(times) if times else datetime.min
            return (newest, fac.lower() == "aquatics")

        best_fac = max(by_fac.items(), key=fac_key)[0]
        grouped["Pool"] = [a for a in pool if a["f"] == best_fac]

    out = []
    for cat in OVERVIEW_CATEGORIES:
        items = grouped[cat]
        if not items:
            continue
        open_items = [a for a in items if not a["x"]]
        if not open_items:
            out.append({"name": cat, "count": 0, "capacity": 0, "closed": True, "updatedAt": None})
            continue
        total_count = sum(a["c"] for a in open_items)
        total_cap = sum(a["cap"] for a in open_items)
        times = [t for t in (parse_timestamp(a["u"]) for a in open_items) if t is not None]
        newest = max(times) if times else None
        pct = 0 if total_cap <= 0 else max(0, min(100, round(total_count * 100.0 / total_cap)))
        out.append(
            {
                "name": cat,
                "count": total_count,
                "capacity": total_cap,
                "percent": pct,
                "closed": False,
                "updatedAt": newest,
            }
        )
    return out


def last_snapshot_areas(data_file: Path) -> list[dict] | None:
    if not data_file.exists():
        return None
    last_line = ""
    with data_file.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if stripped:
                last_line = stripped
    if not last_line:
        return None
    try:
        return json.loads(last_line).get("areas")
    except json.JSONDecodeError:
        return None


def append_log(log_file: Path, message: str) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(PACIFIC).isoformat(timespec="seconds")
    line = f"[{ts}] {message}\n"
    if log_file.exists() and log_file.stat().st_size > 256_000:
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]
        log_file.write_text("\n".join(lines) + "\n" + line, encoding="utf-8")
    else:
        with log_file.open("a", encoding="utf-8") as f:
            f.write(line)


def collect_once(data_file: Path, log_file: Path) -> int:
    req = urllib.request.Request(
        GOBOARD_URL,
        headers={"Accept": "application/json", "User-Agent": "bingus-barcode-collector/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status < 200 or resp.status >= 300:
                append_log(log_file, f"ERROR HTTP {resp.status}")
                return 1
            raw = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        append_log(log_file, f"ERROR {type(exc).__name__}: {exc}")
        return 1

    if not isinstance(raw, list) or not raw:
        append_log(log_file, "SKIP empty response")
        return 0

    areas = parse_areas(raw)
    if not areas:
        append_log(log_file, "SKIP no parsed areas")
        return 0

    prev = last_snapshot_areas(data_file)
    if prev == areas:
        append_log(log_file, f"UNCHANGED ({len(areas)} areas)")
        return 0

    data_file.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "fetchedAt": datetime.now(PACIFIC).isoformat(timespec="seconds"),
        "areas": areas,
    }
    with data_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, separators=(",", ":")) + "\n")

    cats = overview_categories(areas)
    parts = []
    for c in cats:
        val = "closed" if c["closed"] else f"{c['count']}/{c['capacity']}"
        parts.append(f"{c['name']}={val}")
    append_log(log_file, f"SAVED ({len(areas)} areas) {', '.join(parts)}")
    return 0


def summarize_snapshots(data_file: Path) -> dict:
    # Deduplicate to one latest reading per (category, Pacific date, hour), matching CountsHistory.kt.
    slots: dict[tuple[str, str, int], tuple[datetime, int]] = {}
    snapshots = 0
    first_fetch = None
    last_fetch = None

    if data_file.exists():
        with data_file.open("r", encoding="utf-8") as f:
            for line in f:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    rec = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                snapshots += 1
                fetched_raw = rec.get("fetchedAt")
                fetched_dt = parse_timestamp(fetched_raw)
                if fetched_dt is None:
                    continue
                if first_fetch is None or fetched_dt < first_fetch:
                    first_fetch = fetched_dt
                if last_fetch is None or fetched_dt > last_fetch:
                    last_fetch = fetched_dt

                for cat in overview_categories(rec.get("areas") or []):
                    if cat["closed"] or cat["capacity"] <= 0:
                        continue
                    ts = cat["updatedAt"] or fetched_dt
                    age = fetched_dt - ts
                    if age > MAX_AGE_FOR_RECORDING or age < -MAX_FUTURE_SKEW:
                        continue
                    key = (cat["name"], ts.date().isoformat(), ts.hour)
                    prev = slots.get(key)
                    if prev is None or ts >= prev[0]:
                        slots[key] = (ts, cat["percent"])

    by_cat_day_hour: dict[str, dict[str, dict[int, list[int]]]] = {
        c: defaultdict(lambda: defaultdict(list)) for c in OVERVIEW_CATEGORIES
    }
    by_cat_all_hour: dict[str, dict[int, list[int]]] = {
        c: defaultdict(list) for c in OVERVIEW_CATEGORIES
    }
    dates_by_cat: dict[str, set[str]] = {c: set() for c in OVERVIEW_CATEGORIES}

    for (cat, date_str, hour), (_ts, pct) in slots.items():
        dow = str(datetime.fromisoformat(date_str).isoweekday())  # 1=Mon..7=Sun
        by_cat_day_hour[cat][dow][hour].append(pct)
        by_cat_all_hour[cat][hour].append(pct)
        dates_by_cat[cat].add(date_str)

    categories_out = {}
    for cat in OVERVIEW_CATEGORIES:
        days_map = {}
        for dow, hours_map in sorted(by_cat_day_hour[cat].items()):
            days_map[dow] = {
                str(h): {
                    "avgPercent": round(sum(vals) / len(vals)),
                    "days": len(vals),
                }
                for h, vals in sorted(hours_map.items())
            }
        all_map = {
            str(h): {
                "avgPercent": round(sum(vals) / len(vals)),
                "days": len(vals),
            }
            for h, vals in sorted(by_cat_all_hour[cat].items())
        }
        categories_out[cat] = {
            "totalDays": len(dates_by_cat[cat]),
            "allDays": all_map,
            "byDayOfWeek": days_map,
        }

    return {
        "generatedAt": datetime.now(PACIFIC).isoformat(timespec="seconds"),
        "snapshots": snapshots,
        "firstFetchedAt": first_fetch.isoformat(timespec="seconds") if first_fetch else None,
        "lastFetchedAt": last_fetch.isoformat(timespec="seconds") if last_fetch else None,
        "categories": categories_out,
    }


def print_stats(data_file: Path) -> None:
    summary = summarize_snapshots(data_file)
    print(f"Dataset: {data_file}")
    print(f"Snapshots: {summary['snapshots']}")
    if summary["firstFetchedAt"]:
        print(f"Span: {summary['firstFetchedAt']} .. {summary['lastFetchedAt']}")
    for cat in OVERVIEW_CATEGORIES:
        info = summary["categories"][cat]
        hours_covered = len(info["allDays"])
        days_covered = len(info["byDayOfWeek"])
        print(
            f"  {cat:<9} totalDays={info['totalDays']}  "
            f"weekdaysWithData={days_covered}/7  hoursCovered={hours_covered}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect and summarize UCR SRC GoBoard counts.")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_FILE, help="JSONL snapshot path")
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG_FILE, help="Collector log path")
    parser.add_argument("--stats", action="store_true", help="Print dataset collection stats")
    parser.add_argument("--export", type=Path, help="Export aggregated baseline JSON to path")
    args = parser.parse_args(argv)

    if args.stats:
        print_stats(args.data)
        return 0
    if args.export is not None:
        summary = summarize_snapshots(args.data)
        args.export.parent.mkdir(parents=True, exist_ok=True)
        args.export.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(f"Exported baseline to {args.export} ({summary['snapshots']} snapshots)")
        return 0
    return collect_once(args.data, args.log)


if __name__ == "__main__":
    raise SystemExit(main())
