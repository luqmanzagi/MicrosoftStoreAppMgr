"""Match a mitmproxy capture to an ETL and report who opened each connection
and which processes/modules read or wrote privacy-relevant registry keys.

The frame above the Windows network/registry DLLs is the caller. The process's
own binaries are first-party. A WebView, a hook DLL, or another vendor's module
is third-party.
"""

import argparse
import bisect
import ipaddress
import json
import os
import re
import struct
import sys
from collections import Counter, defaultdict

from read_etl import read_etl
from read_flows import read_flows

OS_SKIP = {
    "ntdll.dll", "kernelbase.dll", "kernel32.dll", "ws2_32.dll", "mswsock.dll",
    "wininet.dll", "winhttp.dll", "webio.dll", "dnsapi.dll", "nsi.dll",
    "winnsi.dll", "iphlpapi.dll", "fwpuclnt.dll", "rasadhlp.dll",
    "dhcpcsvc.dll", "dhcpcsvc6.dll", "nlaapi.dll", "crypt32.dll",
    "bcrypt.dll", "ncrypt.dll", "schannel.dll", "secur32.dll", "sspicli.dll",
    "cryptbase.dll", "bcryptprimitives.dll", "rpcrt4.dll", "combase.dll",
    "ucrtbase.dll", "sechost.dll", "advapi32.dll", "msvcrt.dll",
    "wintrust.dll", "cryptsp.dll", "rsaenh.dll", "user32.dll",
    "gdi32.dll", "gdi32full.dll", "msvcp_win.dll", "imm32.dll",
    "kernel.appcore.dll", "clbcatq.dll", "ole32.dll", "oleaut32.dll",
    "shlwapi.dll", "shell32.dll", "cfgmgr32.dll", "devobj.dll",
    "ntasn1.dll", "msasn1.dll", "cryptngc.dll", "dpapi.dll",
    "gpapi.dll", "wldp.dll", "regsvc.dll", "kernel.appcore.dll",
}
# Present because this trace recorded the stacks, not because it sent the traffic.
TRACER = {"windowsperformancerecordercontrol.dll", "wpr.exe"}
# Bitdefender's Winsock hook. The frame behind it is the real caller.
HOOKS = {"bdhkm64.dll"}

GENERIC_DIRS = {
    "windows", "system32", "syswow64", "program files", "program files (x86)",
    "users", "appdata", "local", "roaming", "locallow", "application",
    "microsoft", "windowsapps", "device", "programdata", "packages",
    "localstate", "localcache", "agent", "desktop", "client", "service",
    "services", "security", "update", "host", "setup", "helper", "runtime",
    "redist", "common", "files", "data", "cache", "temp", "root",
}
HOST_ALIASES = {
    "chrome": ("google", "gvt1", "gvt2", "gstatic", "googleapis", "ggpht"),
    "google": ("google", "gvt1", "gvt2", "gstatic", "googleapis"),
    "msedge": ("msedge", "bing.com", "skype.com", "microsoft", "footprintdns"),
    "searchhost": ("bing.com", "msedge", "skype.com", "microsoft", "footprintdns"),
    "edge": ("msedge", "bing.com", "skype.com", "microsoft"),
    "whatsapp": ("whatsapp",),
    "cursor": ("cursor.sh", "cursor.com"),
    "bitdefender": ("bitdefender",),
    "grammarly": ("grammarly",),
}
WINDOWS_HOSTS = (
    "microsoft.com", "microsoftonline", "live.com", "bing.com", "msedge.net",
    "skype.com", "windows.com", "windows.net", "msn.com", "footprintdns",
)
OWNER_EVENTS = (1033, 1300, 1002, 1017, 1031, 1007, 1013, 1018, 1021)
STACK_EVENTS = {
    1002: 0, 1033: 1, 1300: 2, 1017: 3, 1031: 4,
    1007: 0, 1013: 0, 1018: 1, 1021: 1,
}
# Microsoft-Windows-Kernel-Registry opcode names, keyed by Event ID.
# Event ID 7 is QueryValueKey. The System header opcode for that event is 38.
REG_OPCODE = {
    1: "CreateKey",
    2: "OpenKey",
    3: "DeleteKey",
    4: "QueryKey",
    5: "SetValueKey",
    6: "DeleteValueKey",
    7: "QueryValueKey",
    8: "EnumerateKey",
    9: "EnumerateValueKey",
    10: "QueryMultipleValueKey",
    11: "SetInformationKey",
    12: "FlushKey",
    13: "CloseKey",
}

