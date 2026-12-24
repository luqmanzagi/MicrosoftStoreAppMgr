"""Read a network-stack and registry ETL into processes, modules, TCP/UDP connections, and registry events."""

import datetime
import html
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
from collections import defaultdict

FILETIME_EPOCH = datetime.datetime(1601, 1, 1, tzinfo=datetime.timezone.utc)

DATA_RE = re.compile(r'<Data Name="([^"]+)">([^<]*)</Data>')
TIME_RE = re.compile(r'SystemTime="([^"]+)"')
ADDR_RE = re.compile(r"<Address>(0x[0-9A-Fa-f]+)</Address>")
MATCH_RE = re.compile(r"<MatchId>(0x[0-9A-Fa-f]+)</MatchId>")
EVENTID_RE = re.compile(r"<EventID>(\d+)</EventID>")
OPCODE_RE = re.compile(r"<Opcode>([^<]*)</Opcode>")
EXEC_PID_RE = re.compile(r'ProcessID="(\d+)"')

# Microsoft-Windows-Kernel-Registry Event IDs
REG_OP_MAP = {
    1: "create_key",
    2: "open_key",
    3: "delete_key",
    4: "query_key",
    5: "set_value",
    6: "delete_value",
    7: "query_value",
    8: "enumerate_key",
    9: "enumerate_value_key",
    10: "query_multiple_value",
    11: "set_information_key",
    12: "flush_key",
    13: "close_key",
}


def filetime_to_datetime(value):
    return FILETIME_EPOCH + datetime.timedelta(microseconds=int(value) / 10)


def parse_num(value):
    value = (value or "").strip()
    if not value:
        return None
    return int(value, 16) if value.lower().startswith("0x") else int(value)


def norm_ptr(value):
    num = parse_num(value)
    return hex(num) if num else None


def split_addr(value):
    value = value.strip()
    if value.startswith("["):
        host, port = value[1:].split("]:")
        return norm_ip(host), int(port)
    if ":" not in value:
        return None
    host, port = value.rsplit(":", 1)
    return norm_ip(host), int(port)


def norm_ip(value):
    text = (value or "").strip().lower()
    if text.startswith("::ffff:"):
        text = text[7:]
    return text


def _stamp(chunk):
    match = TIME_RE.search(chunk)
    if not match:
        return ""
    # Clock portion only. The offset tracerpt writes is not usable,
    # and ordering is all the module lifetime checks need.
    return match.group(1)[:26]


def _fields(chunk):
    return {key: html.unescape(value.strip()) for key, value in DATA_RE.findall(chunk)}


def _named_opcode(chunk):
    """RenderingInfo opcode name. The System header stores a number instead."""
    named = ""
    for item in OPCODE_RE.findall(chunk):
        text = item.strip()
        if text and not text.isdigit():
            named = text
    return named


def _join_reg_path(base_path, relative_name):
    rel = (relative_name or "").strip("\\")
    if not base_path:
        return rel
    if not rel:
        return base_path
    return f"{base_path.rstrip(chr(92))}\\{rel}"


def xml_path_for(etl_path):
    """XML path for an ETL: sibling xml folder when the ETL lives in etl/."""
    etl_path = os.fspath(etl_path)
    directory, filename = os.path.split(etl_path)
    stem = os.path.splitext(filename)[0]
    parent, folder = os.path.split(directory)
    if folder.lower() == "etl":
        xml_dir = os.path.join(parent, "xml") if parent else "xml"
    else:
        xml_dir = os.path.join(directory, "xml") if directory else "xml"
    return os.path.join(xml_dir, stem + ".xml")


def _convert_etl(etl_path, xml_path):
    print("Converting ETL with tracerpt...", file=sys.stderr, flush=True)
    xml_dir = os.path.dirname(xml_path)
    if xml_dir:
        os.makedirs(xml_dir, exist_ok=True)
    try:
        completed = subprocess.run(
            ["tracerpt", "-l", etl_path, "-o", xml_path, "-of", "XML", "-y"],
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        if exc.filename != "tracerpt":
            raise
        raise RuntimeError(
            "'tracerpt' is a Windows utility and is not available in this "
            "environment. Convert the ETL on Windows with "
            "'tracerpt input.etl -o output.xml -of XML -y', then pass "
            "the resulting XML file to read_etl()."
        ) from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"tracerpt failed ({completed.returncode}): {detail}")


