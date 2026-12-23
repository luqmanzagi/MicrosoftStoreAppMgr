"""Summarize per-app test durations from terminal logs.

Reads an app-list JSON, matches each itemID to the latest completed
results/logs/terminal log, and prints start/stop times plus duration
statistics (total, mean, median, Q1, Q3, shortest, longest).
"""

import argparse
import json
import re
import statistics
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_LIST_DIR = ROOT / "app_list"
RESULTS_DIR = ROOT / "results"
LOG_DIR = RESULTS_DIR / "logs" / "terminal"
DEFAULT_JSON = "apps_40_random.json"

STARTED_RE = re.compile(
    r"=== guest_runner started: (\d{1,2}/\d{1,2}/\d{4} \d{1,2}:\d{2}:\d{2}) ==="
)
LABEL_RE = re.compile(r"\[([A-Za-z0-9]+)\]\s*$")
TRANSCRIPT_START_RE = re.compile(r"^Start time:\s*(\d{14})\s*$", re.MULTILINE)
TRANSCRIPT_END_RE = re.compile(r"^End time:\s*(\d{14})\s*$", re.MULTILINE)


def resolve_json(name):
    path = Path(name)
    if path.is_file():
        return path.resolve()
    candidate = APP_LIST_DIR / path.name
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(f"JSON not found: {name}")


def load_apps(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError(f"JSON does not contain an app list: {path}")
    apps = []
    for item in data:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("itemID") or "").strip()
        if not item_id:
            continue
        apps.append({
            "itemName": str(item.get("itemName") or "").strip(),
            "itemID": item_id,
        })
    return apps


def parse_started(text):
    match = STARTED_RE.search(text)
    if not match:
        return None
    return datetime.strptime(match.group(1), "%m/%d/%Y %H:%M:%S")


def parse_transcript_time(text, pattern):
    match = pattern.search(text)
    if not match:
        return None
    return datetime.strptime(match.group(1), "%Y%m%d%H%M%S")


def log_item_id(text):
    for line in text.splitlines():
        match = LABEL_RE.search(line.strip())
        if match:
            return match.group(1)
    return None


def read_text(path):
    return path.read_text(encoding="utf-8", errors="replace")


def collect_runs():
    runs = {}
    if not LOG_DIR.is_dir():
        return runs
    for log_path in LOG_DIR.glob("*.log"):
        if log_path.name.endswith(".transcript.log"):
            continue
        text = read_text(log_path)
        item_id = log_item_id(text)
        if not item_id or "=== Completed ===" not in text:
            continue
        start = parse_started(text)
        transcript_path = log_path.with_name(log_path.stem + ".transcript.log")
        stop = None
        if transcript_path.is_file():
            transcript = read_text(transcript_path)
            if start is None:
                start = parse_transcript_time(transcript, TRANSCRIPT_START_RE)
            stop = parse_transcript_time(transcript, TRANSCRIPT_END_RE)
        if start is None:
            start = datetime.strptime(log_path.stem, "%Y-%m-%d_%H-%M-%S")
        if stop is None:
            stop = datetime.fromtimestamp(log_path.stat().st_mtime)
        if stop < start:
            continue
        previous = runs.get(item_id)
        if previous is None or start > previous["start"]:
            runs[item_id] = {
                "start": start,
                "stop": stop,
                "duration": (stop - start).total_seconds(),
                "log": log_path.name,
            }
    return runs


def format_duration(seconds):
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d} ({seconds:.1f}s)"


def format_time(value):
    return value.strftime("%Y-%m-%d %H:%M:%S")


def app_ref(row):
    return {
        "itemName": row["itemName"],
        "itemID": row["itemID"],
    }


def json_path_for(json_path):
    return RESULTS_DIR / f"duration_{json_path.name}"


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Summarize test durations from terminal logs for apps in a JSON list."
    )
    parser.add_argument(
        "json_file",
        nargs="?",
        default=DEFAULT_JSON,
        help="JSON file in app_list, or a path to a JSON file (default: apps_40_random.json)",
    )
    parser.add_argument(
        "--print",
        dest="save_json",
        action="store_true",
        help="also save the result as JSON in the results folder",
    )
    args = parser.parse_args(argv)

    try:
        json_path = resolve_json(args.json_file)
        apps = load_apps(json_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    runs = collect_runs()
    matched = []
    missing = []
    for app in apps:
        run = runs.get(app["itemID"])
        if run is None:
            missing.append(app)
            continue
        matched.append({**app, **run})

    if not matched:
        print("No completed terminal logs found for apps in this JSON.", file=sys.stderr)
        return 1

    matched.sort(key=lambda row: row["start"])
    first = matched[0]
    last = max(matched, key=lambda row: row["stop"])
    durations = [row["duration"] for row in matched]
    shortest = min(matched, key=lambda row: row["duration"])
    longest = max(matched, key=lambda row: row["duration"])
    q1, median, q3 = statistics.quantiles(durations, n=4) if len(durations) >= 2 else (
        durations[0], durations[0], durations[0]
    )

    print(f"JSON: {json_path}")
    print(f"Apps matched: {len(matched)}/{len(apps)}")
    print(
        f"Start time (first application): {format_time(first['start'])}  "
        f"{first['itemName']} [{first['itemID']}]"
    )
    print(
        f"Stop time (last application):  {format_time(last['stop'])}  "
        f"{last['itemName']} [{last['itemID']}]"
    )
    print(f"Total duration: {format_duration(sum(durations))}")
    print(f"Mean:           {format_duration(statistics.mean(durations))}")
    print(f"Median:         {format_duration(median)}")
    print(f"Q1:             {format_duration(q1)}")
    print(f"Q3:             {format_duration(q3)}")
    print(
        f"Shortest:       {format_duration(shortest['duration'])}  "
        f"{shortest['itemName']} [{shortest['itemID']}]"
    )
    print(
        f"Longest:        {format_duration(longest['duration'])}  "
        f"{longest['itemName']} [{longest['itemID']}]"
    )
    if missing:
        print("Missing logs:")
        for app in missing:
            print(f"  {app['itemName']} [{app['itemID']}]")

    if args.save_json:
        payload = {
            "json": str(json_path),
            "apps_matched": len(matched),
            "apps_total": len(apps),
            "start_time": format_time(first["start"]),
            "first_application": app_ref(first),
            "stop_time": format_time(last["stop"]),
            "last_application": app_ref(last),
            "total_seconds": sum(durations),
            "mean_seconds": statistics.mean(durations),
            "median_seconds": median,
            "q1_seconds": q1,
            "q3_seconds": q3,
            "shortest": {**app_ref(shortest), "duration_seconds": shortest["duration"]},
            "longest": {**app_ref(longest), "duration_seconds": longest["duration"]},
            "missing": [app_ref(app) for app in missing],
        }
        out = json_path_for(json_path)
        write_json(out, payload)
        print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
