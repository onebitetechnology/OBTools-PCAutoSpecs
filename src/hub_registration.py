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
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, suffix=".tmp",
                                         delete=False, encoding="utf-8") as handle:
            temporary = Path(handle.name)
            try:
                data = _post(code=code)
                token = data.get("credential")
                if not isinstance(token, str) or not re.fullmatch(r"[\w-]{43}", token, re.ASCII):
                    raise RegistrationError("Invalid Staff Hub credential.")
                json.dump({"credential": token}, handle)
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
    try:
        token = json.loads(device_file().read_text(encoding="utf-8"))["credential"]
        if not isinstance(token, str) or not re.fullmatch(r"[\w-]{43}", token, re.ASCII):
            raise ValueError()
    except (OSError, KeyError, TypeError, ValueError):
        raise RegistrationError("Missing or invalid registration file.") from None
    return token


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
