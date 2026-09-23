from types import SimpleNamespace

import pytest

import system_specs


def collect_ram(monkeypatch, capacities, usable=7.7, ram_type=26):
    memory = SimpleNamespace(total=int(usable * 1024**3), used=2 * 1024**3,
                             available=5.7 * 1024**3, percent=26.0)
    monkeypatch.setattr(system_specs.psutil, 'virtual_memory', lambda: memory)
    modules = []
    for index, capacity in enumerate(capacities):
        values = dict(Capacity=capacity, SMBIOSMemoryType=ram_type, Speed=3200,
                      ConfiguredClockSpeed=3200, DeviceLocator=f'DIMM {index}',
                      BankLabel='', Manufacturer='Unknown', PartNumber='')
        modules.append(SimpleNamespace(Properties_=lambda name, v=values:
                                       SimpleNamespace(Value=v[name])))
    monkeypatch.setattr(system_specs, '_query_com_wmi', lambda *args:
                        SimpleNamespace(Count=len(modules), ItemIndex=modules.__getitem__))
    return system_specs._get_ram_info(object())


@pytest.mark.parametrize('sizes,usable,expected', [
    ([1] * 8, 7.7, '8 GB installed'),
    ([8, 8], 15.7, '16 GB installed'),
    ([4, 8], 11.7, '12 GB installed'),
    ([8, 16], 23.7, '24 GB installed'),
])
def test_headline_uses_installed_capacity(monkeypatch, sizes, usable, expected):
    result = collect_ram(monkeypatch, [s * 1024**3 for s in sizes], usable)
    assert result.startswith(expected)
    assert f'{usable} GB usable' in result
    assert '26.0% used, 5.7 GB available' in result


@pytest.mark.parametrize('capacities', [[], [None], [0], ['invalid'],
                                       [4 * 1024**3, None], [-1024], [4 * 1024**3]])
def test_incomplete_or_inconsistent_modules_keep_usable_total(monkeypatch, capacities):
    result = collect_ram(monkeypatch, capacities)
    assert result.startswith('7.7 GB usable')
    assert 'installed' not in result


def test_installed_capacity_does_not_require_known_ddr_type(monkeypatch):
    result = collect_ram(monkeypatch, [8 * 1024**3], ram_type=0)
    assert result.startswith('8 GB installed')


@pytest.mark.parametrize('label', ['', 'installed ', 'usable '])
def test_hardware_report_preserves_ram_type_and_speed(label):
    from report_formatter import ReportFormatter

    specs = {'RAM': f'8 GB {label}DDR4 @ 3200MHz (2 modules)',
             'RAMDetails': [{'size_gb': 4}, {'size_gb': 4}]}
    result = '\n'.join(ReportFormatter()._format_hardware_config(specs))
    assert '<strong>RAM:</strong> 8GB DDR4-3200 (Dual Channel)' in result
    assert '<strong>Slot Population:</strong>' in result