# High-value Windows fingerprinting / tracking registry paths & value names.
# Suffixes must end the key. Parts match anywhere in it.
SENSITIVE_KEY_SUFFIXES = (
    "\\cryptography",
    "\\sqmclient",
    "\\windows nt\\currentversion",
)
SENSITIVE_KEY_PARTS = (
    "\\hardware\\description\\system",
    "\\advertisinginfo",
    "\\currentversion\\uninstall",
    "\\explorer\\userassist",
    "\\explorer\\recentdocs",
    "\\policies\\microsoft\\windows\\datacollection",
)
SENSITIVE_VALUE_NAMES = {
    "machineguid", "machineid", "advertisingid", "productid",
    "installdate", "digitalproductid", "systembiosversion",
    "processorname", "baseboardproduct", "computername",
    "susclientid", "sqmuser", "deviceid", "uuid", "guid",
}
# Noisy background OS processes to exclude from registry reports unless a 3rd-party module is on the stack
NOISY_OS_PROCS = {
    "system", "registry", "svchost.exe", "csrss.exe", "services.exe",
    "lsass.exe", "smss.exe", "wininit.exe", "dwm.exe", "explorer.exe",
    "searchindexer.exe", "searchhost.exe", "runtimebroker.exe",
    "sihost.exe", "taskhostw.exe", "ctfmon.exe", "fontdrvhost.exe",
    "audiodg.exe", "conhost.exe", "wmiapsrv.exe", "wmiprvse.exe",
    "tiworker.exe", "trustedinstaller.exe", "msmpeng.exe", "wpr.exe",
}


def basename(path):
    return (path or "").replace("/", "\\").rsplit("\\", 1)[-1].lower()


def product_of(path):
    text = (path or "").lower().replace("/", "\\")
    name = basename(text)
    if any(token in text for token in ("mitmproxy", "mitmdump", "mitmweb")):
        return "mitmproxy"
    if "bitdefender" in text or name in HOOKS or name in (
        "bdservicehost.exe", "bdvpnservice.exe", "productagentservice.exe"
    ):
        return "Bitdefender"
    if "cursor" in text:
        return "Cursor"
    if "whatsapp" in text:
        return "WhatsApp"
    if "msedgewebview2" in text or "edgewebview" in text:
        return "WebView2"
    if "\\microsoft\\edge\\" in text or name == "msedge.exe":
        return "Microsoft Edge"
    if "chrome" in text:
        return "Google Chrome"
    if "\\windowsapps\\" in text:
        package = text.split("\\windowsapps\\")[-1].split("\\")[0]
        return package.split("_")[0]
    if "\\windows\\" in text:
        return "Windows"
    parts = [part for part in text.split("\\") if part]
    return parts[-2] if len(parts) >= 2 else (name or "unknown")


def path_tokens(path):
    tokens = []
    for part in re.split(r"[\\/]+", (path or "").lower()):
        part = re.sub(r"\.(exe|dll)$", "", part)
        part = re.sub(r"_[0-9].*$", "", part)
        for word in re.split(r"[^a-z0-9]+", part):
            if word in GENERIC_DIRS or len(word) < 4 or word.startswith("harddiskvolume"):
                continue
            tokens.append(word)
    return tokens


def is_local_host(host):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host.lower() in ("localhost",)
    return address.is_private or address.is_loopback or address.is_link_local


def destination_kind(exe, process, host, webview_host, command=""):
    if is_local_host(host):
        return "local network"
    host_l = (host or "").lower()
    tokens = path_tokens(exe) + path_tokens(command) + path_tokens(webview_host or "")
    if process and process.lower() not in ("svchost.exe", "idle"):
        tokens.append(re.sub(r"\.exe$", "", process.lower()))
    for token in tokens:
        if token and token in host_l:
            return "own service"
        for alias in HOST_ALIASES.get(token, ()):
            if alias in host_l:
                return "own service"
    if product_of(exe) == "Windows" and any(item in host_l for item in WINDOWS_HOSTS):
        return "own service"
    return "other service"


# One ETL's process list is reused for every event. Keep the pid groups
# until a different list is passed in.
_process_index = None


