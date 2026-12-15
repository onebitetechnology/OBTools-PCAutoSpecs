"""Sanitized drive descriptors from the 2026 report review, with simulated bus evidence."""
from types import SimpleNamespace

import pytest

from hardware_classification import classify_drive_identity
from report_formatter import ReportFormatter
import system_specs


@pytest.mark.parametrize('model, expected', [
    ('WDC PC SN520 SDAPNUW-512G-1014', 'NVMe SSD'),
    ('WD PC SN740 SDDP SCSI Disk Device', 'NVMe SSD'),
    ('WD PC SN810 SDCPNRY-1T00-1006', 'NVMe SSD'),
    ('KBG50ZNV512G KIOXIA', 'NVMe SSD'),
    ('Micron_2450_MTFDKBA512TFK', 'NVMe SSD'),
    ('INTEL SSDPEKKF256G8L', 'NVMe SSD'),
    ('WDC  WDS200T2B0A-00SM50', 'SATA SSD'),
    ('ATA WDC WDS500G2B0A SCSI Disk Device', 'SATA SSD'),
    ('KINGSTON SUV500240G', 'SATA SSD'),
    ('WDC WDBNCE0010PNC', 'SATA SSD'),
    ('TOSHIBA KSG60ZMV512G M.2 2280 512GB', 'SATA SSD'),
    ('ADATA SU800', 'SATA SSD'),
    ('KINGSTON RBUSNS8154P3256GJ1', 'NVMe SSD'),
    ('HFM512GD3JX016N', 'NVMe SSD'),
    ('HFM256GDJTNI-82A0A', 'NVMe SSD'),
    ('HFM128GD3GX013N-SKhynix', 'NVMe SSD'),
    ('MTFDHBA256TCK-1AS1AABHA', 'NVMe SSD'),
    ('SAMSUNG MZVLQ256HBJD-00BTW', 'NVMe SSD'),
    ('SAMSUNG MZVLW256HEHP-000L7', 'NVMe SSD'),
    ('SAMSUNG MZVLW256 SCSI Disk Device', 'NVMe SSD'),
    ('Microsoft Storage Space Device', 'Virtual Disk'),
])
def test_controller_hides_interface(model, expected):
    drive = dict(model=model, smart_bus_type='RAID', smart_media_type='SSD',
                 windows_media_type='Fixed hard disk media', status='Unknown', size_gb=512,
                 drive_letters=['C'])
    assert classify_drive_identity(drive).physical_type == expected
    f = ReportFormatter()
    summary = f._summarize_storage_line(
        'Drive C: 512GB total, 20 GB free (96% used) - ' + model + ' (HDD)', [drive])
    report = ' '.join(f._format_storage_health_comprehensive({'StorageHealth': [drive]}))
    assert f'({expected})' in summary and '(HDD)' not in summary
    assert f'{model} ({expected})' in report
    assert f'<strong>Type:</strong> {expected}' in report


@pytest.mark.parametrize('evidence, expected', [
    (dict(windows_bus_type='NVMe', smart_bus_type='SCSI', smart_media_type='SSD'), 'NVMe SSD'),
    (dict(windows_bus_type='SATA', smart_bus_type='RAID', smart_media_type='SSD'), 'SATA SSD'),
    (dict(model='NVMe Micron', smart_media_type='SSD'), 'NVMe SSD'),
    (dict(smart_available_spare=0, smart_media_type='SSD'), 'NVMe SSD'),
    (dict(model='WD PC SN740', windows_bus_type='USB'), 'USB'),
    (dict(model='WDC PC SN520', smart_media_type='HDD'), 'HDD'),
    (dict(model='PC SN7400', smart_media_type='SSD'), 'SSD'),
    (dict(model='WDC PC SN7400', windows_media_type='Fixed hard disk media'), 'Unknown'),
    (dict(model='Intel Raid 0 Volume', smart_bus_type='RAID', smart_media_type='SSD'), 'SSD'),
    (dict(model='M.2 2280', windows_media_type='Fixed hard disk media'), 'Unknown'),
])
def test_evidence_priority(evidence, expected):
    assert classify_drive_identity(evidence).physical_type == expected


def test_windows_health_fallback_does_not_identify_a_protocol_or_controller():
    drive = dict(model='Example', size_gb=512, rst=True, data_source='WINDOWS_HEALTH_RST',
                 smart_bus_type='RAID', smart_media_type='SSD', status='Good')
    report = ' '.join(ReportFormatter()._format_storage_health_comprehensive({'StorageHealth': [drive]}))
    assert 'Windows' in report and 'RAID' in report
    assert all(word not in report for word in ('NVMe', 'Intel RST', 'SATA'))


