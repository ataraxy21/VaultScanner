import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import App, DEFAULTS
from ledger import read_log
from ledger import Reward
from ocr import (
    Catalog, Line, gem_level, items_without_heading, locate_headings, match_unique,
    reward_details, scan_reliquaries, support_has_no_quality_row,
)
from panels import HeaderCrop, PanelLocator
from PIL import Image

root = Path(__file__).resolve().parents[1]
catalog = Catalog(json.loads((root / "items.json").read_text()),
                  json.loads((root / "unique-bases.json").read_text()))
assert match_unique(["Umbilicus Immor"], catalog.unique_bases["leatherbelt"]) == "Umbilicus Immortalis"
assert match_unique(["Nycta's Lan"], catalog.unique_bases["crystalsceptre"]) == "Nycta's Lantern"
assert match_unique(["Immortal"], {"Umbilicus Immortalis", "Immortal Flesh"}) is None
assert match_unique(["Leather Belt"], catalog.unique_bases["leatherbelt"]) is None


def check_header_cache():
    original = HeaderCrop(12, 18, 212, 50, 1)
    moved = HeaderCrop(66, 63, 266, 95, 1)
    other = HeaderCrop(12, 105, 212, 137, 1)
    patch_image = Image.new("RGB", (200, 32), "#47494f")
    frame = Image.new("RGB", (320, 160))
    for crop in (original, moved, other):
        frame.paste(patch_image, crop.box)
    reader = SimpleNamespace(
        panel_locator=PanelLocator(),
        scan=Mock(return_value=[Line("Forbidden Reliquary", 20, 7, 14, 94, 165)]),
    )
    with patch.object(reader.panel_locator, "candidates", return_value=[original]) as propose:
        assert locate_headings(reader, frame) == [Line("Forbidden Reliquary", 22, 25, 14, 94, 165)]
        assert reader.scan.call_count == 1
        propose.return_value = [moved, other]
        assert locate_headings(reader, frame) == [
            Line("Forbidden Reliquary", 76, 70, 14, 94, 165),
            Line("Forbidden Reliquary", 22, 112, 14, 94, 165),
        ]
        assert reader.scan.call_count == 1

        # A one-pixel difference must go through the verifier, even at the same position.
        frame.putpixel((other.left, other.top), (72, 73, 79))
        reader.scan.return_value = []
        for count in (2, 3):
            assert locate_headings(reader, frame) == [Line("Forbidden Reliquary", 76, 70, 14, 94, 165)]
            assert reader.scan.call_count == count
            assert reader.scan.call_args.args[0].height == 47  # Only the unverified crop.
        assert len(reader.panel_locator.header_reads) == 1


check_header_cache()

support = "Greater Spell Cascade Support"
assert reward_details(support, ["Level: |", "Requires Level 72, 114 Int"], catalog) == {"gem_level": 1}
assert gem_level("Requires Level 72, 114 Int") is None
support_rows = [
    Line("Level: 1", 280, 82, 16, 94, 72),
    Line("Cost & Reservation Multiplier: 140%", 169, 106, 16, 94, 294),
    Line("Requires Level 72, 114 Int", 214, 137, 16, 94, 204),
]
assert support_has_no_quality_row(support_rows)
# A faint quality row that OCR missed leaves a gap before the requirements.
gap = [*support_rows[:2], Line("Requires Level 72, 114 Int", 214, 161, 16, 94, 204)]
assert not support_has_no_quality_row(gap)
assert not support_has_no_quality_row([*support_rows, Line("Quality:", 260, 132, 16, 64, 59)])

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
