import hashlib
import io
import subprocess
import sys
from threading import Event
from unittest.mock import Mock

import pytest

import workers as w
from report_formatter import ReportFormatter

GPU = "NVIDIA GeForce RTX 3090 (24.0 GB VRAM)"
START = "Standard 5-minute test of 1: Bus=0x01:00 DevId=0x2204   24GB NVIDIA GeForce RTX 3090"
PASS = "Standard 5-minute test PASSed! Just press Ctrl+C unless you plan long test run."


def test_verdict_requires_match_duration_and_progress():
    run = w.VramRun(GPU)
    assert run.line(PASS)['status'] == 'Incomplete'
    assert run.line(START.replace('3090', '3080'))['status'] == 'Unavailable'
    assert run.line(START) is None
    assert run.line('   1 iteration. Passed  1.8044 seconds') is None
    assert run.line(PASS)['status'] == 'Incomplete'
    run.started -= 305
    assert run.line(PASS)['status'] == 'Passed'


@pytest.mark.parametrize('message', ['Error found. Mode INITIAL_READ, total errors 0x1',
                                     'Standard 5-minute test fail - ERRORS FOUND'])
def test_memory_errors(message):
    run = w.VramRun(GPU)
    run.line(START)
    result = run.line(message)
    assert result['status'] == 'Failed'
    specs = {'GPU': GPU, 'VRAMTest': result}
    fmt = ReportFormatter()
    assert 'VRAM test failed' in str(fmt._format_critical_issues(specs))
    assert 'VRAM test failed' in str(fmt._get_critical_issues_list(specs))


def test_watchdog():
    run = w.VramRun(GPU)
    assert run.sample((84, 99)) is None
    assert run.sample((85, 0))['status'] == 'Stopped'
    assert run.load == 99
    assert run.sample(None)['status'] == 'Unavailable'
    stop = Event()
    proc = Mock(stdout=io.BytesIO(b''))
    def watch():
        return w._watch_vram(proc, run, stop, Mock(), lambda m: (40, None))['status']
    assert watch() == 'Incomplete'
    run.started -= 421
    assert watch() == 'Incomplete'
    stop.set()
    assert watch() == 'Stopped'


def test_pinned_cache(monkeypatch, tmp_path):
    data = b'test-tool'
    monkeypatch.setattr(w, 'VRAM_SIZE', len(data))
    monkeypatch.setattr(w, 'VRAM_SHA256', hashlib.sha256(data).hexdigest())
    from unittest.mock import MagicMock
    get = MagicMock()
    monkeypatch.setattr('requests.get', get)
    response = get.return_value.__enter__.return_value
    response.iter_content.return_value = [b'bad']
    with pytest.raises(ValueError):
        w._vram_binary(tmp_path.resolve(), Event())
    response.iter_content.return_value = [data]
    path = w._vram_binary(tmp_path.resolve(), Event())
    assert path == w._vram_binary(tmp_path.resolve(), Event())
    assert get.call_count == 2
    path.write_bytes(b'X' * len(data))
    with pytest.raises(ValueError):
        w._vram_binary(tmp_path.resolve(), Event())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process containment")
def test_child_exits_when_job_closes():
    import win32job
    job = w._vram_job()
    with subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(15);raise SystemExit(123)']) as proc:
        try:
            win32job.AssignProcessToJobObject(job, int(proc._handle))
            assert proc.poll() is None
            job.Close()
            assert proc.wait(timeout=5) != 123
        finally:
            if proc.poll() is None:
                proc.kill()


@pytest.mark.parametrize('code,free,retry', [(68, '16384', True), (68, '1200', False),
                                             (68, 'N/A', False), (1, '16384', False)])
def test_worker_retries_only_initialization_abort(monkeypatch, tmp_path, code, free, retry):
    from unittest.mock import MagicMock
    monkeypatch.setitem(sys.modules, 'win32job', Mock())
    monkeypatch.setattr(w, '_driver_check', lambda *args: dict(status='Ready', reason='test'))
    monkeypatch.setattr(w, '_vram_job', Mock())
    monkeypatch.setattr(w, '_vram_sensor', lambda model: (45, 1))
    monkeypatch.setattr(w, '_vram_binary', lambda *args: 'tester.exe')
    monkeypatch.setattr('settings.get_app_dir', lambda: str(tmp_path))
    monkeypatch.setattr('diagnostics.advanced_health._run_nvidia_smi_query',
                        lambda *args, **kw: ['NVIDIA GeForce RTX 3090, ' + free])
    monkeypatch.setattr(subprocess, 'CREATE_NO_WINDOW', 0, raising=False)
    proc = MagicMock()
    proc.stdout = io.BytesIO(b'')
    proc.wait.return_value = code
    popen = MagicMock()
    popen.return_value.__enter__.return_value = proc
    monkeypatch.setattr(subprocess, 'Popen', popen)
    worker = w.VramWorker(GPU)
    worker.run()
    assert worker.outcome['status'] == 'Incomplete'
    assert worker.outcome['exit_code'] == code
    trace = next((tmp_path / 'logs').glob('*/autospec-gpu.log')).read_text(encoding='utf-8')
    assert f'code {code}' in trace
    assert popen.call_count == 1 + int(retry)
    if retry:
        assert popen.call_args.args[0][-1] == str(12288 * 1024**2)
        assert '12288 MiB' in worker.outcome['reason']
        assert worker.outcome['limit_mib'] == 12288