def _processes_by_pid(processes):
    global _process_index
    if _process_index is not None and _process_index[0] is processes:
        return _process_index[1]
    grouped = defaultdict(list)
    for item in processes:
        grouped[item["pid"]].append(item)
    _process_index = (processes, grouped)
    return grouped


def proc_at(processes, pid, when):
    hits = _processes_by_pid(processes).get(pid)
    if not hits:
        return None
    if when:
        alive = [
            item for item in hits
            if item["t0"] <= when and (item["t1"] is None or when <= item["t1"])
        ]
        if alive:
            hits = alive
    return sorted(hits, key=lambda item: item["t0"])[-1]


def full_exe(images, pid, name, when):
    name_l = (name or "").lower()
    matches = [item for item in images.get(pid, []) if basename(item["file"]) == name_l]
    if when:
        alive = [
            item for item in matches
            if item["t0"] <= when and (item["t1"] is None or when <= item["t1"])
        ]
        if alive:
            matches = alive
    if matches:
        return matches[-1]["file"]
    return name


# Same idea for loaded modules: one sorted index per pid, reused for every stack.
_module_index = None


def _modules_by_pid(images):
    global _module_index
    if _module_index is not None and _module_index[0] is images:
        return _module_index[1]
    indexes = {}
    for pid, modules in images.items():
        if not modules:
            continue
        indexed = tuple(sorted(enumerate(modules), key=lambda pair: pair[1]["base"]))
        bases = [module["base"] for _, module in indexed]
        max_end = []
        running = 0
        for _, module in indexed:
            if module["end"] > running:
                running = module["end"]
            max_end.append(running)
        indexes[pid] = (indexed, bases, max_end)
    _module_index = (images, indexes)
    return indexes


def _module_at(prepared, address, when):
    """First in-time module covering address, else the first covering module.

    Modules are sorted by base. max_end[i] is the furthest end at or before i,
    so the walk stops once no module to the left can reach address. Original
    load order still decides which overlapping module wins.
    """
    indexed, bases, max_end = prepared
    i = bisect.bisect_right(bases, address) - 1
    overlapping = []
    while i >= 0:
        if max_end[i] <= address:
            break
        orig_i, module = indexed[i]
        if module["base"] <= address < module["end"]:
            overlapping.append((orig_i, module))
        i -= 1
    if not overlapping:
        return None
    overlapping.sort()
    hit = None
    for _, module in overlapping:
        in_time = module["t0"] <= when and (module["t1"] is None or when <= module["t1"])
        if in_time:
            return module["file"]
        if hit is None:
            hit = module["file"]
    return hit


def resolve_stack(images, pid, addresses, when):
    if not addresses:
        return []
    prepared = _modules_by_pid(images).get(pid)
    if not prepared:
        return []
    found = []
    for address in addresses:
        hit = _module_at(prepared, address, when)
        if hit:
            found.append(hit)
    return found


def caller_frames(resolved):
    """Paths above the Windows network/registry DLLs, leaf first."""
    frames = []
    seen = set()
    for path in resolved:
        name = basename(path)
        if name in OS_SKIP or name in TRACER or path.lower().endswith(".sys"):
            continue
        if name in seen:
            continue
        seen.add(name)
        frames.append(path)
        if len(frames) >= 4:
            break
    return frames


def service_name(command):
    match = re.search(r"-s\s+(\S+)", command or "")
    return match.group(1) if match else ""


def webview_host(command):
    match = re.search(r"--webview-exe-name=([^\s\"]+)", command or "")
    return match.group(1) if match else ""


def choose_connection(candidates):
    """Pick the socket owner and the connect stack for one 4-tuple."""
    owners = [
        item for item in candidates
        if item["pid"] and item["pid"] > 4 and item["eid"] in OWNER_EVENTS
    ]
    pid = None
    for event_id in OWNER_EVENTS:
        for item in owners:
            if item["eid"] == event_id:
                pid = item["pid"]
                break
        if pid:
            break
    if pid is None:
        nonzero = [item for item in candidates if item["pid"] and item["pid"] > 4]
        pid = nonzero[0]["pid"] if nonzero else candidates[0]["pid"]

    stacked = [item for item in candidates if item.get("ustack") and item["eid"] in STACK_EVENTS]
    stacked.sort(key=lambda item: STACK_EVENTS.get(item["eid"], 9))
    source = stacked[0] if stacked else None
    return {
        "pid": pid,
        "eid": source["eid"] if source else (owners[0]["eid"] if owners else candidates[0]["eid"]),
        "ustack": source.get("ustack") if source else None,
        "ustack_pid": source.get("ustack_pid") if source else None,
        "t": source["t"] if source else candidates[0]["t"],
    }


