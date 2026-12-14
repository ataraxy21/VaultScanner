import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import App, DEFAULTS
from ledger import read_log
from ledger import Reward
from ocr import Catalog, Line, items_without_heading, match_unique, scan_reliquaries
from PIL import Image

root = Path(__file__).resolve().parents[1]
catalog = Catalog(json.loads((root / "items.json").read_text()),
                  json.loads((root / "unique-bases.json").read_text()))
assert match_unique(["Umbilicus Immor"], catalog.unique_bases["leatherbelt"]) == "Umbilicus Immortalis"
assert match_unique(["Nycta's Lan"], catalog.unique_bases["crystalsceptre"]) == "Nycta's Lantern"
assert match_unique(["Immortal"], {"Umbilicus Immortalis", "Immortal Flesh"}) is None
assert match_unique(["Leather Belt"], catalog.unique_bases["leatherbelt"]) is None

# Both title tokens are damaged and one card's header is hidden by a game tooltip.
lines = [
    Line("Forbidden Reliquary", 1338, 64, 18, 98, 191),
    Line("Emberwake", 1370, 110, 17, 93, 125),
    Line("Ruby Ring", 1379, 137, 18, 92, 111),
    Line("Forbidden Reliquary", 1333, 816, 17, 97, 190),
    Line("Umbilicus Immor", 1305, 861, 18, 85, 172),
    Line("Leather Belt", 1358, 890, 17, 94, 139),
    Line("Nycta's Lan", 15, 134, 17, 80, 126),
    Line("Crystal Sceptre", 17, 164, 17, 84, 175),
    Line("Hidden tooltip text", 94, 90, 17, 86, 175),
    Line("Map device", 114, 400, 17, 95, 160),  # No matching base or heading.
    Line("Stacked Deck", 760, 230, 18, 88, 125),
    Line("Stack Size: 20/20", 752, 261, 17, 90, 141),
]
class FragmentedEngine:
    def scan(self, _image, _threshold, mode=11, whitelist=None):
        return lines if mode == 11 else []

result = scan_reliquaries(FragmentedEngine(), Image.new("RGB", (2048, 1152)), catalog, 0)
assert dict((item.name, item.quantity) for item in result[0]) == {
    "Emberwake": 1, "Umbilicus Immortalis": 1, "Nycta's Lantern": 1, "Stacked Deck": 20,
}, result
assert result[2] == 4 and len(result[0]) == 4 and not result[1]
assert items_without_heading([Line("Ruby Ring", 100, 145, 17, 95, 100)], [], catalog) == ([], [])

for title in ("Incur sion Thread", "Incursion Th read", "Incur sion Th read"):
    assert catalog.exact(title) == "Incursion Thread"
thread_lines = [
    Line("Forbidden Reliquary", 210, 64, 18, 98, 200),
    Line("Incur sion", 231, 110, 17, 91, 87),
    Line("Th read", 327, 110, 17, 92, 63),
    Line("Stack Size: 20/100", 229, 146, 17, 94, 158),
]
with patch.object(FragmentedEngine, "scan", return_value=thread_lines):
    observed = scan_reliquaries(FragmentedEngine(), Image.new("RGB", (850, 500)), catalog, 0)
assert observed == ([Reward("Incursion Thread", 20)], [], 1), observed
with patch.object(FragmentedEngine, "scan", side_effect=[thread_lines[1:], [thread_lines[2]], []]):
    observed = scan_reliquaries(FragmentedEngine(), Image.new("RGB", (850, 500)), catalog, 0)
assert observed == ([Reward("Incursion Thread", 20)], [], 1), observed

def generation(identifier, seed):
    return f'2026/12/09 12:00:00 0 [DEBUG Client 18] [AREA] Generating level 84 area "{identifier}" with seed {seed}\n'.encode()

def entry(area):
    return f'2026/12/09 12:00:01 0 [INFO Client 18] : You have entered {area}.\n'.encode()

with TemporaryDirectory() as work:
    log = Path(work) / "Client.txt"
    log.write_bytes(generation("MapWorldsMemoryVault4", 123) + entry("Memory Vault"))
    state = {"visits": [], "revision": 0}
    read_log(log, state)
    assert state["active"]["area"] == "Scholar's Vault"
    previous = state["active"]["id"]
    with log.open("ab") as file:
        file.write(generation("MapWorldsMemoryVault4", 123) + entry("Scholar’s Vault"))
    read_log(log, state)
    assert state["active"]["id"] == previous and not state["visits"]
    with log.open("ab") as file:
        file.write(generation("MapWorldsMemoryVault4", 124) + entry("Scholar’s Vault"))
    read_log(log, state)
    assert state["active"]["id"] != previous and len(state["visits"]) == 1
    with log.open("ab") as file:
        file.write(generation("HideoutHoarder", 150))
    read_log(log, state)
    assert "active" not in state and state["visits"][-1]["exit_area"] == "HideoutHoarder"
    with log.open("ab") as file:
        file.write(entry("Hideout"))
    read_log(log, state)
    assert len(state["visits"]) == 2 and state["visits"][-1]["exit_area"] == "Hideout"

app = App.__new__(App)
app.settings = {**DEFAULTS}
app.state = {"visits": [], "area": "Hideout"}
app.quitting = app.pending = app.settings_window = False
app.poll_log = Mock()
app.show_scan_status = Mock()
app.log_ok = False
app.scan()
assert "select Client.txt" in app.show_scan_status.call_args.args[0]
app.log_ok = True
app.scan()
assert "Hideout" in app.show_scan_status.call_args.args[0]
app.pending = "vault-id"
app.scan_progress = None
app.finish_scan(RuntimeError("blank capture"))
assert app.pending is None and "blank capture" in app.show_scan_status.call_args.args[0]

print("Passed four rewards with split names/hidden header, ignored unrelated UI, internal area IDs, instance changes, exit fallback, and visible scan errors.")
