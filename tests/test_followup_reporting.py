from types import SimpleNamespace as NS
import pytest
from report_formatter import ReportFormatter
from assessments import assess_smart_status
import system_specs


def test_uploaded_memory_is_one_friendly_line():
    specs = {'RAM': '8 GB installed DDR4 @ 4267MHz (8 modules) - 7.7 GB usable - 67.2% used, 2.5 GB available',
             'RAMDetails': [{'size_gb': 1, 'slot': f'Controller{i}'} for i in range(8)]}
    assert ReportFormatter()._format_ram_section(specs) == [
        '<strong>Memory</strong>',
        '<strong>Total Memory:</strong> 8 GB - 67.2% used, 2.5 GB available']


def test_legacy_uploaded_memory_uses_module_total():
    specs = {'RAM': '7.7 GB - 67.2% used, 2.5 GB available',
             'RAMDetails': [{'size_gb': 1} for _ in range(8)]}
    assert '8 GB - 67.2% used, 2.5 GB available' in ReportFormatter()._format_ram_section(specs)[1]


@pytest.mark.parametrize('model,chassis,want', [
    ('ZenBook UX363EA_UX363EA', 31, 'ASUSTeK COMPUTER INC. ZenBook UX363EA_UX363EA'),
    ('ROG Zephyrus G14', 10, 'ASUSTeK COMPUTER INC. ROG Zephyrus G14'),
    ('PRIME B550-PLUS', 3, 'Not Available'),
    ('System Product Name', 31, 'Not Available'),
])
def test_asus_notebooks_keep_their_model(monkeypatch, model, chassis, want):
    def query(connection, name):
        values = {'Model': model, 'Manufacturer': 'ASUSTeK COMPUTER INC.'} if name == 'Win32_ComputerSystem' else {'ChassisTypes': [chassis]}
        item = NS(Properties_=lambda prop: NS(Value=values[prop]))
        return NS(Count=1, ItemIndex=lambda i:item)
    monkeypatch.setattr(system_specs, '_query_com_wmi', query)
    assert system_specs._get_laptop_model(object()) == want


def test_ssd_wear_is_not_failure_and_interpretation_agrees():
    drive = dict(status='Good', media_type='SSD', health_percent=84,
                 percentage_used=16, critical_warning='00', media_errors=0,
                 temperature=42, power_on_hours=19)
    assessment = assess_smart_status(drive)
    assert assessment['severity'] == 'OK'
    assert '16%' in assessment['description']
    interp = system_specs._interpret_smart_data(drive, 'Example', 256)
    assert interp['recommendation'] == assessment['recommendation']
    assert not interp['critical_issues']
    report = ' '.join(ReportFormatter()._format_storage_health_comprehensive({'StorageHealth':[drive]}))
    assert '84.0% health' not in report
    assert '16% endurance used' in report


@pytest.mark.parametrize('extra', [dict(status='Bad'), dict(critical_warning='04'),
    dict(media_errors=1), dict(pending_sectors=1), dict(uncorrectable_errors=1),
    dict(full_smart_output='SMART overall-health self-assessment test result: FAILED')])
def test_failure_evidence_overrides_high_or_missing_percentage(extra):
    for percent in (99, None):
        drive = dict(status='Good', health_percent=percent)
        drive.update(extra)
        assert assess_smart_status(drive)['severity'] in ('WARN','CRITICAL')


@pytest.mark.parametrize('used', [84, 100, 130])
def test_wear_recommendations_do_not_predict_failure_dates(used):
    drive = dict(status='Good', percentage_used=used, health_percent=max(0,100-used))
    result = system_specs._interpret_smart_data(drive, 'Example', 256)
    assert 'months' not in result['recommendation']
    assert 'imminent' not in result['recommendation']
    if used >= 100:
        assert assess_smart_status(drive)['severity'] == 'WARN'


def test_report_counts_real_errors_as_alerts_not_unavailable():
    drive = dict(status='Good', percentage_used=16, health_percent=84, media_errors=1)
    report = ' '.join(ReportFormatter()._format_storage_health_comprehensive({'StorageHealth':[drive]}))
    assert '1 requiring review' in report
    assert '1 SMART unavailable' not in report


def test_gui_uses_smart_status_not_numeric_grade():
    from panels import SystemInfoPanel
    rows = []
    sec = NS(clear_dynamic=lambda:None, add_group_gap=lambda:None,
             add_info_row=lambda label,value,**kwargs:rows.append((label,value)))
    panel = NS(_sec_storage=sec, _detect_drive_type=SystemInfoPanel._detect_drive_type,
               _format_storage_capacity_summary=SystemInfoPanel._format_storage_capacity_summary,
               _display_smart_rows=lambda *args:None)
    drive = dict(model='Example', status='Good', health_percent=84, percentage_used=16,
                 drive_letters=['C'], physical_type='NVMe SSD')
    SystemInfoPanel._update_storage(panel, {'Storage':'Drive C: 256GB - Example', 'StorageHealth':[drive]})
    assert ('SMART Status','SMART passed') in rows
    assert not any('/100' in value for _,value in rows)


