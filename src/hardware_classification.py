"""Pure interpretation of hardware evidence; no hardware or network access."""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Literal, Mapping

DriveType = Literal['NVMe SSD', 'SATA SSD', 'SSD', 'HDD', 'Virtual Disk', 'USB', 'Unknown']
EvidenceSource = Literal['smart', 'windows', 'model', 'unknown']
DisplayRole = Literal['internal', 'external', 'unknown']


@dataclass(frozen=True)
class DisplayConnection:
    role: DisplayRole
    connection_label: str


def classify_display_connection(video_output_technology) -> DisplayConnection:
    """Interpret D3DKMDT_VIDEO_OUTPUT_TECHNOLOGY, never GPU identity."""
    labels = {0: 'HD15/VGA', 1: 'S-Video', 2: 'Composite', 3: 'Component',
              4: 'DVI', 5: 'HDMI', 6: 'LVDS', 8: 'D-Jpn', 9: 'SDI',
              10: 'DisplayPort (External)', 11: 'DisplayPort (Embedded)',
              12: 'UDI (External)', 13: 'UDI (Embedded)', 14: 'SDTV Dongle',
              15: 'Miracast', 16: 'Indirect Wired', 2147483648: 'Internal'}
    try:
        if isinstance(video_output_technology, bool) or isinstance(video_output_technology, float):
            raise ValueError
        value = int(video_output_technology)
        if not -2147483648 <= value <= 4294967295:
            raise ValueError
        value &= 0xffffffff
    except (TypeError, ValueError, OverflowError):
        value = None
    if value not in labels:
        return DisplayConnection('unknown', 'Other' if value == 4294967295 else 'Unknown connection')
    return DisplayConnection('internal' if value in (6, 11, 13, 2147483648) else 'external', labels[value])


@dataclass(frozen=True)
class PanelSize:
    exact_inches: float | None
    nominal_inches: float | None
    display_label: str


def normalize_panel_size(exact_inches) -> PanelSize:
    try:
        exact = float(exact_inches)
    except (TypeError, ValueError):
        return PanelSize(None, None, 'Unavailable')
    if not math.isfinite(exact) or exact <= 0:
        return PanelSize(None, None, 'Unavailable')
    nominal = min((10.1, 11.6, 12.5, 13.3, 14.0, 15.6, 16.0, 17.3, 18.4, 21.5, 24.0, 27.0), key=lambda n: abs(n-exact))
    if abs(nominal-exact) > 0.6:
        nominal = None
    label = f'{exact:g} in measured'
    if nominal is not None:
        label += f' ({nominal:g}-inch class)'
    return PanelSize(exact, nominal, label)


@dataclass(frozen=True)
class DriveIdentity:
    physical_type: DriveType
    evidence_source: EvidenceSource


# Only match identifiable model families or complete part numbers. Windows
# may add a vendor prefix, OEM suffix or "SCSI Disk Device" under RAID.
_NVME_MODEL = re.compile(
    r'\b(?:WDC?\s+PC\s+SN(?:520|740|810)|KBG50ZNV(?:512G|1T02)|'
    r'MICRON[ _]2450[ _]MTFDKBA512TFK|SSDPEKKF256G8L|MTFDHBA256TCK-1AS1AABHA|'
    r'RBUSNS8154P3256GJ1|HFM512GD3JX016N|HFM256GDJTNI-82A0A|HFM128GD3GX013N|'
    r'MZVLQ256HBJD-00BTW|MZVLW256HEHP-000L7|SAMSUNG\s+MZVLW256\s+SCSI DISK DEVICE)\b'
)
_SATA_SSD_MODEL = re.compile(
    r'\b(?:WDS(?:250G|500G|100T|200T|400T)2B0A|WDBNCE0010PNC|SUV500240G|'
    r'KSG60ZMV512G|ADATA\s+SU800)\b'
)


