import json
import tempfile
from pathlib import Path

from openpyxl import load_workbook
from ledger import (
    Reward, atomic_output, export_data, item_rows, log_snapshot, merge_scan, read_log,
    save_json, update_item, vault_type, write_exports,
)
from ocr import Catalog, stack_quantity

names = json.loads((Path(__file__).resolve().parents[1] / "items.json").read_text())
assert len(names) >= 2400
catalog = Catalog(names)

def event(area, second):
    return f"2026/12/09 11:10:{second:02d} 81721 1234 [INFO Client 19320] : You have entered {area}.\r\n".encode()

items = [Reward("Stacked Deck", 14), Reward("The Doctor", 1), Reward("Divine Orb", 3)]
unmatched = ["Apotheosis Glyph"]
assert stack_quantity("Stack S1ze: 3/2O") == 3
assert catalog.lookup("Orb of Remembranee") == "Orb of Remembrance"

with tempfile.TemporaryDirectory() as work:
    folder = Path(work)
    log = folder / "Client.txt"
    log.write_bytes(event("Hideout", 1))
    state = {"visits": [], "revision": 0}
    read_log(log, state)
    assert "active" not in state
    def add(payload):
        with log.open("ab") as file:
            file.write(payload)
        read_log(log, state)

    add(event("Machinist's Vault", 2)[:-1])
    assert "active" not in state
    add(b"\n")
    vault = state["active"]
    merge_scan(vault, items, unmatched)
    merge_scan(vault, [Reward("Stacked Deck", 14), Reward("The Doctor", 1), Reward("Headhunter", 1)], [])
    rows = list(item_rows(vault))
    assert [row["quantity"] for row in rows if row["name"] == "Stacked Deck"] == [14, 14]
    assert [row["quantity"] for row in rows if row["name"] == "The Doctor"] == [1, 1]
    assert len({row["id"] for row in rows}) == 6 and vault["scans"] == 2
    assert vault_type(vault, names) == "Machinist's Vault"
    add(event("Hideout", 3) + event("The Zealot’s Vault", 4))
    assert state["active"]["id"] != vault["id"] and state["visits"][0] is vault
    merge_scan(vault, [Reward("Divine Orb", 3), Reward("Chaos Orb", 2)], [])
    merge_scan(state["active"], [Reward("Molten Strike", 1)], [])
    add(event("Hideout", 5))
    add(event("Scholar's Vault", 6))
    merge_scan(state["active"], [Reward("=1+1", 1), Reward("Valdo's Puzzle Box", 1), Reward("Chaos Orb", 2)], [])
    add(event("Hideout", 7))
    data = export_data(state["visits"], names)
    assert list(dict.fromkeys(row["vault_type"] for row in data)) == ["Machinist's Vault", "Zealot's Vault", "Scholar's Vault"]
    assert [item["item_quantity"] for item in data[0]["items"] if item["item_name"] == "Divine Orb"] == [3, 3]
    assert state["visits"][0]["exit_area"] == "Hideout"
    protected = [folder / "Vault Scanner.json.tmp", folder / "Vault Scanner.xlsx.tmp"]
    for path in protected:
        path.write_bytes(b"unrelated file")
    write_exports(folder, data)
    assert all(path.read_bytes() == b"unrelated file" for path in protected)
    original = folder / "Vault Scanner.json"
    before = original.read_bytes()
    try:
        with atomic_output(original, "wb") as file:
            file.write(b"incomplete data")
            raise RuntimeError("interrupted save")
    except RuntimeError as error:
        assert str(error) == "interrupted save"
    assert original.read_bytes() == before
    assert not list(folder.glob(".Vault Scanner.*.tmp"))
    assert json.loads((folder / "Vault Scanner.json").read_text()) == data
    workbook = load_workbook(folder / "Vault Scanner.xlsx")
    assert workbook.sheetnames == ["Items"] and workbook["Items"].max_row == len(data) + 1
    sheet = workbook["Items"]
    assert sheet["B4"].value == "=1+1 × 1" and sheet["B4"].data_type == "s"
    assert sheet["E4"].value is None
    assert sheet["E2"].value == (
        "Stacked Deck × 14\nThe Doctor × 1\nHeadhunter × 1\nDivine Orb × 3\nChaos Orb × 2"
    )
    assert tuple(cell.value for cell in workbook["Items"][1]) == ("Vault Type", "Item 1", "Item 2", "Item 3", "Item 4")
    write_exports(folder, data)
    assert load_workbook(folder / "Vault Scanner.xlsx")["Items"].max_row == len(data) + 1
    active_source = {**state, "fill_exit_name": True}
    pending = log_snapshot(active_source)
    with log.open("ab") as file:
        file.write(event("Coastal Hideout", 8))
    read_log(log, pending)
    assert pending["visits"][-1]["exit_area"] == "Coastal Hideout"
    assert active_source["visits"][-1]["exit_area"] == "Hideout"
    assert active_source["revision"] + 1 == pending["revision"]
    assert active_source["fill_exit_name"] is True
    internal = folder / "state.json"
    save_json(internal, pending, compact=True)
    assert json.loads(internal.read_text(encoding="utf-8")) == pending
    assert original.read_bytes() == before

for label, expected in [("Reflecting Mist", "Scholar's Vault"), ("Greater Spell Cascade Support", "Arkhon's Vault"),
                        ("Vaal Fireball", "Zealot's Vault")]:
    assert label in names
    assert vault_type({"area":"Templar Vault","items":{label:1}},names) == expected
assert vault_type({"area":"Templar Vault","items":{"Stacked Deck":1,"Cortex":1}},names) == "Unclassified"
gem_vault = {"area": "Zealot's Vault", "items": {}, "scans": 0}
merge_scan(gem_vault, [Reward("Arcane Link", 1, gem_quality=20), Reward("Arcane Link", 1)], [])
assert [item["item_name"] for item in export_data([gem_vault], names)[0]["items"]] == [
    "Arcane Link (Level Unknown)(Quality +20%)",
    "Arcane Link (Level Unknown)",
]
four = {"area": "Zealot's Vault", "items": {}, "scans": 0}
merge_scan(four, [Reward("Arcane Link", 1, gem_level=20), Reward("Fireball", 1, gem_level=20),
                  Reward("Chaos Orb", 2), Reward("Divine Orb", 3)], [])
with tempfile.TemporaryDirectory() as work:
    folder = Path(work)
    write_exports(folder, export_data([four], names))
    sheet = load_workbook(folder / "Vault Scanner.xlsx")["Items"]
    assert sheet["E2"].value == "Divine Orb × 3"
update_item(four, four["items"][0]["id"], "Fireball", 1, names)
assert export_data([four], names)[0]["items"][:2] == [
    {"item_name": "Fireball (Level 20)", "item_quantity": 1},
    {"item_name": "Fireball (Level 20)", "item_quantity": 1},
]

legacy = {"area": "Zealot's Vault", "items": {"Arcane Link": 3},
          "variants": {"Arcane Link": [{"quantity": 2, "gem_level": 20, "gem_quality": 20}]}, "scans": 1}
before = list(item_rows(legacy))
merge_scan(legacy, [Reward("Arcane Link", 1, gem_level=20, gem_quality=20)], [])
assert list(item_rows(legacy))[:2] == before
assert [item["quantity"] for item in item_rows(legacy)] == [2, 1, 1]
print("Passed separate scan rows, legacy history, partial log lines, vault tracking, and matching JSON/XLSX.")
