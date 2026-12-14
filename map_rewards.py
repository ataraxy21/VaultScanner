"""Names and tooltip markers for Arkhon's Vault map rewards."""
import re
import unicodedata


NIGHTMARE_MAP = "Nightmare Map"
CONQUEROR_MAP = "Conqueror Map"
ELDER_MAP = "Elder Guardian Map"
SHAPER_MAP = "Shaper Guardian Map"
DISTANT_MEMORY = "Distant Memory"
CORTEX = "Cortex"
UNKNOWN_UNIQUE = "Unidentified Unique Map (Tier 16)"
CONQUERORS = {
    "Baran": "the Crusader",
    "Drox": "the Warlord",
    "Al-Hezmin": "the Hunter",
    "Veritania": "the Redeemer",
}
ELDER_GUARDIANS = ("The Enslaver", "The Eradicator", "The Constrictor", "The Purifier")
SHAPER_GUARDIANS = ("Forge of the Phoenix", "Lair of the Hydra", "Maze of the Minotaur", "Pit of the Chimera")
DISTANT_MEMORIES = tuple(f"{prefix} Distant Memory" for prefix in ("Altered", "Augmented", "Rewritten", "Twisted"))

MAP_LISTINGS = {f"{family} ({boss})": f"{boss} Map (Tier 16)"
                for family, bosses in ((CONQUEROR_MAP, CONQUERORS), (ELDER_MAP, ELDER_GUARDIANS))
                for boss in bosses}
MAPS_WITHOUT_QUOTES = {CONQUEROR_MAP, ELDER_MAP, DISTANT_MEMORY, UNKNOWN_UNIQUE}


def map_key(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


TITLES = {map_key(name): name for name in (
    NIGHTMARE_MAP, CONQUEROR_MAP, ELDER_MAP, SHAPER_MAP, DISTANT_MEMORY, CORTEX, UNKNOWN_UNIQUE,
    *MAP_LISTINGS, *DISTANT_MEMORIES,
)}
TITLES["synthesisedmap"] = DISTANT_MEMORY
TITLES["synthesizedmap"] = DISTANT_MEMORY
for area in SHAPER_GUARDIANS:
    TITLES[map_key(area)] = SHAPER_MAP
    TITLES[map_key(area + " Map")] = SHAPER_MAP
for name, market_name in MAP_LISTINGS.items():
    TITLES[map_key(market_name)] = name

CONQUEROR_KEYS = {map_key(label): boss for boss, title in CONQUERORS.items()
                  for label in (boss, title, title.removeprefix("the "), f"{boss} {title}")}
CITADEL_MODS = {
    map_key(f"Map contains {boss}{possessive} Citadel"): boss
    for boss in CONQUERORS for possessive in ("'s", "")
}
ELDER_KEYS = {map_key(label): boss for boss in ELDER_GUARDIANS
              for label in (boss, boss.removeprefix("The "))}
MAP_MOD = re.compile(r"^(?:(?:map|area)is|(?:map|area))?(?:occupied|influenced)by(.+)")
TIER_TITLE = re.compile(r"^(?:unique)?(?:map(?:tier)?|mapt|tier|t)(1[0-7]|[1-9])(?:uniquemap|map)?$")
MONSTER_LEVEL = re.compile(r"^monsterlevel(8[134])$")


def map_title(text):
    """Match printed map titles, or recover the tier from a generic map base."""
    key = map_key(text)
    if name := TITLES.get(key):
        return name
    if match := TIER_TITLE.fullmatch(key):
        return f"Map (Tier {match[1]})"
    return None


def map_modifiers(keys):
    """Prefer a specific boss over its influence line on the same tooltip."""
    names = set()
    for key in keys:
        if boss := CITADEL_MODS.get(key):
            names.add(f"{CONQUEROR_MAP} ({boss})")
            continue
        match = MAP_MOD.match(key)
        target = match[1] if match else ""
        if target in ELDER_KEYS:
            names.add(f"{ELDER_MAP} ({ELDER_KEYS[target]})")
        elif target in CONQUEROR_KEYS:
            names.add(f"{CONQUEROR_MAP} ({CONQUEROR_KEYS[target]})")
        elif target in {"elder", "theelder", "elderguardian", "anelderguardian"}:
            names.add(ELDER_MAP)
        elif target in {"shaper", "theshaper", "shaperguardian", "ashaperguardian"}:
            names.add(SHAPER_MAP)
        elif target in {"conqueror", "theconqueror", "aconqueror"}:
            names.add(CONQUEROR_MAP)
        elif key == "modifiablewithlimitedcurrency":
            names.add(NIGHTMARE_MAP)
    return {name for name in names if not any(other.startswith(name + " (") for other in names)}


def classify_map(titles, details, *, unique_tint=False, hidden_cortex=False):
    """Read the identity from a map base and the lines belonging to its tooltip."""
    names = [name for text in titles if (name := map_title(text))]
    named = {name for name in names if not name.startswith("Map (Tier")}
    # A specific Distant Memory title takes precedence over a generic base title.
    if DISTANT_MEMORY in named and named.intersection(DISTANT_MEMORIES):
        named.remove(DISTANT_MEMORY)
    if len(named) == 1:
        return named.pop()
    if named:
        return None

    keys = {map_key(line) for line in details}
    modifiers = map_modifiers(keys)
    generic = next(iter(names), None)
    if len(modifiers) == 1:
        return modifiers.pop()
    if modifiers:
        return generic

    tier16 = generic == "Map (Tier 16)" or "maptier16" in keys
    unique = unique_tint or bool(keys & {"rarityunique", "uniquemap", "unique"})
    unidentified = bool(keys & {"unidentified", "unidentlfied", "unidentifled", "unindentified"})
    if tier16 and unique and "corrupted" in keys:
        levels = {m[1] for key in keys if (m := MONSTER_LEVEL.fullmatch(key))}
        if levels == {"81"}:
            return DISTANT_MEMORY
        if levels == {"83"} or (hidden_cortex and unidentified and not levels):
            return CORTEX
        if unidentified:
            return UNKNOWN_UNIQUE
    return generic
