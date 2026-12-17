"""
PC AutoSpec — Background workers (QThread subclasses).
Handles system spec collection, upload, and GPU monitoring.
"""

import time
from threading import Event
import logging
from typing import Optional

from PySide6.QtCore import QThread, Signal

from log_safety import redact_sensitive_text
from repairdesk_api import RequestOutcome


def _log_upload_terminal_event(
        *, outcome: str, ticket_id: str, attempts: int,
        http_status: Optional[int]) -> None:
    logging.info(
        "RepairDesk upload terminal outcome=%s ticket=%s attempts=%d http_status=%s",
        outcome,
        ticket_id,
        attempts,
        http_status if http_status is not None else "none",
    )


class _ScanCancelled(Exception):
    pass


class SpecCollectorWorker(QThread):
    """Collect system specifications in the background."""
    progress = Signal(str)        # phase text ("Detecting CPU...")
    log_message = Signal(str)     # messages for the activity log
    spec_update = Signal(dict)    # partial specs as each section completes
    finished = Signal(dict)       # complete specs dict
    error = Signal(str)           # error message
    stress_test_started = Signal()         # emitted just before stress test begins
    stress_test_temp = Signal(float)       # live temp sample during stress test
    stress_test_finished = Signal()        # emitted when stress test ends

    def __init__(self, skip_categories=None, quick_mode=False, parent=None, device_type="Auto", inventory=None):
        super().__init__(parent)
        self.inventory = inventory or {}
        self.device_type = device_type
        self.skip_categories = set(skip_categories or ())
        self.quick_mode = quick_mode
        self._cancel_stress_test = False
        self._stop_scan = Event()

    def cancel_scan(self):
        self._stop_scan.set()

    def _checkpoint(self):
        if self._stop_scan.is_set():
            raise _ScanCancelled()

    def cancel_stress_test(self):
        """Request cancellation of the CPU stress test phase."""
        self._cancel_stress_test = True

    def run(self):
        specs = None
        try:
            self._checkpoint()
            import pythoncom
            pythoncom.CoInitialize()
            try:
                from system_specs import get_system_specs
                specs = get_system_specs(
                    checkpoint=self._checkpoint,
                    log_callback=lambda msg: self.log_message.emit(msg),
                    progress_callback=lambda phase: self.progress.emit(phase),
                    spec_callback=lambda s: self.spec_update.emit(dict(s)),
                    skip_categories=self.skip_categories, device_type=self.device_type, inventory=self.inventory,
                )
                self._checkpoint()
                from scan_policy import device_policy
                kind, excluded = device_policy(specs.get('SystemType'), self.device_type)
                specs['SystemType'] = kind
                self.skip_categories.update(excluded)
                specs['_job_skip_cats'] = self.skip_categories
                if excluded:
                    self.log_message.emit("  Desktop — skipping display, keyboard and battery tests.\n")

                if self.quick_mode:
                    specs['AdvancedHealth'] = {}
                    self.log_message.emit(
                        "  Quick upload mode — advanced health checks skipped\n"
                    )
                else:
                    # Run advanced health checks (temperatures, disk speed, etc.)
                    try:
                        self.progress.emit("Running advanced health checks...")
                        self.log_message.emit("Running advanced health checks...\n")
                        from diagnostics import collect_advanced_health_summary
                        adv_health = collect_advanced_health_summary(
                            log_callback=lambda msg: self.log_message.emit(f"{msg}\n"),
                            stress_started_callback=lambda: self.stress_test_started.emit(),
                            stress_temp_callback=lambda t: self.stress_test_temp.emit(t),
                            stress_finished_callback=lambda: self.stress_test_finished.emit(),
                            stress_cancel_requested_callback=lambda: self._cancel_stress_test or self._stop_scan.is_set(),
                            scan_cancelled=self._stop_scan.is_set,
                            # The monitored, opt-in worker owns GPU load. Keep the
                            # legacy PyOpenCL installer out of packaged scans.
                            skip_categories=self.skip_categories | {'gpu'},
                        )
                        self._checkpoint()
                        specs['AdvancedHealth'] = adv_health
                        from system_specs import windows_update_summary
                        specs.setdefault('AdvancedDiagnostics', {})['WindowsUpdate'] = windows_update_summary(
                            adv_health.get('windows_update') or {})

                        # Bridge device manager errors from AdvancedHealth
                        dm_errors = adv_health.pop('_device_manager_errors', None)
                        if dm_errors:
                            specs['DeviceManagerErrors'] = dm_errors

                        if 'network' not in self.skip_categories and adv_health.get('wifi'):
                            from system_specs import wifi_diagnosis
                            adv_health['wifi'] = wifi_diagnosis(adv_health['wifi'],
                                    specs.get('_wifi_devices'), dm_errors or [])
                        self.log_message.emit("  Advanced health checks complete\n")
                    except _ScanCancelled:
                        raise
                    except Exception as e:
                        logging.warning(f"Advanced health checks failed: {e}")

                self._checkpoint()
                self.finished.emit(specs)
            finally:
                import gc
                del specs
                gc.collect()
                pythoncom.CoUninitialize()
        except _ScanCancelled:
            logging.info("Scan cancelled by technician")
        except Exception as e:
            if self._stop_scan.is_set():
                return
            logging.error(f"Spec collection failed: {e}", exc_info=True)
            self.error.emit(str(e))


