"""Check whether each app in a JSON list has non-empty capture files.

Looks for .mitm, .etl, .pml, and .mp4 under results. A missing file or a
0-byte file counts as absent. Prints a table by default; --print also writes
a CSV named after the JSON input with a _YYMMDD_HHMM suffix.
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
DEFAULT_JSON = "apps_40_random.json"

CAPTURES = (
    ("mitm", RESULTS_DIR / "netdump", ".mitm"),
    ("etl", RESULTS_DIR / "logs" / "etl", ".etl"),
    ("pml", RESULTS_DIR / "logs" / "pml", ".pml"),
    ("mp4", RESULTS_DIR / "screen_records", ".mp4"),
)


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


def capture_stem(item_name, item_id):
    label = f"{item_name} [{item_id}]" if item_name else item_id
    return re.sub(r"[^a-zA-Z0-9]", "_", label)


def file_has_content(path):
    return path.is_file() and path.stat().st_size > 0


def check_app(app):
    stem = capture_stem(app["itemName"], app["itemID"])
    row = {
        "itemName": app["itemName"],
        "itemID": app["itemID"],
        "stem": stem,
    }
    present = True
    for key, folder, ext in CAPTURES:
        ok = file_has_content(folder / f"{stem}{ext}")
        row[key] = "yes" if ok else "no"
        present = present and ok
    row["complete"] = "yes" if present else "no"
    return row


def format_table(rows):
    headers = ["itemName", "itemID", "mitm", "etl", "pml", "mp4", "complete"]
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
    complete = sum(1 for row in rows if row["complete"] == "yes")
    lines.append("")
    lines.append(f"{complete}/{len(rows)} apps have all four capture files with content")
    return "\n".join(lines) + "\n"


def csv_path_for(json_path):
    stamp = datetime.now().strftime("%y%m%d_%H%M")
    return RESULTS_DIR / f"{json_path.stem}_{stamp}.csv"


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["itemName", "itemID", "stem", "mitm", "etl", "pml", "mp4", "complete"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Check whether capture files exist and have content for each app in a JSON list."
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

    rows = [check_app(app) for app in apps]
    sys.stdout.write(format_table(rows))

    if args.save_csv:
        out = csv_path_for(json_path)
        write_csv(out, rows)
        print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
