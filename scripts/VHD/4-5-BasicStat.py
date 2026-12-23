#!/usr/bin/env python3
"""
Collect basic system information for Windows machines.
Includes: username, system name, machine ID, Windows version, laptop brand/series,
MAC address, private IP, public IP, geolocation (latitude/longitude), each
monitor resolution plus the combined desktop size, hardware identifiers (BIOS, CPUID, motherboard,
disk/display/network/PnP device names, fans, CPU cache, voltage probes, and
temperature sensors), and the registry device identifiers compared when looking
for leaked values.
"""

import json
import os
import platform
import socket
import subprocess
import sys
from typing import Dict, Optional

import psutil
import requests


def get_windows_username() -> str:
    """Get the current Windows username."""
    try:
        return os.getlogin()
    except (OSError, AttributeError):
        return os.environ.get("USERNAME", os.environ.get("USER", "Unknown"))


def get_windows_version() -> str:
    """Get Windows version information."""
    try:
        version_info = platform.platform()
        return version_info
    except Exception:
        return "Unknown"


def get_system_name() -> str:
    """Get the system/computer name (hostname)."""
    try:
        # Try platform.node() first
        hostname = platform.node()
        if hostname:
            return hostname
    except Exception:
        pass
    
    try:
        # Fallback to socket.gethostname()
        hostname = socket.gethostname()
        if hostname:
            return hostname
    except Exception:
        pass
    
    try:
        # Try WMI as last resort
        result = subprocess.run(
            ["wmic", "computersystem", "get", "name", "/format:list"],
            capture_output=True,
            text=True,
            timeout=5
        )
        if result.returncode == 0:
            for line in result.stdout.split("\n"):
                if line.startswith("Name="):
                    name = line.split("=", 1)[1].strip()
                    if name:
                        return name
    except (subprocess.TimeoutExpired, subprocess.SubprocessError, FileNotFoundError):
        pass
    
    return "Unknown"


