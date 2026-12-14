from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from app import DEFAULTS, check_hotkey_availability, hotkey_codes, pressed_hotkey
from ledger import VAULTS, read_log

def press(keycode, *held):
    return pressed_hotkey(keycode, lambda value: value in held)

assert press(0x10, 0x10) is None
assert press(0x77, 0x10, 0x11) == "Ctrl+Shift+F8"
assert press(0x41, 0x12) == "Alt+A"
assert press(0x21, 0x5C) == "Win+Page Up"
assert press(0x70) == "F1"
assert hotkey_codes("Ctrl+Shift+F8") == (0x4006, 0x77)
assert hotkey_codes("Win+Page Up") == (0x4008, 0x21)
for key in (0x31, 0xBA, 0x1B):
    try:
        press(key)
        raise AssertionError(f"unexpected accepted key {key}")
    except ValueError:
        pass

registered = []
unregistered = []
user32 = SimpleNamespace(
    RegisterHotKey=lambda _, identifier, flags, key: registered.append((identifier, flags, key)) or key != 0x7B,
    UnregisterHotKey=lambda _, identifier: unregistered.append(identifier),
)
with patch("app.LINUX", False), patch("app.ctypes.windll", SimpleNamespace(user32=user32), create=True):
    try:
        check_hotkey_availability(("Ctrl+Shift+F8", "F12"))
        raise AssertionError("reserved hotkey reported as available")
    except ValueError as error:
        assert "F12" in str(error)
assert registered == [(19001, 0x4006, 0x77), (19002, 0x4000, 0x7B)]
assert unregistered == [19001]

assert "vault_names" not in DEFAULTS
with TemporaryDirectory() as temporary:
    log = Path(temporary) / "Client.txt"
    log.touch()
    state = {"visits": [], "revision": 0}
    read_log(log, state)
    for name in VAULTS:
        with log.open("ab") as file:
            pretty = name.replace("'", "’")
            for area in ("The " + pretty, "Hideout"):
                file.write(f"2026/12/09 12:00:00 0 [INFO Client 18] : You have entered {area}.\n".encode())
    read_log(log, state)
    assert len(state["visits"]) == 4
    with log.open("ab") as file:
        file.write(b"2026/12/09 12:00:00 0 [INFO Client 18] : You have entered Templar Vault.\n")
    read_log(log, state)
    assert "active" not in state
print("Passed key capture, modifier formatting, reserved key handling, recognition of all four vault names, and exclusion of generic names.")
