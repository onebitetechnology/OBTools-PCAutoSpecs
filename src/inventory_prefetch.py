"""One-launch hardware snapshot. Never share a COM object between threads."""
import logging
import platform
from threading import Event, Lock, Thread
from time import monotonic

FIELDS = (
    ('SystemType', '_get_system_type'), ('OS', '_get_os_info'),
    ('CPU', '_get_cpu_info'), ('RAM', '_get_ram_info'),
    ('LaptopModel', '_get_laptop_model'), ('SerialNumber', '_get_serial_number'),
    ('Storage', '_get_storage_info'), ('GPU', '_get_gpu_info'),
    ('WindowsDetails', '_get_windows_details'),
    ('RAMDetails', '_get_ram_details'), ('RAMSlots', '_get_ram_slot_count'),
    ('Motherboard', '_get_motherboard_info'), ('BIOSPair', '_get_bios_info'),
)


class StartupInventory:
    def __init__(self):
        self._lock = Lock()
        self._data = {}
        self._stop = Event()
        self._done = Event()
        self._started = monotonic()

    def start(self):
        Thread(target=self._run, name='PCAutoSpec inventory', daemon=True).start()

    def _run(self):
        try:
            if platform.system() != 'Windows':
                return
            import system_specs as collectors
            import pythoncom
            pythoncom.CoInitialize()
            try:
                locator = collectors.win32com.client.Dispatch('WbemScripting.SWbemLocator')
                wmi = locator.ConnectServer('.', r'root\cimv2')
                try:
                    self._collect(collectors, wmi)
                finally:
                    del wmi, locator
            finally:
                pythoncom.CoUninitialize()
        except Exception as error:
            logging.info("Startup inventory unavailable (%s), using normal scan", type(error).__name__)
        finally:
            self._done.set()

    def _collect(self, collectors, wmi):
        for field, name in FIELDS:
            if self._stop.is_set():
                break
            try:
                # Prefetch volumes only. Physical disk mapping belongs to the scan,
                # so removable drives cannot leave stale mappings after Job Setup.
                value = getattr(collectors, name)(None if field == 'Storage' else wmi)
                if not value or value in ('Unknown', 'Not Available'):
                    continue
                with self._lock:
                    if self._stop.is_set():
                        break
                    self._data[field] = value
            except Exception as error:
                logging.debug("Will retry %s at scan time (%s)", field, type(error).__name__)

    def progress(self):
        with self._lock:
            return len(self._data), self._data.get('SystemType'), self._done.is_set()

    def snapshot(self):
        """Return completed values without consuming the worker's scan cache."""
        with self._lock:
            return self._data.copy(), self._done.is_set()

    def take(self):
        # Never hold up a quick start waiting for the entire inventory.
        self._stop.set()
        with self._lock:
            data, self._data = self._data, {}
        return data if monotonic() - self._started <= 300 else {}

def display_inventory(data):
    """Translate the internal BIOS pair for display without changing the scan inputs."""
    view = data.copy()
    pair = view.pop('BIOSPair', None)
    if isinstance(pair, (tuple, list)) and len(pair) == 2:
        view['BIOS'], view['BIOSDetails'] = pair
    return view