class UploadWorker(QThread):
    """Resolve ticket and upload diagnostic note to RepairDesk."""
    progress = Signal(str, str)    # (message, tag) for activity log
    finished = Signal(bool, str)   # (success, message_or_id)
    confirm_customer = Signal(dict)  # emitted with customer info before upload

    def __init__(self, api, ticket_id, note_html, skip_confirmation=False, parent=None, confirmed_ticket=None):
        super().__init__(parent)
        self.api = api
        self.ticket_id = ticket_id
        self.note_html = note_html
        self._confirmed = True if skip_confirmation else None
        self.confirmed_ticket = confirmed_ticket
        self.submission_started = False

    def set_confirmed(self, confirmed):
        """Called from GUI thread after customer confirmation dialog."""
        self._confirmed = confirmed

    def run(self):
        outcome = "failed"
        try:
            self.progress.emit("Resolving ticket ID...", "")
            ticket_info = self.api.get_ticket_customer(self.ticket_id)
            from scan_policy import same_ticket
            if self.confirmed_ticket is not None and not same_ticket(self.confirmed_ticket, ticket_info):
                raise RuntimeError("Ticket details changed. Review and confirm the ticket again before uploading.")
            resolved_id = ticket_info['id']
            self.progress.emit(
                f"Found ticket T-{self.ticket_id}", "success")

            # Emit customer info and wait for GUI confirmation unless this
            # ticket was already confirmed earlier in the flow.
            if self._confirmed is not True:
                self._confirmed = None
                self.confirm_customer.emit(ticket_info)
                # Spin-wait for GUI thread to respond (max 60s)
                import time
                deadline = time.monotonic() + 60
                while self._confirmed is None and time.monotonic() < deadline:
                    time.sleep(0.1)

            if not self._confirmed:
                outcome = "cancelled"
                self.finished.emit(False, "Upload cancelled by tech")
                return

            self.progress.emit("Uploading to RepairDesk...", "")
            self.submission_started = True
            result = self.api.add_diagnostic_note(resolved_id, self.note_html)

            if result.get('success'):
                outcome = "success"
                self.finished.emit(True, str(resolved_id))
            else:
                message = redact_sensitive_text(
                    result.get('message', 'Unknown error')
                )
                self.finished.emit(False, message)
        except Exception as e:
            message = redact_sensitive_text(e)
            logging.error("Upload failed: %s", message, exc_info=True)
            self.finished.emit(False, message)
        finally:
            request_outcome = getattr(
                self.api,
                "last_request_outcome",
                RequestOutcome(),
            )
            _log_upload_terminal_event(
                outcome=outcome,
                ticket_id=str(self.ticket_id),
                attempts=getattr(request_outcome, "attempts", 0),
                http_status=getattr(request_outcome, "status_code", None),
            )


