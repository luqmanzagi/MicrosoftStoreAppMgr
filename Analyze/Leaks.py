"""Find experiment-PC identifiers in outbound HTTP path, query, referrer, and body.

Sensitive values come from results/basic_info.json. Each mitmproxy request is
matched to the ETL so the row can name the process and the library that made
the call. Hits are written as a parquet table.
"""

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote, quote

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from correlate import (
    choose_connection,
    classify,
    full_exe,
    norm_ip,
    proc_at,
    resolve_stack,
    caller_frames,
    _label,
)
from read_etl import read_etl, xml_path_for
from read_flows import read_flows

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASIC_INFO = ROOT / "results" / "basic_info.json"
DEFAULT_ETL = ROOT / "results" / "logs" / "etl" / "CapCut__xp9kn75rrb9nhs_.etl"
DEFAULT_MITM = ROOT / "results" / "netdump" / "CapCut__xp9kn75rrb9nhs_.mitm"
DEFAULT_OUT = Path(__file__).resolve().parent / "leaks.parquet"

SKIP_VALUES = {
    "unknown", "true", "false", "none", "null", "microsoft", "intel",
    "scsi", "ok", "system", "windows",
    "genuineintel", "intel corporation", "intel(r) corporation",
    "intel® corporation", "(standard disk drives)",
    "(standard system devices)", "(standard display types)",
    "(standard computers)", "(standard monitor types)",
    "(generic usb audio)", "ethernet 802.3", "fixed hard disk media",
    "cooling device", "numeric sensor", "x64-based pc",
    "microsoft corporation",
    # "dell inc.", "dell, inc.",
}
MAC_RE = re.compile(r"^(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")
GUID_RE = re.compile(
    r"^\{?[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}?$"
)
GENERIC_PNP_RE = re.compile(
    r"^(ROOT\\|ACPI\\|ACPI_HAL\\|SW\\\\|UEFI\\|USB\\ROOT_HUB)",
    re.IGNORECASE,
)
# Keys whose values can identify this experiment PC if they leave in a request.
IDENTIFYING_KEYS = {
    "username", "system_name", "machine_id", "windows_version", "password"
    "mac_address", "private_ip", "public_ip",
    "latitude", "longitude", "regionname", "city", "zip", "isp",
    "serial_number", "identifying_number", "uuid", "processor_id",
    "machine_guid", "sqm_machine_id", "sqm_user_machine_id",
    "advertising_id", "product_id", "install_date", "install_date_iso",
    "digital_product_id_hex", "digital_product_id_base64",
    "system_bios_version", "sus_client_id", "sqm_user",
    "system_product_name", "system_family", "system_sku",
    "baseboard_product", "processor_name_string", "pnp_device_id",
    "feature_set", "os_version"
}
RESOLUTION_SEP_RE = re.compile(r"(?<!\d)(\d+)\s*[xX*×]\s*(\d+)(?!\d)")
WIDTH_KEY_RE = re.compile(
    r'(?i)(?<![A-Za-z])(?:screen[_\s-]?)?width["\']?\s*[:=]\s*["\']?(\d+)'
)
HEIGHT_KEY_RE = re.compile(
    r'(?i)(?<![A-Za-z])(?:screen[_\s-]?)?height["\']?\s*[:=]\s*["\']?(\d+)'
)
HARDWARE_NAME_KEYS = {"name", "model", "product"}
HARDWARE_NAME_PATHS = (
    "bios", "system", "system_product", "cpu", "disks", "displays",
    "network_adapters", "motherboard", "pnp"
)
COLUMNS = [
    "applicationName", "host", "library", "destination", "where", "leaks",
    "detail_leaks", "variable",
]


def etl_source(path):
    path = Path(path)
    if path.suffix.lower() == ".xml":
        return path
    xml_path = Path(xml_path_for(path))
    if xml_path.is_file():
        return xml_path
    old_xml = path.with_suffix(".xml")
    if old_xml.is_file():
        return old_xml
    return path


def walk_items(obj, key="", path=""):
    if isinstance(obj, dict):
        for child_key, value in obj.items():
            child_path = f"{path}.{child_key}" if path else child_key
            yield from walk_items(value, child_key, child_path)
    elif isinstance(obj, list):
        for value in obj:
            yield from walk_items(value, key, path)
    else:
        yield key, path, obj


def variable_label(path):
    parts = path.rsplit(".", 2)
    return "/".join(parts[-2:])


def keep_secret(value):
    if value is None or isinstance(value, bool):
        return False
    text = str(value).strip()
    if not text or text.lower() in SKIP_VALUES:
        return False
    if text.lower().startswith("wan miniport"):
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Keep install_date and coordinates. Drop small enum codes and sizes
        # that collide with ordinary request numbers.
        if isinstance(value, int) and value < 10000:
            return False
        if isinstance(value, float) and abs(value) < 1:
            return False
    if len(text) < 4:
        return False
    if len(text) < 5 and not text.isdigit():
        return False
    if GENERIC_PNP_RE.match(text) and len(text) < 20:
        return False
    return True