@pytest.mark.parametrize('raw, expected', [
    ('NVMe Version: 1.4', 'NVMe SSD'),
    ('SATA Version is: SATA 3.3\nRotation Rate: Solid State Device', 'SATA SSD'),
    ('Rotation Rate: 7200 rpm', 'HDD'),
])
def test_smartctl_identity_survives_generic_bus(monkeypatch, raw, expected):
    output = 'Good|0|BusType:SCSI|MediaType:Unspecified|FullSMARTOutput:' + raw
    monkeypatch.setattr(system_specs.platform, 'system', lambda: 'Windows')
    monkeypatch.setattr(system_specs, '_resolve_bundled_smartctl_path', lambda: 'fixture')
    monkeypatch.setattr(system_specs.subprocess, 'run',
                        lambda *a, **kw: SimpleNamespace(returncode=0, stdout=output))
    result = system_specs._get_disk_smart_structured(0)
    assert classify_drive_identity(result).physical_type == expected


def _run_collector(monkeypatch, prelude):
    import os
    import shutil
    pwsh = os.getenv('PCAUTOSPEC_TEST_PWSH') or shutil.which('powershell.exe') or shutil.which('pwsh')
    if not pwsh:
        pytest.skip('PowerShell runtime unavailable')
    run = system_specs.subprocess.run
    monkeypatch.setattr(system_specs.platform, 'system', lambda: 'Windows')
    monkeypatch.setattr(system_specs, '_resolve_bundled_smartctl_path', lambda: 'FixtureSmartctl')
    monkeypatch.setattr(system_specs.subprocess, 'run', lambda args, **kw:
                        run([pwsh, '-NoProfile', '-Command', prelude + '\n' + args[-1]],
                            capture_output=True, text=True, timeout=20))
    return system_specs._get_disk_smart_structured(0)


@pytest.mark.parametrize('serial, expected_source', [
    ('second', 'REAL_SMART_CSMI_RST'),
    ('unmatched', 'WINDOWS_HEALTH_RST'),
    ('duplicate', 'WINDOWS_HEALTH_RST'),
    ('', 'WINDOWS_HEALTH_RST'),
])
def test_raid_never_uses_first_responder(monkeypatch, serial, expected_source):
    prelude = """
    function Test-Path { param($Path) return $true }
    function Get-PhysicalDisk {
        [pscustomobject]@{DeviceId='0'; MediaType='SSD'; BusType='RAID'; FriendlyName='Example';
            SerialNumber='SERIAL_FIXTURE'; HealthStatus='Healthy'}
    }
    function Get-StorageReliabilityCounter { }
    function FixtureSmartctl {
        $global:LASTEXITCODE=0
        if ($args -contains '--version') { return 'fixture' }
        if ($args -contains '--scan') { return "/dev/csmi0,0 /dev/csmi0,1" }
        if ($args -contains 'sat') { $global:LASTEXITCODE=2; return 'unsupported' }
        if ($args -contains '/dev/csmi0,0') { 'Serial Number: first' }
        else { 'Serial Number: second' }
        'SMART overall-health self-assessment test result: PASSED'
        'Rotation Rate: Solid State Device'
        'SATA Version is: SATA 3.2'
    }
    """.replace('SERIAL_FIXTURE', serial)
    if serial == 'duplicate':
        prelude = prelude.replace('Serial Number: first', 'Serial Number: duplicate')
        prelude = prelude.replace('Serial Number: second', 'Serial Number: duplicate')
    result = _run_collector(monkeypatch, prelude)
    assert result['data_source'] == expected_source
    assert 'Serial Number: first' not in result.get('full_smart_output', '')
    if serial == 'second':
        assert 'Serial Number: second' in result['full_smart_output']
        assert classify_drive_identity(result).physical_type == 'SATA SSD'
    else:
        assert classify_drive_identity(result).physical_type == 'SSD'


def test_summary_without_detailed_health_uses_the_same_model_rules():
    f = ReportFormatter()
    line = 'Drive C: 512GB total, 20 GB free (96% used) - '
    assert 'WDC PC SN520 (NVMe SSD)' in f._summarize_storage_line(line + 'WDC PC SN520', [])
    assert f._summarize_storage_line(line + 'Example (SSD)', []).count('(SSD)') == 1


def test_failed_smart_keeps_windows_identity(monkeypatch):
    result = _run_collector(monkeypatch, """
    function Test-Path { param($Path) return $true }
    function Get-PhysicalDisk {
        [pscustomobject]@{DeviceId='0'; MediaType='SSD'; BusType='SATA'; FriendlyName='Example'}
    }
    function FixtureSmartctl {
        if ($args -contains '--version') { $global:LASTEXITCODE=0; return 'fixture' }
        $global:LASTEXITCODE=2
        return 'unsupported'
    }
    """)
    assert result['status'] == 'Error'
    assert result['health_percent'] is None
    assert classify_drive_identity(result).physical_type == 'SATA SSD'
