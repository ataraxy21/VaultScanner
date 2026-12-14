"""Fetch public poe.ninja market summaries and display Chaos or Divine Orb values."""
from dataclasses import dataclass
from gzip import GzipFile
from math import isfinite
import json
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ledger import LENS, canonical_thread, is_gem, item_key, item_rows
from map_rewards import MAP_LISTINGS, MAPS_WITHOUT_QUOTES


ROOT = "https://poe.ninja/poe1/api"
EXCHANGE = {"Currency", "Fragment", "DivinationCard", "Thread"}
UNIQUES = {"UniqueAccessory", "UniqueArmour", "UniqueFlask", "UniqueJewel", "UniqueWeapon"}
PRICE_TTL = 20 * 60
RETRY_DELAY = 60
MAX_RESPONSE = 12 * 1024 * 1024
DIVINE_ORB = "divine orb"


@dataclass(frozen=True)
class Listing:
    chaos: float
    level: int | None = None
    quality: int | None = None
    corrupted: bool | None = None


@dataclass(frozen=True)
class Snapshot:
    league: str
    prices: dict
    unavailable: tuple
    expires: float

    @property
    def chaos_per_divine(self):
        listings = self.prices.get("Currency", {}).get(DIVINE_ORB, ())
        return listings[0].chaos if listings else None


@dataclass(frozen=True)
class Estimate:
    chaos: float = 0
    priced: int = 0
    missing: int = 0
    assumes_uncorrupted: bool = False
    assumes_zero_quality: bool = False

    def __add__(self, other):
        return Estimate(self.chaos + other.chaos, self.priced + other.priced,
                        self.missing + other.missing,
                        self.assumes_uncorrupted or other.assumes_uncorrupted,
                        self.assumes_zero_quality or other.assumes_zero_quality)

    def text(self, chaos_per_divine=None):
        if not self.priced:
            return "—"
        scale, unit = 1, "c"
        if chaos_per_divine and self.chaos > chaos_per_divine:
            scale, unit = chaos_per_divine, "div"
        marker = "*" if self.assumes_uncorrupted or self.assumes_zero_quality else ""
        value = f"{format_value(self.chaos / scale)} {unit}{marker}"
        return f"{value} + ?" if self.missing else value


def format_value(value):
    if 0 < value < 0.01:
        return "<0.01"
    if value >= 1_000:
        return f"{value / 1_000:.3g}k"
    return f"{value:.2f}".rstrip("0").rstrip(".")


def feeds_for_item(name, catalog):
    if name == LENS or name in MAPS_WITHOUT_QUOTES:
        return set()
    if canonical_thread(name):
        return {"Thread"}
    tags = catalog.get(name, ())
    if is_gem(name, catalog):
        return {"SkillGem"}
    if "Unique" in tags:
        return UNIQUES
    if "Map" in tags:
        return {"Map", "UniqueMap"}
    if "Divination card" in tags:
        return {"DivinationCard"}
    if "Currency" in tags or "Fragment" in tags:
        # Some rewards in the currency catalog trade in the fragment feed.
        return {"Currency", "Fragment"}
    return set()


def feeds_for_vault(vault, catalog):
    feeds = set().union(*(feeds_for_item(item["name"], catalog) for item in item_rows(vault)))
    if feeds:
        feeds.add("Currency")
    return feeds


def request_json(endpoint, **query):
    url = f"{ROOT}/{endpoint}" + (f"?{urlencode(query)}" if query else "")
    headers = {"Accept": "application/json", "Accept-Encoding": "gzip",
               "User-Agent": "VaultScanner/1.0 (Path of Exile 1 market overlay)"}
    with urlopen(Request(url, headers=headers), timeout=8) as response:
        if response.headers.get("Content-Encoding") == "gzip":
            with GzipFile(fileobj=response) as decoded:
                body = decoded.read(MAX_RESPONSE + 1)
        else:
            body = response.read(MAX_RESPONSE + 1)
    if len(body) > MAX_RESPONSE:
        raise ValueError("The market response was too large.")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise ValueError("The market returned an unexpected response.")
    return result


def amount(value):
    return float(value) if type(value) in (float, int) and 0 < value <= 10**12 and isfinite(value) else None