def classify(process_name, exe, command, frames):
    host_app = webview_host(command)
    process_product = product_of(exe or process_name)
    hook = None
    caller_path = frames[0] if frames else None
    if caller_path and basename(caller_path) in HOOKS:
        hook = basename(caller_path)
        caller_path = frames[1] if len(frames) > 1 else None
    caller_name = basename(caller_path) if caller_path else process_name
    caller_product = product_of(caller_path) if caller_path else process_product

    if host_app or process_product == "WebView2" or (process_name or "").lower() == "msedgewebview2.exe":
        caller_kind = "webview"
    elif hook and caller_path is None:
        caller_kind = "hook only"
    elif caller_path and caller_product not in (process_product, "unknown"):
        caller_kind = "other module"
    else:
        caller_kind = "own binary"
    return {
        "caller_kind": caller_kind,
        "caller": caller_name,
        "hook": hook,
        "webview_host": host_app,
        "product": host_app or process_product,
    }


def norm_ip(value):
    text = (value or "").strip().lower()
    if text.startswith("::ffff:"):
        text = text[7:]
    return text


_NON_HEX = re.compile(r"[^0-9A-Fa-f]")


def decode_reg_data(reg_type, hex_data):
    """Decode ETW CapturedData hex string into a readable Python value."""
    if not hex_data:
        return ""
    cleaned = _NON_HEX.sub("", hex_data)
    if not cleaned or len(cleaned) % 2 != 0:
        return hex_data
    try:
        raw = bytes.fromhex(cleaned)
    except ValueError:
        return hex_data

    # REG_SZ (1), REG_EXPAND_SZ (2), REG_MULTI_SZ (7) -> UTF-16LE
    if reg_type in (1, 2, 7):
        text = raw.decode("utf-16-le", errors="replace").rstrip("\x00")
        if reg_type == 7:
            return ", ".join(part for part in text.split("\x00") if part)
        return text
    # REG_DWORD (4)
    if reg_type == 4 and len(raw) >= 4:
        val = struct.unpack("<I", raw[:4])[0]
        return f"{val} (0x{val:08x})"
    # REG_QWORD (11)
    if reg_type == 11 and len(raw) >= 8:
        val = struct.unpack("<Q", raw[:8])[0]
        return f"{val} (0x{val:016x})"
    # REG_BINARY (3) or other -> compact hex preview
    return raw.hex()[:64] + ("..." if len(raw) > 32 else "")


def shorten_reg_key(key):
    """Convert kernel path (\\REGISTRY\\MACHINE\\...) to standard HKLM/HKCU notation."""
    if not key:
        return ""
    k = key.lstrip("\\")
    upper = k.upper()
    if upper.startswith("REGISTRY\\MACHINE\\"):
        return "HKLM\\" + k[17:]
    if upper.startswith("REGISTRY\\USER\\"):
        rest = k[14:]
        parts = rest.split("\\", 1)
        if len(parts) == 2 and parts[0].upper().startswith("S-1-5-"):
            return "HKCU\\" + parts[1]
        return "HKU\\" + rest
    return k


def is_sensitive_reg(key, value_name):
    val_l = (value_name or "").lower()
    if val_l in SENSITIVE_VALUE_NAMES:
        return True
    key_l = (key or "").lower()
    if any(key_l.endswith(suffix) for suffix in SENSITIVE_KEY_SUFFIXES):
        return True
    return any(part in key_l for part in SENSITIVE_KEY_PARTS)


def _basic_info_path(path=None):
    if path:
        return os.fspath(path)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "results", "basic_info.json")


def load_basic_info(path=None):
    """Load experiment-PC identifiers. Missing file yields an empty dict."""
    path = _basic_info_path(path)
    if not os.path.isfile(path):
        print(
            f"No basic info at {path}; leak strings stay the ETL captured data",
            file=sys.stderr,
            flush=True,
        )
        return {}
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    return data if isinstance(data, dict) else {}