def read_etl(etl_path):
    """Read an ETL or tracerpt-exported XML file.

    An .etl is converted with tracerpt and the XML is kept in the xml
    folder, with the same name and a .xml suffix. A later call on that
    XML skips tracerpt. If tracerpt is not on the system, the ETL is
    read with the etl-parser library.
    """
    etl_path = os.fspath(etl_path)
    if os.path.splitext(etl_path)[1].lower() == ".xml":
        return _parse_xml(etl_path)

    if shutil.which("tracerpt"):
        xml_path = xml_path_for(etl_path)
        _convert_etl(etl_path, xml_path)
        print(f"Wrote {xml_path}", file=sys.stderr, flush=True)
        return _parse_xml(xml_path)

    print("tracerpt not found; reading ETL with etl-parser...", file=sys.stderr, flush=True)
    return _parse_etl(etl_path)


# Provider GUIDs used by the network-stack / registry traces.
_TCPIP_GUID = (0x2F07E2EE, 0x15DB, 0x40F1)
_AFD_GUID = (0xE53C6823, 0x7BB8, 0x44BB)
_REGISTRY_GUID = (0x70EB4F03, 0xC1DE, 0x4F73)
_EVENT_TRACING_GUID = (0xB675EC37, 0xBDB6, 0x4648)