def test_preflight_stops_before_download(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'win32job', Mock())
    monkeypatch.setattr('settings.get_app_dir', lambda: str(tmp_path))
    monkeypatch.setattr(w, '_vram_sensor', lambda model: (48, 1))
    checks = Mock(side_effect=[dict(status='Unavailable', reason='No OpenCL'),
                               dict(status='Unavailable', reason='Missing Vulkan')])
    monkeypatch.setattr(w, '_driver_check', checks)
    binary = Mock()
    monkeypatch.setattr(w, '_vram_binary', binary)
    worker = w.VramWorker(GPU)
    worker.run()
    binary.assert_not_called()
    assert worker.outcome['reason'] == 'Missing Vulkan'
    assert worker.core['reason'] == 'No OpenCL'
    lines = ReportFormatter()._format_gpu_section(dict(GPU=GPU, VRAMTest=worker.outcome,
                                                       GPUCoreTest=worker.core))
    assert 'No OpenCL' in lines[1] and 'Missing Vulkan' in lines[2]


def test_vulkan_device_match(monkeypatch):
    import ctypes as c
    vk = Mock()
    def version(ptr):
        ptr._obj.value = 0x401000
        return 0

    def devices(instance, ptr, handles):
        ptr._obj.value = 1
        if handles is not None:
            handles[0] = 1234
        return 0

    def properties(handle, ptr):
        header = (c.c_uint32 * 5).from_buffer(ptr._obj)
        header[0], header[4] = 0x401000, 2
        name = b'NVIDIA GeForce RTX 3090'
        c.memmove(c.addressof(ptr._obj) + 20, name, len(name))
    vk.vkEnumerateInstanceVersion.side_effect = version
    vk.vkCreateInstance.return_value = 0
    vk.vkEnumeratePhysicalDevices.side_effect = devices
    vk.vkGetPhysicalDeviceProperties.side_effect = properties
    monkeypatch.setattr(w, '_system_driver', lambda name: vk)
    w._check_vulkan(GPU)
    with pytest.raises(ValueError, match='matching'):
        w._check_vulkan('RTX 3080')
    assert vk.vkDestroyInstance.call_count == 2


def test_spawned_driver_probe_exits_cleanly():
    # Query only. No GPU load on the build host.
    result = w._driver_check('Vulkan', 'Synthetic device', Event(), Mock())
    assert result['status'] == 'Unavailable'
    assert 'Vulkan' in result['reason'] and 'could not complete' not in result['reason']


def test_opencl_readback_mismatch(monkeypatch):
    cl = Mock()
    def enumerate_devices(platform, kind, capacity, devices, count):
        count._obj.value = 1
        devices[0] = 345
        return 0

    def query(device, field, capacity, buf, size):
        buf.value = b'NVIDIA GeForce RTX 3090'
        return 0
    cl.clGetPlatformIDs.side_effect = lambda cap, arr, count: enumerate_devices(None, None, cap, arr, count)
    cl.clGetDeviceIDs.side_effect = enumerate_devices
    cl.clGetDeviceInfo.side_effect = query
    for method in ('Context', 'CommandQueue', 'ProgramWithSource', 'Kernel', 'Buffer'):
        getattr(cl, 'clCreate' + method).return_value = 456
    for method in ('BuildProgram', 'Flush', 'SetKernelArg', 'EnqueueNDRangeKernel', 'EnqueueReadBuffer'):
        getattr(cl, 'cl' + method).return_value = 0
    monkeypatch.setattr(w, '_system_driver', lambda name: cl)
    assert w._opencl_load(GPU)[0] == 'Failed'
    cl.clReleaseContext.assert_called_once()


@pytest.mark.parametrize('previous,seconds,expected', [
    (1, .0001, 2), (8, .024, 4), (64, .0001, 64), (4, .8, 1), (8, .012, 8)])
def test_core_batches_adapt_and_stay_bounded(previous, seconds, expected):
    assert w._core_batch_size(previous, seconds) == expected


def test_core_zero_tick_grows_batch():
    size = 1
    for _ in range(10):
        size = w._core_batch_size(size, 0)
    assert size == 64


@pytest.mark.parametrize('loads,status,average', [
    ([26] * 20, 'Low load', 26),
    ([0] * 10 + [100], 'Low load', 9.09),
    ([89] * 9 + [99], 'Passed', 90),
    ([99] * 9, 'Load unverified', 99),
    ([None, -1, 110], 'Load unverified', None),
])
def test_core_load_verdict_excludes_startup(loads, status, average):
    run = w._CoreRun(GPU)
    run.sample((55, 100))
    run.begin()
    for load in loads:
        run.sample((49, load))
    result = run.result('Passed', 'matched')
    assert result['peak_c'] == 49
    assert result['status'] == status and result['average_load'] == average
    assert result['load_samples'] == sum(x is not None and 0 <= x <= 100 for x in loads)
    assert run.result('Failed', 'mismatch')['status'] == 'Failed'
    assert run.sample((85, 0))['status'] == 'Stopped'
    assert run.sample(None)['status'] == 'Unavailable'
    if average is not None:
        html = str(ReportFormatter()._format_gpu_section(dict(GPU=GPU, GPUCoreTest=result)))
        assert f'{average:g}% average GPU load' in html


def test_memory_results_do_not_require_load():
    run = w.VramRun(GPU)
    run.sample((47, 0))
    result = run.result('Passed', 'VRAM')
    assert result['status'] == 'Passed' and 'average_load' not in result
