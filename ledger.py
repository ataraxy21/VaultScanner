"""Track vault visits from Client.txt and publish local data files."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
import re
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

AREA_LINE = re.compile(r"\[(?:INFO|DEBUG) Client(?: \d+)?\]\s*:?\s*You have entered\s*:?\s+(.+?)\.?\s*$", re.I)
GENERATED_AREA = re.compile(
    r'\[(?:INFO|DEBUG) Client(?: \d+)?\].*?Generating level \d+ area "([^"]+)" with seed (\d+)', re.I,
)
VAULT_AREA_IDS = {
    "mapworldsmemoryvault1": "Machinist's Vault",
    "mapworldsmemoryvault2": "Zealot's Vault",
    "mapworldsmemoryvault3": "Arkhon's Vault",
    "mapworldsmemoryvault4": "Scholar's Vault",
}
GENERIC_VAULT_NAMES = {"templar vault", "the templar vault", "memory vault", "the memory vault"}
VAULTS = {
    "Machinist's Vault": {"Stacked Deck"},
    "Zealot's Vault": {
        "Facetor's Lens", "Greater Multistrike Support", "Invention Support",
        "Empower Support", "Enhance Support", "Enlighten Support",
    },
    "Scholar's Vault": {"Orb of Intention", "Orb of Remembrance", "Orb of Unravelling", "Reflecting Mist"},
    "Arkhon's Vault": {
        "Greater Spell Cascade Support", "Cooldown Recovery Support", "Cortex",
        "Fragment of Knowledge", "Fragment of Shape", "Fragment of Emptiness", "Fragment of Terror",
    },
}
UNCLASSIFIED = "Unclassified"


GEM_DETAIL_KEYS = ("gem_level", "gem_quality", "gem_corrupted")
DETAIL_KEYS = (*GEM_DETAIL_KEYS, "lens_xp")
GEM_TAGS = {"Skill gem", "Support gem"}
LENS = "Facetor's Lens"
THREAD_NAMES = {
    f"{mechanic.casefold()}thread": f"{mechanic} Thread"
    for mechanic in ("Abyss", "Bestiary", "Betrayal", "Blight", "Breach", "Expedition",
                     "Incursion", "Legion", "Ritual", "Ultimatum")
}


@dataclass(frozen=True)
class Reward:
    name: str
    quantity: int
    gem_level: int | None = None
    gem_quality: int | None = None
    lens_xp: int | None = None
    gem_corrupted: bool | None = None

    def details(self):
        return {key: value for key in DETAIL_KEYS if (value := getattr(self, key)) is not None}


def item_key(value):
    return " ".join(value.casefold().replace("’", "'").split())


def canonical_thread(name):
    return THREAD_NAMES.get("".join(name.casefold().split()))


def is_gem(name, catalog):
    return not GEM_TAGS.isdisjoint(catalog.get(name, ()))


def timestamp(line=""):
    try:
        return datetime.strptime(line[:19], "%Y/%m/%d %H:%M:%S").astimezone().isoformat()
    except ValueError:
        return datetime.now().astimezone().isoformat(timespec="seconds")


@contextmanager
def atomic_output(path, mode, encoding=None):
    file = NamedTemporaryFile(mode=mode, encoding=encoding, prefix=f".{path.name}.",
                              suffix=".tmp", dir=path.parent, delete=False)
    temp = Path(file.name)
    try:
        with file:
            yield file
            file.flush()
            os.fsync(file.fileno())
        temp.replace(path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def save_json(path, value, *, compact=False):
    with atomic_output(path, "w", encoding="utf-8") as file:
        if compact:
            file.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
        else:
            json.dump(value, file, ensure_ascii=False, indent=2)
        file.write("\n")


def named_vault(area):
    key = item_key(area).removeprefix("the ")
    return next((name for name in VAULTS if item_key(name) == key), None)


def vault_type(vault, catalog):
    if vault.get("type_override"):
        return vault["type_override"]
    exact = named_vault(vault["area"])
    if exact:
        return exact
    names = {item["name"] for item in item_rows(vault)}
    matches = {vault_name for vault_name, markers in VAULTS.items() if names & markers}
    for name in names:
        category = catalog.get(name, [])
        if "Divination card" in category:
            matches.add("Machinist's Vault")
        if "Map" in category and name != "Valdo's Puzzle Box":
            matches.add("Arkhon's Vault")
        if is_gem(name, catalog) and name not in VAULTS["Arkhon's Vault"]:
            matches.add("Zealot's Vault")
    return next(iter(matches)) if len(matches) == 1 else UNCLASSIFIED


def log_snapshot(state):
    # Zone transitions can change the active visit and correct the last exit
    # area. The other saved records and the reward rows are read-only here.
    snapshot = {**state, "visits": state["visits"].copy()}
    if (active := state.get("active")) is not None:
        snapshot["active"] = active.copy()
    if snapshot["visits"]:
        snapshot["visits"][-1] = snapshot["visits"][-1].copy()
    return snapshot


def read_log(path, state, *, archive_only=None):
    """Advance the cursor only through complete lines."""
    cursor = state.get("cursor")
    with path.open("rb") as file:
        stat = os.fstat(file.fileno())
        identity = [str(path.resolve()), stat.st_dev, stat.st_ino]
        reset = not cursor or cursor["identity"] != identity or cursor["offset"] > stat.st_size
        if reset:
            start = max(stat.st_size - 256 * 1024, 0)
            file.seek(start)
            if start:
                file.readline()
        else:
            file.seek(cursor["offset"])
        start = file.tell()
        data = file.read(512 * 1024)
    end = data.rfind(b"\n") + 1
    entries = []
    for line in data[:end].decode("utf-8", errors="replace").splitlines():
        if match := AREA_LINE.search(line):
            entries.append((match[1].strip().rstrip("."), timestamp(line), None))
        elif match := GENERATED_AREA.search(line):
            entries.append((match[1], timestamp(line), match[2]))
    if reset and entries:
        previous = entries[-2:-1]
        if (item_key(entries[-1][0]) in GENERIC_VAULT_NAMES and previous
                and previous[0][0].casefold() in VAULT_AREA_IDS):
            entries = entries[-2:]
        else:
            entries = entries[-1:]
        state.pop("generated_vault", None)
    for area, time, seed in entries:
        apply_area_entry(state, area, time, seed, archive_only=archive_only)
    state["cursor"] = {"identity": identity, "offset": start + end}


def apply_area_entry(state, area, time, seed, *, archive_only=None):
    if seed is not None:
        state.pop("fill_exit_name", None)
        generated_vault = VAULT_AREA_IDS.get(area.casefold())
        state["generated_vault"] = generated_vault
        area = generated_vault or area
    else:
        generated_vault = state.pop("generated_vault", None)
        if generated_vault and item_key(area) in GENERIC_VAULT_NAMES:
            area = generated_vault
        if state.pop("fill_exit_name", False) and state["visits"]:
            # Replace a machine area ID with the display name when the entry message follows it.
            state["visits"][-1]["exit_area"] = area
            state["revision"] += 1

    state["area"] = area
    active = state.get("active")
    if active and (named_vault(active["area"]) or item_key(active["area"])) == (named_vault(area) or item_key(area)):
        if seed is None or active.get("seed") in (None, seed):
            if seed is not None:
                active["seed"] = seed
            return
    if active:
        state.pop("active")
        if archive_only is None or active["id"] == archive_only:
            active["exited"] = time
            active["exit_area"] = area
            state["visits"].append(active)
            state["revision"] += 1
            if seed is not None and not named_vault(area):
                state["fill_exit_name"] = True
    if named_vault(area):
        state["active"] = {"id": uuid4().hex, "area": area, "entered": time, "items": [], "scans": 0}
        if seed is not None:
            state["active"]["seed"] = seed


def clear_scan_data(vault):
    """Keep the area and instance identity while starting a fresh set of rewards."""
    metadata = {key: value for key, value in vault.items() if key in {"id", "area", "entered", "seed"}}
    return {**metadata, "items": [], "scans": 0}


def untracked_session(saved):
    session = {"visits": [], "revision": 0}
    session.update({key: saved[key] for key in ("area", "cursor", "generated_vault") if key in saved})
    if "active" in saved:
        session["active"] = clear_scan_data(saved["active"])
    return session


def resume_tracking(saved, session):
    """Apply the current zone to saved state without saving rewards scanned while paused."""
    resumed = {**session, "visits": list(saved["visits"]), "revision": saved["revision"]}
    active, previous = session.get("active"), saved.get("active")
    if active:
        resumed["active"] = clear_scan_data(active)
    if previous:
        if active and active["id"] == previous["id"]:
            resumed["active"] = {**previous, **{key: active[key] for key in ("area", "seed") if key in active}}
        elif session["visits"]:
            closed = session["visits"][0]
            resumed["visits"].append({**previous, "exited": closed["exited"], "exit_area": closed["exit_area"]})
            resumed["revision"] += 1
    return resumed


def merge_scan(vault, items, unmatched):
    """Keep one row for each reward in scan order, including repeated names."""
    rows = editable_rows(vault)
    rows.extend({"id": uuid4().hex, "name": canonical_thread(item.name) or item.name,
                 "quantity": item.quantity, **item.details()}
                for item in items if item.quantity > 0)
    vault["scans"] += 1
    if unmatched:
        previous = vault.get("unmatched_labels", [])
        vault["unmatched_labels"] = list(dict.fromkeys([*previous, *unmatched]))[-50:]


def editable_rows(vault):
    if isinstance(vault["items"], dict):
        vault["items"] = list(item_rows(vault))
        vault.pop("variants", None)
    return vault["items"]


def remove_item(vault, item_id):
    rows = editable_rows(vault)
    rows[:] = [row for row in rows if row["id"] != item_id]


def update_item(vault, item_id, name, amount, catalog):
    if amount == 0:
        if item_id is not None:
            remove_item(vault, item_id)
        return
    rows = editable_rows(vault)
    name = canonical_thread(name) or name
    if item_id is None:
        rows.append({"id": uuid4().hex, "name": name, "quantity": amount})
        return
    row = next((row for row in rows if row["id"] == item_id), None)
    if row is None:
        return
    if name != row["name"]:
        keep = GEM_DETAIL_KEYS if is_gem(name, catalog) else ("lens_xp",) if name == LENS else ()
        for key in DETAIL_KEYS:
            if key not in keep:
                row.pop(key, None)
    row.update(name=name, quantity=amount)


def item_rows(vault):
    if isinstance(vault["items"], list):
        yield from vault["items"]
        return

    # Earlier builds stored totals. Recover each saved variant and any remaining
    # quantity as recorded so opening old history preserves counts and details.
    variants = vault.get("variants", {})
    for index, (name, amount) in enumerate(sorted(vault["items"].items(), key=lambda entry: entry[0].casefold())):
        remaining = amount
        for variant, row in enumerate(variants.get(name, [])):
            quantity = min(remaining, row["quantity"])
            if quantity > 0:
                yield {**row, "id": f"legacy-{index}-{variant}", "name": name, "quantity": quantity}
                remaining -= quantity
        if remaining > 0:
            yield {"id": f"legacy-{index}-remaining", "name": name, "quantity": remaining}


def item_display_name(item, gem=False, *, show_corruption=False):
    details = []
    if gem or "gem_level" in item or "gem_quality" in item:
        level, quality = item.get("gem_level"), item.get("gem_quality")
        level_text = str(level) if level is not None else "Unknown"
        details.append(f"(Level {level_text})")
        if quality is not None:
            details.append(f"(Quality {quality:+d}%)")
    if show_corruption and item.get("gem_corrupted") is True:
        details.append("(Corrupted)")
    if "lens_xp" in item:
        details.append(f"({item['lens_xp']:,} XP)")
    name = canonical_thread(item["name"]) or item["name"]
    return name + (" " + "".join(details) if details else "")


def export_data(visits, catalog):
    return [
        {
            "vault_type": vault_type(vault, catalog),
            "items": [
                {"item_name": item_display_name(item, is_gem(item["name"], catalog)),
                 "item_quantity": item["quantity"]}
                for item in item_rows(vault)
            ],
        }
        for vault in visits
    ]


def write_exports(folder, data):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    folder.mkdir(parents=True, exist_ok=True)
    save_json(folder / "Vault Scanner.json", data)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Items"
    headings = ["Vault Type", "Item 1", "Item 2", "Item 3", "Item 4"]
    sheet.append(headings)
    item_alignment = Alignment(wrap_text=True, vertical="top")
    for row_index, vault in enumerate(data, 2):
        labels = [f"{item['item_name']} × {item['item_quantity']}" for item in vault["items"]]
        # Keep every recorded reward on its visit's row if scans accumulate extra entries.
        if len(labels) > 4:
            labels[3:] = ["\n".join(labels[3:])]
        sheet.append([vault["vault_type"], *labels])
        for column_index in range(1, len(headings) + 1):
            cell = sheet.cell(row=row_index, column=column_index)
            if cell.data_type in ("f", "e"):
                cell.data_type = "s"
            if cell.column > 1 and cell.value is not None:
                cell.alignment = item_alignment
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.column_dimensions["A"].width = 25
    for column in "BCDE":
        sheet.column_dimensions[column].width = 34
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="33444D")
    with atomic_output(folder / "Vault Scanner.xlsx", "wb") as file:
        workbook.save(file)