class GpuMonitorWorker(QThread):
    """Poll GPU metrics periodically."""
    metrics_updated = Signal(dict)

    def __init__(self, gpu_name, parent=None):
        super().__init__(parent)
        self.gpu_name = gpu_name
        self._running = True

    def run(self):
        try:
            import pythoncom
            pythoncom.CoInitialize()
            try:
                from system_specs import _get_gpu_detailed_metrics
                while self._running:
                    try:
                        metrics = _get_gpu_detailed_metrics(self.gpu_name)
                        if metrics:
                            self.metrics_updated.emit(metrics)
                    except Exception:
                        pass
                    # Sleep in small increments so stop() is responsive
                    for _ in range(100):
                        if not self._running:
                            break
                        time.sleep(0.1)
            finally:
                pythoncom.CoUninitialize()
        except Exception as e:
            logging.debug(f"GPU monitor error: {e}")

    def stop(self):
        self._running = False
        self.wait(3000)


class UpdateCheckWorker(QThread):
    """Check GitHub Releases for a newer packaged installer."""
    finished = Signal(dict)
    error = Signal(str)

    def __init__(self, include_prereleases=False, parent=None):
        super().__init__(parent)
        self.include_prereleases = include_prereleases

    def run(self):
        try:
            from updater import check_for_updates
            self.finished.emit(check_for_updates(include_prereleases=self.include_prereleases))
        except Exception as e:
            logging.error(f"Update check failed: {e}", exc_info=True)
            self.error.emit(str(e))


class UpdateDownloadWorker(QThread):
    """Download the latest Windows installer in the background."""
    progress = Signal(int, str)   # (percent, message)
    finished = Signal(dict)
    error = Signal(str)

    def __init__(self, update_info, parent=None):
        super().__init__(parent)
        self.update_info = update_info

    def run(self):
        try:
            from updater import download_update
            result = download_update(
                self.update_info,
                progress_callback=lambda pct, msg: self.progress.emit(pct, msg),
            )
            self.finished.emit(result)
        except Exception as e:
            logging.error(f"Update download failed: {e}", exc_info=True)
            self.error.emit(str(e))


# USB kits can only update existing source modules. Keep the optional VRAM
# worker here so enrolled drives need no manual Python or DLL installation.
VRAM_TOOL = 'memtest_vulkan-v0.5.0.exe'
VRAM_URL = 'https://github.com/GpuZelenograd/memtest_vulkan/releases/download/v0.5.0/' + VRAM_TOOL
VRAM_SHA256 = '09e67704210762ae8d8ad70fe6d71275eefbe815cc2c0658cd5afc8e231d0df6'
VRAM_SIZE = 598528
VRAM_CORE_LIMIT = 85  # Shop stop policy, not a manufacturer's failure rating.


def _vram_binary(root, stop):
    """Pin the exact upstream executable. Never run an unverified cached copy."""
    import hashlib
    import requests
    import os
    from uuid import uuid4
    folder = root / 'tools' / 'memtest-vulkan-0.5.0'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / VRAM_TOOL
    if folder.resolve() != folder or path.is_symlink():
        raise ValueError('Unexpected tool location')
    if not path.exists():
        data = bytearray()
        with requests.get(VRAM_URL, timeout=(5, 10), stream=True) as response:
            response.raise_for_status()
            for chunk in response.iter_content(65536):
                if stop.is_set():
                    raise InterruptedError()
                data.extend(chunk)
                if len(data) > VRAM_SIZE:
                    raise ValueError('Unexpected VRAM tool size')
        if len(data) != VRAM_SIZE or hashlib.sha256(data).hexdigest() != VRAM_SHA256:
            raise ValueError('VRAM tool download checksum mismatch')
        temp = folder / (uuid4().hex + '.tmp')
        with temp.open('xb') as f:
            try:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            except Exception:
                f.close()
                temp.unlink(missing_ok=True)
                raise
        try:
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    if (path.stat().st_size != VRAM_SIZE or hashlib.sha256(path.read_bytes()).hexdigest() != VRAM_SHA256
            or any(other != path and not other.name.startswith('._') for other in folder.iterdir())):
        raise ValueError('Check the cached VRAM tool and its folder')
    return path


