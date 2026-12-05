"""Read only the KiwiVM quota. Store the key in Windows Credential Manager."""
import json
import math
import re
from datetime import datetime, timedelta, timezone
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

import win32cred
import pywintypes

URL = "https://api.64clouds.com/v1/getServiceInfo"
BEIJING = timezone(timedelta(hours=8))


class QuotaError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def target(veid):
    return "TaskbarIsland/KiwiVM/" + veid


def read_key(veid):
    try:
        blob = win32cred.CredRead(target(veid), win32cred.CRED_TYPE_GENERIC, 0)["CredentialBlob"]
    except pywintypes.error as exc:
        if exc.winerror == 1168:  # ERROR_NOT_FOUND
            return None
        raise
    return blob if isinstance(blob, str) else blob.decode("utf-16-le")


def save_key(veid, key):
    win32cred.CredWrite({
        "Type": win32cred.CRED_TYPE_GENERIC,
        "TargetName": target(veid),
        "UserName": veid,
        "CredentialBlob": key,
        "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
    }, 0)


def parse(data):
    if not isinstance(data, dict) or data.get("error") not in (0, "0"):
        raise QuotaError("rejected")
    try:
        multiplier = float(data.get("monthly_data_multiplier", 1))
        used = float(data["data_counter"]) * multiplier / (1024 ** 3)
        total = float(data["plan_monthly_data"]) * multiplier / (1024 ** 3)
        if not all(math.isfinite(n) for n in (used, total, multiplier)) or used < 0 or total <= 0 or multiplier <= 0:
            raise ValueError
        reset = datetime.fromtimestamp(float(data["data_next_reset"]), BEIJING).date()
        if not 2000 <= reset.year <= 2100:
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        raise QuotaError("invalid_response") from None
    return round(used, 2), round(total, 2), reset.isoformat()


def fetch_quota(veid, key):
    if not re.fullmatch(r"[0-9]{1,20}", veid) or not re.fullmatch(r"[A-Za-z0-9_.~-]{8,160}", key):
        raise QuotaError("invalid_input")
    body = urlencode({"veid": veid, "api_key": key}).encode("ascii")
    req = Request(URL, data=body, headers={"Accept": "application/json"}, method="POST")
    try:
        with build_opener(NoRedirect()).open(req, timeout=15) as response:
            result = json.loads(response.read(262144))
    except (URLError, OSError, ValueError):
        raise QuotaError("connection") from None
    return parse(result)


def setup():
    import tkinter as tk
    from tkinter import simpledialog, messagebox
    from .kiwivm import DATA_DIR, VEID

    def report(state):
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            (DATA_DIR / 'api-setup-status.txt').write_text(state, encoding='ascii')
        except OSError:
            pass

    window = tk.Tk()
    window.withdraw()
    window.attributes("-topmost", True)
    try:
        if not VEID:
            messagebox.showerror("KiwiVM", "No KiwiVM instance configured. Set the instance ID in veid.txt first.", parent=window)
            return
        report("awaiting_input")
        key = simpledialog.askstring(
            "KiwiVM API | One-time setup",
            "Open your KiwiVM control panel > API and copy your existing API key.\n"
            "Do not send it in chat. Only enter it here.\n"
            "This key can also manage the VPS. The player only queries quota.",
            show="*", parent=window,
        )
        if not key:
            report("cancelled_or_empty")
            return
        key = key.strip()
        try:
            report("validating")
            used, total, reset = fetch_quota(VEID, key)
            save_key(VEID, key)
        except QuotaError as exc:
            report(str(exc))
            reason = {"invalid_input": "Check the API key format.", "rejected": "KiwiVM rejected the request. Check the key is for this instance.",
                      "invalid_response": "KiwiVM did not return valid quota data.", "connection": "Could not connect to KiwiVM."}[str(exc)]
            messagebox.showerror("KiwiVM", reason + "\nThe saved key was not changed.", parent=window)
            return
        except (pywintypes.error, OSError, TypeError):
            report("credential_save_failed")
            messagebox.showerror("KiwiVM", "Could not save the key to Windows Credential Manager.", parent=window)
            return
        report("saved")
        # The local endpoint receives only a refresh signal, never the API key.
        try:
            req = Request("http://127.0.0.1:8765/api/kiwivm/connect", data=b"",
                          headers={"X-Island-Action": "1"}, method="POST")
            with build_opener(NoRedirect()).open(req, timeout=3):
                pass
        except (URLError, OSError):
            pass  # On next launch the player will pick up the key.
        messagebox.showinfo("KiwiVM", f"Key saved in Windows Credential Manager.\n"
                            f"{used:.2f} / {total:g} GB | Reset (Beijing): {reset}\n"
                            "The player can now check daily without browser login.", parent=window)
    finally:
        window.destroy()


if __name__ == "__main__":
    setup()