def _identifier_forms(value):
    """String forms of one basic_info value, including a GUID without braces."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        forms = []
        for item in value:
            forms.extend(_identifier_forms(item))
        return forms
    text = str(value).strip()
    if not text or text.lower() == "unknown":
        return []
    forms = [text]
    if len(text) >= 2 and text[0] == "{" and text[-1] == "}":
        inner = text[1:-1].strip()
        if inner:
            forms.append(inner)
    return forms


def known_reg_values(info):
    """Map a registry value name to the experiment PC's strings for that name."""
    if not info:
        return {}
    reg = info.get("registry_identifiers") or {}
    hardware = info.get("hardware") or {}
    cpu = hardware.get("cpu") or {}
    bios_reg = (hardware.get("bios") or {}).get("registry") or {}
    motherboard = hardware.get("motherboard") or {}
    product = hardware.get("system_product") or {}
    processor = cpu.get("processor_name_string") or cpu.get("name")
    baseboard = bios_reg.get("baseboard_product") or motherboard.get("product")
    install_date = reg.get("install_date")

    grouped = {
        "machineguid": _identifier_forms(reg.get("machine_guid")),
        "machineid": _identifier_forms(
            [reg.get("sqm_machine_id"), reg.get("sqm_user_machine_id")]
        ),
        "advertisingid": _identifier_forms(reg.get("advertising_id")),
        "productid": _identifier_forms(reg.get("product_id")),
        "installdate": _identifier_forms(
            [None if install_date is None else str(install_date), reg.get("install_date_iso")]
        ),
        "digitalproductid": _identifier_forms(
            [reg.get("digital_product_id_hex"), reg.get("digital_product_id_base64")]
        ),
        "systembiosversion": _identifier_forms(reg.get("system_bios_version")),
        "processorname": _identifier_forms(processor),
        "processornamestring": _identifier_forms(processor),
        "baseboardproduct": _identifier_forms(baseboard),
        "computername": _identifier_forms(info.get("system_name")),
        "susclientid": _identifier_forms(reg.get("sus_client_id")),
        "sqmuser": _identifier_forms(reg.get("sqm_user")),
        "uuid": _identifier_forms(product.get("uuid")),
    }
    known = {}
    for name, forms in grouped.items():
        unique = []
        seen = set()
        for text in forms:
            key = text.lower()
            if key in seen:
                continue
            seen.add(key)
            unique.append(text)
        if unique:
            known[name] = unique
    return known