def get_machine_id() -> str:
    """Get the machine ID/UUID (unique identifier for the system)."""
    try:
        # Try WMI to get UUID from ComputerSystemProduct
        result = subprocess.run(
            ["wmic", "csproduct", "get", "uuid", "/format:list"],
            capture_output=True,
            text=True,
            timeout=5
        )
        if result.returncode == 0:
            for line in result.stdout.split("\n"):
                if line.startswith("UUID="):
                    uuid = line.split("=", 1)[1].strip()
                    if uuid and uuid.upper() != "FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF":
                        return uuid
    except (subprocess.TimeoutExpired, subprocess.SubprocessError, FileNotFoundError):
        pass
    
    try:
        # Try PowerShell to get MachineGuid from registry
        ps_cmd = (
            "Get-ItemProperty -Path 'HKLM:\\SOFTWARE\\Microsoft\\Cryptography' "
            "-Name MachineGuid | Select-Object -ExpandProperty MachineGuid"
        )
        result = subprocess.run(
            ["powershell", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=5
        )
        if result.returncode == 0:
            machine_guid = result.stdout.strip()
            if machine_guid:
                return machine_guid
    except (subprocess.TimeoutExpired, subprocess.SubprocessError, FileNotFoundError):
        pass
    
    try:
        # Alternative: Try using wmic computersystem get UUID
        result = subprocess.run(
            ["wmic", "computersystem", "get", "UUID", "/format:list"],
            capture_output=True,
            text=True,
            timeout=5
        )
        if result.returncode == 0:
            for line in result.stdout.split("\n"):
                if line.startswith("UUID="):
                    uuid = line.split("=", 1)[1].strip()
                    if uuid and uuid.upper() != "FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF":
                        return uuid
    except (subprocess.TimeoutExpired, subprocess.SubprocessError, FileNotFoundError):
        pass
    
    return "Unknown"


def get_laptop_brand_series() -> Dict[str, str]:
    """Get laptop brand and series/model using WMI."""
    brand = "Unknown"
    series = "Unknown"
    
    try:
        # Try using wmic command
        result = subprocess.run(
            ["wmic", "computersystem", "get", "manufacturer,model", "/format:list"],
            capture_output=True,
            text=True,
            timeout=5
        )
        if result.returncode == 0:
            output = result.stdout
            for line in output.split("\n"):
                if line.startswith("Manufacturer="):
                    brand = line.split("=", 1)[1].strip() or "Unknown"
                elif line.startswith("Model="):
                    series = line.split("=", 1)[1].strip() or "Unknown"
    except (subprocess.TimeoutExpired, subprocess.SubprocessError, FileNotFoundError):
        pass
    
    # If wmic didn't work, try alternative method
    if brand == "Unknown" or series == "Unknown":
        try:
            # Try using Get-CimInstance via PowerShell
            ps_cmd = (
                "Get-CimInstance -ClassName Win32_ComputerSystem | "
                "Select-Object -ExpandProperty Manufacturer,Model | "
                "ForEach-Object { $_.Manufacturer; $_.Model }"
            )
            result = subprocess.run(
                ["powershell", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                lines = [l.strip() for l in result.stdout.strip().split("\n") if l.strip()]
                if len(lines) >= 2:
                    if brand == "Unknown":
                        brand = lines[0] or "Unknown"
                    if series == "Unknown":
                        series = lines[1] if len(lines) > 1 else "Unknown"
        except (subprocess.TimeoutExpired, subprocess.SubprocessError, FileNotFoundError):
            pass
    
    return {"brand": brand, "series": series}


def get_mac_address() -> str:
    """Get the MAC address of the primary network interface."""
    try:
        # Get all network interfaces
        interfaces = psutil.net_if_addrs()
        
        # Prefer Ethernet, then Wi-Fi, then any active interface
        for interface_name in ["Ethernet", "Wi-Fi", "Local Area Connection"]:
            if interface_name in interfaces:
                for addr in interfaces[interface_name]:
                    if addr.family == psutil.AF_LINK:  # MAC address
                        return addr.address
        
        # If preferred interfaces not found, get first available MAC
        for interface_name, addrs in interfaces.items():
            # Skip loopback and virtual interfaces
            if "Loopback" in interface_name or "Virtual" in interface_name:
                continue
            for addr in addrs:
                if addr.family == psutil.AF_LINK:
                    return addr.address
        
        return "Unknown"
    except Exception:
        return "Unknown"


def get_private_ip() -> str:
    """Get the private IP address of the primary network interface (like ipconfig)."""
    # Method 1: Use ipconfig command (most reliable, matches what user sees)
    try:
        result = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            text=True,
            timeout=5
        )
        if result.returncode == 0:
            output = result.stdout
            # Look for IPv4 Address in the output
            # Prefer non-autoconfiguration addresses
            lines = output.split("\n")
            ipv4_addresses = []
            for i, line in enumerate(lines):
                if "IPv4 Address" in line or "IPv4 地址" in line:
                    # Extract IP address
                    parts = line.split(":")
                    if len(parts) >= 2:
                        ip = parts[1].strip().split("(")[0].strip()  # Remove any trailing info in parentheses
                        if ip and ip != "127.0.0.1":
                            # Check if it's not an autoconfiguration address
                            if i + 1 < len(lines) and "Autoconfiguration" not in lines[i + 1]:
                                ipv4_addresses.append((ip, False))
                            else:
                                ipv4_addresses.append((ip, True))
            
            # Return first non-autoconfiguration IP, or first IP if all are autoconfig
            if ipv4_addresses:
                # Sort: non-autoconfig first
                ipv4_addresses.sort(key=lambda x: x[1])
                return ipv4_addresses[0][0]
    except (subprocess.TimeoutExpired, subprocess.SubprocessError, FileNotFoundError):
        pass
    
    # Method 2: Use PowerShell Get-NetIPAddress
    try:
        ps_cmd = (
            "Get-NetIPAddress -AddressFamily IPv4 | "
            "Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } | "
            "Sort-Object InterfaceIndex | "
            "Select-Object -First 1 -ExpandProperty IPAddress"
        )
        result = subprocess.run(
            ["powershell", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=5
        )
        if result.returncode == 0:
            ip = result.stdout.strip()
            if ip and ip != "127.0.0.1":
                return ip
    except (subprocess.TimeoutExpired, subprocess.SubprocessError, FileNotFoundError):
        pass
    
    # Method 3: Use psutil (fallback)
    try:
        # Get all network interfaces with their stats
        interfaces = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
        
        # Find active interfaces (prefer those with high speed/active status)
        active_interfaces = []
        for interface_name, addrs in interfaces.items():
            # Skip loopback and virtual interfaces
            if "Loopback" in interface_name or "Virtual" in interface_name or "Teredo" in interface_name:
                continue
            
            # Check if interface is up
            is_up = False
            if interface_name in stats:
                is_up = stats[interface_name].isup
            
            # Get IPv4 address
            for addr in addrs:
                if addr.family == psutil.AF_INET:  # IPv4
                    ip = addr.address
                    # Skip localhost and link-local addresses
                    if ip and ip != "127.0.0.1" and not ip.startswith("169.254."):
                        active_interfaces.append((interface_name, ip, is_up))
        
        # Prefer Ethernet, then Wi-Fi, then any active interface
        preferred_names = ["Ethernet", "Wi-Fi", "Local Area Connection", "Wireless", "WLAN"]
        for preferred in preferred_names:
            for iface_name, ip, is_up in active_interfaces:
                if preferred.lower() in iface_name.lower():
                    return ip
        
        # If no preferred interface found, get first active one
        for iface_name, ip, is_up in active_interfaces:
            if is_up:
                return ip
        
        # If no active interface, return first available
        if active_interfaces:
            return active_interfaces[0][1]
    except Exception:
        pass
    
    # Method 4: Fallback - try to get IP by connecting to a remote address
    try:
        # Connect to a remote address to determine local IP
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.1)
        try:
            # Doesn't actually connect, just determines local IP
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            if ip and ip != "127.0.0.1":
                return ip
        except Exception:
            s.close()
    except Exception:
        pass
    
    return "Unknown"


def get_public_ip() -> str:
    """Get the public IP address using an external service."""
    services = [
        "https://api.ipify.org",
        "https://icanhazip.com",
        "https://ifconfig.me/ip",
    ]
    
    for service in services:
        try:
            response = requests.get(service, timeout=5)
            if response.status_code == 200:
                ip = response.text.strip()
                if ip:
                    return ip
        except (requests.RequestException, Exception):
            continue
    
    return "Unknown"


def get_geolocation(ip: Optional[str] = None) -> Dict:
    """Get geolocation data (latitude, longitude, regionName, city, zip, isp) based on IP address."""
    if not ip or ip == "Unknown":
        ip = get_public_ip()
    
    if ip == "Unknown":
        return {
            "latitude": None,
            "longitude": None,
            "regionName": None,
            "city": None,
            "zip": None,
            "isp": None,
        }
    
    services = [
        f"http://ip-api.com/json/{ip}",
        f"https://ipapi.co/{ip}/json/",
    ]
    
    for service in services:
        try:
            response = requests.get(service, timeout=5)
            if response.status_code == 200:
                data = response.json()
                
                # Try ip-api.com format
                if "lat" in data and "lon" in data:
                    lat = data.get("lat")
                    lon = data.get("lon")
                    if lat and lon:
                        return {
                            "latitude": float(lat),
                            "longitude": float(lon),
                            "regionName": data.get("regionName") or data.get("region") or None,
                            "city": data.get("city") or None,
                            "zip": data.get("zip") or data.get("postal") or None,
                            "isp": data.get("isp") or data.get("org") or None,
                        }
                
                # Try ipapi.co format
                if "latitude" in data and "longitude" in data:
                    lat = data.get("latitude")
                    lon = data.get("longitude")
                    if lat is not None and lon is not None:
                        return {
                            "latitude": float(lat),
                            "longitude": float(lon),
                            "regionName": data.get("region") or data.get("regionName") or None,
                            "city": data.get("city") or None,
                            "zip": data.get("postal") or data.get("zip") or None,
                            "isp": data.get("org") or data.get("isp") or None,
                        }
        except (requests.RequestException, ValueError, KeyError, Exception):
            continue
    
    return {
        "latitude": None,
        "longitude": None,
        "regionName": None,
        "city": None,
        "zip": None,
        "isp": None,
    }


def _run_powershell(script: str, timeout: int = 30, executable: str = "powershell") -> Optional[str]:
    """Run a PowerShell command and return stdout, or None on failure."""
    try:
        result = subprocess.run(
            [
                executable,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; " + script,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (subprocess.TimeoutExpired, subprocess.SubprocessError, FileNotFoundError, OSError):
        return None
    return None


def _json_text(raw: str) -> str:
    """Keep the JSON document if the host wrote extra text around it."""
    text = raw.lstrip("\ufeff").strip()
    start = text.find("{")
    start_list = text.find("[")
    if start_list >= 0 and (start < 0 or start_list < start):
        start = start_list
    end_obj = text.rfind("}")
    end_list = text.rfind("]")
    end = end_obj if end_obj > end_list else end_list
    if start >= 0 and end > start:
        return text[start:end + 1]
    return text


def _as_list(value) -> list:
    """Normalize a JSON value that PowerShell may emit as one object or an array."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _rows(value, fields) -> list:
    """Copy selected fields from CIM rows and drop empty ones."""
    rows = []
    for item in _as_list(value):
        if not isinstance(item, dict):
            continue
        row = {new: item.get(old) for old, new in fields}
        if any(v not in (None, "") for v in row.values()):
            rows.append(row)
    return rows


def _u32(value) -> int:
    return int(value) & 0xFFFFFFFF


def _cpuid_chars(*dwords: int) -> str:
    raw = b"".join(_u32(part).to_bytes(4, "little") for part in dwords)
    return raw.decode("ascii", errors="replace").replace("\x00", "").strip()


def _decode_cpuid(leaves: list) -> Dict:
    """Turn raw CPUID registers into vendor, brand, and hypervisor fields."""
    by_leaf = {}
    formatted = []
    for leaf in leaves:
        if not isinstance(leaf, dict):
            continue
        leaf_id = _u32(leaf.get("leaf", 0))
        eax = _u32(leaf.get("eax", 0))
        ebx = _u32(leaf.get("ebx", 0))
        ecx = _u32(leaf.get("ecx", 0))
        edx = _u32(leaf.get("edx", 0))
        by_leaf[leaf_id] = (eax, ebx, ecx, edx)
        formatted.append({
            "leaf": f"0x{leaf_id:08X}",
            "eax": f"0x{eax:08X}",
            "ebx": f"0x{ebx:08X}",
            "ecx": f"0x{ecx:08X}",
            "edx": f"0x{edx:08X}",
        })

    vendor = None
    brand = None
    hypervisor_bit = None
    hypervisor_vendor = None

    # Leaf 0 stores the vendor string as EBX, EDX, ECX.
    if 0 in by_leaf:
        _, ebx, ecx, edx = by_leaf[0]
        vendor = _cpuid_chars(ebx, edx, ecx) or None

    brand_parts = []
    for leaf_id in (0x80000002, 0x80000003, 0x80000004):
        if leaf_id in by_leaf:
            brand_parts.append(_cpuid_chars(*by_leaf[leaf_id]))
    if brand_parts:
        brand = "".join(brand_parts).strip() or None

    if 1 in by_leaf:
        _, _, ecx, _ = by_leaf[1]
        hypervisor_bit = bool(ecx & 0x80000000)
        # Leaf 0x40000000 stores the hypervisor vendor as EBX, ECX, EDX.
        if hypervisor_bit and 0x40000000 in by_leaf:
            _, ebx, ecx, edx = by_leaf[0x40000000]
            hypervisor_vendor = _cpuid_chars(ebx, ecx, edx) or None

    return {
        "vendor": vendor,
        "brand": brand,
        "hypervisor_bit": hypervisor_bit,
        "hypervisor_vendor": hypervisor_vendor,
        "leaves": formatted,
    }


def get_hardware_fingerprint() -> Dict:
    """Collect BIOS, CPUID, motherboard, I/O device names, and sensor classes.

    CPUID register dumps use the .NET X86Base.CpuId API when this PowerShell
    host provides it. ProcessorId, vendor, and feature set from WMI and the
    CPU registry are always included.
    """
    script = r"""
$ErrorActionPreference = 'SilentlyContinue'

function Take($items, $props) {
    return @($items | Select-Object -Property $props)
}

$bios = Get-CimInstance Win32_BIOS | Select-Object -First 1
$board = Get-CimInstance Win32_BaseBoard | Select-Object -First 1
$computer = Get-CimInstance Win32_ComputerSystem | Select-Object -First 1
$product = Get-CimInstance Win32_ComputerSystemProduct | Select-Object -First 1
$enclosure = Get-CimInstance Win32_SystemEnclosure | Select-Object -First 1
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$biosReg = Get-ItemProperty 'HKLM:\HARDWARE\DESCRIPTION\System\BIOS'
$cpuReg = Get-ItemProperty 'HKLM:\HARDWARE\DESCRIPTION\System\CentralProcessor\0'

$disks = Take (Get-CimInstance Win32_DiskDrive) @(
    'Model', 'Manufacturer', 'InterfaceType', 'SerialNumber', 'PNPDeviceID', 'MediaType', 'Size'
)
$displays = Take (Get-CimInstance Win32_VideoController) @(
    'Name', 'AdapterCompatibility', 'VideoProcessor', 'PNPDeviceID', 'DriverVersion'
)
$adapters = Take (Get-CimInstance Win32_NetworkAdapter | Where-Object { $_.Name }) @(
    'Name', 'Manufacturer', 'MACAddress', 'PNPDeviceID', 'AdapterType', 'PhysicalAdapter'
)
$controllers = @()
$controllers += Take (Get-CimInstance Win32_SCSIController) @('Name', 'Manufacturer', 'PNPDeviceID')
$controllers += Take (Get-CimInstance Win32_IDEController) @('Name', 'Manufacturer', 'PNPDeviceID')
$pnpClasses = @(
    'System', 'Computer', 'DiskDrive', 'Display', 'Net', 'SCSIAdapter', 'HDC',
    'CDROM', 'MEDIA', 'USB', 'Processor', 'Firmware', 'Monitor'
)
$pnp = Take (Get-CimInstance Win32_PnPEntity | Where-Object {
    $_.Name -and ($pnpClasses -contains $_.PNPClass)
}) @('Name', 'PNPClass', 'Manufacturer', 'PNPDeviceID')
$fans = Take (Get-CimInstance Win32_Fan) @(
    'DeviceID', 'Name', 'Status', 'DesiredSpeed', 'VariableSpeed'
)
$cacheMemory = Take (Get-CimInstance Win32_CacheMemory) @(
    'DeviceID', 'Purpose', 'Level', 'InstalledSize', 'MaxCacheSize', 'CacheType'
)
$voltageProbes = Take (Get-CimInstance Win32_VoltageProbe) @(
    'DeviceID', 'Name', 'Status', 'Description', 'CurrentReading', 'NominalReading'
)
$temperatureSensors = Take (Get-CimInstance CIM_TemperatureSensor) @(
    'DeviceID', 'Name', 'Caption', 'Status', 'Description', 'CurrentReading'
)

$featureSet = $null
if ($cpuReg.FeatureSet -ne $null) { $featureSet = '{0:X8}' -f [uint32]$cpuReg.FeatureSet }
$updateRevision = $null
if ($cpuReg.'Update Revision' -is [byte[]]) {
    $updateRevision = ($cpuReg.'Update Revision' | ForEach-Object { '{0:X2}' -f $_ }) -join ''
}

$payload = [pscustomobject]@{
    bios = [pscustomobject]@{
        manufacturer = $bios.Manufacturer
        name = $bios.Name
        version = $bios.Version
        smbios_version = $bios.SMBIOSBIOSVersion
        serial_number = $bios.SerialNumber
        release_date = $(if ($bios.ReleaseDate) { $bios.ReleaseDate.ToString('yyyy-MM-dd') })
        bios_version = $(if ($bios.BIOSVersion) { ($bios.BIOSVersion -join ' | ') })
        registry = [pscustomobject]@{
            bios_vendor = $biosReg.BIOSVendor
            bios_version = $biosReg.BIOSVersion
            bios_release_date = $biosReg.BIOSReleaseDate
            system_manufacturer = $biosReg.SystemManufacturer
            system_product_name = $biosReg.SystemProductName
            system_family = $biosReg.SystemFamily
            system_sku = $biosReg.SystemSKU
            system_version = $biosReg.SystemVersion
            baseboard_manufacturer = $biosReg.BaseBoardManufacturer
            baseboard_product = $biosReg.BaseBoardProduct
            baseboard_version = $biosReg.BaseBoardVersion
        }
    }
    motherboard = [pscustomobject]@{
        manufacturer = $board.Manufacturer
        product = $board.Product
        version = $board.Version
        serial_number = $board.SerialNumber
    }
    system = [pscustomobject]@{
        manufacturer = $computer.Manufacturer
        model = $computer.Model
        family = $computer.SystemFamily
        system_type = $computer.SystemType
        pc_system_type = $computer.PCSystemType
        hypervisor_present = [bool]$computer.HypervisorPresent
    }
    system_product = [pscustomobject]@{
        vendor = $product.Vendor
        name = $product.Name
        version = $product.Version
        identifying_number = $product.IdentifyingNumber
        uuid = $product.UUID
    }
    enclosure = [pscustomobject]@{
        manufacturer = $enclosure.Manufacturer
        serial_number = $enclosure.SerialNumber
        chassis_types = @($enclosure.ChassisTypes)
    }
    cpu = [pscustomobject]@{
        name = $cpu.Name
        manufacturer = $cpu.Manufacturer
        description = $cpu.Description
        processor_id = $cpu.ProcessorId
        family = $cpu.Family
        stepping = $cpu.Stepping
        architecture = $cpu.Architecture
        cores = $cpu.NumberOfCores
        logical_processors = $cpu.NumberOfLogicalProcessors
        virtualization_firmware_enabled = $cpu.VirtualizationFirmwareEnabled
        vm_monitor_mode_extensions = $cpu.VMMonitorModeExtensions
        second_level_address_translation = $cpu.SecondLevelAddressTranslationExtensions
        vendor_identifier = $cpuReg.VendorIdentifier
        identifier = $cpuReg.Identifier
        processor_name_string = $cpuReg.ProcessorNameString
        feature_set = $featureSet
        mhz = $cpuReg.'~MHz'
        update_revision = $updateRevision
    }
    io_devices = [pscustomobject]@{
        disks = $disks
        displays = $displays
        network_adapters = $adapters
        controllers = $controllers
        pnp = $pnp
    }
    sensors = [pscustomobject]@{
        fans = $fans
        cache_memory = $cacheMemory
        voltage_probes = $voltageProbes
        temperature_sensors = $temperatureSensors
    }
}
$payload | ConvertTo-Json -Depth 6 -Compress
"""
    raw = _run_powershell(script, timeout=45)
    if not raw:
        return {}

    try:
        data = json.loads(_json_text(raw))
    except json.JSONDecodeError:
        return {}

    if not isinstance(data, dict):
        return {}

    io_devices = data.get("io_devices") or {}
    cpu = data.get("cpu") or {}
    system = data.get("system") or {}
    cpuid = _decode_cpuid(_query_cpuid_leaves())
    cpuid["processor_id"] = cpu.get("processor_id")
    cpuid["vendor_identifier"] = cpu.get("vendor_identifier")
    cpuid["identifier"] = cpu.get("identifier")
    cpuid["feature_set"] = cpu.get("feature_set")
    cpuid["hypervisor_present"] = system.get("hypervisor_present")
    data["cpuid"] = cpuid
    data["io_devices"] = {
        "disks": _rows(io_devices.get("disks"), (
            ("Model", "model"),
            ("Manufacturer", "manufacturer"),
            ("InterfaceType", "interface_type"),
            ("SerialNumber", "serial_number"),
            ("PNPDeviceID", "pnp_device_id"),
            ("MediaType", "media_type"),
            ("Size", "size"),
        )),
        "displays": _rows(io_devices.get("displays"), (
            ("Name", "name"),
            ("AdapterCompatibility", "adapter_compatibility"),
            ("VideoProcessor", "video_processor"),
            ("PNPDeviceID", "pnp_device_id"),
            ("DriverVersion", "driver_version"),
        )),
        "network_adapters": _rows(io_devices.get("network_adapters"), (
            ("Name", "name"),
            ("Manufacturer", "manufacturer"),
            ("MACAddress", "mac_address"),
            ("PNPDeviceID", "pnp_device_id"),
            ("AdapterType", "adapter_type"),
            ("PhysicalAdapter", "physical_adapter"),
        )),
        "controllers": _rows(io_devices.get("controllers"), (
            ("Name", "name"),
            ("Manufacturer", "manufacturer"),
            ("PNPDeviceID", "pnp_device_id"),
        )),
        "pnp": _rows(io_devices.get("pnp"), (
            ("Name", "name"),
            ("PNPClass", "class"),
            ("Manufacturer", "manufacturer"),
            ("PNPDeviceID", "pnp_device_id"),
        )),
    }
    sensors = data.get("sensors") or {}
    data["sensors"] = {
        "fans": _rows(sensors.get("fans"), (
            ("DeviceID", "device_id"),
            ("Name", "name"),
            ("Status", "status"),
            ("DesiredSpeed", "desired_speed"),
            ("VariableSpeed", "variable_speed"),
        )),
        "cache_memory": _rows(sensors.get("cache_memory"), (
            ("DeviceID", "device_id"),
            ("Purpose", "purpose"),
            ("Level", "level"),
            ("InstalledSize", "installed_size_kb"),
            ("MaxCacheSize", "max_cache_size_kb"),
            ("CacheType", "cache_type"),
        )),
        "voltage_probes": _rows(sensors.get("voltage_probes"), (
            ("DeviceID", "device_id"),
            ("Name", "name"),
            ("Status", "status"),
            ("Description", "description"),
            ("CurrentReading", "current_reading"),
            ("NominalReading", "nominal_reading"),
        )),
        "temperature_sensors": _rows(sensors.get("temperature_sensors"), (
            ("DeviceID", "device_id"),
            ("Name", "name"),
            ("Caption", "caption"),
            ("Status", "status"),
            ("Description", "description"),
            ("CurrentReading", "current_reading"),
        )),
    }
    enclosure = data.get("enclosure") or {}
    enclosure["chassis_types"] = _as_list(enclosure.get("chassis_types"))
    data["enclosure"] = enclosure
    return data


def _query_cpuid_leaves() -> list:
    """Read CPUID leaves when the PowerShell host exposes X86Base.CpuId.

    The type is loaded by name so Windows PowerShell 5.1 can skip it.
    PowerShell 7 is tried when the default host returns no leaves.
    """
    script = r"""
$ErrorActionPreference = 'Stop'
$x86 = [type]::GetType('System.Runtime.Intrinsics.X86.X86Base, System.Runtime.Intrinsics')
if (-not $x86) { $x86 = [type]::GetType('System.Runtime.Intrinsics.X86.X86Base') }
if (-not $x86) { '[]'; exit 0 }
$supported = $x86.GetProperty('IsSupported').GetValue($null)
if (-not $supported) { '[]'; exit 0 }
$method = $x86.GetMethod('CpuId', [type[]]@([int], [int]))
$cpuid = @()
# Leaf ids above 0x7FFFFFFF are passed as signed Int32, which is what CpuId accepts.
foreach ($leaf in 0, 1, -2147483648, -2147483646, -2147483645, -2147483644, 1073741824) {
    $regs = $method.Invoke($null, @([int]$leaf, [int]0))
    # Invoke returns ValueTuple Item1..Item4 (Eax, Ebx, Ecx, Edx). The Eax names are not on that object.
    $cpuid += [pscustomobject]@{
        leaf = [uint32]([int64]$leaf -band 4294967295)
        eax = [uint32]([int64]$regs.Item1 -band 4294967295)
        ebx = [uint32]([int64]$regs.Item2 -band 4294967295)
        ecx = [uint32]([int64]$regs.Item3 -band 4294967295)
        edx = [uint32]([int64]$regs.Item4 -band 4294967295)
    }
}
@($cpuid) | ConvertTo-Json -Compress
"""
    for executable in ("powershell", "pwsh"):
        raw = _run_powershell(script, timeout=20, executable=executable)
        if not raw:
            continue
        try:
            leaves = _as_list(json.loads(_json_text(raw)))
        except json.JSONDecodeError:
            continue
        if leaves and isinstance(leaves[0], dict) and "leaf" in leaves[0]:
            return leaves
    return []


def get_registry_identifiers() -> Dict:
    """Read the registry values used as device identifiers.

    machine_guid is Cryptography\\MachineGuid. The top-level machine_id can
    be a WMI UUID instead, so the registry value is stored separately.
    sqm_machine_id is the Windows Device ID.
    """
    script = r"""
$ErrorActionPreference = 'SilentlyContinue'

function RegValue($path, $name) {
    $item = Get-ItemProperty -Path $path -Name $name -ErrorAction SilentlyContinue
    if ($null -eq $item) { return $null }
    # The comma keeps byte arrays and multi-strings from being unrolled.
    return ,$item.$name
}

function RegText($path, $name) {
    $value = RegValue $path $name
    if ($null -eq $value -or $value -is [Array]) { return $null }
    $text = ([string]$value).Trim()
    if ([string]::IsNullOrWhiteSpace($text)) { return $null }
    return $text
}

$digital = RegValue 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' 'DigitalProductId'
$digitalHex = $null
$digitalBase64 = $null
if ($digital -is [Array] -and $digital.Length -gt 0 -and ($digital -is [byte[]] -or $digital[0] -is [byte])) {
    $digitalBytes = [byte[]]$digital
    $digitalHex = ($digitalBytes | ForEach-Object { '{0:x2}' -f $_ }) -join ''
    $digitalBase64 = [Convert]::ToBase64String($digitalBytes)
}

$install = RegValue 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' 'InstallDate'
$installInt = $null
$installIso = $null
if ($install -ne $null) {
    $installInt = [int64]$install
    $installIso = [DateTimeOffset]::FromUnixTimeSeconds($installInt).UtcDateTime.ToString('yyyy-MM-ddTHH:mm:ssZ')
}

$bios = RegValue 'HKLM:\HARDWARE\DESCRIPTION\System' 'SystemBiosVersion'
$biosList = $null
if ($bios -is [Array]) {
    $biosList = @($bios | ForEach-Object { [string]$_ } | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object { $_.Trim() })
} elseif ($bios -is [string] -and -not [string]::IsNullOrWhiteSpace($bios)) {
    $biosList = @($bios.Trim())
}

$sqmUser = RegText 'HKLM:\SOFTWARE\Microsoft\SQMClient' 'SQMUser'
if (-not $sqmUser) { $sqmUser = RegText 'HKLM:\SOFTWARE\Microsoft\SQMClient\Windows' 'SQMUser' }
if (-not $sqmUser) { $sqmUser = RegText 'HKCU:\Software\Microsoft\SQMClient' 'SQMUser' }

[pscustomobject]@{
    registered_owner = RegText 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' 'RegisteredOwner'
    registered_organization = RegText 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' 'RegisteredOrganization'
    machine_guid = RegText 'HKLM:\SOFTWARE\Microsoft\Cryptography' 'MachineGuid'
    sqm_machine_id = RegText 'HKLM:\SOFTWARE\Microsoft\SQMClient' 'MachineId'
    sqm_user_machine_id = RegText 'HKCU:\Software\Microsoft\SQMClient' 'MachineId'
    advertising_id = RegText 'HKCU:\Software\Microsoft\Windows\CurrentVersion\AdvertisingInfo' 'AdvertisingId'
    product_id = RegText 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' 'ProductId'
    install_date = $installInt
    install_date_iso = $installIso
    digital_product_id_hex = $digitalHex
    digital_product_id_base64 = $digitalBase64
    system_bios_version = $biosList
    sus_client_id = RegText 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate' 'SusClientId'
    sqm_user = $sqmUser
} | ConvertTo-Json -Compress
"""
    raw = _run_powershell(script, timeout=20)
    if not raw:
        return {}
    try:
        data = json.loads(_json_text(raw))
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}

    bios = [
        part.strip()
        for part in _as_list(data.get("system_bios_version"))
        if isinstance(part, str) and part.strip()
    ]
    data["system_bios_version"] = bios or None
    install_date = data.get("install_date")
    if isinstance(install_date, bool) or not isinstance(install_date, (int, float)):
        data["install_date"] = None
    else:
        data["install_date"] = int(install_date)
    for key in (
        "machine_guid",
        "sqm_machine_id",
        "sqm_user_machine_id",
        "advertising_id",
        "product_id",
        "install_date_iso",
        "digital_product_id_hex",
        "digital_product_id_base64",
        "sus_client_id",
        "sqm_user",
    ):
        value = data.get(key)
        if isinstance(value, str):
            data[key] = value.strip() or None
        elif value is None:
            data[key] = None
    return data


def _set_dpi_aware() -> None:
    """Use physical pixels instead of the scaled logical size."""
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def get_monitor_resolution() -> Dict:
    """Get every monitor and the combined desktop size in physical pixels."""
    monitors = []
    desktop_width = None
    desktop_height = None
    try:
        import ctypes
        from ctypes import wintypes

        _set_dpi_aware()
        user32 = ctypes.windll.user32

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        collected = []

        def _on_monitor(hmon, _hdc, _lprect, _lparam):
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                rect = info.rcMonitor
                width = int(rect.right - rect.left)
                height = int(rect.bottom - rect.top)
                if width > 0 and height > 0:
                    collected.append({
                        "width": width,
                        "height": height,
                        "primary": bool(info.dwFlags & 1),
                    })
            return 1

        callback = ctypes.WINFUNCTYPE(
            ctypes.c_int,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(RECT),
            wintypes.LPARAM,
        )
        user32.EnumDisplayMonitors(0, 0, callback(_on_monitor), 0)
        collected.sort(key=lambda item: (not item["primary"], item["width"], item["height"]))
        monitors = collected
        desktop_width = int(user32.GetSystemMetrics(78)) or None  # SM_CXVIRTUALSCREEN
        desktop_height = int(user32.GetSystemMetrics(79)) or None  # SM_CYVIRTUALSCREEN
    except Exception:
        monitors = []

    if not monitors:
        try:
            result = subprocess.run(
                [
                    "wmic",
                    "path",
                    "Win32_VideoController",
                    "get",
                    "CurrentHorizontalResolution,CurrentVerticalResolution",
                    "/format:list",
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0:
                width = None
                height = None
                for line in result.stdout.split("\n"):
                    if line.startswith("CurrentHorizontalResolution="):
                        value = line.split("=", 1)[1].strip()
                        if value.isdigit():
                            width = int(value)
                    elif line.startswith("CurrentVerticalResolution="):
                        value = line.split("=", 1)[1].strip()
                        if value.isdigit():
                            height = int(value)
                if width and height:
                    monitors = [{"width": width, "height": height, "primary": True}]
        except (subprocess.TimeoutExpired, subprocess.SubprocessError, FileNotFoundError):
            pass

    primary = next((item for item in monitors if item.get("primary")), None)
    if primary is None and monitors:
        primary = monitors[0]
    return {
        "width": None if primary is None else primary["width"],
        "height": None if primary is None else primary["height"],
        "monitors": monitors,
        "desktop_width": desktop_width,
        "desktop_height": desktop_height,
    }


def get_basic_stats() -> Dict:
    """Collect all basic system information."""
    print("Collecting system information...")
    
    username = get_windows_username()
    # print(f"  Username: {username}")
    
    system_name = get_system_name()
    # print(f"  System Name: {system_name}")
    
    machine_id = get_machine_id()
    # print(f"  Machine ID: {machine_id}")
    
    windows_version = get_windows_version()
    # print(f"  Windows Version: {windows_version}")
    
    laptop_info = get_laptop_brand_series()
    # print(f"  Brand: {laptop_info['brand']}, Series: {laptop_info['series']}")
    
    mac_address = get_mac_address()
    # print(f"  MAC Address: {mac_address}")
    
    private_ip = get_private_ip()
    # print(f"  Private IP: {private_ip}")
    
    public_ip = get_public_ip()
    # print(f"  Public IP: {public_ip}")
    
    location = get_geolocation(public_ip if public_ip != "Unknown" else None)
    # print(f"  Location: Lat {location['latitude']}, Lon {location['longitude']}")
    # print(f"  Region: {location['regionName']}, City: {location['city']}, ZIP: {location['zip']}")
    # print(f"  ISP: {location['isp']}")

    monitor = get_monitor_resolution()
    # print(f"  Monitor: {monitor['width']}x{monitor['height']}")

    hardware = get_hardware_fingerprint()
    registry_identifiers = get_registry_identifiers()
    
    return {
        "username": username,
        "system_name": system_name,
        "machine_id": machine_id,
        "windows_version": windows_version,
        "laptop_brand": laptop_info["brand"],
        "laptop_series": laptop_info["series"],
        "mac_address": mac_address,
        "private_ip": private_ip,
        "public_ip": public_ip,
        "latitude": location["latitude"],
        "longitude": location["longitude"],
        "regionName": location["regionName"],
        "city": location["city"],
        "zip": location["zip"],
        "isp": location["isp"],
        "monitor_width": monitor["width"],
        "monitor_height": monitor["height"],
        "monitors": monitor["monitors"],
        "desktop_width": monitor["desktop_width"],
        "desktop_height": monitor["desktop_height"],
        "hardware": hardware,
        "registry_identifiers": registry_identifiers,
    }


def main():
    """Main function to collect and display/return basic stats."""
    try:
        stats = get_basic_stats()
        
        # Determine output directory
        script_dir = os.path.dirname(os.path.abspath(__file__))
        project_dir = os.path.abspath(os.path.join(script_dir, os.pardir, os.pardir))
        results_dir = os.path.join(project_dir, "results")
        os.makedirs(results_dir, exist_ok=True)
        
        # Save to JSON file
        output_path = os.path.join(results_dir, "basic_info.json")
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(stats, f, indent=2, ensure_ascii=False)
        
        # Print as JSON
        print("\n" + "=" * 50)
        print("System Information Summary:")
        print("=" * 50)
        print(json.dumps(stats, indent=2))
        print(f"\nResults saved to: {output_path}")
        
        return stats
    except Exception as e:
        print(f"Error collecting system information: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
