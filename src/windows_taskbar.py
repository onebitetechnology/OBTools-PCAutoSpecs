"""Explicit Windows shell properties for the portable Qt window."""
import ctypes as c
import logging
from pathlib import Path
from uuid import UUID

USB_ID = 'OneBiteTechnology.PCAutoSpec.USB'
STORE_ID = UUID('886d8eeb-8cf2-4446-8d02-cdba1dbdcf99').bytes_le
APP_KEY = UUID('9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3').bytes_le


class PropertyKey(c.Structure):
    _fields_ = [('guid', c.c_ubyte * 16), ('pid', c.c_uint32)]


class Variant(c.Structure):
    # PROPVARIANT for VT_EMPTY or VT_LPWSTR, including the full union space.
    _fields_ = [('vt', c.c_uint16), ('reserved', c.c_uint16 * 3),
                ('string', c.c_void_p), ('padding', c.c_void_p)]


def properties(root):
    launcher = Path(root) / 'PCAutoSpec.exe'
    # Relaunch command, icon group 1, display name, then AppUserModelID last.
    return [(2, f'"{launcher}"'), (3, f'{launcher},-1'), (4, 'PCAutoSpec'), (5, USB_ID)]


def _check(hr):
    if hr < 0:
        raise OSError(f'Windows Shell HRESULT 0x{hr & 0xffffffff:08x}')


def _write(hwnd, values):
    # SHGetPropertyStoreForWindow returns IPropertyStore for this HWND only.
    ptr = c.c_void_p
    get_store = c.WinDLL('shell32').SHGetPropertyStoreForWindow
    get_store.argtypes = [ptr, ptr, c.POINTER(ptr)]
    get_store.restype = c.c_int32
    store = ptr()
    _check(get_store(hwnd, c.create_string_buffer(STORE_ID), c.byref(store)))
    if not store:
        raise OSError('No window property store')
    table = c.cast(store, c.POINTER(c.POINTER(ptr))).contents
    release = c.WINFUNCTYPE(c.c_uint32, ptr)(table[2])
    try:
        set_value = c.WINFUNCTYPE(c.c_int32, ptr, c.POINTER(PropertyKey), c.POINTER(Variant))(table[6])
        for pid, text in values:
            key = PropertyKey((c.c_ubyte * 16).from_buffer_copy(APP_KEY), pid)
            value = Variant()
            if text is not None:
                buffer = c.create_unicode_buffer(text)
                value.vt = 31  # VT_LPWSTR, borrowed for SetValue
                value.string = c.cast(buffer, ptr)
            _check(set_value(store, c.byref(key), c.byref(value)))
    finally:
        release(store)


def set_taskbar(window, root, clear=False):
    values = properties(root)
    if clear:
        values = [(pid, None) for pid, _ in reversed(values)]
    try:
        _write(int(window.winId()), values)
        logging.info('Windows taskbar group properties %s', 'cleared' if clear else 'set')
    except (OSError, AttributeError, c.ArgumentError, RuntimeError):
        logging.warning('Windows taskbar properties unavailable', exc_info=True)