def parse_feed(feed, data):
    prices = {}
    lines = data.get("lines")
    if not isinstance(lines, list):
        raise ValueError("The market response is missing its price list.")
    if feed in EXCHANGE:
        core = data["core"]
        rate = 1 if core["primary"] == "chaos" else amount(core["rates"].get("chaos"))
        if rate is None:
            raise ValueError("The market did not provide a Chaos Orb conversion.")
        names = {item["id"]: item["name"] for item in data["items"]}
        for line in lines:
            name, value = names.get(line["id"]), amount(line.get("primaryValue"))
            if name and value is not None:
                prices.setdefault(item_key(name), []).append(Listing(value * rate))
        if feed == "Currency" and DIVINE_ORB not in prices:
            if core["primary"] == "divine":
                prices[DIVINE_ORB] = [Listing(rate)]
            elif core["primary"] == "chaos" and (divines_per_chaos := amount(core["rates"].get("divine"))):
                prices[DIVINE_ORB] = [Listing(1 / divines_per_chaos)]
    else:
        for line in lines:
            name, value = line.get("name"), amount(line.get("chaosValue"))
            if name and value is not None:
                # The gem feed omits this field on uncorrupted listings.
                corrupted = line.get("corrupted", False) if feed == "SkillGem" else None
                prices.setdefault(item_key(name), []).append(
                    Listing(value, line.get("gemLevel"), line.get("gemQuality", 0),
                            corrupted if type(corrupted) is bool else None)
                )
    return prices


class MarketCache:
    """Keep recent market snapshots in memory. Accessed by one background worker at a time."""

    def __init__(self):
        self.leagues = (), 0
        self.feeds = {}
        self.retry_after = 0

    def fetch(self, preferred, feeds, stop):
        if stop.is_set():
            return Snapshot("", {}, (), time.monotonic())
        if self.retry_after > time.monotonic():
            return Snapshot(preferred or "current league", {}, tuple(feeds), self.retry_after)
        leagues, expires = self.leagues
        if expires <= time.monotonic():
            state = request_json("data/index-state")
            leagues = tuple(league["name"] for league in state["economyLeagues"] if not league.get("isPrivate"))
            self.leagues = leagues, time.monotonic() + PRICE_TTL
        if not leagues:
            raise ValueError("poe.ninja did not provide any trade leagues.")
        league = next((name for name in leagues if name.casefold() == preferred.casefold()), "") if preferred else leagues[0]
        if not league:
            raise ValueError("Check the league name in Options. Leave it blank for the current trade league.")

        prices, unavailable = {}, []
        deadlines = []
        for feed in sorted(feeds):
            if stop.is_set():
                break
            data, expires = self.feeds.get((league, feed), (None, 0))
            if expires <= time.monotonic():
                market = "exchange/current/overview" if feed in EXCHANGE else "stash/current/item/overview"
                try:
                    data = parse_feed(feed, request_json(f"economy/{market}", league=league, type=feed))
                    expires = time.monotonic() + PRICE_TTL
                except (OSError, ValueError, TypeError, KeyError) as error:
                    data = None
                    expires = time.monotonic() + RETRY_DELAY
                    # Once the service asks us to slow down, leave the other categories for a later scan.
                    if getattr(error, "code", None) == 429:
                        self.retry_after = expires
                        self.feeds[league, feed] = data, expires
                        unavailable.extend(feeds - prices.keys())
                        deadlines.append(expires)
                        break
                self.feeds[league, feed] = data, expires
            if data is None:
                unavailable.append(feed)
            else:
                prices[feed] = data
            deadlines.append(expires)
        return Snapshot(league, prices, tuple(unavailable), min(deadlines, default=time.monotonic() + RETRY_DELAY))


def estimates(vault, catalog, snapshot):
    values = {}
    prices = snapshot.prices if snapshot else {}
    for item in item_rows(vault):
        name, quantity = item["name"], item["quantity"]
        listing = item_key(canonical_thread(name) or MAP_LISTINGS.get(name, name))
        candidates = [entry for feed in feeds_for_item(name, catalog)
                      for entry in prices.get(feed, {}).get(listing, ())]
        assumes_uncorrupted = assumes_zero_quality = False
        if is_gem(name, catalog):
            level, quality = item.get("gem_level"), item.get("gem_quality")
            corrupted = item.get("gem_corrupted")
            assumes_uncorrupted = corrupted is None
            assumes_zero_quality = quality is None
            variant = level, 0 if assumes_zero_quality else quality, False if assumes_uncorrupted else corrupted
            candidates = ([entry for entry in candidates
                           if (entry.level, entry.quality, entry.corrupted) == variant]
                          if level is not None else [])
        lowest = min((entry.chaos for entry in candidates), default=None)
        quote = (Estimate(lowest * quantity, quantity, assumes_uncorrupted=assumes_uncorrupted,
                          assumes_zero_quality=assumes_zero_quality)
                 if lowest is not None else Estimate(missing=quantity))
        values[item["id"]] = quote
    return values
