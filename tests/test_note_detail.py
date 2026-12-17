from copy import deepcopy

from report_formatter import ReportFormatter


def test_note_selection_applies_by_section_across_devices():
    specs = {
        'SystemType': 'Laptop', 'RAM': '16 GB DDR4', 'SerialNumber': 'KEEP-SYSTEM',
        'CPU': 'Demo | Current: 2.16 GHz (4C/8T)',
        'CPUDetails': {'generation': '12th Gen', 'socket': 'Hidden socket', 'tdp': 15},
        'BIOS': 'KEEP-BIOS', 'BIOSDetails': ['Version: 1.23', 'Boot Mode: UEFI'],
        'Network': 'Extra - MAC: hidden1 | Driver: x\nExtra2 - MAC: hidden2 | Driver: y',
        'PanelDetails': {'model_code': 'KEEP-PANEL', 'serial_number': 'Hidden panel serial'},
        'StorageHealth': [
            dict(model=name, status='Good', physical_type='NVMe SSD', power_on_hours=1000,
                 percentage_used=12, power_cycles=16, temperature=31, unsafe_shutdowns=2)
            for name in ['Drive A', 'Drive B']],
        'BatteryDetails': {'health_percent': 90, 'wear_percent': 10,
                           'design_capacity_mwh': 50000, 'cycle_count': 270, 'voltage_v': 11.5},
        'AdvancedHealth': {
            'wifi': dict(status='ok', ssid='Hidden SSID', signal_pct=90),
            'internet_speed': dict(status='ok', download_mbps=310, upload_mbps=120),
            'cpu_load_temp': dict(status='ok', ramp_peak_temp_c=94, load_peak_temp_c=72),
        }}
    original = deepcopy(specs)
    formatter = ReportFormatter()
    short = formatter.format_diagnostic_note(specs)
    expanded = formatter.format_detailed_report(specs)
    assert specs == original
    for field in ('System Type:', 'Hidden socket', 'Current Clock:', 'Transient ramp peak',
                  'Total Memory:', 'Boot Mode:', 'hidden1', 'hidden2', 'Hidden SSID',
                  'Internet speed test:', 'Hidden panel serial', 'Power Cycles:', 'Temperature:',
                  'Endurance Used:', 'Unsafe Shutdowns:', 'Cycle Count:', 'Voltage:'):
        assert field in expanded and field not in short, field
    for field in ('RAM:</strong> 16GB', 'KEEP-SYSTEM', '12th Gen', 'KEEP-BIOS', '1.23',
                  'KEEP-PANEL', 'Drive A', 'Drive B', '12% endurance used', 'Design Capacity:',
                  '310.0 Mbps', '120.0 Mbps', 'WiFi Signal:', '72°C'):
        assert field in short, field