def classify_drive_identity(drive: Mapping[str, object]) -> DriveIdentity:
    """Interpret recorded evidence without using health or benchmark speed."""
    def upper(key):
        value = str(drive.get(key) or '').strip().upper()
        return '' if value in ('UNKNOWN', 'UNSPECIFIED', 'N/A', 'NONE') else value

    model = upper('model')
    if any(marker in model for marker in ('MICROSOFT VIRTUAL', 'VMWARE', 'VBOX', 'VIRTUALBOX', 'VIRTUAL DISK',
                                           'MICROSOFT STORAGE SPACE DEVICE')):
        return DriveIdentity('Virtual Disk', 'model')
    provenance = any(key in drive for key in ('smart_bus_type', 'smart_media_type', 'windows_bus_type', 'windows_media_type'))
    smart_bus, smart_media = upper('smart_bus_type'), upper('smart_media_type')
    windows_bus = upper('windows_bus_type') if provenance else upper('bus_type')
    windows_media = upper('windows_media_type') if provenance else upper('media_type')
    for bus, source in ((smart_bus, 'smart'), (windows_bus, 'windows')):
        if bus == 'USB':
            return DriveIdentity('USB', source)
    # smart_bus_type on Windows can be Get-PhysicalDisk's controller
    # transport. SCSI/RAID cannot rule out a more specific protocol.
    raw = str(drive.get('full_smart_output') or '')
    if re.search(r'^\s*NVMe Version:\s*\d', raw, re.I | re.M):
        return DriveIdentity('NVMe SSD', 'smart')
    if smart_bus == 'NVME' or (smart_bus != 'SATA' and windows_bus == 'NVME'):
        return DriveIdentity('NVMe SSD', 'smart' if smart_bus == 'NVME' else 'windows')
    sata = bool(re.search(r'^\s*SATA Version is:\s*SATA\b', raw, re.I | re.M))
    bus = 'SATA' if sata or 'SATA' in (smart_bus, windows_bus) else ''

    def media_identity(media, source):
        if 'SSD' in media or 'SOLID STATE' in media:
            return DriveIdentity('SATA SSD' if bus == 'SATA' else 'SSD', source)
        if 'HDD' in media or media == 'HARD DISK' or media.startswith('HARD DISK ('):
            return DriveIdentity('HDD', source)
        return None

    if re.search(r'^\s*Rotation Rate:\s*[1-9]\d*\s+rpm\b', raw, re.I | re.M):
        return DriveIdentity('HDD', 'smart')
    if re.search(r'^\s*Rotation Rate:\s*Solid State Device\b', raw, re.I | re.M):
        smart_media = 'SSD'
    measured = media_identity(smart_media, 'smart')
    if measured and measured.physical_type != 'SSD':
        return measured
    if drive.get('smart_available_spare') is not None:
        return DriveIdentity('NVMe SSD', 'smart')
    # A generic SSD result still leaves the protocol unresolved.
    if 'NVME' in model or 'NVM EXPRESS' in model or (not bus and _NVME_MODEL.search(model)):
        return DriveIdentity('NVMe SSD', 'model')
    if _SATA_SSD_MODEL.search(model):
        return DriveIdentity('SATA SSD', 'model')
    if measured:
        return measured
    if 'SSD' in model:
        return DriveIdentity('SATA SSD' if bus == 'SATA' else 'SSD', 'model')
    if result := media_identity(windows_media, 'windows'):
        return result
    return DriveIdentity('Unknown', 'unknown')


@dataclass(frozen=True)
class DrivePerformance:
    band: Literal['Very fast', 'Fast', 'Standard', 'Slow', 'Unavailable']
    severity: Literal['success', 'info', 'warning', 'unavailable']