def _wstring(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    raw = getattr(value, "string", None)
    if raw is None:
        return str(value)
    data = bytearray(raw)
    if len(data) >= 2 and data[-2:] == b"\x00\x00":
        data = data[:-2]
    elif data[-1:] == b"\x00":
        data = data[:-1]
    try:
        return data.decode("utf-16le")
    except UnicodeDecodeError:
        return data.decode("utf-8", "replace")


def _captured_text(value):
    raw = bytes(value or b"")
    if not raw:
        return ""
    if len(raw) % 2 == 0:
        try:
            text = raw.decode("utf-16le").rstrip("\x00")
            if text and text.isprintable():
                return text
        except UnicodeDecodeError:
            pass
    return raw.hex()


def _ptr_hex(value):
    if value in (None, "", 0, "0"):
        return None
    if isinstance(value, str):
        return norm_ptr(value)
    return hex(int(value))


def _sockaddr(raw):
    raw = bytes(raw or b"")
    if len(raw) < 8:
        return None
    family = struct.unpack_from("<H", raw, 0)[0]
    port = struct.unpack_from("!H", raw, 2)[0]
    if family == 2:
        return f"{socket.inet_ntoa(raw[4:8])}:{port}"
    if family == 23 and len(raw) >= 24:
        return f"[{socket.inet_ntop(socket.AF_INET6, raw[8:24])}]:{port}"
    return None


def _etl_header_times(etl_bytes):
    """Start, end, boot FILETIME and PerfFreq from the ETL logfile header."""
    from etl.etl import ChunkParser, EtlLogFile

    chunks = EtlLogFile.parse(etl_bytes)
    mof = ChunkParser.parse(chunks[0].payload)[0].value.mof_data
    end = struct.unpack_from("<Q", mof, 16)[0]
    pointer_size = struct.unpack_from("<I", mof, 44)[0]
    times_at = 72 + 172  # fixed fields, then TIME_ZONE_INFORMATION
    if pointer_size == 8 and times_at % 8:
        times_at += 8 - (times_at % 8)
    boot, freq, start = struct.unpack_from("<QQQ", mof, times_at)
    return start, end, boot, freq or 10_000_000


def _qpc_stamp(qpc, boot, freq):
    ticks = int(qpc)
    if freq != 10_000_000:
        ticks = int(ticks * 10_000_000 / freq)
    return filetime_to_datetime(boot + ticks).strftime("%Y-%m-%dT%H:%M:%S.%f")


def _event_guid(event):
    inner = event.source.event_header.provider_id.inner
    return (inner.data1, inner.data2, inner.data3)


def _event_stack(event):
    match_id = 0
    addresses = []
    for item in event.source.extended_data or []:
        if item.ext_type not in (5, 6):
            continue
        raw = bytes(item.data_item)
        width = 4 if item.ext_type == 5 else 8
        if len(raw) < width:
            continue
        item_match = int.from_bytes(raw[:width], "little")
        if item_match:
            match_id = item_match
        addresses.extend(
            int.from_bytes(raw[offset : offset + width], "little")
            for offset in range(width, len(raw) - width + 1, width)
        )
    return match_id, addresses


def _parse_etw_event(event):
    """Decode a manifest ETW payload. Fall back to schema version 0 when needed.

    Installed etl-parser 1.0.1 reads provider_id.data1, but the GUID lives on
    provider_id.inner, so this calls build_etw directly.
    """
    from etl.error import EventIdNotFound, EtwVersionNotFound, GuidNotFound
    from etl.parsers.etw.core import Guid as EtwGuid
    from etl.parsers.etw.core import build_etw

    inner = event.source.event_header.provider_id.inner
    guid = EtwGuid(inner.data1, inner.data2, inner.data3, list(inner.data4))
    desc = event.source.event_header.event_descriptor
    payload = event.source.user_data
    try:
        return build_etw(guid, desc.Id, desc.Version, payload)
    except EtwVersionNotFound:
        try:
            return build_etw(guid, desc.Id, 0, payload)
        except Exception:
            return None
    except (EventIdNotFound, GuidNotFound):
        return None
    except Exception:
        return None


def _parse_etl(etl_path):
    """Read an ETL with etl-parser and return the same structure as _parse_xml."""
    try:
        from etl.error import EventTypeNotFound, GroupNotFound, VersionNotFound
        from etl.etl import IEtlFileObserver, build_from_stream
        from etl.parsers.kernel.image import ImageLoad
        from etl.parsers.kernel.process import (
            ImageLoad as ImageLoadProcess,
            Process_Defunct_TypeGroup1,
            Process_V3_TypeGroup1,
            Process_V4_TypeGroup1,
        )
    except ImportError as exc:
        raise RuntimeError(
            "tracerpt is not available and the etl-parser package is not installed. "
            "Install it with 'pip install etl-parser'."
        ) from exc

    with open(etl_path, "rb") as handle:
        etl_bytes = handle.read()
    try:
        start_ft, end_ft, boot, freq = _etl_header_times(etl_bytes)
        etl_start = filetime_to_datetime(start_ft)
        etl_end = filetime_to_datetime(end_ft)
        reader = build_from_stream(etl_bytes)
    except Exception as exc:
        raise RuntimeError(f"etl-parser failed to read {etl_path}: {exc}") from exc

    print(
        f"ETL window {etl_start.isoformat()} to {etl_end.isoformat()}",
        file=sys.stderr,
        flush=True,
    )

    processes = []
    images = defaultdict(list)
    connections = []
    registry_events = []
    key_handles = {}
    pending = {}
    stacks = {}
    seen = 0
    process_types = (
        Process_V3_TypeGroup1,
        Process_V4_TypeGroup1,
        Process_Defunct_TypeGroup1,
    )
    image_types = (ImageLoad, ImageLoadProcess)

    def note():
        nonlocal seen
        seen += 1
        if seen % 100000 == 0:
            print(
                f"  {seen} events, {len(connections)} connections, {len(registry_events)} registry ops",
                file=sys.stderr,
                flush=True,
            )

    def on_kernel(get_mof, qpc):
        note()
        try:
            mof = get_mof()
        except (GroupNotFound, VersionNotFound, EventTypeNotFound):
            return
        except Exception:
            return
        stamp = _qpc_stamp(qpc, boot, freq)
        # Match the XML path: System Opcode is numeric, so End/UnLoad stay open.
        if isinstance(mof, process_types):
            processes.append(
                {
                    "pid": mof.get_process_id(),
                    "name": mof.get_image_file_name(),
                    "parent": mof.get_parent_id(),
                    "cmd": mof.get_command_line().strip(),
                    "t0": stamp,
                    "t1": None,
                }
            )
            return
        if isinstance(mof, image_types):
            pid = mof.get_process_id()
            base = mof.get_image_base()
            size = mof.get_image_size()
            images[pid].append(
                {
                    "base": base,
                    "end": base + size,
                    "file": mof.get_image_filename(),
                    "t0": stamp,
                    "t1": None,
                }
            )

    def on_event(event):
        note()
        guid = _event_guid(event)
        desc = event.source.event_header.event_descriptor
        event_id = desc.Id
        exec_pid = event.get_process_id()
        stamp = _qpc_stamp(event.get_timestamp(), boot, freq)
        match_id, stack = _event_stack(event)

        if guid == _EVENT_TRACING_GUID:
            if match_id:
                stacks[match_id] = (stack, exec_pid)
            record = pending.get(match_id)
            if record is not None and "ustack" not in record:
                record["ustack"] = stack
                record["ustack_pid"] = exec_pid
            return

        etw = _parse_etw_event(event)
        if etw is None:
            return
        src = etw.source

        if guid == _REGISTRY_GUID:
            op_name = REG_OP_MAP.get(event_id)
            if not op_name:
                return
            key_obj = _ptr_hex(src.get("KeyObject") if hasattr(src, "get") else getattr(src, "KeyObject", None))
            base_obj = _ptr_hex(getattr(src, "BaseObject", None))
            rel_name = _wstring(getattr(src, "RelativeName", None) or getattr(src, "KeyName", None))
            if event_id in (1, 2):
                base_path = key_handles.get(base_obj, "") if base_obj else ""
                full_path = _join_reg_path(base_path, rel_name)
                if key_obj and full_path:
                    key_handles[key_obj] = full_path
            elif event_id == 13:
                if key_obj:
                    key_handles.pop(key_obj, None)
                return
            if event_id not in (1, 3, 5, 6, 7):
                return
            resolved_path = key_handles.get(key_obj) or _join_reg_path(
                key_handles.get(base_obj, ""), rel_name
            )
            reg_record = {
                "eid": event_id,
                "op": op_name,
                "opcode": op_name,
                "pid": exec_pid,
                "key": resolved_path,
                "value": _wstring(getattr(src, "ValueName", None)),
                "type": getattr(src, "Type", None),
                "data": _captured_text(getattr(src, "CapturedData", None)),
                "status": getattr(src, "Status", None),
                "t": stamp,
            }
            if stack:
                reg_record["ustack"] = stack
                reg_record["ustack_pid"] = exec_pid
            registry_events.append(reg_record)
            if match_id:
                pending[match_id] = reg_record
                if "ustack" not in reg_record and match_id in stacks:
                    reg_record["ustack"], reg_record["ustack_pid"] = stacks[match_id]
            return

        if guid == _AFD_GUID:
            if "Address" not in src:
                return
            if int(getattr(src, "EnterExit", 0) or 0) == 1:
                return
            if event_id not in (1007, 1013, 1018, 1021):
                return
            parsed = split_addr(_sockaddr(src.Address) or "")
            if not parsed:
                return
            remote_ip, remote_port = parsed
            if remote_port == 443:
                return
            field_pid = int(getattr(src, "Pid", 0) or getattr(src, "ProcessId", 0) or 0)
            pid = exec_pid or field_pid
            record = {
                "eid": event_id,
                "pid": pid,
                "lip": "",
                "lp": None,
                "rip": remote_ip,
                "rp": remote_port,
                "proto": "udp",
                "t": stamp,
            }
            if stack:
                record["ustack"] = stack
                record["ustack_pid"] = pid
            connections.append(record)
            if match_id:
                pending[match_id] = record
                if "ustack" not in record and match_id in stacks:
                    record["ustack"], record["ustack_pid"] = stacks[match_id]
            return

        if guid != _TCPIP_GUID:
            return
        if "LocalAddress" not in src or "RemoteAddress" not in src:
            return
        local_parsed = split_addr(_sockaddr(src.LocalAddress) or "")
        remote_parsed = split_addr(_sockaddr(src.RemoteAddress) or "")
        if not local_parsed or not remote_parsed:
            return
        local_ip, local_port = local_parsed
        remote_ip, remote_port = remote_parsed
        field_pid = int(getattr(src, "Pid", 0) or getattr(src, "ProcessId", 0) or 0)
        if event_id in (1002, 1031):
            pid = exec_pid or field_pid
        else:
            pid = field_pid
        record = {
            "eid": event_id,
            "pid": pid,
            "lip": local_ip,
            "lp": local_port,
            "rip": remote_ip,
            "rp": remote_port,
            "proto": "tcp",
            "t": stamp,
        }
        connections.append(record)
        if match_id:
            pending[match_id] = record
            if match_id in stacks:
                record["ustack"], record["ustack_pid"] = stacks[match_id]

    class _Observer(IEtlFileObserver):
        def on_system_trace(self, event):
            on_kernel(event.get_mof, event.source.system_header.system_time)

        def on_perfinfo_trace(self, event):
            on_kernel(event.get_mof, event.get_timestamp())

        def on_trace_record(self, event):
            note()

        def on_event_record(self, event):
            on_event(event)

        def on_win_trace(self, event):
            note()

    try:
        reader.parse(_Observer())
    except Exception as exc:
        raise RuntimeError(f"etl-parser failed while reading {etl_path}: {exc}") from exc

    print(
        f"Parsed {seen} events, {len(processes)} process records, "
        f"{len(connections)} connection rows, {len(registry_events)} registry rows",
        file=sys.stderr,
        flush=True,
    )
    return {
        "start": etl_start,
        "end": etl_end,
        "processes": processes,
        "images": images,
        "connections": connections,
        "registry": registry_events,
    }


def _parse_xml(xml_path):
    processes = []
    images = defaultdict(list)
    connections = []
    registry_events = []
    key_handles = {}  # KeyObject hex ptr -> resolved full registry path
    pending = {}
    etl_start = None
    etl_end = None
    seen = 0

    buf = []
    with open(xml_path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not buf:
                if "<Event " in line:
                    buf = [line]
                continue
            buf.append(line)
            if "</Event>" not in line:
                continue
            chunk = "".join(buf)
            buf = []
            seen += 1
            if seen % 100000 == 0:
                print(
                    f"  {seen} events, {len(connections)} connections, {len(registry_events)} registry ops",
                    file=sys.stderr,
                    flush=True,
                )

            if etl_start is None and "StartTime" in chunk and "BufferSize" in chunk:
                fields = _fields(chunk)
                if "StartTime" in fields and "EndTime" in fields:
                    etl_start = filetime_to_datetime(fields["StartTime"])
                    etl_end = filetime_to_datetime(fields["EndTime"])
                    print(
                        f"ETL window {etl_start.isoformat()} to {etl_end.isoformat()}",
                        file=sys.stderr,
                        flush=True,
                    )

            is_user_stack = "Microsoft-Windows-Kernel-EventTracing" in chunk
            is_process = "ImageFileName" in chunk and "UniqueProcessKey" in chunk
            is_image = "ImageBase" in chunk and "ImageSize" in chunk and "FileName" in chunk
            is_tcp = "Microsoft-Windows-TCPIP" in chunk and "RemoteAddress" in chunk
            is_udp = "Microsoft-Windows-Winsock-AFD" in chunk and 'Name="Address"' in chunk
            is_reg = "Microsoft-Windows-Kernel-Registry" in chunk
            if not (is_user_stack or is_process or is_image or is_tcp or is_udp or is_reg):
                continue

            stamp = _stamp(chunk)
            if is_user_stack:
                match = MATCH_RE.search(chunk)
                if not match:
                    continue
                record = pending.get(match.group(1))
                if record is not None and "ustack" not in record:
                    exec_pid = EXEC_PID_RE.search(chunk)
                    record["ustack"] = [int(item, 16) for item in ADDR_RE.findall(chunk)]
                    record["ustack_pid"] = int(exec_pid.group(1)) if exec_pid else None
                continue

            fields = _fields(chunk)
            opcode_match = OPCODE_RE.search(chunk)
            opcode = opcode_match.group(1).strip() if opcode_match else ""

            if is_process:
                pid = parse_num(fields.get("ProcessId", ""))
                if pid is None:
                    continue
                if opcode in ("End", "DCEnd", "Terminate"):
                    for record in reversed(processes):
                        if record["pid"] == pid and record["t1"] is None:
                            record["t1"] = stamp
                            break
                else:
                    processes.append(
                        {
                            "pid": pid,
                            "name": fields.get("ImageFileName", ""),
                            "parent": parse_num(fields.get("ParentId", "") or "0"),
                            "cmd": fields.get("CommandLine", ""),
                            "t0": stamp,
                            "t1": None,
                        }
                    )
                continue

            if is_image:
                pid = parse_num(fields.get("ProcessId", ""))
                base = parse_num(fields.get("ImageBase", ""))
                size = parse_num(fields.get("ImageSize", ""))
                if pid is None or base is None or size is None:
                    continue
                if opcode in ("UnLoad", "Unload", "DCEnd"):
                    for record in reversed(images[pid]):
                        if record["base"] == base and record["t1"] is None:
                            record["t1"] = stamp
                            break
                else:
                    images[pid].append(
                        {
                            "base": base,
                            "end": base + size,
                            "file": fields.get("FileName", ""),
                            "t0": stamp,
                            "t1": None,
                        }
                    )
                continue

            event_match = EVENTID_RE.search(chunk)
            event_id = int(event_match.group(1)) if event_match else None
            exec_match = EXEC_PID_RE.search(chunk)
            exec_pid = int(exec_match.group(1)) if exec_match else 0

            if is_reg:
                op_name = REG_OP_MAP.get(event_id)
                if not op_name:
                    continue

                key_obj = norm_ptr(fields.get("KeyObject"))
                base_obj = norm_ptr(fields.get("BaseObject"))
                rel_name = fields.get("RelativeName") or ""

                # Track KeyObject handle -> full path lifecycle
                if event_id in (1, 2):  # CreateKey / OpenKey
                    base_path = key_handles.get(base_obj, "") if base_obj else ""
                    full_path = _join_reg_path(base_path, rel_name)
                    if key_obj and full_path:
                        key_handles[key_obj] = full_path
                elif event_id == 13:  # CloseKey
                    if key_obj:
                        key_handles.pop(key_obj, None)
                    continue

                # Only emit privacy-relevant mutations and value reads (skip noisy open/close/enum)
                if event_id not in (1, 3, 5, 6, 7):
                    continue

                resolved_path = key_handles.get(key_obj) or _join_reg_path(
                    key_handles.get(base_obj, ""), rel_name
                )
                inline_stack = [int(item, 16) for item in ADDR_RE.findall(chunk)]

                reg_record = {
                    "eid": event_id,
                    "op": op_name,
                    "opcode": _named_opcode(chunk) or opcode,
                    "pid": exec_pid,
                    "key": resolved_path,
                    "value": fields.get("ValueName") or "",
                    "type": parse_num(fields.get("Type")),
                    "data": fields.get("CapturedData") or "",
                    "status": parse_num(fields.get("Status")),
                    "t": stamp,
                }
                if inline_stack:
                    reg_record["ustack"] = inline_stack
                    reg_record["ustack_pid"] = exec_pid

                registry_events.append(reg_record)
                match = MATCH_RE.search(chunk)
                if match and int(match.group(1), 16) != 0:
                    pending[match.group(1)] = reg_record
                continue

            field_pid = parse_num(fields.get("Pid") or fields.get("ProcessId") or "0") or 0
            if is_udp:
                # Enter and exit are both logged. The entry stack is the caller.
                if (fields.get("EnterExit") or "").strip() == "1":
                    continue
                if event_id not in (1007, 1013, 1018, 1021):
                    continue
                parsed = split_addr(fields.get("Address") or "")
                if not parsed:
                    continue
                remote_ip, remote_port = parsed
                # QUIC. Connected QUIC data is AfdSend and is not collected.
                # A sendto or connect aimed at UDP/443 is the same traffic.
                if remote_port == 443:
                    continue
                local_ip, local_port = "", None
                pid = exec_pid or field_pid
                proto = "udp"
                inline_stack = [int(item, 16) for item in ADDR_RE.findall(chunk)]
            else:
                remote = fields.get("RemoteAddress")
                local = fields.get("LocalAddress")
                if not remote or not local:
                    continue
                local_parsed = split_addr(local)
                remote_parsed = split_addr(remote)
                if not local_parsed or not remote_parsed:
                    continue
                local_ip, local_port = local_parsed
                remote_ip, remote_port = remote_parsed
                # 1002 has no Pid field. 1031 reports ProcessId 0. On both, the
                # executing process is the caller. Rundown event 1300 is logged
                # by the trace session, so only its Pid field owns the socket.
                if event_id in (1002, 1031):
                    pid = exec_pid or field_pid
                else:
                    pid = field_pid
                proto = "tcp"
                inline_stack = None
            record = {
                "eid": event_id,
                "pid": pid,
                "lip": local_ip,
                "lp": local_port,
                "rip": remote_ip,
                "rp": remote_port,
                "proto": proto,
                "t": stamp,
            }
            if inline_stack:
                record["ustack"] = inline_stack
                record["ustack_pid"] = pid
            connections.append(record)
            match = MATCH_RE.search(chunk)
            if match and int(match.group(1), 16) != 0:
                pending[match.group(1)] = record

    print(
        f"Parsed {seen} events, {len(processes)} process records, "
        f"{len(connections)} connection rows, {len(registry_events)} registry rows",
        file=sys.stderr,
        flush=True,
    )
    return {
        "start": etl_start,
        "end": etl_end,
        "processes": processes,
        "images": images,
        "connections": connections,
        "registry": registry_events,
    }