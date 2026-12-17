import sys
from types import SimpleNamespace as NS
import pytest
from diagnostics import advanced_health as health

KEYS = {'event_viewer','windows_update','defender','temperatures','startup_impact','device_manager','power_plan','boot_time','wifi','ethernet','internet_speed','webcam','disk_speed','cpu_load_temp','memory_temp_c','gpu_load_temp'}

@pytest.fixture
def collectors(monkeypatch):
    names = ['collect_event_viewer_summary','collect_windows_update_health','collect_defender_status','collect_temperatures','collect_startup_impact','collect_device_manager_errors','collect_active_power_plan','collect_boot_time','collect_wifi_info','collect_ethernet_info','collect_internet_speed','collect_webcam_info','collect_disk_speed_test','collect_cpu_temp_under_load','collect_gpu_temp_under_load']
    for name in names:
        monkeypatch.setattr(health,name,lambda *a,**kw:{'status':'ok'})
    monkeypatch.setattr(health,'_run_with_timeout',lambda f,*a:f())
    monkeypatch.setattr(health,'_collect_memory_temp_lhm',lambda:42)
    monkeypatch.setattr(health,'_query_nvidia_gpu_name',lambda:'Fixture dedicated GPU')
    monkeypatch.setitem(sys.modules,'wmi',NS(WMI=lambda:NS(Win32_VideoController=lambda:[])))

def test_all_pass(collectors):
    logs=[]
    result=health.collect_advanced_health_summary(log_callback=logs.append)
    assert set(health.ADVANCED_CHECK_REGISTRY) == KEYS == {k for k in result if not k.startswith('_')}
    assert result['_check_summary'] == dict(registered=16,attempted=16,passed=16,failed=0,unavailable=0,skipped=0)
    assert logs[-1] == 'Advanced health: 16/16 attempted checks passed; 0 failed; 0 unavailable; 0 skipped'

def test_mixed_and_metadata(collectors,monkeypatch):
    monkeypatch.setattr(health,'collect_defender_status',lambda:{'status':'failed'})
    monkeypatch.setattr(health,'collect_cpu_temp_under_load',lambda **kw:{'status':'cancelled'})
    monkeypatch.setattr(health,'_collect_memory_temp_lhm',lambda:None)
    monkeypatch.setattr(health,'collect_device_manager_errors',lambda:{'status':'ok','devices':[{'status':'ok'}]})
    result=health.collect_advanced_health_summary(skip_categories={'network','display'})
    assert result['_check_summary'] == dict(registered=16,attempted=11,passed=9,failed=1,unavailable=1,skipped=5)
    assert result['_device_manager_errors']

def test_skipped_categories(collectors):
    result=health.collect_advanced_health_summary(skip_categories={'event_logs','windows_update','defender','startup_items','device_manager','power_boot','network','display','cpu','gpu','ram','storage'})
    assert result['_check_summary'] == dict(registered=16,attempted=0,passed=0,failed=0,unavailable=0,skipped=16)

def test_no_dedicated_gpu(collectors,monkeypatch):
    monkeypatch.setattr(health,'_query_nvidia_gpu_name',lambda:None)
    result=health.collect_advanced_health_summary()
    assert result['gpu_load_temp']['status']=='skipped'
    assert result['_check_summary']['attempted']==15

def test_dynamic_failures_remain_registered(collectors,monkeypatch):
    def unavailable(*args,**kwargs):
        raise RuntimeError('fixture unavailable')
    for name in ('collect_disk_speed_test','collect_cpu_temp_under_load','collect_gpu_temp_under_load','_collect_memory_temp_lhm'):
        monkeypatch.setattr(health,name,unavailable)
    result=health.collect_advanced_health_summary()
    assert result['_check_summary']==dict(registered=16,attempted=16,passed=12,failed=0,unavailable=4,skipped=0)


@pytest.mark.parametrize('skip', [{'network'}, {'internet_speed'}])
def test_no_transfers_when_network_or_speed_disabled(collectors, monkeypatch, skip):
    from unittest.mock import Mock
    meter = Mock()
    monkeypatch.setattr(health, 'collect_internet_speed', meter)
    result = health.collect_advanced_health_summary(skip_categories=skip)
    meter.assert_not_called()
    assert result['internet_speed']['status'] == 'skipped'
    assert result['wifi']['status'] == ('skipped' if 'network' in skip else 'ok')
    assert result['ethernet']['status'] == result['wifi']['status']


def test_patch8_retest_and_missing_check_logging(collectors, monkeypatch):
    logs = []
    monkeypatch.setattr(health, 'collect_disk_speed_test', lambda *a, **kw: {
        'status': 'ok', 'cached_read_likely': True, 'read_mb_s': 1553, 'write_mb_s': 280})
    monkeypatch.setattr(health, 'collect_windows_update_health', lambda: {
        'status': 'unavailable', 'reason': 'Update search timed out'})
    result = health.collect_advanced_health_summary(log_callback=logs.append)
    assert result['_check_summary']['unavailable'] == 2
    assert any('1553' in msg and 'inconclusive' in msg for msg in logs)
    assert any('Windows Update' in msg and 'Update search timed out' in msg for msg in logs)


@pytest.mark.parametrize('count,expected', [(None, 'unknown'), (0, 'ok'), (2, 'warning'), (7, 'critical')])
def test_one_bounded_update_search(monkeypatch, count, expected):
    from system_specs import windows_update_summary
    times = iter([0, 0, 5, 10, 15])
    monkeypatch.setattr(health, 'time', NS(monotonic=lambda: next(times)))
    searches = []

    def query(script, timeout):
        if 'Microsoft.Update.Session' in script:
            searches.append(timeout)
            return None if count is None else {'AvailableCount': count}
        assert timeout <= 5
        return None

    monkeypatch.setattr(health, '_run_powershell_json', query)
    result = health.collect_windows_update_health()
    assert searches == [11]
    assert result['available_updates_count'] == count
    assert windows_update_summary(result)[1] == expected


def test_scan_cancel_blocks_remaining_checks(collectors, monkeypatch):
    from threading import Event
    stop = Event()
    monkeypatch.setattr(health, 'collect_windows_update_health', lambda: stop.set() or {'status':'ok'})
    monkeypatch.setattr(health, 'collect_defender_status', lambda: pytest.fail('continued scan'))
    assert health.collect_advanced_health_summary(scan_cancelled=stop.is_set) == {}


def test_scan_cancel_after_cpu_skips_gpu(collectors, monkeypatch):
    from threading import Event
    stop = Event()
    monkeypatch.setattr(health, 'collect_cpu_temp_under_load', lambda **kw: stop.set() or {'status':'cancelled'})
    monkeypatch.setattr(health, '_collect_memory_temp_lhm', lambda: pytest.fail('continued scan'))
    assert health.collect_advanced_health_summary(scan_cancelled=stop.is_set) == {}
