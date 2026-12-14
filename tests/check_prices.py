"""Verify market matching and pause/resume behavior without network requests."""
from threading import Event
from unittest.mock import patch

from ledger import Reward, apply_area_entry, export_data, item_rows, merge_scan, resume_tracking, untracked_session
from map_rewards import classify_map
from prices import Estimate, Listing, MarketCache, Snapshot, estimates, feeds_for_vault, parse_feed


catalog = {"Stacked Deck": ["Currency"], "Fireball": ["Skill gem"], "Facetor's Lens": ["Currency"]}
saved = {"visits": [], "revision": 0}
apply_area_entry(saved, "Machinist's Vault", "entered", "123")
merge_scan(saved["active"], [Reward("Stacked Deck", 20)], [])
paused = untracked_session(saved)
assert paused["active"]["items"] == []
merge_scan(paused["active"], [Reward("Stacked Deck", 10)], [])
assert resume_tracking(saved, paused)["active"]["items"] == saved["active"]["items"]
archived_id = saved["active"]["id"]
apply_area_entry(paused, "SomeAreaId", "exited", "234", archive_only=archived_id)
apply_area_entry(paused, "Hideout", "after exit", None, archive_only=archived_id)
apply_area_entry(paused, "Zealot's Vault", "next visit", "345", archive_only=archived_id)
merge_scan(paused["active"], [Reward("Fireball", 1, gem_level=20, gem_quality=20)], [])
apply_area_entry(paused, "Scholar's Vault", "later", "456", archive_only=archived_id)
merge_scan(paused["active"], [Reward("Stacked Deck", 1)], [])
resumed = resume_tracking(saved, paused)
assert [(item["name"], item["quantity"]) for item in resumed["visits"][0]["items"]] == [("Stacked Deck", 20)]
assert resumed["visits"][0]["exit_area"] == "Hideout"
assert len(resumed["visits"]) == 1 and resumed["revision"] == 1
assert resumed["active"]["items"] == []

vault = {"area": "Zealot's Vault", "items": {}, "scans": 0}
merge_scan(vault, [
    Reward("Stacked Deck", 10),
    Reward("Fireball", 2, gem_level=20, gem_quality=20, gem_corrupted=False),
    Reward("Fireball", 1, gem_level=20, gem_quality=20, gem_corrupted=True),
    Reward("Fireball", 1, gem_level=20, gem_quality=20),
    Reward("Fireball", 1, gem_level=20, gem_quality=23, gem_corrupted=True),
    Reward("Fireball", 1, gem_level=19, gem_quality=0, gem_corrupted=False),
    Reward("Fireball", 1, gem_level=19, gem_corrupted=False),
    Reward("Fireball", 1, gem_quality=20, gem_corrupted=False),
    Reward("Fireball", 1, gem_level=21, gem_quality=20, gem_corrupted=False),
    Reward("Facetor's Lens", 1, lens_xp=1_000_000),
], [])
feeds = feeds_for_vault(vault, catalog)
assert feeds_for_vault({"items": {"Fireball": 1}}, catalog) == {"SkillGem", "Currency"}
assert feeds_for_vault({"items": {"Facetor's Lens": 1}}, catalog) == set()

assert Estimate(25, 1).text(100) == "25 c"
assert Estimate(100, 1).text(100) == "100 c"
assert Estimate(125, 1).text(100) == "1.25 div"
assert Estimate(125, 1, 1).text(100) == "1.25 div + ?"
assert Estimate(125, 1).text() == "125 c"
assert Estimate(missing=1).text(100) == "—"
assert parse_feed("Currency", {
    "core": {"primary": "chaos", "rates": {"divine": 0.005}},
    "items": [], "lines": [],
}) == {"divine orb": [Listing(200)]}


def reply(endpoint, **query):
    if endpoint == "data/index-state":
        return {"economyLeagues": [{"name": "Example Trade"}, {"name": "Standard"}]}
    assert query["league"] == "Example Trade"
    if query["type"] == "SkillGem":
        return {"lines": [
            {"name": "Fireball", "chaosValue": 8, "gemLevel": 20, "gemQuality": 20, "corrupted": True},
            {"name": "Fireball", "chaosValue": 5, "gemLevel": 20, "gemQuality": 20, "corrupted": True},
            {"name": "Fireball", "chaosValue": 10, "gemLevel": 20, "gemQuality": 20},
            {"name": "Fireball", "chaosValue": 2, "gemLevel": 19, "gemQuality": 20},
            {"name": "Fireball", "chaosValue": 3, "gemLevel": 20, "gemQuality": 19},
            {"name": "Fireball", "chaosValue": 30, "gemLevel": 20, "gemQuality": 23, "corrupted": True},
            {"name": "Fireball", "chaosValue": 1, "gemLevel": 21, "gemQuality": 20, "corrupted": True},
            {"name": "Fireball", "chaosValue": 4, "gemLevel": 19},
        ]}
    return {
        "core": {"primary": "divine", "rates": {"chaos": 100}},
        "items": [{"id": "stacked-deck", "name": "Stacked Deck"}],
        "lines": [{"id": "stacked-deck", "primaryValue": 0.02}] if query["type"] == "Currency" else [],
    }