def identifying_item(key, path, value):
    key_l = (key or "").lower()
    if key_l in IDENTIFYING_KEYS:
        if key_l == "pnp_device_id":
            text = str(value or "")
            return keep_secret(value) and len(text) >= 20 and not text.endswith("\\000000")
        return keep_secret(value)
    if key_l in HARDWARE_NAME_KEYS and any(part in path.lower() for part in HARDWARE_NAME_PATHS):
        return keep_secret(value)
    return False


def secret_forms(value):
    text = str(value).strip()
    forms = {text, text.lower(), text.upper()}
    if GUID_RE.match(text):
        inner = text.strip("{}")
        forms.update({inner, inner.lower(), inner.upper(), "{" + inner + "}"})
    if MAC_RE.match(text):
        hex_only = re.sub(r"[^0-9A-Fa-f]", "", text)
        dashed = "-".join(hex_only[i:i + 2] for i in range(0, 12, 2))
        colon = ":".join(hex_only[i:i + 2] for i in range(0, 12, 2))
        forms.update({
            hex_only, hex_only.lower(), hex_only.upper(),
            dashed, dashed.lower(), dashed.upper(),
            colon, colon.lower(), colon.upper(),
        })
    if "\\" in text:
        forms.add(text.replace("\\", "\\\\"))
        forms.add(text.replace("\\", "/"))
    encoded = quote(text, safe="")
    if encoded != text:
        forms.add(encoded)
        forms.add(encoded.lower())
    return [form for form in forms if form]


def load_secrets(path):
    with open(path, "r", encoding="utf-8") as handle:
        info = json.load(handle)
    secrets = []
    seen = set()
    for variable, path, value in walk_items(info):
        if not identifying_item(variable, path, value):
            continue
        variable = variable_label(path)
        canonical = str(value).strip()
        canonical_key = canonical.lower()
        if canonical_key in seen:
            continue
        seen.add(canonical_key)
        secrets.append((canonical, secret_forms(canonical), variable))
        # Motherboard serial is stored as /service-tag/board-serial/.
        if canonical.startswith("/") and canonical.endswith("/") and canonical.count("/") >= 2:
            for part in canonical.strip("/").split("/"):
                part = part.strip()
                if keep_secret(part) and part.lower() not in seen:
                    seen.add(part.lower())
                    secrets.append((part, secret_forms(part), variable))
    for width, height in _resolution_sizes(info):
        canonical = f"{width}x{height}"
        if canonical.lower() not in seen:
            seen.add(canonical.lower())
            secrets.append((canonical, [canonical], "resolution"))
    secrets.sort(key=lambda item: -len(item[0]))
    return secrets


def _resolution_sizes(info):
    """Yield unique monitor and desktop sizes from basic_info.json."""
    sizes = []
    seen = set()

    def add(width, height):
        if not isinstance(width, (int, float)) or not isinstance(height, (int, float)):
            return
        width, height = int(width), int(height)
        if width <= 0 or height <= 0 or (width, height) in seen:
            return
        seen.add((width, height))
        sizes.append((width, height))

    for monitor in info.get("monitors") or []:
        if isinstance(monitor, dict):
            add(monitor.get("width"), monitor.get("height"))
    add(info.get("desktop_width"), info.get("desktop_height"))
    add(info.get("monitor_width"), info.get("monitor_height"))
    return sizes


def decode_field(value):
    text = value or ""
    for _ in range(3):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    return text.replace("\\\\", "\\")


def field_hit(haystack, form):
    if not haystack or not form:
        return False
    if form.isdigit() or re.fullmatch(r"\d+\.\d+", form):
        return re.search(rf"(?<!\d){re.escape(form)}(?!\d)", haystack) is not None
    if len(form) <= 6 and form.isalpha():
        return re.search(rf"(?<![A-Za-z]){re.escape(form)}(?![A-Za-z])", haystack, re.I) is not None
    return form.lower() in haystack.lower()


def resolution_hit(haystack, width, height):
    """Match a monitor size written as 1920x1080, 1920*1080, or width/height fields."""
    if not haystack:
        return False
    width = int(width)
    height = int(height)
    for match in RESOLUTION_SEP_RE.finditer(haystack):
        if int(match.group(1)) == width and int(match.group(2)) == height:
            return True
    widths = {int(match.group(1)) for match in WIDTH_KEY_RE.finditer(haystack)}
    heights = {int(match.group(1)) for match in HEIGHT_KEY_RE.finditer(haystack)}
    return width in widths and height in heights


def leak_detail(flow, where):
    path = flow.get("path") or ""
    if where == "path":
        return path.split("?", 1)[0]
    if where == "query":
        return path.partition("?")[2]
    if where == "referrer":
        return flow.get("referer") or ""
    if where == "post body":
        body = flow.get("body") or ""
        return body if isinstance(body, str) else str(body)
    return ""


