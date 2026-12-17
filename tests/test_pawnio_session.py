from pathlib import Path
from unittest.mock import Mock
import pytest
import pawnio_session as pawn


def test_bundled_setup_is_pinned(tmp_path):
    monitor = Path(__file__).resolve().parents[1] / 'assets/LibreHardwareMonitor/LibreHardwareMonitor.exe'
    assert pawn._installer(monitor).startswith(b'MZ')
    fake = tmp_path / 'other.exe'
    fake.write_bytes(b'MZ')
    with pytest.raises(ValueError):
        pawn._installer(fake)


def test_leave_existing_installation(monkeypatch):
    monkeypatch.setattr(pawn, '_present', lambda: True)
    monkeypatch.setattr(pawn.subprocess, 'run', Mock(side_effect=AssertionError()))
    session = pawn.PawnSession()
    assert session.prepare(None)
    assert session.cleanup(lambda: False) is None


@pytest.mark.parametrize('scenario', ['success','reboot','cancel','changed','busy','failed'])
def test_only_remove_own_installation(monkeypatch, tmp_path, scenario):
    installed = False
    identity = (tmp_path / 'PawnIO/uninstall.exe', 1, 2, 3)
    monkeypatch.setattr(pawn, '_present', lambda: installed)
    monkeypatch.setattr(pawn, '_installer', lambda _: b'test')
    monkeypatch.setattr(pawn, '_verified_install', lambda: identity)
    def run(args, **kwargs):
        nonlocal installed
        if len(args) == 1:
            assert Path(args[0]).read_bytes() == b'test'
            installed = scenario != 'cancel'
            return Mock(returncode=int(not installed))
        assert args == [str(identity[0]), '-uninstall', '-silent']
        installed = scenario != 'success'
        return Mock(returncode={'reboot':3010,'failed':1}.get(scenario, 0))
    calls = Mock(side_effect=run)
    monkeypatch.setattr(pawn.subprocess, 'run', calls)
    session = pawn.PawnSession()
    assert session.prepare(None) == (scenario != 'cancel')
    assert not Path(calls.call_args.args[0][0]).exists()
    if scenario == 'changed':
        identity = (*identity[:3], 4)
    warning = session.cleanup(lambda: scenario == 'busy')
    assert bool(warning) == installed
    assert session.cleanup(lambda: False) is None
    assert calls.call_count == (2 if scenario in ('success','reboot','failed') else 1)
