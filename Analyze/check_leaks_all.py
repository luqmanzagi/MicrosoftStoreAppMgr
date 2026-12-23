"""Run correlate_leaks for every app in an app_list JSON and combine the tables.

Each capture is named from the app's itemName and itemID, matching the
results folders. The combined table is the correlate_leaks dataframe with
a leading session column set to the app's itemName.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from Leaks import DEFAULT_BASIC_INFO
from correlate_leaks import COLUMNS, DEFAULT_PROCMON, correlate

ROOT = Path(__file__).resolve().parent.parent
APP_LIST_DIR = ROOT / "app_list"
RESULTS_DIR = ROOT / "results"
DEFAULT_JSON = "apps_40_random.json"
OUT_COLUMNS = ["session"] + COLUMNS


def default_out(json_path):
    return Path(__file__).resolve().parent / f"leaks_all_{json_path.stem}.parquet"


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


def capture_paths(stem):
    return {
        "mitm": RESULTS_DIR / "netdump" / f"{stem}.mitm",
        "etl": RESULTS_DIR / "logs" / "etl" / f"{stem}.etl",
        "pml": RESULTS_DIR / "logs" / "pml" / f"{stem}.pml",
    }


def missing_captures(paths):
    missing = []
    for kind, path in paths.items():
        if not path.is_file() or path.stat().st_size == 0:
            missing.append(f"{kind}={path}")
    return missing


def with_session(df, session):
    out = df.copy()
    out.insert(0, "session", session)
    return out.reindex(columns=OUT_COLUMNS)


def check_all(apps, basic_info_path, procmon_exe):
    frames = []
    skipped = 0
    for index, app in enumerate(apps, start=1):
        session = app["itemName"] or app["itemID"]
        stem = capture_stem(app["itemName"], app["itemID"])
        paths = capture_paths(stem)
        print(f"[{index}/{len(apps)}] {session} ({stem})", file=sys.stderr, flush=True)
        missing = missing_captures(paths)
        if missing:
            skipped += 1
            print(f"  skip, missing capture: {'; '.join(missing)}", file=sys.stderr, flush=True)
            continue
        try:
            df = correlate(paths["mitm"], paths["etl"], paths["pml"], basic_info_path, procmon_exe)
        except RuntimeError as exc:
            skipped += 1
            print(f"  skip, {exc}", file=sys.stderr, flush=True)
            continue
        frames.append(with_session(df, session))
        print(f"  rows={len(df)}", file=sys.stderr, flush=True)
    if frames:
        combined = pd.concat(frames, ignore_index=True)
    else:
        combined = pd.DataFrame(columns=OUT_COLUMNS)
    combined["procmonPid"] = combined["procmonPid"].astype("Int64")
    return combined, skipped


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Join HTTP identifier leaks to Procmon registry reads for every app in a JSON list."
    )
    parser.add_argument(
        "json_file",
        nargs="?",
        default=DEFAULT_JSON,
        help="JSON file in app_list, or a path to a JSON file (default: apps_40_random.json)",
    )
    parser.add_argument("--basic-info", default=str(DEFAULT_BASIC_INFO), help="sensitive values JSON")
    parser.add_argument("--procmon", default=str(DEFAULT_PROCMON), help="procmonc64.exe")
    parser.add_argument("--out", default=None, help="parquet output path (default: leaks_all_<app_list name>.parquet)")
    args = parser.parse_args(argv)

    try:
        json_path = resolve_json(args.json_file)
        apps = load_apps(json_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"Checking {len(apps)} apps from {json_path}", file=sys.stderr, flush=True)
    df, skipped = check_all(apps, args.basic_info, args.procmon)
    out = Path(args.out) if args.out else default_out(json_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    print(f"Wrote {len(df)} rows to {out}", file=sys.stderr, flush=True)
    matched = int((df["procmonProcess"] != "").sum()) if len(df) else 0
    sessions = df["session"].nunique() if len(df) else 0
    print(
        f"rows={len(df)} matched={matched} sessions={sessions} "
        f"apps={df['applicationName'].nunique() if len(df) else 0} "
        f"hosts={df['host'].nunique() if len(df) else 0} skipped={skipped}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
