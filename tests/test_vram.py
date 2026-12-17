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