def _gpu_key(name):
    import re
    name = re.split(r'\s+-\s+Driver:|\s*\([\d.]+ GB VRAM\)', name, flags=re.I)[0]
    name = re.sub(r'\((?:TM|R)\)|\b(?:NVIDIA|GeForce|AMD|Intel)\b', '', name, flags=re.I)
    return re.sub('[^a-z0-9]', '', name.casefold())


def _vram_sensor(model):
    from diagnostics.advanced_health import _collect_gpu_temp_lhm, _run_nvidia_smi_query
    if any(term in model.lower() for term in ('nvidia', 'rtx', 'gtx', 'geforce', 'quadro')):
        rows = _run_nvidia_smi_query('name,temperature.gpu,utilization.gpu', timeout=2) or []
        if len(rows) > 1:
            return None
        if rows:
            name, *values = [v.strip() for v in rows[0].split(',')]
            if len(values) == 2 and _gpu_key(name) == _gpu_key(model) and values[0].isdigit():
                return int(values[0]), int(values[1]) if values[1].isdigit() else None
    reading = _collect_gpu_temp_lhm()
    if reading and _gpu_key(reading['name']) == _gpu_key(model):
        return reading['temp_c'], None
    return None


class VramRun:
    """Only a device-matched, explicit standard-test verdict can pass."""
    def __init__(self, model):
        self.model = model
        self.matched = False
        self.iterations = 0
        self.peak = self.load = None
        self.started = time.monotonic()

    def result(self, status, reason):
        return dict(status=status, reason=reason, device=self.model,
                    elapsed=int(time.monotonic() - self.started), iterations=self.iterations,
                    peak_c=self.peak, peak_load=self.load)

    def sample(self, reading):
        if not reading or not 1 <= reading[0] <= 150:
            return self.result('Unavailable', 'No matching GPU core temperature')
        temp, load = reading
        self.peak = max(self.peak or 0, temp)
        if load is not None and 0 <= load <= 100:
            self.load = max(self.load or 0, load)
        if temp >= VRAM_CORE_LIMIT:
            return self.result('Stopped', f'GPU core reached {VRAM_CORE_LIMIT}°C stop limit')

    def line(self, line):
        import re
        line = line.strip()
        if line.startswith('Standard 5-minute test of '):
            match = re.search(r'\s\d+(?:\.\d+)?GB\s+(.+)$', line)
            if not match or not _gpu_key(self.model) or _gpu_key(match[1]) != _gpu_key(self.model):
                return self.result('Unavailable', 'Vulkan selected a different or unidentified GPU')
            self.matched = True
        elif 'Error found. Mode ' in line or 'ERRORS FOUND' in line:
            return self.result('Failed' if self.matched else 'Error',
                               'Memory errors detected' if self.matched else 'Error before GPU identification')
        elif line.startswith('Standard 5-minute test PASSed!'):
            if self.matched and self.iterations and time.monotonic() - self.started >= 290:
                return self.result('Passed', 'Standard 5-minute VRAM test')
            return self.result('Incomplete', 'Could not verify the full run')
        elif self.matched:
            progress = re.match(r'(\d+) iteration\. Passed ', line)
            if progress:
                self.iterations = int(progress[1])


def _vram_job():
    import win32job
    job = win32job.CreateJobObject(None, '')
    info_class = win32job.JobObjectExtendedLimitInformation
    info = win32job.QueryInformationJobObject(job, info_class)
    info['BasicLimitInformation']['LimitFlags'] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, info_class, info)
    return job


