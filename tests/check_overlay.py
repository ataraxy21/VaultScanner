"""Exercise the desktop overlay on a real Tk display with Windows calls mocked."""
import json
from pathlib import Path
import tempfile
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import Mock, patch
from time import monotonic

import app
from ledger import Reward, merge_scan, export_data
from prices import Listing, Snapshot

SRC = Path(__file__).resolve().parents[1]


def widgets(parent, kind):
    for child in parent.winfo_children():
        if isinstance(child, kind):
            yield child
        yield from widgets(child, kind)


def button(parent, text):
    return next(widget for widget in widgets(parent, ttk.Button) if widget.cget("text") == text)


def click(widget, x=5, y=5, start=1000):
    widget.event_generate("<ButtonPress-1>", x=x, y=y, time=start)
    if widget.winfo_exists():
        widget.event_generate("<ButtonRelease-1>", x=x, y=y, time=start + 25)


def row_click(tree, row, column, time):
    x, y, width, height = tree.bbox(row, column)
    click(tree, x + width // 2, y + height // 2, time)


with (
    tempfile.TemporaryDirectory() as temporary,
    patch.object(app, "ASSETS", SRC),
    patch.object(app, "LINUX", False),
    patch.object(app, "DATA", Path(temporary) / "VaultScanner"),
    patch.object(tk.Tk, "iconbitmap"),
    patch.object(app.App, "start_hotkey"),
    patch.object(app.App, "stop_hotkey"),
    patch.object(app.App, "start_tray"),
    patch.object(app.App, "tick"),
    patch.object(app, "check_hotkey_availability"),
    patch.object(app.ctypes, "windll", SimpleNamespace(user32=SimpleNamespace(GetKeyState=Mock(return_value=0))), create=True),
):
    previous = Path(temporary) / app.PREVIOUS_DATA_FOLDER
    previous.mkdir()
    app.DATA.mkdir()
    existing_log = previous / "Client.txt"
    existing_log.touch()
    old_settings = {"output": str(previous / "Exports"), "region": [10, 20, 200, 300],
                    "fallback_display": r"\\.\DISPLAY2", "log": str(existing_log)}
    old_state = {"visits": [], "revision": 7}
    app.save_json(previous / "settings.json", old_settings)
    app.save_json(previous / "state.json", old_state)
    app.import_previous_data()
    assert app.App.load(app.DATA / "settings.json", None) == old_settings
    assert app.App.load(app.DATA / "state.json", None) == old_state
    assert app.App.load(previous / "settings.json", None) == old_settings
    assert app.App.load(previous / "state.json", None) == old_state
    app.save_json(app.DATA / "state.json", {"visits": [], "revision": 8})
    app.import_previous_data()
    assert app.App.load(app.DATA / "state.json", None)["revision"] == 8
    root = tk.Tk()
    instance = app.App(root, None)
    root.update()
    assert root.title() == "Vault Scanner"
    assert instance.settings["log"] == str(existing_log) and root.state() == "normal"
    assert instance.settings["output"] == ""
    assert "region" not in instance.settings
    assert "fallback_display" not in instance.settings
    assert instance.state["revision"] == 8
    assert instance.output_folder() == SRC / "exports"
    with patch.object(app, "ASSETS", Path(temporary) / "new location"):
        assert instance.output_folder() == Path(temporary) / "new location" / "exports"
    instance.settings["output"] = str(Path(temporary) / "custom exports")
    assert instance.output_folder() == Path(temporary) / "custom exports"
    instance.settings["output"] = ""
    assert {widget.cget("text") for widget in widgets(root, ttk.Button)} == {"Options", "Output folder", "Quit"}
    active = {"id": "test", "area": "Zealot's Vault", "items": {}, "scans": 0}
    merge_scan(active, [Reward("Arcane Link", 1, gem_level=20), Reward("Divine Orb", 2),
                        Reward("Stacked Deck", 20)], ["unmatched example"])
    merge_scan(active, [Reward("Divine Orb", 3)], [])
    gem_id, orb_id, deck_id, other_orb_id = [item["id"] for item in active["items"]]
    instance.state["active"] = active
    with (patch.object(app, "save_json", side_effect=OSError("Temporary save failure")),
          patch.object(app.messagebox, "showerror") as error):
        instance.edit_vault("test", lambda draft: draft["items"][1].__setitem__("quantity", 99))
        error.assert_called_once()
        assert instance.state["active"]["items"][1]["quantity"] == 2
    root.withdraw()
    instance.show_overlay(active)
    root.update()
    overlay = instance.overlay
    tree = next(widgets(overlay, ttk.Treeview))
    assert {widget.cget("text") for widget in widgets(overlay, ttk.Button)} == {"Add item", "Vault type"}
    assert tuple(tree.item(gem_id, "values")) == ("Arcane Link (Level 20)", "1", "✎", "×")
    assert tree.set(orb_id, "qty") == "2" and tree.set(other_orb_id, "qty") == "3"

    row_click(tree, orb_id, "item", 1000)
    root.update()
    assert tree.selection() == (orb_id,)
    assert instance.state["active"]["items"][1]["quantity"] == 2

    row_click(tree, orb_id, "item", 1080)
    root.update()
    editor = next(widgets(overlay, tk.Toplevel))
    assert editor.title() == "Edit item"
    name, quantity = widgets(editor, ttk.Entry)
    assert name.get() == "Divine Orb" and quantity.get() == "2"
    quantity.delete(0, "end")
    quantity.insert(0, "5")
    button(editor, "Save").invoke()
    root.update()
    assert instance.state["active"]["items"][1]["quantity"] == 5
    assert instance.state["active"]["items"][3]["quantity"] == 3

    overlay = instance.overlay
    tree = next(widgets(overlay, ttk.Treeview))
    row_click(tree, gem_id, "edit", 2000)
    root.update()
    editor = next(widgets(overlay, tk.Toplevel))
    name, quantity = widgets(editor, ttk.Entry)
    name.delete(0, "end")
    name.insert(0, "Fireball")
    button(editor, "Save").invoke()
    root.update()
    assert instance.state["active"]["items"][0]["name"] == "Fireball"
    assert export_data([instance.state["active"]], instance.names)[0]["items"][0]["item_name"] == "Fireball (Level 20)"

    tree = next(widgets(instance.overlay, ttk.Treeview))
    row_click(tree, deck_id, "remove", 3000)
    root.update()
    assert deck_id not in {item["id"] for item in instance.state["active"]["items"]}
    tree = next(widgets(instance.overlay, ttk.Treeview))
    row_click(tree, orb_id, "item", 4000)
    tree.focus_force()
    root.update()
    tree.event_generate("<KeyPress-Delete>")
    root.update()
    assert next(widgets(instance.overlay, ttk.Treeview)).get_children() == (gem_id, other_orb_id)
    assert instance.state["active"]["items"][1]["quantity"] == 3
    assert json.loads(instance.state_path.read_text()) == instance.state

    instance.hide_overlay()
    root.deiconify()
    root.update()
    button(root, "Options").invoke()
    root.update()
    options = instance.settings_window
    options.focus_force()
    root.update()
    assert instance.stop_hotkey.call_count == 1
    assert "Record" not in {widget.cget("text") for widget in widgets(options, ttk.Button)}
    assert "Select capture region" not in {widget.cget("text") for widget in widgets(options, ttk.Button)}
    scan_entry, dashboard_entry = [entry for entry in widgets(options, ttk.Entry)
                                   if entry.winfo_class() == "TEntry" and entry.instate(("readonly",))]
    assert not list(widgets(options, ttk.Combobox))
    click(scan_entry, start=5000)
    root.update()
    assert scan_entry.get() == "Press shortcut…"
    actual_pressed_hotkey = app.pressed_hotkey
    with patch.object(app, "pressed_hotkey", side_effect=lambda _, is_down: actual_pressed_hotkey(0x79, is_down)):
        scan_entry.event_generate("<KeyPress-F10>")
        root.update()
    assert scan_entry.get() == "F10"
    click(dashboard_entry, start=6000)
    root.update()
    assert dashboard_entry.get() == "Press shortcut…"
    dashboard_entry.event_generate("<KeyPress-Escape>")
    root.update()
    assert dashboard_entry.get() == app.DEFAULTS["dashboard_hotkey"]
    button(options, "Save options").invoke()
    root.update()
    assert instance.settings["hotkey"] == "F10"
    assert instance.settings_window is None
    assert instance.start_hotkey.call_count == 2
    assert json.loads(instance.settings_path.read_text())["hotkey"] == "F10"
    assert json.loads(instance.settings_path.read_text())["output"] == ""
    assert "fallback_display" not in json.loads(instance.settings_path.read_text())

    saved_data = instance.state_path.read_bytes()
    instance.configure()
    options = instance.settings_window
    checks = {widget.cget("text"): widget for widget in widgets(options, ttk.Checkbutton)}
    checks["Save vault tracking data"].invoke()
    checks["Check prices on poe.ninja"].invoke()
    button(options, "Save options").invoke()
    root.update()
    assert instance.settings["track_data"] is False
    assert instance.settings["price_check"] is True
    assert instance.state["active"]["items"] == []

    session = instance.state.copy()
    merge_scan(session["active"], [Reward("Divine Orb", 2),
                                  Reward("Arcane Link", 1, gem_level=20, gem_quality=20),
                                  Reward("Greater Spell Cascade Support", 1, gem_level=1)], [])
    merge_scan(session["active"], [Reward("Divine Orb", 1)], [])
    orb_id, link_id, cascade_id, other_orb_id = [item["id"] for item in session["active"]["items"]]
    instance.commit(session)
    instance.market.fetch = Mock(return_value=Snapshot(
        "Trade League",
        {"Currency": {"divine orb": [Listing(42.0)]},
         "SkillGem": {"arcane link": [Listing(2, 20, 20, True), Listing(5, 20, 20, False)],
                      "greater spell cascade support": [Listing(15, 1, 0, False)]}},
        (), monotonic() + 60,
    ))
    instance.show_overlay(session["active"])
    root.update()
    kind, result = instance.events.get(timeout=2)
    assert kind == "prices"
    instance.finish_prices(result)
    tree = next(widgets(instance.overlay, ttk.Treeview))
    assert tree.set(orb_id, "value") == "2 div"
    assert tree.set(other_orb_id, "value") == "42 c"
    assert tree.set(link_id, "value") == "5 c*"
    assert tree.set(cascade_id, "value") == "15 c*"
    market_status = instance.price_view[1].cget("text")
    assert "3.48 div*" in market_status and "Assumes uncorrupted and 0% quality" in market_status
    assert instance.state_path.read_bytes() == saved_data

    instance.configure()
    options = instance.settings_window
    checks = {widget.cget("text"): widget for widget in widgets(options, ttk.Checkbutton)}
    checks["Save vault tracking data"].invoke()
    checks["Check prices on poe.ninja"].invoke()
    button(options, "Save options").invoke()
    assert instance.settings["track_data"] is True and instance.settings["price_check"] is False
    assert [item["quantity"] for item in instance.state["active"]["items"] if item["name"] == "Divine Orb"] == [3]
    instance.show_overlay(instance.state["active"])
    assert instance.price_view is None
    instance.market.fetch.assert_called_once()

    log_path = Path(temporary) / "Client.txt"
    instance.settings["log"] = str(log_path)
    log_path.write_text("2026/03/15 20:00:00 [INFO Client 19320] : You have entered Arkhon's Vault.\n")
    instance.poll_log()
    before_chat = instance.state_path.read_bytes()
    saved_offset = instance.state["cursor"]["offset"]
    with log_path.open("a") as file:
        file.write("2026/03/15 20:00:04 [INFO Client 19320] A chat line.\n")
    instance.poll_log()
    assert instance.state["cursor"]["offset"] > saved_offset
    assert instance.state_path.read_bytes() == before_chat
    with log_path.open("a") as file:
        file.write("2026/03/15 20:00:07 [INFO Client 19320] : You have entered Hideout.\n")
    instance.poll_log()
    saved = json.loads(instance.state_path.read_bytes())
    assert "active" not in saved and saved["visits"][-1]["exit_area"] == "Hideout"
    assert saved["cursor"]["offset"] == log_path.stat().st_size
    root.destroy()

print("Passed dashboard button removal, row selection and double-click, pencil edit, X and Delete, and inline shortcut settings.")