def test_estimated_data_does_not_claim_smart_passed():
    result = assess_smart_status(dict(status='Good', health_percent=100, data_source='ESTIMATED'))
    assert result['severity'] == 'NOTICE'
    assert result['label'] != 'SMART passed'


def test_full_uploaded_memory_omits_module_details():
    specs = {'RAM':'8 GB installed - 7.7 GB usable - 67.2% used, 2.5 GB available',
             'RAMDetails':[{'size_gb':1, 'slot':f'Controller{i}', 'part_number':'K4U6E3S4AA-MGCR'} for i in range(8)]}
    html = ReportFormatter().format_diagnostic_note(specs)
    assert 'Total Memory:' not in html and 'RAM:</strong> 8GB' in html
    assert 'Controller0' not in html and 'K4U6E3S4AA' not in html
    assert '8 GB - 67.2% used, 2.5 GB available' in ReportFormatter().format_detailed_report(specs)


def test_legacy_synthetic_bad_status_does_not_override_explicit_smart_pass():
    drive = dict(status='Bad', health_percent=16, percentage_used=84,
                 full_smart_output='SMART overall-health self-assessment test result: PASSED')
    assert assess_smart_status(drive)['severity'] == 'OK'


@pytest.mark.parametrize('used', [None, 16])
@pytest.mark.parametrize('source', ['WINDOWS_HEALTH_RST', 'ESTIMATED'])
def test_limited_sources_do_not_claim_verified_smart(source, used):
    result = assess_smart_status(dict(status='Good', data_source=source,
                                      percentage_used=used, health_percent=84))
    assert result['label'] != 'SMART passed'


@pytest.mark.parametrize('used,smart_result,code,want', [(84,'PASSED',0,'OK'), (16,'FAILED',8,'CRITICAL')])
def test_actual_smart_collector_script(monkeypatch, used, smart_result, code, want):
    import os
    import shutil
    import sys
    pwsh = os.environ.get('PCAUTOSPEC_TEST_PWSH') or shutil.which('powershell.exe') or shutil.which('pwsh')
    if not pwsh:
        if sys.platform == 'win32':
            pytest.fail('Windows PowerShell is required')
        pytest.skip('PowerShell runtime unavailable')
    prelude = f'''
    function Test-Path {{ param($Path) return $true }}
    function Get-PhysicalDisk {{ [pscustomobject]@{{DeviceId='0';MediaType='SSD';BusType='NVMe';FriendlyName='Fixture'}} }}
    function FixtureSmartctl {{
        if ($args -contains '--version') {{ $global:LASTEXITCODE=0; return 'smartctl fixture' }}
        if ($args -contains 'sat') {{ $global:LASTEXITCODE=2; return 'unsupported device type' }}
        $global:LASTEXITCODE={code}
        'SMART overall-health self-assessment test result: {smart_result}'
        'Percentage Used: {used}%'
        'Critical Warning: 0x00'
        'Media and Data Integrity Errors: 0'
    }}
    '''
    run = system_specs.subprocess.run
    monkeypatch.setattr(system_specs.platform, 'system', lambda:'Windows')
    monkeypatch.setattr(system_specs, '_resolve_bundled_smartctl_path', lambda:'FixtureSmartctl')
    monkeypatch.setattr(system_specs.subprocess, 'run', lambda args, **kw:
        run([pwsh,'-NoProfile','-Command',prelude+'\n'+args[-1]], capture_output=True,text=True,timeout=20))
    drive = system_specs._get_disk_smart_structured(0)
    assert drive is not None
    assert drive['status'] == ('Good' if smart_result == 'PASSED' else 'Bad')
    assert drive['health_percent'] == 100-used
    assert assess_smart_status(drive)['severity'] == want


def test_ticket_header_and_local_only_product_sku():
    from html import unescape
    import re
    from settings import APP_VERSION
    formatter = ReportFormatter()
    sku = 'LENOVO_MT_20NB_BU_SMB_FM_ThinkPad E590'
    specs = {'_job_tech_name': 'Brendon', 'HPSpecific': {'system_sku': sku, 'system_family': 'ThinkPad'}}
    full = formatter.format_diagnostic_note(specs)
    overview = formatter.format_diagnostic_note(specs, upload_mode='overview')
    local = formatter.format_detailed_report(specs)

    def first_line(html):
        return unescape(re.sub('<[^>]+>', '', html.split('<br>', 1)[0]))

    assert first_line(full) == f'Version {APP_VERSION}. Uploaded by: Brendon'
    assert first_line(formatter.format_diagnostic_note({})) == f'Version {APP_VERSION}'
    assert first_line(overview) == f'System Overview: PC AutoSpec Version {APP_VERSION}. Uploaded by: Brendon'
    assert first_line(local).startswith('Full Diagnostic Results: PC AutoSpec Version')
    assert 'Product Family:' in full
    for note in (full, overview):
        assert 'Product SKU' not in note and sku not in note
    assert 'Product SKU:' in local and sku in local