def _watch_vram(proc, run, stop, notify, sensor, record=None):
    from subprocess import TimeoutExpired
    from queue import Queue, Empty
    from threading import Thread
    lines = Queue()

    def read():
        try:
            for line in proc.stdout:
                lines.put(line.decode('utf-8', errors='replace'))
        finally:
            lines.put(None)

    Thread(target=read, daemon=True, name='VRAM output').start()
    next_sample = 0
    while not stop.is_set():
        now = time.monotonic()
        elapsed = int(now - run.started)
        if elapsed >= 420 or (not run.matched and elapsed >= 30):
            return run.result('Incomplete', 'Timed out waiting for Vulkan')
        if now >= next_sample:
            halted = run.sample(sensor(run.model))
            if halted:
                return halted
            notify(f'VRAM test  •  {elapsed // 60}:{elapsed % 60:02d} elapsed  •  Peak core {run.peak:g}°C')
            next_sample = time.monotonic() + 1
        try:
            line = lines.get(timeout=.2)
        except Empty:
            continue
        if line is None:
            try:
                code = proc.wait(timeout=2)
            except TimeoutExpired:
                return run.result('Incomplete', 'Tester stopped sending output')
            logging.warning('VRAM tester exited before verdict, exit code %s', code)
            return dict(run.result('Incomplete', f'Tester exited early (code {code}). Check Vulkan logs.'),
                        exit_code=code)
        if record:
            record(line.rstrip()[:2048])
        verdict = run.line(line)
        if verdict:
            return verdict
    return run.result('Stopped', 'Stopped by technician')