def find_leaks(flow, secrets):
    path = flow.get("path") or ""
    query = path.partition("?")[2]
    fields = {
        "path": decode_field(path.split("?")[0]),
        "query": decode_field(query),
        "referrer": decode_field(flow.get("referer") or ""),
        "post body": decode_field(flow.get("body") or ""),
    }
    raw_fields = {
        "path": path.split("?")[0],
        "query": query,
        "referrer": flow.get("referer") or "",
        "post body": flow.get("body") or "",
    }
    hits = []
    seen = set()
    for canonical, forms, variable in secrets:
        resolution = None
        if variable == "resolution":
            parts = canonical.lower().split("x")
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                resolution = (int(parts[0]), int(parts[1]))
        for field_name in fields:
            haystacks = (fields[field_name], raw_fields[field_name])
            if resolution:
                matched = any(
                    resolution_hit(haystack, resolution[0], resolution[1])
                    for haystack in haystacks
                )
            else:
                matched = any(
                    field_hit(haystack, form)
                    for form in forms
                    for haystack in haystacks
                )
            key = (canonical, field_name)
            if matched and key not in seen:
                seen.add(key)
                hits.append((canonical, field_name, variable))
    return hits


def connection_index(etl):
    by_tuple = defaultdict(list)
    by_remote = defaultdict(list)
    for connection in etl["connections"]:
        key = (
            norm_ip(connection["lip"]),
            connection["lp"],
            norm_ip(connection["rip"]),
            connection["rp"],
        )
        by_tuple[key].append(connection)
        if connection.get("proto") == "udp" and connection["rp"]:
            by_remote[(norm_ip(connection["rip"]), connection["rp"])].append(connection)
    return by_tuple, by_remote


def attribute_flow(flow, etl, by_tuple, by_remote):
    peer = flow.get("client_peer")
    sock = flow.get("client_sock")
    if not peer or not sock:
        return "", ""
    proto = flow.get("proto")
    candidates = by_tuple.get((norm_ip(peer[0]), peer[1], norm_ip(sock[0]), sock[1]))
    if not candidates:
        candidates = by_tuple.get((norm_ip(sock[0]), sock[1], norm_ip(peer[0]), peer[1]))
    if candidates and proto:
        candidates = [item for item in candidates if item.get("proto") in (None, proto)]
    if not candidates and proto == "udp":
        candidates = by_remote.get((norm_ip(sock[0]), sock[1]))
        if not candidates:
            candidates = by_remote.get((norm_ip(peer[0]), peer[1]))
    if not candidates:
        return "", ""
    chosen = choose_connection(candidates)
    stack_pid = (
        chosen["ustack_pid"]
        if chosen.get("ustack_pid") and chosen["ustack_pid"] > 4
        else chosen["pid"]
    )
    process = proc_at(etl["processes"], chosen["pid"], chosen["t"])
    process_name = process["name"] if process else str(chosen["pid"])
    command = process["cmd"] if process else ""
    exe = full_exe(etl["images"], chosen["pid"], process_name, chosen["t"])
    resolved = resolve_stack(etl["images"], stack_pid, chosen.get("ustack") or [], chosen["t"])
    info = classify(process_name, exe, command, caller_frames(resolved))
    row = {
        **info,
        "process": process_name,
        "service": "",
    }
    match = re.search(r"-s\s+(\S+)", command or "")
    if match:
        row["service"] = match.group(1)
    library = info["caller"]
    if (library or "").lower() in {"wow64cpu.dll", "wow64.dll", "wow64win.dll"}:
        library = process_name
    return _label(row), library


def destination_of(flow):
    host = flow.get("host") or flow.get("sni") or ""
    path = flow.get("path") or ""
    scheme = flow.get("scheme") or ""
    if host and path:
        prefix = f"{scheme}://" if scheme else ""
        return f"{prefix}{host}{path}"
    if host:
        return host
    sock = flow.get("client_sock")
    if sock:
        return sock[0]
    return ""


def analyze(mitm_path, etl_path, basic_info_path):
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
            })
    return pd.DataFrame(rows, columns=COLUMNS)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Find basic_info identifiers in HTTP path, query, referrer, and POST body."
    )
    parser.add_argument("--mitm", default=str(DEFAULT_MITM), help="mitmproxy capture")
    parser.add_argument("--etl", default=str(DEFAULT_ETL), help="network-stack ETL or tracerpt XML")
    parser.add_argument("--basic-info", default=str(DEFAULT_BASIC_INFO), help="sensitive values JSON")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="parquet output path")
    args = parser.parse_args(argv)

    df = analyze(args.mitm, args.etl, args.basic_info)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    print(f"Wrote {len(df)} leak rows to {out}", file=sys.stderr, flush=True)
    print(f"rows={len(df)} apps={df['applicationName'].nunique()} hosts={df['host'].nunique()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