def correlate_registry(etl, matched_flows, basic_info=None):
    """Classify registry operations and flag values leaked in outbound HTTP flows.

    Known identifier strings come from results/basic_info.json. ETL captured
    data is used only for value names that file does not contain.
    """
    reg_events = etl.get("registry") or []
    if not reg_events:
        return [], []
    if isinstance(basic_info, dict):
        basic = basic_info
    else:
        basic = load_basic_info(basic_info)
    known_values = known_reg_values(basic)

    # Build a searchable corpus of outbound HTTP traffic to detect leaked registry values
    outbound_blobs = []
    for flow in matched_flows:
        blob = " ".join(
            part for part in (
                flow.get("path", ""),
                flow.get("query", ""),
                flow.get("body", ""),
                flow.get("referer", ""),
            ) if part
        ).lower()
        if blob:
            outbound_blobs.append((flow, blob))
    # One haystack for the miss path. Hits still name the individual flow.
    combined_outbound = "\n".join(blob for _, blob in outbound_blobs)
    leaks_by_value = {}

    processed = []
    leaked_values = []
    seen_leaks = set()

    for ev in reg_events:
        pid = ev.get("pid") or 0
        if pid <= 4:
            continue
        # Value reads that are not fingerprint keys are dropped. That decision
        # only needs the key, so it comes before the stack walk.
        op = ev.get("op") or ""
        raw_value = ev.get("value") or ""
        short_key = shorten_reg_key(ev.get("key") or "")
        sensitive = is_sensitive_reg(short_key, raw_value)
        if op == "query_value" and not sensitive:
            continue

        when = ev.get("t") or ""
        process = proc_at(etl["processes"], pid, when)
        process_name = process["name"] if process else str(pid)
        command = process["cmd"] if process else ""
        exe = full_exe(etl["images"], pid, process_name, when)

        stack_pid = ev.get("ustack_pid") if ev.get("ustack_pid") and ev["ustack_pid"] > 4 else pid
        resolved = resolve_stack(etl["images"], stack_pid, ev.get("ustack") or [], when)
        frames = caller_frames(resolved)
        info = classify(process_name, exe, command, frames)

        # Skip routine Windows OS background noise unless a 3rd-party module/webview is responsible
        if (
            process_name.lower() in NOISY_OS_PROCS
            and info["caller_kind"] == "own binary"
            and product_of(exe) == "Windows"
        ):
            continue

        val_name = raw_value or "(Default)"
        decoded = decode_reg_data(ev.get("type"), ev.get("data") or "")
        # basic_info holds the experiment PC's values. CapturedData in these
        # traces is empty, so the name is looked up there first.
        known = [
            item for item in known_values.get(val_name.lower(), [])
            if len(item) >= 8
        ]
        if known:
            candidates = known
            if not decoded.strip():
                decoded = known[0]
        else:
            text = decoded.strip()
            candidates = [text] if len(text) >= 8 and not text.isdigit() else []

        raw_opcode = (ev.get("opcode") or "").strip()
        if raw_opcode and not raw_opcode.isdigit():
            opcode = raw_opcode
        else:
            opcode = REG_OPCODE.get(ev.get("eid"), raw_opcode)
        row = {
            **info,
            "process": process_name,
            "service": service_name(command),
            "op": op,
            "opcode": opcode,
            "t": when,
            "key": short_key,
            "value": val_name,
            "decoded": decoded,
            "sensitive": sensitive,
        }
        processed.append(row)

        # Check if a meaningful string/GUID read or written in the registry appears in outbound traffic
        for candidate in candidates:
            cand_l = candidate.lower()
            matches = leaks_by_value.get(cand_l)
            if matches is None:
                if cand_l not in combined_outbound:
                    matches = ()
                else:
                    matches = tuple(
                        flow for flow, blob in outbound_blobs if cand_l in blob
                    )
                leaks_by_value[cand_l] = matches
            for flow in matches:
                leak_key = (short_key, val_name, candidate, flow["host"], opcode or op)
                if leak_key not in seen_leaks:
                    seen_leaks.add(leak_key)
                    sock = flow.get("sock") or (None, None)
                    leaked_values.append({
                        "t": when,
                        "opcode": opcode,
                        "op": op,
                        "key": short_key,
                        "value": val_name,
                        "data": candidate,
                        "reg_process": process_name,
                        "reg_caller": info["caller"],
                        "flow_process": flow["process"],
                        "flow_host": flow["host"],
                        "flow_path": flow["path"],
                        "destination": flow["host"],
                        "destination_ip": sock[0] or "",
                        "destination_port": sock[1] or "",
                        "destination_kind": flow.get("destination_kind") or "",
                    })

    return processed, leaked_values


def correlate(flows, etl):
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

    start = etl["start"].timestamp() if etl["start"] else None
    end = etl["end"].timestamp() if etl["end"] else None
    matched = []
    unmatched = []
    for flow in flows:
        timestamp = flow.get("ts")
        if start is not None and (timestamp is None or timestamp < start or timestamp > end):
            continue
        peer = flow.get("client_peer")
        sock = flow.get("client_sock")
        host = flow.get("host") or flow.get("sni") or flow["type"]
        if not peer or not sock:
            unmatched.append(host)
            continue
        proto = flow.get("proto")
        candidates = by_tuple.get((norm_ip(peer[0]), peer[1], norm_ip(sock[0]), sock[1]))
        if not candidates:
            candidates = by_tuple.get((norm_ip(sock[0]), sock[1], norm_ip(peer[0]), peer[1]))
        if candidates and proto:
            candidates = [item for item in candidates if item.get("proto") in (None, proto)]
        # A UDP datagram event has the destination and the caller. It does not
        # carry the source port, so DNS and other UDP flows join on the remote
        # address after the 4-tuple misses.
        if not candidates and proto == "udp":
            candidates = by_remote.get((norm_ip(sock[0]), sock[1]))
            if not candidates:
                candidates = by_remote.get((norm_ip(peer[0]), peer[1]))
        if not candidates:
            unmatched.append(host)
            continue
        chosen = choose_connection(candidates)
        stack_pid = chosen["ustack_pid"] if chosen.get("ustack_pid") and chosen["ustack_pid"] > 4 else chosen["pid"]
        process = proc_at(etl["processes"], chosen["pid"], chosen["t"])
        process_name = process["name"] if process else str(chosen["pid"])
        command = process["cmd"] if process else ""
        exe = full_exe(etl["images"], chosen["pid"], process_name, chosen["t"])
        resolved = resolve_stack(etl["images"], stack_pid, chosen.get("ustack") or [], chosen["t"])
        frames = caller_frames(resolved)
        info = classify(process_name, exe, command, frames)
        parent = proc_at(etl["processes"], process["parent"], chosen["t"]) if process else None
        matched.append(
            {
                **info,
                "process": process_name,
                "parent": parent["name"] if parent else "",
                "service": service_name(command),
                "host": host,
                "method": flow.get("method") or "",
                "path": (flow.get("path") or "").split("?")[0][:140],
                "query": (flow.get("path") or "").partition("?")[2],
                "qtype": flow.get("qtype") or "",
                "body": flow.get("body") or "",
                "referer": flow.get("referer") or "",
                "sock": sock,
                "destination_kind": destination_kind(
                    exe, process_name, host, info["webview_host"], command
                ),
            }
        )
    return matched, unmatched