def _vram_retry_limit(model):
    """Reserve at least 1 GiB and use at most 75% of measured free VRAM."""
    from diagnostics.advanced_health import _run_nvidia_smi_query
    rows = _run_nvidia_smi_query('name,memory.free', timeout=2) or []
    if len(rows) != 1:
        return None
    name, _, free = rows[0].rpartition(',')
    if _gpu_key(name) != _gpu_key(model) or not free.strip().isdigit():
        return None
    available = int(free)
    limit = min(available - 1024, available * 3 // 4)
    return limit if limit >= 1024 else None


class VramWorker(QThread):
    core_completed = Signal(dict)
    progress = Signal(str)

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self.model = model
        self.stop = Event()
        self.outcome = None
        self.core = None

    def run(self):
        import subprocess
        from pathlib import Path
        from uuid import uuid4
        from settings import get_app_dir
        run = VramRun(self.model)
        trace = None

        def record(message):
            if trace:
                print(message, file=trace, flush=True)

        try:
            import win32job
            root = Path(get_app_dir()).resolve()
            log_dir = root / 'logs' / ('vram-' + uuid4().hex)
            log_dir.mkdir(parents=True)
            trace = (log_dir / 'autospec-gpu.log').open('x', encoding='utf-8')
            record(f'GPU {self.model}')
            self.progress.emit('Checking GPU sensors…')
            self.outcome = run.sample(_vram_sensor(self.model))
            if self.outcome:
                return
            if self.stop.is_set():
                raise InterruptedError()
            self.core = _driver_check('OpenCL', self.model, self.stop, self.progress.emit)
            record(self.core)
            self.core_completed.emit(self.core.copy())
            if self.stop.is_set() or self.core['status'] in ('Stopped', 'Failed'):
                self.outcome = run.result('Stopped', 'GPU core check stopped or failed')
                return
            if self.core['reason'] == 'No matching GPU core temperature':
                self.outcome = run.result('Stopped', 'GPU temperature reading lost')
                return
            run = VramRun(self.model)
            probe = _driver_check('Vulkan', self.model, self.stop, self.progress.emit)
            record(probe)
            if probe['status'] != 'Ready':
                self.outcome = probe
                return
            self.progress.emit('Verifying memtest_vulkan…')
            exe = _vram_binary(root, self.stop)
            if self.stop.is_set():
                raise InterruptedError()
            command = [str(exe), '1']
            for attempt in range(2):
                self.outcome = run.sample(_vram_sensor(self.model))
                if self.outcome:
                    return
                if self.stop.is_set():
                    raise InterruptedError()
                record(f'Attempt {attempt + 1}, memory limit in bytes: {command[2] if attempt else "automatic"}')
                job = _vram_job()
                try:
                    run.started = time.monotonic()
                    # Numeric device 1 selects upstream's noninteractive, single-process
                    # mode. Stop on the standard verdict, before the endless phase.
                    with subprocess.Popen(command, cwd=log_dir, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                          creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                        try:
                            win32job.AssignProcessToJobObject(job, int(proc._handle))
                            self.outcome = _watch_vram(proc, run, self.stop, self.progress.emit, _vram_sensor, record)
                            record(self.outcome)
                        finally:
                            if proc.poll() is None:
                                proc.kill()
                            proc.wait(timeout=5)
                finally:
                    job.Close()
                if attempt:
                    self.outcome['limit_mib'] = limit
                    self.outcome['reason'] += f' (retry limited to {limit} MiB)'
                    break
                if self.stop.is_set() or run.matched or self.outcome.get('exit_code') != 68:
                    break
                # Upstream v0.5.0 retries SIGNATURE | RUNTIME_ABORT before initialization.
                limit = _vram_retry_limit(self.model)
                if not limit:
                    break
                command = [str(exe), '1', str(limit * 1024 * 1024)]
                self.progress.emit(f'VRAM initialization retry with {limit} MiB limit…')
                logging.info('Retrying VRAM with %s MiB limit', limit)
        except InterruptedError:
            self.outcome = run.result('Stopped', 'Stopped by technician')
        except Exception as exc:
            logging.exception('VRAM test could not complete')
            record(f'GPU worker exception: {type(exc).__name__} {exc}')
            self.outcome = run.result('Unavailable', str(exc) if isinstance(exc, ValueError)
                                      else 'Check tool download, drivers and application log')
        finally:
            if trace:
                try:
                    record(self.outcome)
                finally:
                    trace.close()
        if self.stop.is_set() and (self.outcome or {}).get('status') != 'Failed':
            self.outcome = run.result('Stopped', 'Stopped by technician')


# Run native driver calls outside the GUI process. Both launchers call freeze_support.
def _system_driver(filename):
    import ctypes as c
    # LOAD_LIBRARY_SEARCH_SYSTEM32 keeps DLLs on the USB out of the search.
    return c.WinDLL(filename, winmode=0x800)


def _check_vulkan(model):
    import ctypes as c
    from ctypes import c_uint32 as U, c_void_p as P, byref
    vk = _system_driver("vulkan-1.dll")
    version = U()
    if not hasattr(vk, "vkEnumerateInstanceVersion") or vk.vkEnumerateInstanceVersion(byref(version)) or version.value < 0x401000:
        raise ValueError("Vulkan 1.1 loader required")

    class Application(c.Structure):
        _fields_ = [('type', U), ('next', P), ('name', P), ('version', U),
                    ('engine', P), ('engine_version', U), ('api', U)]

    class CreateInfo(c.Structure):
        _fields_ = [('type', U), ('next', P), ('flags', U), ('app', c.POINTER(Application)),
                    ('layers', U), ('layer_names', P), ('extensions', U), ('names', P)]

    app = Application(api=0x401000)
    info = CreateInfo(type=1, app=c.pointer(app))
    instance = P()
    result = vk.vkCreateInstance(byref(info), None, byref(instance))
    if result:
        raise ValueError(f"Vulkan initialization failed ({result})")
    try:
        count = U()
        if vk.vkEnumeratePhysicalDevices(instance, byref(count), None) or not 0 < count.value <= 128:
            raise ValueError("No Vulkan devices available")
        devices = (P * count.value)()
        if vk.vkEnumeratePhysicalDevices(instance, byref(count), devices):
            raise ValueError("Vulkan device enumeration failed")
        discrete = []
        for device in devices[:count.value]:
            # VkPhysicalDeviceProperties starts with five uint32s and a 256-byte name.
            props = (c.c_uint64 * 512)()
            vk.vkGetPhysicalDeviceProperties.restype = None
            vk.vkGetPhysicalDeviceProperties(P(device), byref(props))
            header = (U * 5).from_buffer(props)
            if header[4] == 2:  # VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU
                name = bytes(props)[20:276].split(b'\0')[0].decode(errors='replace')
                discrete.append((name, header[0]))
        if len(discrete) != 1 or _gpu_key(discrete[0][0]) != _gpu_key(model):
            raise ValueError("Vulkan requires one matching dedicated GPU")
        if discrete[0][1] < 0x401000:
            raise ValueError("GPU driver lacks Vulkan 1.1 support")
    finally:
        vk.vkDestroyInstance.restype = None
        vk.vkDestroyInstance(instance, None)


_CORE_KERNEL = b"""
__kernel void exercise(__global uint *out, uint seed) {
    uint i = get_global_id(0);
    uint x = i ^ seed;
    for (uint k = 0; k < 1024; k++) {
        x = (x ^ (x >> 13)) * 1664525u + 1013904223u;
    }
    out[i] = x;
}
"""


def _core_reference(index, seed):
    x = index ^ seed
    for _ in range(1024):
        x = ((x ^ (x >> 13)) * 1664525 + 1013904223) & 0xffffffff
    return x


def _core_batch_size(previous, seconds):
    """Aim for about 12 ms between readbacks, doubling at most per step."""
    # A sub-tick completion is a fast batch. Never reset to one on a zero tick.
    ceiling = min(64, previous * 2)
    if seconds <= 0:
        return ceiling
    return max(1, min(ceiling, round(previous * .012 / seconds)))


def _opencl_load(model, on_start=None):
    """Short compute check using the OS OpenCL ABI, with sampled readback."""
    import ctypes as c
    from ctypes import c_void_p as P, c_uint as U, c_size_t as Size, byref
    from contextlib import ExitStack
    cl = _system_driver('OpenCL.dll')

    def check(code, label):
        if code:
            raise ValueError(f"OpenCL {label} failed ({code})")

    platforms = (P * 32)()
    count = U()
    check(cl.clGetPlatformIDs(len(platforms), platforms, byref(count)), "platform query")
    matched = []
    for platform in platforms[:count.value]:
        devices = (P * 32)()
        size = U()
        if cl.clGetDeviceIDs(P(platform), c.c_uint64(4), len(devices), devices, byref(size)):
            continue
        for handle in devices[:size.value]:
            name = c.create_string_buffer(512)
            if not cl.clGetDeviceInfo(P(handle), 0x102b, Size(len(name)), name, None):
                if _gpu_key(name.value.decode(errors='replace')) == _gpu_key(model):
                    matched.append(P(handle))
    if len(matched) != 1:
        raise ValueError("No unique matching OpenCL GPU")
    device = matched[0]
    with ExitStack() as resources:
        def create(kind, release, *args):
            func = getattr(cl, 'clCreate' + kind)
            func.restype = P
            err = c.c_int()
            obj = P(func(*args, byref(err)))
            check(err.value, kind)
            if not obj:
                raise ValueError(f"OpenCL {kind} unavailable")
            resources.callback(getattr(cl, 'clRelease' + release), obj)
            return obj

        ctx = create('Context', 'Context', None, 1, byref(device), None, None)
        queue = create('CommandQueue', 'CommandQueue', ctx, device, c.c_uint64(0))
        source = c.c_char_p(_CORE_KERNEL)
        program = create('ProgramWithSource', 'Program', ctx, 1, byref(source), None)
        check(cl.clBuildProgram(program, 1, byref(device), None, None, None), 'build')
        kernel = create('Kernel', 'Kernel', program, b'exercise')
        # More work per dispatch, with bounded queues for slower GPUs.
        n = Size(262144)
        sample = U()
        word = c.sizeof(sample)
        buf = create('Buffer', 'MemObject', ctx, c.c_uint64(2), Size(n.value * word), None)
        check(cl.clSetKernelArg(kernel, 0, Size(c.sizeof(P)), byref(buf)), 'output')
        if on_start:
            on_start()
        start = time.perf_counter()
        batch = 0
        dispatches = 0
        count = 1
        while time.perf_counter() - start < 30:
            if batch % 16 == 0:
                from multiprocessing import parent_process
                parent = parent_process()
                if parent and not parent.is_alive():
                    return "Stopped", "Parent exited"
            before = time.perf_counter()
            for _ in range(count):
                dispatches += 1
                seed = U(dispatches)
                check(cl.clSetKernelArg(kernel, 1, Size(word), byref(seed)), 'seed')
                check(cl.clEnqueueNDRangeKernel(queue, kernel, 1, None, byref(n), None,
                                                0, None, None), 'dispatch')
            # Submit before computing the reference so CPU verification overlaps GPU work.
            check(cl.clFlush(queue), 'flush')
            index = (batch * 7919) % n.value
            expected = _core_reference(index, seed.value)
            check(cl.clEnqueueReadBuffer(queue, buf, 1, Size(index * word), Size(word),
                                         byref(sample), 0, None, None), 'readback')
            count = _core_batch_size(count, time.perf_counter() - before)
            if sample.value != expected:
                return "Failed", "GPU compute result mismatch"
            batch += 1
        if batch < 2:
            return "Incomplete", "Too few compute samples"
        return "Passed", f"30s OpenCL compute check, {dispatches} dispatches, {batch} samples verified"


def _driver_child(pipe, mode, model):
    try:
        if mode == 'Vulkan':
            _check_vulkan(model)
            result = ('Ready', 'Matching Vulkan 1.1+ GPU')
        else:
            result = _opencl_load(model, lambda: pipe.send(('CoreStarted', '')))
        pipe.send(result)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ValueError) else f"{mode} driver unavailable ({type(exc).__name__})"
        pipe.send(('Unavailable', reason))
    finally:
        pipe.close()


class _CoreRun(VramRun):
    """Keep the load verdict separate from compute errors and thermal stops."""
    TARGET = 90
    MIN_SAMPLES = 10

    def __init__(self, model):
        super().__init__(model)
        self.active = False
        self.loads = []

    def begin(self):
        self.active = True
        self.started = time.monotonic()
        self.peak = self.load = None

    def sample(self, reading):
        if self.active and reading:
            load = reading[1]
            if load is not None and 0 <= load <= 100:
                self.loads.append(load)
        return super().sample(reading)

    def result(self, status, reason):
        average = sum(self.loads) / len(self.loads) if self.loads else None
        if status == 'Passed':
            if len(self.loads) < self.MIN_SAMPLES:
                status = 'Load unverified'
                reason = 'Compute samples matched. Too few GPU load readings.'
            elif average < self.TARGET:
                status = 'Low load'
                reason = f'Compute samples matched. Average below {self.TARGET}% target.'
        result = super().result(status, reason)
        result['load_samples'] = len(self.loads)
        result['average_load'] = round(average, 2) if average is not None else None
        return result


def _driver_check(mode, model, stop, notify):
    import multiprocessing
    ctx = multiprocessing.get_context('spawn')
    reader, writer = ctx.Pipe(duplex=False)
    child = ctx.Process(target=_driver_child, args=(writer, mode, model), daemon=True)
    run = _CoreRun(model) if mode == 'OpenCL' else VramRun(model)
    launch = run.started
    try:
        child.start()
        writer.close()
        next_sample = 0
        while not stop.is_set():
            now = time.monotonic()
            if now - launch > (15 if mode == 'Vulkan' else 55):
                return run.result('Stopped', f'{mode} driver timed out')
            if now >= next_sample:
                notify(f'{mode} GPU check · {int(now - run.started)}s')
                if mode == 'OpenCL':
                    halted = run.sample(_vram_sensor(model))
                    if halted:
                        return halted
                next_sample = time.monotonic() + 1
            if reader.poll(.15):
                status, reason = reader.recv()
                if mode == 'OpenCL' and status == 'CoreStarted':
                    run.begin()
                    # Allow the utilization sensor one interval to leave idle.
                    next_sample = run.started + 1
                    continue
                return run.result(status, reason)
        return run.result('Stopped', 'Stopped by technician')
    except (EOFError, OSError, RuntimeError) as exc:
        logging.warning('%s child failed: %s, exit %s', mode, exc, child.exitcode)
        return run.result('Unavailable', f'{mode} check could not complete')
    finally:
        writer.close()
        reader.close()
        if child.pid:
            if child.is_alive():
                child.terminate()
            child.join(3)
            child.close()