def assess_drive_performance(*, read_mb_s: float | None, write_mb_s: float | None) -> DrivePerformance:
    try:
        read = float(read_mb_s)
    except (TypeError, ValueError):
        return DrivePerformance('Unavailable', 'unavailable')
    if not math.isfinite(read) or read <= 0:
        return DrivePerformance('Unavailable', 'unavailable')
    if read > 2000:
        return DrivePerformance('Very fast', 'success')
    if read > 400:
        return DrivePerformance('Fast', 'success')
    if read >= 100:
        return DrivePerformance('Standard', 'info')
    return DrivePerformance('Slow', 'warning')


@dataclass(frozen=True)
class CpuIdentity:
    family: str
    generation: str
    generation_number: int | None
    windows_compatibility: str


def classify_intel_cpu(cpu_name: str) -> CpuIdentity:
    name = re.sub(r'\((?:R|TM)\)|[®™]', '', (cpu_name or '').upper())
    family = 'Intel Core Ultra' if 'CORE ULTRA' in name else 'Intel Core'
    unknown = CpuIdentity(family, 'Unknown', None, 'Unknown — verify manually')
    if family == 'Intel Core Ultra':
        model = re.search(r'CORE ULTRA\s+[579]\s+([12])\d{2}[A-Z]+\b', name)
        return (CpuIdentity(family, f'Core Ultra Series {model[1]}', None,
                            'Windows 11 compatible') if model else unknown)
    explicit = re.search(r'\b(\d+)(?:ST|ND|RD|TH)\s+GEN\b', name)
    generation = int(explicit[1]) if explicit else None
    if generation is None:
        model = re.search(r'\bI[3579]\s*-?\s*(\d{4,5})([A-Z][A-Z0-9]*)?\b', name)
        if model:
            digits, suffix = model.groups()
            number = int(digits)
            if 10000 <= number <= 14999 or (1100 <= number <= 1499 and suffix):
                generation = int(digits[:2])
            elif len(digits) == 4 and 2000 <= number <= 9999:
                generation = int(digits[0])
    if generation is None or not 1 <= generation <= 14:
        return unknown
    ending = 'th' if 10 <= generation % 100 <= 20 else {1:'st',2:'nd',3:'rd'}.get(generation % 10, 'th')
    return CpuIdentity(family, f'{generation}{ending} Gen', generation,
                       'Windows 11 compatible' if generation >= 8 else 'Windows 10 only')


@dataclass(frozen=True)
class CpuClockSummary:
    base_ghz: float | None
    boost_ghz: float | None
    current_ghz: float | None
    wmi_max_ghz: float | None

    def display_parts(self) -> tuple[str, ...]:
        seen, parts = set(), []
        for label, value in [('Base', self.base_ghz), ('Boost', self.boost_ghz),
                             ('Current', self.current_ghz), ('WMI max', self.wmi_max_ghz)]:
            if value is not None and f'{value:.2f}' not in seen:
                seen.add(f'{value:.2f}')
                parts.append(f'{label}: {value:.2f} GHz')
        return tuple(parts)


def normalize_cpu_clocks(*, authoritative_base_mhz, authoritative_boost_mhz,
                         current_mhz, wmi_max_mhz) -> CpuClockSummary:
    def ghz(value):
        return value / 1000 if isinstance(value, (float, int)) and math.isfinite(value) and value > 0 else None
    return CpuClockSummary(*(ghz(value) for value in
        (authoritative_base_mhz, authoritative_boost_mhz, current_mhz, wmi_max_mhz)))


def drive_benchmark_summary(sample):
    """Describe a cached sample without scoring it or inventing a read speed."""
    write = sample.get('write_mb_s', sample.get('display_write_mb_s', 0))
    if sample.get('cached_read_likely'):
        return f"Read inconclusive (possible cache hit) — retest. Write {write:.0f} MB/s", "text_secondary"
    read = sample.get('read_mb_s', sample.get('display_read_mb_s', 0))
    performance = assess_drive_performance(read_mb_s=read, write_mb_s=write)
    return (f"{read:.0f} MB/s read, {write:.0f} MB/s write ({performance.band} performance)",
            performance.severity)
