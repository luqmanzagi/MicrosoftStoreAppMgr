"""Report the Start app and launch score for each app in a JSON list.

Reads an app-list JSON, matches each itemID to the latest completed
results/logs/terminal log, and prints the application name, the launched
Start app (or shortcut), and the match score. Prints a table by default;
--print also writes results/launch_<json stem>.csv.
"""

import argparse
import csv
import json
import re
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
START_APP_RE = re.compile(
    r"Launching Start app '([^']*)'(?: \[[^\]]+\])?(?: \(score (\d+)\))?"
)
SHORTCUT_RE = re.compile(r"Launching shortcut '([^']*)'(?: \(score (\d+)\))?")
APPX_RE = re.compile(r"Launching Appx AppID \[([^\]]+)\]")
EXE_RE = re.compile(r"Launching executable (.+)$")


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


def read_text(path):
    return path.read_text(encoding="utf-8", errors="replace")


def parse_started(text):
    match = STARTED_RE.search(text)
    if not match:
        return None
    return datetime.strptime(match.group(1), "%m/%d/%Y %H:%M:%S")


def log_item_id(text):
    for line in text.splitlines():
        match = LABEL_RE.search(line.strip())
        if match:
            return match.group(1)
    return None


def parse_launch(text):
    start_app = ""
    score = ""
    for line in text.splitlines():
        stripped = line.strip()
        match = START_APP_RE.search(stripped)
        if match:
            start_app = match.group(1)
            score = match.group(2) or ""
            continue
        match = SHORTCUT_RE.search(stripped)
        if match:
            start_app = match.group(1)
            score = match.group(2) or ""
            continue
        match = APPX_RE.search(stripped)
        if match:
            start_app = match.group(1)
            score = ""
            continue
        match = EXE_RE.search(stripped)
        if match:
            start_app = match.group(1).strip()
            score = ""
    return start_app, score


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
        if start is None:
            start = datetime.strptime(log_path.stem, "%Y-%m-%d_%H-%M-%S")
        start_app, score = parse_launch(text)
        previous = runs.get(item_id)
        if previous is None or start > previous["start"]:
            runs[item_id] = {
                "start": start,
                "startApp": start_app,
                "score": score,
            }
    return runs


def format_table(rows):
    headers = ["itemName", "startApp", "score"]
    widths = {h: len(h) for h in headers}
    for row in rows:
        for h in headers:
            widths[h] = max(widths[h], len(str(row[h])))
    lines = [
        "  ".join(h.ljust(widths[h]) for h in headers),
        "  ".join("-" * widths[h] for h in headers),
    ]
    for row in rows:
        lines.append("  ".join(str(row[h]).ljust(widths[h]) for h in headers))
    return "\n".join(lines) + "\n"


def csv_path_for(json_path):
    return RESULTS_DIR / f"launch_{json_path.stem}.csv"


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["itemName", "startApp", "score"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Check the launched Start app and score from terminal logs."
    )
    parser.add_argument(
        "json_file",
        nargs="?",
        default=DEFAULT_JSON,
        help="JSON file in app_list, or a path to a JSON file (default: apps_40_random.json)",
    )
    parser.add_argument(
        "--print",
        dest="save_csv",
        action="store_true",
        help="also save the result as CSV in the results folder",
    )
    args = parser.parse_args(argv)

    try:
        json_path = resolve_json(args.json_file)
        apps = load_apps(json_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    runs = collect_runs()
    rows = []
    for app in apps:
        run = runs.get(app["itemID"])
        rows.append({
            "itemName": app["itemName"],
            "startApp": run["startApp"] if run else "",
            "score": run["score"] if run else "",
        })

    sys.stdout.write(format_table(rows))

    if args.save_csv:
        out = csv_path_for(json_path)
        write_csv(out, rows)
        print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
