"""Join Leaks.py HTTP identifier hits to Procmon registry reads from the same capture.

Each leaked value is matched to a successful RegQueryValue whose Data contains
that value. The preferred read is from the same process, at or before the
HTTP request. Unmatched leaks stay in the table with empty Procmon fields.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from Leaks import (
    DEFAULT_BASIC_INFO,
    attribute_flow,
    connection_index,
    destination_of,
    etl_source,
    field_hit,
    find_leaks,
    leak_detail,
    load_secrets,
    secret_forms,
)
from read_etl import read_etl
from read_flows import read_flows

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MITM = ROOT / "results" / "netdump" / "CapCut__xp9kn75rrb9nhs_.mitm"
DEFAULT_ETL = ROOT / "results" / "logs" / "etl" / "CapCut__xp9kn75rrb9nhs_.etl"
DEFAULT_PML = ROOT / "results" / "logs" / "pml" / "CapCut__xp9kn75rrb9nhs_.pml"
DEFAULT_PROCMON = ROOT / "helpers" / "procmonc64.exe"
DEFAULT_OUT = Path(__file__).resolve().parent / "leaks_procmon.parquet"
CLOCK_SKEW_SEC = 1.0
COLUMNS = [
    "applicationName", "host", "library", "destination", "where", "leaks",
    "detail_leaks", "variable",
    "requestTime", "procmonProcess", "procmonPid", "procmonPath",
    "procmonTime", "procmonData", "sameProcess",
]


def parse_utc(value):
    text = (value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if "." in text:
        head, rest = text.split(".", 1)
        digits = ""
        tz = ""
        for index, char in enumerate(rest):
            if char.isdigit():
                digits += char
            else:
                tz = rest[index:]
                break
        text = f"{head}.{digits[:6]}{tz}"
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def unix_to_utc(ts):
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), tz=timezone.utc)


def format_utc(value):
    if value is None:
        return ""
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def procmon_data(detail):
    text = detail or ""
    marker = "Data:"
    index = text.find(marker)
    if index < 0:
        return ""
    return text[index + len(marker):].strip()


def process_matches(application, procmon_name):
    app = (application or "").lower()
    name = (procmon_name or "").lower()
    if not app or not name:
        return False
    return name in app or app.endswith(name)


def procmon_exe_ready(procmon_exe):
    return bool(procmon_exe) and Path(procmon_exe).is_file()


def export_pml(pml_path, procmon_exe, jsonl_path):
    command = [
        str(procmon_exe),
        "log", "export",
        "--input", str(pml_path),
        "--output", str(jsonl_path),
        "--format", "jsonl",
        "--yes",
    ]
    completed = subprocess.run(command, capture_output=True, text=True)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"procmon export failed ({completed.returncode}): {detail}")
    if not Path(jsonl_path).is_file():
        raise RuntimeError(f"procmon export did not write {jsonl_path}")


def read_procmon_values(jsonl_path):
    reads = []
    with open(jsonl_path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            event = json.loads(line)
            if event.get("operation") != "RegQueryValue":
                continue
            if event.get("result") != "SUCCESS":
                continue
            data = procmon_data(event.get("detail"))
            if not data:
                continue
            reads.append({
                "process": event.get("process_name") or "",
                "pid": event.get("pid"),
                "path": event.get("path") or "",
                "time": parse_utc(event.get("timestamp_utc")),
                "data": data,
            })
    return reads


def parser_value_data(details):
    if not details or "Data" not in details:
        return ""
    value = details.get("Data")
    if value is None:
        return ""
    if isinstance(value, bytes):
        return " ".join(f"{byte:02X}" for byte in value)
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item) for item in value if item is not None).strip()
    return str(value).strip()


def read_pml_values(pml_path):
    try:
        from procmon_parser import ProcmonLogsReader
    except ImportError as exc:
        raise RuntimeError(
            "procmonc64.exe is missing; install procmon-parser to read PML files"
        ) from exc

    reads = []
    try:
        with open(pml_path, "rb") as handle:
            reader = ProcmonLogsReader(
                handle,
                should_get_stacktrace=False,
                should_get_details=True,
            )
            for event in reader:
                operation = getattr(event.operation, "name", "") or ""
                if operation != "RegQueryValue":
                    continue
                if event.result != 0:
                    continue
                data = parser_value_data(event.details)
                if not data:
                    continue
                process = event.process
                reads.append({
                    "process": (process.process_name if process else "") or "",
                    "pid": process.pid if process else None,
                    "path": event.path or "",
                    "time": event.date(True),
                    "data": data,
                })
    except RuntimeError:
        raise
    except (OSError, NotImplementedError) as exc:
        raise RuntimeError(f"failed to read PML {pml_path}: {exc}") from exc
    return reads


def load_procmon_reads(pml_path, procmon_exe):
    if procmon_exe_ready(procmon_exe):
        with tempfile.TemporaryDirectory() as tmp:
            jsonl_path = Path(tmp) / "procmon.jsonl"
            print(f"Exporting PML {pml_path}", file=sys.stderr, flush=True)
            export_pml(pml_path, procmon_exe, jsonl_path)
            return read_procmon_values(jsonl_path)
    print(f"Reading PML {pml_path} with ProcmonLogsReader", file=sys.stderr, flush=True)
    return read_pml_values(pml_path)


def value_matches(data, leak):
    return any(field_hit(data, form) for form in secret_forms(leak))


def choose_read(reads, leak, application, request_time):
    candidates = [item for item in reads if value_matches(item["data"], leak)]
    if request_time is not None:
        prior = []
        for item in candidates:
            when = item["time"]
            if when is None:
                continue
            delta = (request_time - when).total_seconds()
            if delta >= -CLOCK_SKEW_SEC:
                prior.append(item)
        candidates = prior
    if not candidates:
        return None
    same = [item for item in candidates if process_matches(application, item["process"])]
    pool = same or ([] if application else candidates)
    if not pool:
        return None
    if request_time is None:
        chosen = pool[-1]
    else:
        chosen = max(pool, key=lambda item: item["time"] or datetime.min.replace(tzinfo=timezone.utc))
    chosen = dict(chosen)
    chosen["sameProcess"] = bool(same)
    return chosen


def leak_rows(mitm_path, etl_path, basic_info_path):
    secrets = load_secrets(basic_info_path)
    print(f"Loaded {len(secrets)} sensitive values from {basic_info_path}", file=sys.stderr, flush=True)

    print(f"Reading flows {mitm_path}", file=sys.stderr, flush=True)
    flows = read_flows(mitm_path)
    print(f"  {len(flows)} flows", file=sys.stderr, flush=True)

    leaking = []
    for flow in flows:
        if flow.get("type") != "HTTPFlow":
            continue
        hits = find_leaks(flow, secrets)
        if hits:
            leaking.append((flow, hits))
    print(f"HTTP requests with a sensitive value: {len(leaking)}", file=sys.stderr, flush=True)

    source = etl_source(etl_path)
    print(f"Reading ETL {source}", file=sys.stderr, flush=True)
    etl = read_etl(source)
    by_tuple, by_remote = connection_index(etl)

    rows = []
    for flow, hits in leaking:
        application, library = attribute_flow(flow, etl, by_tuple, by_remote)
        host = flow.get("host") or flow.get("sni") or ""
        destination = destination_of(flow)
        request_time = unix_to_utc(flow.get("ts"))
        for leak, where, variable in hits:
            rows.append({
                "applicationName": application,
                "host": host,
                "library": library,
                "destination": destination,
                "where": where,
                "leaks": leak,
                "detail_leaks": leak_detail(flow, where),
                "variable": variable,
                "requestTime": request_time,
            })
    return rows


def correlate(mitm_path, etl_path, pml_path, basic_info_path, procmon_exe):
    mitm_path = Path(mitm_path)
    if not mitm_path.is_file() or mitm_path.stat().st_size == 0:
        raise RuntimeError(
            f"mitm capture is missing or empty: {mitm_path}. "
            "A same-session join needs HTTP bodies from mitmdump."
        )
    pml_path = Path(pml_path)
    if not pml_path.is_file() or pml_path.stat().st_size == 0:
        raise RuntimeError(f"Procmon log is missing or empty: {pml_path}")

    rows = leak_rows(mitm_path, etl_path, basic_info_path)
    reads = load_procmon_reads(pml_path, procmon_exe)
    print(f"Procmon successful value reads: {len(reads)}", file=sys.stderr, flush=True)

    out_rows = []
    matched = 0
    for row in rows:
        chosen = choose_read(reads, row["leaks"], row["applicationName"], row["requestTime"])
        out = {
            "applicationName": row["applicationName"],
            "host": row["host"],
            "library": row["library"],
            "destination": row["destination"],
            "where": row["where"],
            "leaks": row["leaks"],
            "detail_leaks": row["detail_leaks"],
            "variable": row["variable"],
            "requestTime": format_utc(row["requestTime"]),
            "procmonProcess": "",
            "procmonPid": pd.NA,
            "procmonPath": "",
            "procmonTime": "",
            "procmonData": "",
            "sameProcess": False,
        }
        if chosen:
            matched += 1
            out.update({
                "procmonProcess": chosen["process"],
                "procmonPid": chosen["pid"] if chosen["pid"] is not None else pd.NA,
                "procmonPath": chosen["path"],
                "procmonTime": format_utc(chosen["time"]),
                "procmonData": chosen["data"],
                "sameProcess": chosen["sameProcess"],
            })
        out_rows.append(out)
    print(f"Leak rows with a prior Procmon read: {matched}/{len(out_rows)}", file=sys.stderr, flush=True)
    df = pd.DataFrame(out_rows, columns=COLUMNS)
    df["procmonPid"] = df["procmonPid"].astype("Int64")
    return df


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Join HTTP identifier leaks to Procmon registry reads from the same capture."
    )
    parser.add_argument("--mitm", default=str(DEFAULT_MITM), help="mitmproxy capture")
    parser.add_argument("--etl", default=str(DEFAULT_ETL), help="network-stack ETL or tracerpt XML")
    parser.add_argument("--pml", default=str(DEFAULT_PML), help="Procmon PML log")
    parser.add_argument("--basic-info", default=str(DEFAULT_BASIC_INFO), help="sensitive values JSON")
    parser.add_argument("--procmon", default=str(DEFAULT_PROCMON), help="procmonc64.exe")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="parquet output path")
    args = parser.parse_args(argv)

    try:
        df = correlate(args.mitm, args.etl, args.pml, args.basic_info, args.procmon)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr, flush=True)
        return 1
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    print(f"Wrote {len(df)} rows to {out}", file=sys.stderr, flush=True)
    matched = int((df["procmonProcess"] != "").sum()) if len(df) else 0
    print(f"rows={len(df)} matched={matched} apps={df['applicationName'].nunique()} hosts={df['host'].nunique()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