with patch("prices.request_json", side_effect=reply) as request:
    cache = MarketCache()
    stop = Event()
    snapshot = cache.fetch("", feeds, stop)
    assert snapshot.league == "Example Trade"
    assert snapshot.chaos_per_divine == 100
    quotes = estimates(vault, catalog, snapshot)
    assert list(quotes.values()) == [
        Estimate(20, 10), Estimate(20, 2), Estimate(5, 1),
        Estimate(10, 1, assumes_uncorrupted=True), Estimate(30, 1), Estimate(4, 1),
        Estimate(4, 1, assumes_zero_quality=True), Estimate(missing=1),
        Estimate(missing=1), Estimate(missing=1),
    ]
    assert request.call_count == len(feeds) + 1
    exported = export_data([vault], catalog)[0]["items"]
    fireball = [item["item_quantity"] for item in exported
                if item["item_name"] == "Fireball (Level 20)(Quality +20%)"]
    assert fireball == [2, 1, 1], exported

    def gem_price(corrupted, level=20, quality=20):
        gem_vault = {"items": {}, "scans": 0}
        merge_scan(gem_vault, [Reward("Fireball", 1, gem_level=level, gem_quality=quality,
                                      gem_corrupted=corrupted)], [])
        return next(iter(estimates(gem_vault, catalog, snapshot).values())).text(100)

    assert gem_price(None) == "10 c*"
    assert gem_price(False) == "10 c"
    assert gem_price(True) == "5 c"
    assert gem_price(None, level=21) == "—"
    assert gem_price(False, level=21) == "—"
    assert gem_price(True, level=21) == "1 c"
    assert gem_price(False, level=19, quality=None) == "4 c*"
    assert gem_price(False, level=19, quality=0) == "4 c"
    assert gem_price(True, level=19, quality=None) == "—"
    assert gem_price(None, level=None, quality=None) == "—"
    cache.fetch("example trade", feeds, stop)
    assert request.call_count == len(feeds) + 1
    stop.set()
    MarketCache().fetch("", feeds, stop)
    assert request.call_count == len(feeds) + 1

map_rows = {"Conqueror Map (Baran)": ["Map"], "Elder Guardian Map (The Purifier)": ["Map"],
            "Shaper Guardian Map": ["Map"], "Unidentified Unique Map (Tier 16)": ["Map"]}
map_vault = {"items": {name: 1 for name in map_rows}}
map_prices = Snapshot("Trade", {"Map": parse_feed("Map", {"lines": [
    {"name": "Baran Map (Tier 16)", "chaosValue": 8},
    {"name": "The Purifier Map (Tier 16)", "chaosValue": 10},
    {"name": "Shaper Guardian Map", "chaosValue": 5},
    {"name": "Map (Tier 16)", "chaosValue": 1},
]})}, (), 0)
map_quotes = estimates(map_vault, map_rows, map_prices)
assert {item["name"]: map_quotes[item["id"]] for item in item_rows(map_vault)} == {
    "Conqueror Map (Baran)": Estimate(8, 1),
    "Elder Guardian Map (The Purifier)": Estimate(10, 1),
    "Shaper Guardian Map": Estimate(5, 1),
    "Unidentified Unique Map (Tier 16)": Estimate(missing=1),
}
assert classify_map(["Map (Tier 16)"], ["Unidentified", "Corrupted"], hidden_cortex=True) == "Map (Tier 16)"
assert classify_map(["Map (Tier 16)"], ["Rarity: Unique", "Unidentified", "Corrupted"]) == (
    "Unidentified Unique Map (Tier 16)"
)
assert classify_map(["Map (Tier 16)"], ["Unidentified", "Corrupted", "Monster Level: 81"],
                    unique_tint=True, hidden_cortex=True) == "Distant Memory"
for boss in ("Baran", "Drox", "Al-Hezmin", "Veritania"):
    marker = f"Map contains {boss}’s Citadel"
    assert classify_map(["Map (Tier 16)"], [marker, "Unidentified"]) == f"Conqueror Map ({boss})"

old_title = "Incur sion Th read"
thread_vault = {"area": "Arkhon's Vault", "items": {old_title: 2}, "scans": 1}
thread_feed = parse_feed("Thread", {
    "core": {"primary": "divine", "rates": {"chaos": 100}},
    "items": [{"id": "incursion-thread", "name": "Incursion Thread"}],
    "lines": [{"id": "incursion-thread", "primaryValue": 0.02}],
})
thread_prices = Snapshot("Trade", {"Thread": thread_feed}, (), 0)
assert feeds_for_vault(thread_vault, catalog) == {"Thread", "Currency"}
assert list(estimates(thread_vault, catalog, thread_prices).values()) == [Estimate(4, 2)]
merge_scan(thread_vault, [Reward("Incursion Thread", 20)], [])
assert list(estimates(thread_vault, catalog, thread_prices).values()) == [Estimate(4, 2), Estimate(40, 20)]
assert export_data([thread_vault], catalog)[0]["items"] == [
    {"item_name": "Incursion Thread", "item_quantity": 2},
    {"item_name": "Incursion Thread", "item_quantity": 20},
]

print("Passed price matching for gems, maps, and Threads, currency conversion, reuse, cancellation, and tracking pause/resume.")
