"""USB enrollment only. No ticket data or RepairDesk credentials cross this boundary."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

import requests

from settings import APP_VERSION, get_app_dir

ENDPOINT = "https://www.staff-hub.onebitetechnology.ca/api/pcautospec/device"
NAME = "pcautospec-device.json"


class RegistrationError(Exception):
    """Safe to display without exposing credential or server response."""


def device_file():
    return Path(get_app_dir()) / NAME


class DriveMismatch(RegistrationError):
    """The registration belongs to another drive."""


def _descriptor_serial(data):
    import struct
    if len(data) < 36:
        raise ValueError()
    size = struct.unpack_from('<I', data, 4)[0]
    offset = struct.unpack_from('<I', data, 24)[0]
    if not 36 <= size <= len(data):
        raise ValueError()
    if not offset:
        return ''
    if not 36 <= offset < size or b'\0' not in data[offset:size]:
        raise ValueError()
    return data[offset:size].split(b'\0', 1)[0].decode('ascii').strip().upper()


def _windows_drive(directory):
    """Resolve the actual volume, including volumes mounted in a directory."""
    import ctypes as c
    from ctypes import wintypes as w
    kernel = c.WinDLL('kernel32', use_last_error=True)

    def fn(name, ret, *args):
        api = getattr(kernel, name)
        api.argtypes, api.restype = args, ret
        return api

    def check(ok):
        if not ok:
            raise c.WinError(c.get_last_error())

    text, out, num, ptr = w.LPCWSTR, w.LPWSTR, w.DWORD, c.c_void_p
    volume_path = fn('GetVolumePathNameW', w.BOOL, text, out, num)
    volume_guid = fn('GetVolumeNameForVolumeMountPointW', w.BOOL, text, out, num)
    volume_info = fn('GetVolumeInformationW', w.BOOL, text, out, num, ptr, ptr, ptr, out, num)
    create = fn('CreateFileW', w.HANDLE, text, num, num, ptr, num, num, w.HANDLE)
    ioctl = fn('DeviceIoControl', w.BOOL, w.HANDLE, num, ptr, num, ptr, num, ptr, ptr)
    close = fn('CloseHandle', w.BOOL, w.HANDLE)
    root, guid = c.create_unicode_buffer(32768), c.create_unicode_buffer(128)
    check(volume_path(str(directory), root, len(root)))
    check(volume_guid(root.value, guid, len(guid)))
    volume = num()
    check(volume_info(root.value, None, 0, c.byref(volume), None, None, None, 0))
    # Query metadata only. No raw read/write permissions. The GUID locates
    # the volume on this PC and never contributes to its stored identity.
    handle = create(guid.value.rstrip('\\'), 0, 7, None, 3, 0, None)
    check(handle != c.c_void_p(-1).value)
    try:
        query, reply, used = c.create_string_buffer(12), c.create_string_buffer(65536), num()
        # IOCTL_STORAGE_QUERY_PROPERTY, StorageDeviceProperty, PropertyStandardQuery
        check(ioctl(handle, 0x002D1400, query, len(query), reply, len(reply), c.byref(used), None))
        return volume.value, _descriptor_serial(reply.raw[:used.value])
    finally:
        close(handle)


def _drive_id():
    try:
        volume, serial = _windows_drive(Path(get_app_dir()).resolve(strict=True))
        if not volume and not serial:
            raise ValueError()
        return hashlib.sha256(f'pcautospec-v1|{volume:08x}|{serial}'.encode('ascii')).hexdigest()
    except (OSError, ValueError, AttributeError, RuntimeError):
        raise RegistrationError('Cannot verify the drive containing PCAutoSpec. '
                                'Reconnect it and retry. Registration has not been reset.') from None


def _read_registration():
    try:
        data = json.loads(device_file().read_text(encoding='utf-8'))
        token = data['credential']
        if not isinstance(token, str) or not re.fullmatch(r'[\w-]{43}', token, re.ASCII):
            raise ValueError()
        return data
    except OSError:
        raise RegistrationError('Cannot read the registration. Check drive access and retry.') from None
    except (KeyError, TypeError, ValueError):
        raise DriveMismatch('The registration is invalid. Register this drive with a new Staff Hub code.') from None


def prepare_registration():
    """One-time offline migration at startup, never from a network worker."""
    path = device_file()
    if not os.path.lexists(path):
        from settings import uses_staff_hub
        if uses_staff_hub():
            raise DriveMismatch('This installation needs a new Staff Hub registration.')
        return
    data = _read_registration()
    if set(data) != {'credential'}:
        _credential()
        return
    drive = _drive_id()
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, suffix='.tmp',
                                         delete=False, encoding='utf-8') as handle:
            temporary = Path(handle.name)
            try:
                json.dump(dict(data, drive_v1=drive), handle)
                handle.flush()
                os.fsync(handle.fileno())
                handle.close()
                if _read_registration() != data or drive != _drive_id():
                    raise RegistrationError('Drive or registration changed. Restart PCAutoSpec.')
                os.replace(temporary, path)
            finally:
                handle.close()
                temporary.unlink(missing_ok=True)
    except OSError:
        raise RegistrationError('Cannot bind this registration. Check drive write access and retry.') from None
    _credential()


def _post(code=None, credential=None):
    headers = {}
    payload = {"action": "enroll" if code else "check-in", "version": APP_VERSION}
    if code:
        payload["code"] = code
    else:
        headers["Authorization"] = "Bearer " + credential
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(ENDPOINT, json=payload, headers=headers,
                                    allow_redirects=False, timeout=(4, 8))
            if response.status_code == 403:
                raise RegistrationError("Staff Hub denied access. Check the allowed network in PCAutoSpec settings.")
            if response.status_code == 401:
                raise RegistrationError("Code expired or used." if code else
                                        "Registration expired, revoked or unrecognized. Register again with a new code.")
            if response.status_code != 200:
                raise RegistrationError("Staff Hub did not accept the request.")
            data = response.json()
            if not isinstance(data, dict) or not isinstance(data.get("label"), str):
                raise RegistrationError("Invalid Staff Hub response.")
            return data
    except (requests.RequestException, ValueError):
        raise RegistrationError("Could not confirm registration. Check Staff Hub before retrying.") from None


def register(code):
    code = code.strip().lower()
    if not re.fullmatch(r"(?:[a-f0-9]{4}-){7}[a-f0-9]{4}", code):
        raise RegistrationError("Paste the full registration code from Staff Hub.")
    path = device_file()
    drive = _drive_id()
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, suffix=".tmp",
                                         delete=False, encoding="utf-8") as handle:
            temporary = Path(handle.name)
            try:
                data = _post(code=code)
                token = data.get("credential")
                if not isinstance(token, str) or not re.fullmatch(r"[\w-]{43}", token, re.ASCII):
                    raise RegistrationError("Invalid Staff Hub credential.")
                if drive != _drive_id():
                    raise RegistrationError('Drive changed. Check the new registration in Staff Hub.')
                json.dump({"credential": token, "drive_v1": drive}, handle)
                handle.flush()
                os.fsync(handle.fileno())
                handle.close()
                from settings import mark_hub_required
                mark_hub_required(path.parent)
                os.replace(temporary, path)
            finally:
                handle.close()
                temporary.unlink(missing_ok=True)
        cache_label(token, data["label"])
        return data["label"]
    except OSError:
        raise RegistrationError("Could not save registration. Check the USB and revoke any unused registration in Staff Hub.") from None


def _credential():
    data = _read_registration()
    if data.get('drive_v1') != _drive_id():
        raise DriveMismatch('This registration belongs to another drive. Register this USB with '
                            'a new Staff Hub code. The original USB will keep its registration.')
    return data['credential']


def _label_path():
    return device_file().with_name('.pcautospec-label.json')


def _identity(token):
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def _valid_label(label):
    return isinstance(label, str) and 0 < len(label) <= 64 and label.isprintable()


def cache_label(token, label):
    # Never rewrite the actual registration just to cache a display name.
    if not _valid_label(label):
        return
    try:
        _label_path().write_text(json.dumps({'id': _identity(token), 'label': label}), encoding='utf-8')
    except OSError:
        pass  # Read-only drives can still use the live name.


def cached_label():
    try:
        data = json.loads(_label_path().read_text(encoding='utf-8'))
        if data['id'] == _identity(_credential()) and _valid_label(data['label']):
            return data['label']
    except (RegistrationError, OSError, KeyError, TypeError, ValueError):
        pass
    return ''


def check_registration():
    token = _credential()
    label = _post(credential=token)["label"]
    if token != _credential() or not _valid_label(label):
        raise RegistrationError("Registration changed or invalid. Check again.")
    cache_label(token, label)
    return label


def request_missing_label(on_ready):
    # Patch 12 and earlier stored only the credential. Resolve it off the GUI
    # thread. All USB writes stay on the GUI thread, even if the app exits.
    from threading import Thread
    try:
        token = _credential()
    except RegistrationError:
        return

    def fetch():
        try:
            label = _post(credential=token)['label']
            if _valid_label(label):
                on_ready(_identity(token), label)
        except (RegistrationError, RuntimeError):
            pass

    Thread(target=fetch, daemon=True, name='USB registration name').start()


def accept_label(identity, label):
    try:
        token = _credential()
    except RegistrationError:
        return False
    if identity != _identity(token) or not _valid_label(label):
        return False
    cache_label(token, label)
    return True


def ticket_api(technician='', scan_id=None, require_hub=False):
    from settings import get_active_api_key, uses_staff_hub
    if require_hub or uses_staff_hub():
        return StaffHubTickets(scan_id)
    from repairdesk_api import RepairDeskAPI
    key, _ = get_active_api_key(technician)
    return RepairDeskAPI(api_key=key)


class StaffHubTickets:
    """An enrolled installation can only look up one ticket and submit its report."""

    def __init__(self, scan_id=None):
        self.scan_id = scan_id
        self.ticket = None

    def _request(self, payload):
        token = _credential()
        if getattr(self, 'identity', None) is not None and self.identity != _identity(token):
            raise RegistrationError('USB registration changed.')
        payload['version'] = APP_VERSION
        try:
            with requests.Session() as session:
                session.trust_env = False
                response = session.post(
                    ENDPOINT.rsplit('/', 1)[0] + '/report',
                    json=payload, headers={'Authorization': 'Bearer ' + token},
                    timeout=(5, 55), allow_redirects=False)
                data = response.json()
                if response.status_code == 200 and isinstance(data, dict):
                    return data
                if response.status_code == 403:
                    raise RegistrationError("Staff Hub denied access. Check the allowed network in PCAutoSpec settings.")
                if response.status_code == 401:
                    raise RegistrationError("USB registration rejected. Check for expiry or revocation in Staff Hub.")
                if response.status_code == 404:
                    raise RegistrationError("Ticket not found or Staff Hub reporting is unavailable.")
                if response.status_code == 409:
                    raise RegistrationError("Check the ticket before retrying. The target changed or delivery is unconfirmed.")
                if response.status_code == 429:
                    raise RegistrationError("Too many requests. Wait a minute and retry.")
        except (requests.RequestException, ValueError):
            pass
        raise RegistrationError("Staff Hub could not confirm the request. Check the ticket before retrying.")

    def get_ticket_customer(self, ticket):
        number = re.sub(r'^T-', '', str(ticket).strip(), flags=re.I)
        if not re.fullmatch('[0-9]{1,15}', number):
            raise RegistrationError("Enter a numeric RepairDesk ticket number.")
        self.ticket = None
        data = self._request({'action': 'lookup', 'ticket': number})
        if not (data.get('id') and data.get('ticket_number') == number and data.get('target')
                and data.get('reference') and data.get('customer_name')):
            raise RegistrationError("Staff Hub could not verify the ticket.")
        self.ticket = data
        return dict(data)

    def add_diagnostic_note(self, ticket_id, note):
        if not self.scan_id or not self.ticket or self.ticket['id'] != ticket_id:
            raise RegistrationError("Confirm the ticket for this scan first.")
        result = self._request({'action': 'submit', 'reference': self.ticket['reference'],
                                'scan': self.scan_id, 'note': note})
        if result.get('success') is not True or not result.get('noteId'):
            raise RegistrationError("No verified receipt. Check the ticket before retrying.")
        return result


def read_technicians():
    """One authenticated check-in for the open dialog. Never persist a staff directory."""
    token = _credential()
    response = _post(credential=token)
    rows = response.get('technicians')
    if token != _credential() or not isinstance(rows, list):
        raise RegistrationError('Staff list unavailable.')
    result = {}
    for entry in rows:
        if not isinstance(entry, dict):
            raise RegistrationError('Invalid technician list.')
        key, name = entry.get('id'), entry.get('displayName')
        if not isinstance(key, str) or not key or key in result or not isinstance(name, str) or not name.strip() or not name.isprintable():
            raise RegistrationError('Invalid technician list.')
        result[key] = name.strip()
    return _identity(token), result


# Portable reports use the OpenSSL 3 library already shipped with the Windows
# Python runtime. Device credentials and Windows account keys stay out of files.
class SavedReportError(Exception):
    pass


def _crypto_library():
    import ctypes
    import sys
    if sys.platform == 'win32':
        directory = Path(getattr(sys, '_MEIPASS', Path(sys.executable).parent))
        dll = directory / 'libcrypto-3.dll'
        if not dll.is_file() and not getattr(sys, 'frozen', False):
            # Standard Windows CPython (including the Windows test runner).
            dll = Path(sys.base_prefix) / 'DLLs' / 'libcrypto-3.dll'
        return ctypes.CDLL(str(dll))
    if sys.platform == 'darwin':
        lib = Path('/Library/Frameworks/Python.framework/Versions/Current/lib/libcrypto.3.dylib')
        if not lib.is_file():
            raise SavedReportError('OpenSSL 3 unavailable')
        return ctypes.CDLL(str(lib))
    from ctypes.util import find_library
    name = find_library('crypto')
    if not name:
        raise SavedReportError('OpenSSL unavailable')
    return ctypes.CDLL(name)


def _gcm(key, nonce, body, tag=None):
    """OpenSSL EVP AES-256-GCM with a 96-bit nonce and a full 128-bit tag."""
    import ctypes as c
    if len(key) != 32 or len(nonce) != 12 or (tag is not None and len(tag) != 16):
        raise SavedReportError('Invalid cryptographic parameters.')
    lib = _crypto_library()
    ptr, num = c.c_void_p, c.c_int
    def bind(name, result, *args):
        fn = getattr(lib, 'EVP_' + name)
        fn.argtypes, fn.restype = args, result
        return fn

    def check(code):
        if code != 1:
            raise SavedReportError('Incorrect passphrase or damaged report.')

    new = bind('CIPHER_CTX_new', ptr)
    free = bind('CIPHER_CTX_free', None, ptr)
    aes = bind('aes_256_gcm', ptr)
    init = bind('CipherInit_ex', num, ptr, ptr, ptr, ptr, ptr, num)
    update = bind('CipherUpdate', num, ptr, ptr, ptr, ptr, num)
    finish = bind('CipherFinal_ex', num, ptr, ptr, ptr)
    ctrl = bind('CIPHER_CTX_ctrl', num, ptr, num, num, ptr)
    ctx = new()
    if not ctx:
        raise SavedReportError('Could not start encryption.')
    try:
        out = c.create_string_buffer(len(body) + 32)
        length, tail = num(), num()
        check(init(ctx, aes(), None, key, nonce, int(tag is None)))
        check(update(ctx, out, c.byref(length), body, len(body)))
        if tag is not None:
            check(ctrl(ctx, 0x11, 16, tag))  # EVP_CTRL_AEAD_SET_TAG
        check(finish(ctx, c.byref(out, length.value), c.byref(tail)))
        result = out.raw[:length.value + tail.value]
        if tag is None:
            auth = c.create_string_buffer(16)
            check(ctrl(ctx, 0x10, 16, auth))  # EVP_CTRL_AEAD_GET_TAG
            result += auth.raw
        return result
    finally:
        free(ctx)


def _report_key(password, salt):
    if len(password.strip()) < 12:
        raise SavedReportError('Use a passphrase of at least 12 characters.')
    return hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 600000, 32)


def report_folder():
    folder = Path(get_app_dir()).resolve() / 'Saved Reports'
    if folder.resolve() != folder:
        raise SavedReportError('Unexpected saved reports location.')
    return folder


def saved_reports():
    folder = report_folder()
    if not folder.exists():
        return []
    return sorted((p for p in folder.iterdir()
                   if re.fullmatch(r'[a-f0-9-]{36}\.(pending|review|sent)', p.name)
                   and not p.is_symlink() and p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)


def report_path(scan, state):
    from uuid import UUID
    if str(UUID(scan)) != scan or state not in ('pending', 'review', 'sent'):
        raise SavedReportError('Invalid report identifier.')
    return report_folder() / (scan + '.' + state)


def move_report(path, state):
    if path not in saved_reports():
        raise SavedReportError('Report moved or USB disconnected. Reopen saved reports.')
    target = report_path(path.stem, state)
    if target.exists():
        raise SavedReportError('Report already exists. Check its status.')
    path.rename(target)
    return target


def save_report(scan, password, note, technician, ticket='', notes='', uncertain=False, scanned_at=None):
    from datetime import datetime
    path = report_path(scan, 'review' if uncertain else 'pending')
    path.parent.mkdir(exist_ok=True)
    if any(p.stem == scan for p in saved_reports()):
        raise SavedReportError('This scan has already been saved.')
    record = dict(scan=scan, version=APP_VERSION, time=scanned_at or datetime.now().astimezone().isoformat(timespec='seconds'),
                  technician=technician, ticket=ticket, notes=notes, note=note)
    return _write_record(path, record, password)


def _write_record(path, record, password, *, replace=False):
    note = record['note']
    data = json.dumps(record, ensure_ascii=False).encode()
    if not note or len(data) > 2_000_000:
        raise SavedReportError('Empty or oversized report.')
    salt, nonce = os.urandom(16), os.urandom(12)
    key = _report_key(password, salt)
    blob = b'PAS1' + salt + nonce + _gcm(key, nonce, data)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        stage = Path(tmp.name)
        try:
            tmp.write(blob)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            stored = stage.read_bytes()
            if stored != blob or _gcm(key, nonce, stored[32:-16], stored[-16:]) != data:
                raise SavedReportError('Report verification failed.')
            if replace:
                stage.replace(path)
            else:
                stage.rename(path)
        finally:
            tmp.close()
            stage.unlink(missing_ok=True)
    return path


def unlock_report(path, password):
    if path not in saved_reports() or not 48 < path.stat().st_size <= 2_000_048:
        raise SavedReportError('Report missing or damaged.')
    blob = path.read_bytes()
    if blob[:4] != b'PAS1':
        raise SavedReportError('Unknown report format.')
    key = _report_key(password, blob[4:20])
    record = json.loads(_gcm(key, blob[20:32], blob[32:-16], blob[-16:]))
    if (not isinstance(record, dict) or record.get('scan') != path.stem or
            not all(isinstance(record.get(k), str) for k in
                    ('version', 'time', 'technician', 'ticket', 'notes', 'note'))):
        raise SavedReportError('Report identity or contents invalid.')
    return record


class DeferredTicket(StaffHubTickets):
    """Use the same scan UUID and receipt protocol as the original USB scan."""
    def __init__(self, path, tech_id, name, password, record, *, checked=False):
        super().__init__(path.stem)
        self.path = path
        self.tech_id = tech_id
        self.tech_name = name
        self.identity = _identity(_credential())
        self.password = password
        self.record = record
        self.checked = checked

    def _check_tech(self):
        identity, roster = read_technicians()
        if (not self.tech_id or self.tech_id.startswith('sample:') or identity != self.identity
                or roster.get(self.tech_id) != self.tech_name):
            raise RegistrationError('Registration or technician changed. Reopen Saved Reports.')

    def get_ticket_customer(self, ticket):
        self._check_tech()
        return super().get_ticket_customer(ticket)

    def add_diagnostic_note(self, ticket_id, note):
        self._check_tech()
        eligible = self.path.suffix == '.pending' or (self.path.suffix == '.review' and self.checked)
        if not eligible or not self.ticket or self.ticket['id'] != ticket_id:
            raise RegistrationError('Confirm a pending report and ticket first.')
        # Persist the uncertain state before the network write. Even a power
        # loss during the request cannot make this an automatic retry.
        if unlock_report(self.path, self.password) != self.record:
            raise SavedReportError('Report changed. Reopen Saved Reports.')
        updated = dict(self.record, ticket=self.ticket['ticket_number'], uploader=self.tech_name)
        _write_record(self.path, updated, self.password, replace=True)
        self.password = None
        if self.path.suffix == '.pending':
            self.path = move_report(self.path, 'review')
        result = super().add_diagnostic_note(ticket_id, note)
        try:
            self.path = move_report(self.path, 'sent')
        except (OSError, SavedReportError):
            # Already posted. Never encourage another upload after a disk failure.
            pass
        return result