def _label(row):
    who = row["process"]
    if row["service"]:
        who += f" -s {row['service']}"
    if row["webview_host"]:
        who = f"{row['webview_host']} via {row['process']}"
    return who


def _section(row):
    if row["caller_kind"] == "webview":
        return "Third-party: WebView"
    if row["caller_kind"] in ("hook only", "other module"):
        return "Third-party: another vendor's module"
    if row["destination_kind"] == "other service":
        return "Own binary calling another vendor"
    if row["destination_kind"] == "local network":
        return "First-party: local network"
    return "First-party: own service"


def _reg_section(row):
    if row["caller_kind"] == "webview":
        return "Registry — Third-party: WebView"
    if row["caller_kind"] in ("hook only", "other module"):
        return "Registry — Third-party: another vendor's module"
    if row["op"] == "query_value":
        return "Registry — Sensitive Fingerprint Reads (First-party)"
    return "Registry — Mutations (Create / Write / Delete)"


def render_report(flow_path, etl_path, etl, matched, unmatched, reg_rows=None, reg_leaks=None):
    lines = []
    if etl["start"] and etl["end"]:
        start_local = etl["start"].astimezone().strftime("%Y-%m-%d %H:%M:%S")
        end_local = etl["end"].astimezone().strftime("%Y-%m-%d %H:%M:%S")
        lines.append(f"ETL window (local): {start_local} to {end_local}")
        lines.append(f"ETL window (UTC):   {etl['start'].strftime('%Y-%m-%d %H:%M:%S')} to {etl['end'].strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"Flow file: {flow_path}")
    lines.append(f"ETL file:  {etl_path}")
    lines.append(f"Matched connections in the overlap: {len(matched)}")
    lines.append(f"Flows in the overlap with no connection match: {len(unmatched)}")
    if reg_rows is not None:
        lines.append(f"Filtered registry events: {len(reg_rows)}")
    lines.append("")
    lines.append("First-party means the process's own binary made the call.")
    lines.append("Third-party means a WebView, a hook DLL, or another vendor's module made it.")
    lines.append("A hook named on a first-party line intercepted that call; the module after the hook is the caller.")

    grouped = defaultdict(lambda: {"n": 0, "paths": Counter(), "hooks": Counter()})
    for row in matched:
        key = (
            _section(row),
            _label(row),
            row["caller"],
            row["host"],
            row["destination_kind"],
        )
        bucket = grouped[key]
        bucket["n"] += 1
        if row["hook"]:
            bucket["hooks"][row["hook"]] += 1
        target = row["path"] or (f"DNS {row['qtype']}" if row["qtype"] else row["host"])
        shown = f"{row['method']} {target}".strip()
        bucket["paths"][shown] += 1

    order = [
        "First-party: own service",
        "First-party: local network",
        "Own binary calling another vendor",
        "Third-party: WebView",
        "Third-party: another vendor's module",
    ]
    for section in order:
        items = [(key, value) for key, value in grouped.items() if key[0] == section]
        if not items:
            continue
        lines.append("")
        lines.append(section)
        for key, value in sorted(items, key=lambda item: -item[1]["n"]):
            _, who, caller, host, destination = key
            hook = ""
            if value["hooks"]:
                hook = " hook " + ", ".join(name for name, _ in value["hooks"].most_common())
            lines.append(
                f"  {value['n']:4d}  {who}  caller {caller}{hook}  -> {host}  ({destination})"
            )
            for path, count in value["paths"].most_common(4):
                lines.append(f"         {count:4d}  {path}")

    if unmatched:
        lines.append("")
        lines.append("In the overlap, but no matching connection in the ETL")
        for host, count in Counter(unmatched).most_common(20):
            lines.append(f"  {count:4d}  {host}")

    # Confirmed Registry-to-Network Leaks
    if reg_leaks:
        lines.append("")
        lines.append("CONFIRMED REGISTRY-TO-NETWORK LEAKS")
        for leak in reg_leaks:
            opcode = leak.get("opcode") or leak.get("op") or ""
            when = leak.get("t") or ""
            prefix = "  ".join(part for part in (when, opcode) if part)
            shown = f"{prefix}  {leak['key']}" if prefix else leak["key"]
            lines.append(
                f"  [!] {shown} [{leak['value']}] = {leak['data']}"
            )
            dest = leak.get("destination") or leak.get("flow_host") or ""
            path = leak.get("flow_path") or ""
            kind = leak.get("destination_kind") or ""
            ip = leak.get("destination_ip") or ""
            port = leak.get("destination_port") or ""
            where = dest + path
            if ip:
                where += f" [{ip}{':' + str(port) if port else ''}]"
            if kind:
                where += f" ({kind})"
            lines.append(
                f"      Read/written by {leak['reg_process']} (caller {leak['reg_caller']}) "
                f"-> Exfiltrated by {leak['flow_process']} to {where}"
            )

    # Grouped Registry Operations
    if reg_rows:
        reg_grouped = defaultdict(lambda: {"n": 0, "entries": Counter()})
        for row in reg_rows:
            rkey = (_reg_section(row), _label(row), row["caller"], row["op"])
            bucket = reg_grouped[rkey]
            bucket["n"] += 1
            detail = f"{row['key']} [{row['value']}]"
            if row["decoded"]:
                detail += f" = {row['decoded'][:80]}"
            bucket["entries"][detail] += 1

        reg_order = [
            "Registry — Third-party: WebView",
            "Registry — Third-party: another vendor's module",
            "Registry — Sensitive Fingerprint Reads (First-party)",
            "Registry — Mutations (Create / Write / Delete)",
        ]
        for section in reg_order:
            items = [(k, v) for k, v in reg_grouped.items() if k[0] == section]
            if not items:
                continue
            lines.append("")
            lines.append(section)
            for rkey, val in sorted(items, key=lambda item: -item[1]["n"]):
                _, who, caller, op = rkey
                lines.append(f"  {val['n']:4d}  {who}  caller {caller}  [{op}]")
                for entry, count in val["entries"].most_common(8):
                    lines.append(f"         {count:4d}  {entry}")

    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Compare a mitmproxy flow dump with a network-stack & registry ETL on their overlapping time."
    )
    parser.add_argument("--flow", required=True, help="mitmproxy flow file (.mitm or a saved flow dump)")
    parser.add_argument("--etl", required=True, help="network-stack / registry .etl file")
    parser.add_argument("--report", help="also write the report to this path")
    parser.add_argument(
        "--basic-info",
        default=_basic_info_path(),
        help="experiment PC identifiers collected by 4-5-BasicStat.py",
    )
    args = parser.parse_args(argv)

    print(f"Reading flows {args.flow}", file=sys.stderr, flush=True)
    flows = read_flows(args.flow)
    print(f"  {len(flows)} flows", file=sys.stderr, flush=True)
    etl = read_etl(args.etl)
    matched, unmatched = correlate(flows, etl)
    reg_rows, reg_leaks = correlate_registry(etl, matched, args.basic_info)
    report = render_report(args.flow, args.etl, etl, matched, unmatched, reg_rows, reg_leaks)
    sys.stdout.write(report)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as handle:
            handle.write(report)
        print(f"Wrote {args.report}", file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())