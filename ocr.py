"""Screen OCR using the bundled Tesseract library and an offline item catalog."""
from collections import Counter, OrderedDict, defaultdict
import ctypes as c
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from functools import lru_cache
from hashlib import blake2b
import os
from pathlib import Path
import re
import sys
import unicodedata

from PIL import Image, ImageChops, ImageFilter, ImageOps

from ledger import LENS, THREAD_NAMES, Reward, canonical_thread, is_gem, item_key
from map_rewards import UNKNOWN_UNIQUE, classify_map, map_title
from panels import make_panel_locator

NUMBER = r"[0-9][0-9,]{0,8}"
PREFIX = re.compile(rf"({NUMBER})\s*[x×]\s*(.+)", re.I)
SUFFIX = re.compile(rf"(.+?)\s+[x×]\s*({NUMBER})", re.I)
STACK_HINT = re.compile(r"\bsta[cg]k\s*s[i1l]ze\b", re.I)
STACK_NUMBER = r"[0-9OoIiLlZzSs|,]{1,9}"
STACK_FRACTION = rf"({STACK_NUMBER})\s*[/\\⁄∕¦]\s*({STACK_NUMBER})"
STACK = re.compile(rf"{STACK_HINT.pattern}\s*[:;.–-]?\s*{STACK_FRACTION}\s*$", re.I)
BARE_STACK = re.compile(STACK_FRACTION, re.I)
STACKED_DECK = "Stacked Deck"
DECK_CAPACITY = 20
DIVINATION_CARD = "Divination card"
DIVINATION_NUMBER = r"[0-9OoIiLlZzSs]{1,3}"
DIVINATION_FRACTION = re.compile(rf"({DIVINATION_NUMBER})\s*[/\\⁄∕¦|]\s*({DIVINATION_NUMBER})")
HEADER = "forbiddenreliquary"
DIGIT_TRANSLATION = str.maketrans({"O": "0", "o": "0", "I": "1", "i": "1", "L": "1", "l": "1",
                                   "|": "1", "Z": "2", "z": "2", "S": "5", "s": "5", ",": ""})
STACK_TAGS = {"Currency", DIVINATION_CARD, "Fragment"}
LEVEL_LABEL = r"l\s*e\s*v\s*e\s*[l1i|]\s*[:;.]?\s*"
LEVEL_NUMBER = r"[0-9OoIiLl|](?:\s*[0-9OoIiLl|])?"
LEVEL_LABELED = re.compile(rf"^{LEVEL_LABEL}({LEVEL_NUMBER})(?![\w./%])", re.I)
LEVEL_MAX = re.compile(rf"^({LEVEL_NUMBER})\s*\(?(?:max|maximum)\b\)?\s*$", re.I)
LEVEL_LABEL_ONLY = re.compile(LEVEL_LABEL, re.I)
LEVEL_VALUE_ONLY = re.compile(rf"{LEVEL_NUMBER}(?:\s*\(?(?:max|maximum)\)?)?", re.I)
QUALITY_LABEL = r"q\s*u\s*a\s*[li1|]\s*[il1|]\s*t\s*y\s*[:;.]?\s*"
QUALITY_LABEL_ONLY = re.compile(QUALITY_LABEL, re.I)
QUALITY_NUMBER = r"[0-9oi](?:\s*[0-9oi]){0,2}"
QUALITY_VALUE = rf"([+-]?\s*{QUALITY_NUMBER})\s*%"
QUALITY_VALUE_ONLY = re.compile(QUALITY_VALUE, re.I)
GEM_QUALITY = re.compile(rf"^{QUALITY_LABEL}{QUALITY_VALUE}", re.I)
GEM_FOOTER = re.compile(r"\bremove\s+from\s+a\s+socket[.!]?$", re.I)
CORRUPTED = "corrupted"
XP_NUMBER = r"(?:\d{1,3}(?:[ ,.]\d{3})+|\d+(?:[.,]\d+)?)"
XP_VALUE = rf"[+]?{XP_NUMBER}(?:\s*(?:[kmb]\b|thousand\b|million\b|billion\b))?"
XP_WORD = r"(?:gem\s+)?(?:experience|xp)"
XP_LABEL = re.compile(rf"^(?:stored\s+)?{XP_WORD}(?:\s+stored|\s+amount)?(?:\s*[:;]\s*|\s+)({XP_VALUE})(?=\s|$)", re.I)
XP_NOTE = re.compile(rf"^\s*(?:(?:stores?|adds?|has)\s+)?({XP_VALUE})\s+(?:stored\s+)?{XP_WORD}\b", re.I)
NOISE = re.compile(
    r"^(?:forbidden reliquary|templar vault|memory vault|(?:the )?.+ vault|"
    r"inventory|options|menu|loot filter|level|quality|corrupted|unidentified|"
    r"requires .*|right click .*|place into .*|item level.*|stack size.*|"
    r"click .*|choose .*|search|open|close|shop|hideout|waypoint)$", re.I,
)
GENERIC_THREAD_NAMES = {"Thread", "Threads"}


def clean(value):
    return " ".join(unicodedata.normalize("NFKC", value).translate(
        str.maketrans({"‘": "'", "’": "'", "`": "'", "–": "-", "—": "-"})
    ).strip(" |[]{}<>\t_~").split())


def compact(value):
    return "".join(char for char in item_key(clean(value)) if char.isalnum())


class Catalog:
    def __init__(self, names, unique_bases=None, divination_stacks=None):
        self.tags = {**{name: ["Fragment"] for name in THREAD_NAMES.values()}, **names}
        self.by_key = {item_key(clean(name)): name for name in self.tags}
        self.by_key.update({"stacked decks": "Stacked Deck", "facetors lens": "Facetor's Lens"})
        self.divination_stacks = divination_stacks or {}
        self.unique_bases = {compact(base): set(items) for base, items in (unique_bases or {}).items()}
        compact_names = defaultdict(set)
        self.by_length = defaultdict(list)
        for key, name in self.by_key.items():
            compact_names[compact(key)].add(name)
            self.by_length[len(key)].append(key)
        self.by_compact = {key: values.pop() for key, values in compact_names.items() if len(values) == 1}

    def exact(self, value):
        return self.by_key.get(item_key(clean(value))) or self.by_compact.get(compact(value))

    @lru_cache(maxsize=2048)
    def lookup(self, value):
        key = item_key(clean(value))
        exact = self.exact(value)
        if exact:
            return exact
        if len(key) < 7 or len(key) > 85:
            return None
        ranked = []
        for length in range(len(key) - 2, len(key) + 3):
            for candidate in self.by_length[length]:
                if abs(len(candidate.split()) - len(key.split())) > 1:
                    continue
                matcher = SequenceMatcher(None, key, candidate, autojunk=False)
                if matcher.quick_ratio() >= 0.88:
                    ranked.append((matcher.ratio(), candidate))
        ranked.sort(reverse=True)
        if ranked and ranked[0][0] >= 0.90 and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.035):
            return self.by_key[ranked[0][1]]
        return None


def match_unique(reads, candidates):
    if not candidates:
        return None
    keys = {compact(name): name for name in candidates}
    direct = {keys[key] for text in reads if (key := compact(text)) in keys}
    if direct:
        return next(iter(direct)) if len(direct) == 1 else None
    matches = set()
    for text in reads:
        part = compact(text)
        if len(part) >= 6:
            for key, name in keys.items():
                if len(part) >= 0.42 * len(key) and part in key:
                    matches.add(name)
    return next(iter(matches)) if len(matches) == 1 else None


@dataclass(frozen=True)
class Line:
    text: str
    x: int = 0
    y: int = 0
    height: int = 20
    confidence: float = 99
    width: int = 100


def tsv_lines(tsv):
    groups = defaultdict(list)
    for row in tsv.splitlines():
        fields = row.split("\t", 11)
        if len(fields) == 12 and fields[0] == "5" and fields[11].strip():
            groups[tuple(fields[1:5])].append((*map(int, fields[6:10]), float(fields[10]), fields[11]))
    lines = []
    for group in groups.values():
        words = []
        for word in sorted(group, key=lambda value: value[0]):
            if words and word[0] - (words[-1][0] + words[-1][2]) > max(word[3], words[-1][3]) * 2:
                lines.append(pack(words))
                words = []
            words.append(word)
        if words:
            lines.append(pack(words))
    return sorted(lines, key=lambda line: (line.y, line.x))


def pack(words):
    return Line(" ".join(w[5] for w in words), words[0][0], min(w[1] for w in words),
                max(w[3] for w in words), sum(w[4] for w in words) / len(words),
                words[-1][0] + words[-1][2] - words[0][0])


def join_title_fragments(lines, catalog):
    """Reassemble adjacent OCR fragments when together they form a full catalog name."""
    fragments = {index for index, line in enumerate(lines)
                 if line.confidence >= 48
                 and catalog.exact(label_quantity(line.text)[0]) in {None, *GENERIC_THREAD_NAMES}}
    combined = []
    consumed = set()
    left_to_right = sorted(fragments, key=lambda index: lines[index].x)
    for position, index in enumerate(left_to_right):
        if index in consumed:
            continue
        left = lines[index]
        for offset in range(position + 1, len(left_to_right)):
            other = left_to_right[offset]
            right = lines[other]
            gap = right.x - (left.x + left.width)
            if gap > left.height * 1.8:
                break
            if (other in consumed or gap < -2
                    or abs(left.y - right.y) > max(left.height, right.height) * 0.45):
                continue
            text = f"{left.text} {right.text}"
            if catalog.exact(label_quantity(text)[0]):
                combined.append(Line(text, left.x, min(left.y, right.y), max(left.height, right.height),
                                     min(left.confidence, right.confidence), right.x + right.width - left.x))
                consumed.update((index, other))
                break
    return sorted([*combined, *(line for index, line in enumerate(lines) if index not in consumed)],
                  key=lambda line: (line.y, line.x))


def plausible(value):
    return (
        3 <= len(value) <= 100 and value[0].isalpha() and not NOISE.fullmatch(value)
        and all(char.isalnum() or char in " '.&:,()-/" for char in value)
        and sum(char.isalpha() for char in value) >= 2 and ". " not in value
    )


def label_quantity(value):
    value = clean(value)
    prefix, suffix = PREFIX.fullmatch(value), SUFFIX.fullmatch(value)
    if prefix:
        quantity, name = prefix.groups()
    elif suffix:
        name, quantity = suffix.groups()
    else:
        return value, None
    return clean(name), int(quantity.replace(",", ""))


def stack_quantity(value, allow_bare=False, expected_capacity=None):
    value = clean(value)
    match = STACK.search(value) or (BARE_STACK.fullmatch(value) if allow_bare else None)
    if not match:
        # A faint slash can disappear from the isolated numeric part of a stack row.
        if allow_bare and expected_capacity is not None:
            match = re.fullmatch(rf"({STACK_NUMBER})(?:\s*\|\s*|\s+)({STACK_NUMBER})", value, re.I)
        if not match:
            return None
    amount, capacity = (int(part.translate(DIGIT_TRANSLATION) or "0") for part in match.groups())
    if 0 < amount <= capacity and (expected_capacity is None or capacity == expected_capacity):
        return amount
    return None


def deck_description(text):
    label = compact(text)
    return (
        "unknowndivinationcard" in label
        or SequenceMatcher(None, label, "astackofunknowndivinationcards").ratio() >= 0.83
    )


def deck_title(text):
    label = compact(text).translate(str.maketrans({"5": "s", "1": "t", "0": "o"}))
    return 10 <= len(label) <= 13 and SequenceMatcher(None, label, "stackeddeck").ratio() >= 0.86


def gem_level(text):
    match = LEVEL_LABELED.match(text) or LEVEL_MAX.fullmatch(text)
    if not match:
        return None
    level = int(match[1].replace(" ", "").translate(DIGIT_TRANSLATION))
    return level if level > 0 else None


def reward_details(name, lines, catalog):
    text = [clean(line) for line in lines]
    if is_gem(name, catalog.tags):
        levels = {level for line in text if (level := gem_level(line)) is not None}
        qualities = {int(match[1].replace(" ", "").translate(DIGIT_TRANSLATION))
                     for line in text if (match := GEM_QUALITY.match(line))}
        return {
            **({"gem_level": next(iter(levels))} if len(levels) == 1 else {}),
            **({"gem_quality": next(iter(qualities))} if len(qualities) == 1 else {}),
        }
    if name == LENS:
        amounts = {xp for line in text if (xp := lens_experience(line)) is not None}
        return {"lens_xp": next(iter(amounts))} if len(amounts) == 1 else {}
    return {}


def lens_experience(text):
    match = XP_LABEL.match(text) or XP_NOTE.match(text)
    if not match:
        return None
    value = match[1].casefold().replace(" ", "").lstrip("+")
    suffix = re.search(r"[a-z]+$", value)
    scale = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000,
             "thousand": 1_000, "million": 1_000_000, "billion": 1_000_000_000}
    factor = scale.get(suffix[0], 1) if suffix else 1
    if suffix:
        value = value[:suffix.start()]
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", value) and (not suffix or value.count(".") > 1):
        value = value.replace(".", "").replace(",", "")
    elif suffix:
        value = value.replace(",", ".")
    try:
        quantity = Decimal(value) * factor
    except InvalidOperation:
        return None
    return int(quantity) if 0 < quantity <= 999_999_999_999 and quantity == quantity.to_integral_value() else None


def is_requirement(line, neighbors):
    return any(
        0 <= line.x - other.x - other.width <= line.height * 3
        and abs(line.y - other.y) <= max(line.height, other.height) * 0.65
        and clean(other.text).casefold() == "requires"
        for other in neighbors
    )


def gem_detail_fragments(lines):
    fragments = []
    for label in lines:
        text = clean(label.text)
        if LEVEL_LABEL_ONLY.fullmatch(text):
            name, pattern = "Level", LEVEL_VALUE_ONLY
        elif QUALITY_LABEL_ONLY.fullmatch(text):
            name, pattern = "Quality", QUALITY_VALUE_ONLY
        else:
            continue
        row = [other for other in lines if abs(other.y - label.y) <= max(label.height, other.height) * 0.65]
        if is_requirement(label, row):
            continue
        values = [other for other in row
                  if 0 <= other.x - label.x - label.width <= label.height * 4
                  and pattern.fullmatch(clean(other.text))]
        fragments.extend(f"{name}: {clean(number.text)}" for number in values)
    return fragments


def detail_text(lines, gem=False):
    if gem:
        # Keep conflicting gem reads visible to the parser so it can leave that field unset.
        return [*(line.text for line in lines if not (gem_level(clean(line.text)) is not None
                                                     and is_requirement(line, lines))),
                *gem_detail_fragments(lines)]
    chosen = []
    for line in sorted(lines, key=lambda row: row.confidence, reverse=True):
        if not any(abs(line.y - other.y) <= max(line.height, other.height) * 0.6
                   and abs(line.x - other.x) <= max(line.height, other.height) * 1.25 for other in chosen):
            chosen.append(line)
    return [line.text for line in chosen]


def read_reward_details(name, lines, catalog, engine, make_crop, threshold):
    gem = is_gem(name, catalog.tags)
    expected = {"gem_level", "gem_quality"} if gem else {"lens_xp"} if name == LENS else set()
    if not expected:
        return {}
    details = reward_details(name, detail_text(lines, gem), catalog)
    if engine is None or expected <= details.keys():
        return details
    crop = make_crop()
    if crop.width < 18 or crop.height < 15:
        return details
    extra = reward_details(name, detail_text(engine.scan(crop, threshold, mode=6), gem), catalog)
    details = {**extra, **details}
    if gem and "gem_quality" not in details:
        # The blue quality value can blend into the card in grayscale.
        bright = bright_channels(crop)
        contrast = ImageChops.subtract(bright, bright.filter(ImageFilter.GaussianBlur(radius=3)), offset=128)
        recovered = engine.scan(contrast, 136, mode=6)
        details = {**reward_details(name, detail_text(recovered, gem), catalog), **details}
    if not expected <= details.keys():
        recovered = engine.scan(neutral_highlights(crop), 136, mode=6)
        details = {**reward_details(name, detail_text(recovered, gem), catalog), **details}
    return details


def card_reward(engine, image, screen_lines, card, catalog, threshold, name, amount):
    details = read_reward_details(
        name, card.in_band(screen_lines, 0.39, 1.48, 0.75), catalog, engine,
        lambda: card.crop(image, 0.79, 0.38, 1.49), threshold,
    )
    if is_gem(name, catalog.tags):
        details["gem_corrupted"] = read_gem_corruption(engine, image, card, screen_lines, threshold)
    return Reward(name, amount, **details)


def reliquary_headers(lines):
    headers = []
    for line in lines:
        label = compact(line.text)
        if 15 <= len(label) <= 23 and SequenceMatcher(None, label, HEADER).ratio() >= 0.80:
            headers.append(line)
    found = []
    for line in sorted(headers, key=lambda line: (compact(line.text) == HEADER, line.confidence), reverse=True):
        center = line.x + line.width / 2
        if not any(abs(line.y - other.y) <= max(line.height, other.height) * 1.5
                   and abs(center - other.x - other.width / 2) <= min(line.width, other.width) * 0.35
                   for other in found):
            found.append(line)
    return sorted(found, key=lambda line: (line.y, line.x))


def locate_headings(engine, image):
    locator = getattr(engine, "panel_locator", None)
    if locator is None:
        return []
    proposals = sorted(locator.candidates(image)[:8], key=lambda crop: (crop.top, crop.left))
    if len(proposals) < 4:
        # A partial scene can have visible titles without a readable plaque.
        # Leave discovery to the full-frame passes in that case.
        locator.remember([])
        return []

    strips = []
    for crop in proposals:
        patch = image.crop(crop.box).convert("L")
        scale = 32 / patch.height
        strip = patch.resize((max(1, round(patch.width * scale)), 32), Image.Resampling.BILINEAR)
        strips.append((strip, scale))
    step, margin = 47, 10
    page = Image.new("L", (max(strip.width for strip, _ in strips) + 2 * margin, step * len(strips)), 12)
    for index, (strip, _) in enumerate(strips):
        page.paste(strip, (margin, index * step))

    headings, verified = [], []
    for line in engine.scan(page, 0):
        if compact(line.text) != HEADER or line.confidence < 65:
            continue
        index = (line.y + line.height // 2) // step
        if index >= len(proposals):
            continue
        crop = proposals[index]
        _, scale = strips[index]
        headings.append(Line(
            line.text, crop.left + round((line.x - margin) / scale),
            crop.top + round((line.y - index * step) / scale),
            max(1, round(line.height / scale)), line.confidence, max(1, round(line.width / scale)),
        ))
        verified.append(crop)
    locator.remember(verified)
    return reliquary_headers(headings)


@dataclass(frozen=True)
class Card:
    header: Line

    @classmethod
    def from_title(cls, title, *, badge=None):
        if badge is not None:
            title_center = title.x + title.width / 2
            badge_center = badge.x + badge.width / 2
            width = round(((badge.y - title.y) / 1.10 + (title_center - badge_center) / 0.53) / 2)
        else:
            width = round(title.height * 13.5)
        return cls(Line("", round(title.x + (title.width - width) / 2),
                        round(title.y - width * 0.30), title.height, title.confidence, width))

    @property
    def width(self):
        return max(self.header.width, self.header.height * 7)

    @property
    def center(self):
        return self.header.x + self.header.width / 2

    def crop(self, image, extent, top, bottom, offset=0):
        h, w = self.header, self.width
        c = self.center + w * offset
        y0 = max(0, min(image.height, round(h.y + w * top)))
        y1 = max(0, min(image.height, round(h.y + w * bottom)))
        return image.crop((max(0, round(c - w * extent)), y0,
                           min(image.width, round(c + w * extent)), y1))

    def in_band(self, lines, top, bottom, extent):
        return [line for line in lines
                if top <= (line.y + line.height / 2 - self.header.y) / self.width <= bottom
                and abs(line.x + line.width / 2 - self.center) <= extent * self.width]


def in_divination_body(line, cards):
    return any(card.in_band([line], 0.43, 3.12, 0.77) for card in cards)


def read_gem_corruption(engine, image, card, screen_lines, threshold):
    top, bottom = 0.56, 3.65
    # A second reliquary below this one can carry a different corruption state.
    following = reliquary_headers(card.in_band(screen_lines, top, bottom, 0.78))
    if following:
        bottom = (min(line.y for line in following) - card.header.y) / card.width
    if bottom <= top:
        return None

    lines = card.in_band(screen_lines, top, bottom, 0.72)
    if any(compact(line.text) == CORRUPTED for line in lines):
        return True
    if engine is None:
        return None

    # The status is a short red line centered on the card. Scan a narrow strip
    # so a dim red label does not disappear in the normal grayscale pass.
    label = card.crop(image, 0.32, top, bottom)
    if label.width < 18 or label.height < 15:
        return None
    red, green, blue = label.convert("RGB").split()
    red_ink = ImageChops.subtract(red, ImageChops.lighter(green, blue))
    contrast = ImageChops.subtract(red_ink, red_ink.filter(ImageFilter.GaussianBlur(radius=3)), offset=128)
    for line in engine.scan(contrast, 145):
        text = compact(line.text)
        if 8 <= len(text) <= 10 and SequenceMatcher(None, text, CORRUPTED).ratio() >= 0.88:
            return True

    # A clipped panel can hide the label. Require the bottom instruction
    # before treating the absence of the label as an uncorrupted gem.
    if any(GEM_FOOTER.search(clean(line.text)) for line in lines):
        return False
    extent = 1.64
    crop = card.crop(image, extent, top, bottom)
    left = max(0, round(card.center - extent * card.width))
    lines = [line for line in engine.scan(crop, threshold)
             if abs(left + line.x + line.width / 2 - card.center) <= card.width * 0.72]
    if any(compact(line.text) == CORRUPTED for line in lines):
        return True
    if any(GEM_FOOTER.search(clean(line.text)) for line in lines):
        return False
    return None


def unique_map_tint(image):
    if not image.width or not image.height:
        return False
    red, green, blue = image.convert("RGB").split()
    orange = ImageChops.darker(
        ImageChops.subtract(red, green).point(lambda value: 255 if value >= 30 else 0),
        ImageChops.subtract(green, blue).point(lambda value: 255 if value >= 10 else 0),
    )
    return orange.histogram()[255] >= image.width * image.height * 0.045


def read_map_reward(engine, image, card, screen_lines, threshold, titles, canonical, *, hidden_cortex):
    bottom = 2.45
    following = reliquary_headers(card.in_band(screen_lines, 0.58, bottom, 0.74))
    if following:
        bottom = (min(line.y for line in following) - card.header.y) / card.width
    top = 0.14
    visible = card.in_band(screen_lines, top, bottom, 0.75)
    title_reads = [*titles, *(line.text for line in card.in_band(visible, top, 0.56, 0.75))]
    if canonical:
        title_reads.append(canonical)
    title = next((name for text in title_reads if (name := map_title(text))), None)
    if title and not title.startswith("Map (Tier"):
        return title
    details = [line.text for line in visible]
    name = classify_map(title_reads, details)
    if name and not name.startswith("Map (Tier") and name != UNKNOWN_UNIQUE:
        return name
    # Keep extra OCR work on map panels and on panels with a readable map hint.
    if title or canonical or name:
        if engine is not None:
            extent = 1.24
            crop = card.crop(image, extent, top, bottom)
            if crop.width >= 18 and crop.height >= 15:
                left = max(0, round(card.center - extent * card.width))
                local = [line for line in engine.scan(crop, threshold, mode=11)
                         if abs(left + line.x + line.width / 2 - card.center) <= card.width * 0.74]
                details.extend(line.text for line in local)
                crop_top = max(0, round(card.header.y + top * card.width))
                title_reads.extend(line.text for line in local
                                   if crop_top + line.y + line.height / 2 <= card.header.y + 0.56 * card.width)
        tint = unique_map_tint(card.crop(image, 0.31, 0.22, 0.36)) if image is not None else False
        name = classify_map(title_reads, details, unique_tint=tint, hidden_cortex=hidden_cortex)
        if engine is not None and name and name.startswith("Map (Tier") and bottom > 0.48:
            # Influence lines use violet text that can lose contrast in grayscale.
            extent = 1.24
            modifiers = card.crop(image, extent, 0.48, min(bottom, 1.24))
            if modifiers.width >= 18 and modifiers.height >= 15:
                left = max(0, round(card.center - extent * card.width))
                details.extend(line.text for line in engine.scan(bright_channels(modifiers), 0)
                               if abs(left + line.x + line.width / 2 - card.center) <= card.width * 0.74)
                name = classify_map(title_reads, details, unique_tint=tint, hidden_cortex=hidden_cortex)
    return name or canonical


def single_line(engine, crop, cutoff=0, whitelist=None):
    if crop.width < 18 or crop.height < 9:
        return ""
    if whitelist:
        lines = engine.scan(crop, cutoff, mode=7, whitelist=whitelist)
    else:
        lines = engine.scan(crop, cutoff, mode=7)
    return " ".join(line.text for line in lines)


def read_deck_quantity(engine, image, card, threshold, stack_lines):
    screen_amounts = [amount for text in stack_lines
                      if (amount := stack_quantity(text, allow_bare=True, expected_capacity=DECK_CAPACITY)) is not None]
    if len(screen_amounts) >= 2 and len(set(screen_amounts)) == 1 and any(
        stack_quantity(text, expected_capacity=DECK_CAPACITY) is not None for text in stack_lines
    ):
        return screen_amounts[0]
    # The numerator and denominator are brighter than the label and sit right of the card center.
    amount_crop = card.crop(image, 0.30, 0.40, 0.635, offset=0.28)
    digit_text = single_line(engine, neutral_highlights(amount_crop), 135, whitelist="0123456789/")
    digit_amount = stack_quantity(digit_text, allow_bare=True, expected_capacity=DECK_CAPACITY)
    full_stack_crop = card.crop(image, 0.79, 0.405, 0.625)
    labels = [*stack_lines, single_line(engine, full_stack_crop, threshold)]
    label_amount = stack_quantity(labels[-1], expected_capacity=DECK_CAPACITY)
    if digit_amount and digit_amount == label_amount and all(amount == digit_amount for amount in screen_amounts):
        return digit_amount
    numeric_reads = [digit_text, single_line(engine, amount_crop, threshold, whitelist="0123456789/")]
    amounts = [
        amount for text in [*labels, *numeric_reads]
        if (amount := stack_quantity(text, allow_bare=True, expected_capacity=DECK_CAPACITY)) is not None
    ]
    if amounts and len(set(amounts)) == 1:
        return amounts[0]
    # In a disagreement, only accept a quantity corroborated by the separate numeric crop.
    if len(amounts) > 2:
        ranked = Counter(amounts).most_common()
        if ranked[0][1] > ranked[1][1] and any(
            stack_quantity(text, allow_bare=True, expected_capacity=DECK_CAPACITY) == ranked[0][0]
            for text in numeric_reads
        ):
            return ranked[0][0]
    return None


def divination_badge(text, capacity=None):
    match = DIVINATION_FRACTION.fullmatch(clean(text))
    if not match:
        return None
    amount, total = (int(value.translate(DIGIT_TRANSLATION)) for value in match.groups())
    if 0 < amount <= total and (capacity is None or total == capacity):
        return amount, total
    return None


def divination_badges(lines, capacity=None):
    """Keep numeric fragments on the same row together, including a split slash."""
    for line in lines:
        if badge := divination_badge(line.text, capacity):
            yield line, badge
            continue
        if not re.fullmatch(r"[0-9OoIiLlZzSs/\\⁄∕¦| ]{1,7}", line.text):
            continue
        parts = [line]
        for other in sorted(lines, key=lambda row: row.x):
            right = parts[-1].x + parts[-1].width
            if (-1 <= other.x - right <= max(line.height, other.height) * 0.65
                    and abs(other.y + other.height / 2 - line.y - line.height / 2) <= line.height * 0.6
                    and re.fullmatch(r"[0-9OoIiLlZzSs/\\⁄∕¦| ]{1,7}", other.text)):
                parts.append(other)
                if len(parts) == 3:
                    break
        if len(parts) > 1 and (badge := divination_badge(" ".join(part.text for part in parts), capacity)):
            yield Line(line.text, line.x, line.y, line.height, line.confidence,
                       parts[-1].x + parts[-1].width - line.x), badge


def divination_name(text, catalog, badge_capacity=None):
    text = clean(text).strip("-=· ")
    name = catalog.exact(text)
    if not name and badge_capacity is not None:
        name = catalog.lookup(text)
        if catalog.divination_stacks.get(name) != badge_capacity:
            # A clipped banner can lose its first word. Only take an unambiguous
            # remaining name when the printed stack size agrees.
            label = item_key(text)
            suffixes = [candidate for candidate, size in catalog.divination_stacks.items()
                        if size == badge_capacity and len(label) >= 10 and " " in label
                        and item_key(candidate).endswith(" " + label)]
            name = suffixes[0] if len(suffixes) == 1 else None
    expected = catalog.divination_stacks.get(name)
    if expected is not None and badge_capacity is not None and expected != badge_capacity:
        return None
    return name if DIVINATION_CARD in catalog.tags.get(name, ()) else None


def card_badge_lines(card, lines):
    return [line for line in card.in_band(lines, 0.95, 1.99, 0.94)
            if 0.27 <= (card.center - line.x - line.width / 2) / card.width <= 0.94]


def read_divination_quantity(engine, image, card, threshold, screen_lines, capacity=None):
    # Read below and left of the title. Avoid a nearby stack count on another panel.
    lines = card_badge_lines(card, screen_lines)
    amounts = {amount for _, (amount, _) in divination_badges(lines, capacity)}
    if len(amounts) == 1:
        return amounts.pop()
    if engine is None:
        return None
    badge = card.crop(image, 0.18, 1.19, 1.71, offset=-0.53)
    if badge.width >= 18 and badge.height >= 9:
        for crop, cutoff in ((neutral_highlights(badge), 136), (badge, threshold)):
            text = single_line(engine, crop, cutoff, whitelist="0123456789/")
            if parsed := divination_badge(text, capacity):
                if not amounts or parsed[0] in amounts:
                    return parsed[0]
    # A wider strip handles clipped headings and badge positions beyond the first crop.
    badge = card.crop(image, 0.30, 0.94, 2.02, offset=-0.60)
    if badge.width >= 18 and badge.height >= 9:
        for crop, cutoff in ((badge, threshold), (neutral_highlights(badge), 136)):
            local = engine.scan(crop, cutoff)
            found = {amount for _, (amount, _) in divination_badges(local, capacity)}
            if len(found) == 1 and (not amounts or found <= amounts):
                return found.pop()
    return None


def read_divination_banner(engine, image, card, catalog, *, expanded=False, badge_capacity=None):
    if expanded:
        crop = card.crop(image, 0.86, 0.16, 0.57).convert("L")
        if crop.width < 18 or crop.height < 9:
            return None
        # Highlights around strokes preserve dark letters on shaded parchment.
        contrast = ImageChops.subtract(crop.filter(ImageFilter.GaussianBlur(radius=4)), crop, offset=128)
        for variant, cutoff in ((contrast, 140), (ImageOps.invert(crop), 0)):
            lines = join_title_fragments(engine.scan(variant, cutoff), catalog)
            names = {name for line in lines
                     if (name := divination_name(line.text, catalog, badge_capacity))}
            if len(names) == 1:
                return names.pop()
        return None
    for extent, top, bottom in ((0.60, 0.24, 0.40), (0.74, 0.21, 0.43)):
        stripe = card.crop(image, extent, top, bottom).convert("L")
        if name := divination_name(single_line(engine, ImageOps.invert(stripe)), catalog):
            return name
    return None


def read_card(engine, image, screen_lines, card, catalog, threshold, *, strict=False, divination_cards=None):
    title_lines = sorted(card.in_band(screen_lines, 0.16, 0.415, 0.72),
                         key=lambda line: (abs((line.y + line.height / 2 - card.header.y) / card.width - 0.29),
                                           -line.confidence))
    title_reads = [line.text for line in title_lines]
    title_crop = card.crop(image, 1.07, 0.17, 0.395)
    canonical = None
    quantity = None
    name_reads = []
    raw_reads = []
    generic_thread = None

    def consider(text):
        nonlocal generic_thread
        raw_reads.append(text)
        name, amount = label_quantity(text)
        # A known name in a reliquary's title band can also be an area label.
        exact = catalog.exact(name) or map_title(name)
        if exact in GENERIC_THREAD_NAMES:
            generic_thread = exact, amount
            return False
        if exact:
            return exact, amount
        if not plausible(name):
            return False
        name_reads.append((name, amount))
        return False

    # A centered screen match can avoid extra title passes in the easy cases.
    match = next((match for text in title_reads if (match := consider(text))), None)
    if not match:
        match = consider(single_line(engine, title_crop, threshold))
    if not match:
        if name := read_divination_banner(engine, image, card, catalog):
            match = name, None
    if not match:
        for crop, cutoff in (
            (warm_channels(title_crop), 0),
            (cool_channels(title_crop), 0),
            (bright_channels(title_crop), 145),
            (bright_channels(card.crop(image, 0.81, 0.19, 0.375)), 170),
        ):
            match = consider(single_line(engine, crop, cutoff))
            if match:
                break
    if not match:
        badge_lines = card_badge_lines(card, screen_lines)
        sizes = {size for _, (_, size) in divination_badges(badge_lines)}
        badge_capacity = sizes.pop() if len(sizes) == 1 else None
        if name := read_divination_banner(engine, image, card, catalog, expanded=True,
                                          badge_capacity=badge_capacity):
            match = name, None
        elif badge_capacity is not None:
            recovered = {
                (name, amount) for name, title, amount, _ in divination_titles_above_badges(
                    engine, image, badge_lines, (), catalog,
                ) if card.in_band([title], 0.13, 0.57, 0.76)
            }
            if len(recovered) == 1:
                match = recovered.pop()
    if not match and not strict:
        match = generic_thread
    if match:
        canonical, quantity = match
    if not canonical or "Map" in catalog.tags.get(canonical, ()) or map_title(canonical):
        map_name = read_map_reward(engine, image, card, screen_lines, threshold, raw_reads, canonical,
                                   hidden_cortex=True)
        if map_name:
            return Reward(map_name, 1 if quantity is None else quantity), None
    if not canonical and strict:
        return None, None
    if not canonical and name_reads:
        base_lines = card.in_band(screen_lines, 0.38, 0.57, 0.55)
        base_candidates = set().union(*(catalog.unique_bases.get(compact(line.text), set()) for line in base_lines))
        canonical = match_unique([name for name, _ in name_reads], base_candidates)
        if not canonical and catalog.unique_bases:
            base_crop = card.crop(image, 0.96, 0.375, 0.54)
            base_label = compact(single_line(engine, warm_channels(base_crop)))
            canonical = match_unique([name for name, _ in name_reads], catalog.unique_bases.get(base_label, set()))
    stack_lines = [line.text for line in card.in_band(screen_lines, 0.39, 0.67, 0.67)]
    if not canonical:
        # The unique description is useful when the low-contrast title is lost.
        body = card.in_band(screen_lines, 0.61, 0.865, 0.62)
        title_like_deck = any(deck_title(text) for text in raw_reads)
        if title_like_deck:
            quantity = read_deck_quantity(engine, image, card, threshold, stack_lines)
        if quantity or any(deck_description(line.text) for line in body):
            canonical = STACKED_DECK
    if not canonical and name_reads:
        fuzzy = [(catalog.lookup(name), amount) for name, amount in name_reads]
        found = {name for name, _ in fuzzy if name}
        if len(found) == 1:
            canonical, quantity = next((name, amount) for name, amount in fuzzy if name)
            if "Map" in catalog.tags.get(canonical, ()):
                canonical = read_map_reward(engine, image, card, screen_lines, threshold, raw_reads, canonical,
                                            hidden_cortex=True)
    if not canonical:
        body_crop = card.crop(image, 1.10, 0.605, 0.855)
        if deck_description(single_line(engine, bright_channels(body_crop), 145)):
            canonical = STACKED_DECK
    if not canonical and name_reads:
        # Keep genuinely new names when more than one OCR pass reads the same full line.
        counts = Counter(compact(name) for name, _ in name_reads if len(name) >= 5)
        if counts:
            candidate, repeats = counts.most_common(1)[0]
            if repeats >= 2 and not any(candidate in key for key in catalog.by_compact):
                canonical, quantity = next((name, amount) for name, amount in name_reads if compact(name) == candidate)
    if not canonical:
        best = name_reads[0][0] if name_reads else ""
        return None, f"Unread item title: {best}" if best else "Unread item title"

    if canonical == STACKED_DECK:
        amount = quantity if quantity and quantity <= DECK_CAPACITY else read_deck_quantity(engine, image, card, threshold, stack_lines)
        return (Reward(canonical, amount), None) if amount else (None, f"{canonical} · stack size unreadable")

    if DIVINATION_CARD in catalog.tags.get(canonical, ()):
        if divination_cards is not None:
            divination_cards.append(card)
        capacity = catalog.divination_stacks.get(canonical)
        amount = next((amount for line in stack_lines
                       if (amount := stack_quantity(line, expected_capacity=capacity)) is not None), None)
        amount = amount or quantity or read_divination_quantity(engine, image, card, threshold, screen_lines, capacity)
        return (Reward(canonical, amount), None) if amount else (None, f"{canonical} · stack size unreadable")

    stackable = canonical != LENS and bool(set(catalog.tags.get(canonical, ())) & STACK_TAGS)
    quantity_from_stack = next((amount for line in stack_lines if (amount := stack_quantity(line, stackable))), None)
    if quantity is None and quantity_from_stack is None and stackable:
        amount_crop = card.crop(image, 0.75, 0.415, 0.615)
        for cutoff in (threshold, 153):
            stack_lines.append(single_line(engine, amount_crop, cutoff))
            quantity_from_stack = stack_quantity(stack_lines[-1], True)
            if quantity_from_stack is not None:
                break
    if quantity_from_stack is None and quantity is None and (
        any(STACK_HINT.search(line) for line in stack_lines)
    ):
        digits = card.crop(image, 0.31, 0.40, 0.66, offset=0.28)
        quantity_from_stack = stack_quantity(single_line(engine, digits, threshold, whitelist="0123456789/"), True)
        if quantity_from_stack is None:
            return None, f"{canonical} · stack size unreadable"
    amount = quantity_from_stack if quantity_from_stack is not None else quantity
    if strict and stackable and amount is None:
        return None, None
    reward = card_reward(engine, image, screen_lines, card, catalog, threshold,
                         canonical, 1 if amount is None else amount)
    if strict and (is_gem(canonical, catalog.tags) and (reward.gem_level is None or reward.gem_quality is None)
                   or canonical == LENS and reward.lens_xp is None):
        return None, None
    return reward, None


def bright_channels(image):
    red, green, blue = image.convert("RGB").split()
    return ImageChops.lighter(ImageChops.lighter(red, green), blue)


def warm_channels(image):
    red, _, blue = image.convert("RGB").split()
    warm = ImageChops.subtract(red, blue)
    # Remove slow changes in the translucent card background to bring out orange strokes.
    return ImageChops.subtract(warm, warm.filter(ImageFilter.GaussianBlur(radius=3)), offset=128)


def cool_channels(image):
    red, green, blue = image.convert("RGB").split()
    cyan = ImageChops.subtract(ImageChops.darker(green, blue), red)
    return ImageChops.subtract(cyan, cyan.filter(ImageFilter.GaussianBlur(radius=3)), offset=128)


def saturated_channels(image):
    red, green, blue = image.convert("RGB").split()
    upper = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    lower = ImageChops.darker(ImageChops.darker(red, green), blue)
    contrast = ImageChops.subtract(upper, lower)
    return ImageChops.subtract(contrast, contrast.filter(ImageFilter.GaussianBlur(radius=3)), offset=128)


def neutral_highlights(image):
    red, green, blue = image.convert("RGB").split()
    neutral = ImageChops.darker(ImageChops.darker(red, green), blue)
    return ImageChops.subtract(neutral, neutral.filter(ImageFilter.GaussianBlur(radius=3)), offset=128)


def nearby_below(lines, origin, depth):
    center = origin.x + origin.width / 2
    return sorted(
        (line for line in lines
         if origin.height * 0.55 <= line.y - origin.y <= origin.height * depth
         and abs(line.x + line.width / 2 - center) <= max(origin.height * 4, origin.width * 0.55)),
        key=lambda line: line.y,
    )


def divination_titles_above_badges(engine, image, lines, cards, catalog):
    """Find a dark title when the reliquary heading is clipped and the badge is visible."""
    parsed = list(divination_badges(lines))
    processed = []
    for badge, _ in parsed:
        h = badge.height
        x = badge.x + badge.width / 2
        if badge.y < h * 9.5 or any(abs(x - px) <= h and abs(badge.y - py) <= h for px, py in processed):
            continue
        processed.append((x, badge.y))
        nearby = {pair for line, pair in parsed
                  if abs(x - line.x - line.width / 2) <= h and abs(badge.y - line.y) <= h}
        if len(nearby) != 1 or any(card_badge_lines(card, [badge]) for card in cards):
            continue
        amount, capacity = nearby.pop()
        for start, end, far, near, mode in (
            (-0.4, 12.4, 16, 9.5, 7),
            (-3.5, 16, 16, 9.5, 7),
            (-3.5, 16, 20, 7.5, 11),
        ):
            left, right = max(0, round(x + h * start)), min(image.width, round(x + h * end))
            top, bottom = max(0, round(badge.y - h * far)), round(badge.y - h * near)
            if right - left < 18 or bottom - top < 9:
                continue
            banner = ImageOps.invert(image.crop((left, top, right, bottom)).convert("L"))
            matches = []
            for read in engine.scan(banner, 0, mode=mode):
                name = divination_name(read.text, catalog, capacity)
                title = Line(read.text, left + read.x, top + read.y, read.height, read.confidence, read.width)
                if name and 1.5 * h <= title.x + title.width / 2 - x <= 12 * h:
                    matches.append((name, title, amount))
            if len({match[0] for match in matches}) == 1:
                name, title, quantity = max(matches, key=lambda match: match[1].confidence)
                yield name, title, quantity, badge
                break


def has_unique_title_plate(image, title):
    if image is None:
        return False
    h = title.height
    band = image.crop((
        max(0, title.x - h * 5), max(0, title.y - h),
        min(image.width, title.x + title.width + h * 5), min(image.height, title.y + h * 2),
    )).convert("RGB")
    if band.width < h * 3 or band.height < 6:
        return False
    red, green, blue = band.split()
    warm = ImageChops.darker(
        ImageChops.subtract(red, green).point(lambda value: 255 if value >= 22 else 0),
        ImageChops.subtract(red, blue).point(lambda value: 255 if value >= 42 else 0),
    )
    pixels = warm.tobytes()
    rows = [pixels[offset:offset + warm.width].count(255) / warm.width
            for offset in range(0, len(pixels), warm.width)]
    # A thin orange rule extends across the unique nameplate, past the letters.
    # Orange words in flavour and reward text do not have this edge.
    return max(rows) >= 0.55 and max(rows) - min(rows) >= 0.35


def items_without_heading(lines, cards, catalog, colored_lines=(), *, engine=None, image=None, threshold=0,
                          arkhon_vault=False, divination_cards=()):
    """Read known names outside the detected headings, counting each visible title once."""
    recovered, unmatched = [], []
    positions = []
    divination_cards = list(divination_cards)

    def seen(title):
        center = title.x + title.width / 2
        return any(
            abs(title.y - prior.y) <= max(title.height, prior.height)
            and abs(center - prior.x - prior.width / 2)
            <= max(title.height * 2, min(title.width, prior.width) * 0.38)
            for prior in positions
        )

    def remember(name, title, quantity):
        if seen(title):
            return
        positions.append(title)
        if quantity is None:
            unmatched.append(f"{name} · stack size unreadable")
            return
        center = title.x + title.width / 2
        extent = max(title.width * 0.78, title.height * 6)

        def crop():
            return image.crop((
                max(0, round(center - extent)), min(image.height, title.y + title.height),
                min(image.width, round(center + extent)), min(image.height, title.y + 11 * title.height),
            ))

        details = read_reward_details(name, nearby_below(lines, title, 11), catalog, engine, crop, threshold)
        if "Map" in catalog.tags.get(name, ()) or map_title(name):
            name = read_map_reward(engine, image, Card.from_title(title), lines, threshold, [title.text], name,
                                   hidden_cortex=arkhon_vault)
        if is_gem(name, catalog.tags):
            details["gem_corrupted"] = read_gem_corruption(engine, image, Card.from_title(title), lines, threshold)
        recovered.append(Reward(name, quantity, **details))

    available = [line for line in lines if line.confidence >= 48 and
                 not any(card.in_band([line], 0.13, 0.84, 0.76) for card in cards) and
                 not in_divination_body(line, divination_cards)]
    named_threads = [line for line in available if canonical_thread(label_quantity(line.text)[0])]
    if named_threads:
        available = [line for line in available
                     if catalog.exact(label_quantity(line.text)[0]) not in GENERIC_THREAD_NAMES
                     or not any(abs(line.y - title.y) <= max(line.height, title.height) * 0.6
                                and title.x - title.height <= line.x <= title.x + title.width
                                for title in named_threads)]
    if engine is not None:
        for name, title, quantity, badge in divination_titles_above_badges(engine, image, available, cards, catalog):
            if seen(title) or in_divination_body(title, divination_cards):
                continue
            remember(name, title, quantity)
            divination_cards.append(Card.from_title(title, badge=badge))

    # Mark clipped divination cards before matching any of their reward text.
    for line in sorted(available, key=lambda row: (row.y, -row.confidence)):
        if line.confidence < 58 or seen(line) or in_divination_body(line, divination_cards):
            continue
        raw_name, quantity = label_quantity(line.text)
        name = divination_name(raw_name, catalog)
        if not name:
            continue
        capacity = catalog.divination_stacks.get(name)
        panel = Card.from_title(line)
        if quantity is None:
            quantity = next((amount for row in nearby_below(lines, line, 4)
                             if (amount := stack_quantity(row.text, expected_capacity=capacity)) is not None), None)
            if quantity is None:
                quantity = read_divination_quantity(engine, image, panel, threshold, lines, capacity)
        if capacity is not None and quantity is not None and not 0 < quantity <= capacity:
            quantity = None
        remember(name, line, quantity)
        divination_cards.append(panel)
    available = [line for line in available if not in_divination_body(line, divination_cards)]

    # A base type or a printed stack fraction can recover a fragmented title.
    for line in sorted(available, key=lambda row: row.confidence, reverse=True):
        base_names = catalog.unique_bases.get(compact(line.text))
        amount = stack_quantity(line.text)
        if not (base_names or amount):
            continue
        center = line.x + line.width / 2
        titles = [title for title in available
                  if line.height * 0.55 <= line.y - title.y <= line.height * 3.65
                  and abs(title.x + title.width / 2 - center) <= max(line.height * 3.1, line.width * 0.42)]
        if base_names:
            name = match_unique([title.text for title in titles], base_names)
            quantity = 1
        else:
            matches = {
                name for title in titles
                if (name := catalog.exact(title.text))
                and set(catalog.tags.get(name, ())) & STACK_TAGS
                and (name != STACKED_DECK or stack_quantity(line.text, expected_capacity=DECK_CAPACITY))
            }
            name = next(iter(matches)) if len(matches) == 1 else None
            if not matches and stack_quantity(line.text, expected_capacity=DECK_CAPACITY):
                if any(deck_description(row.text) for row in nearby_below(lines, line, 3.65)):
                    name = STACKED_DECK
            quantity = amount
        if name:
            title = next((title for title in titles if catalog.exact(title.text) == name
                          or (base_names and match_unique([title.text], {name}))), None)
            if title is None:
                title = Line(name, line.x, line.y - round(line.height * 1.7), line.height,
                             line.confidence, line.width)
            remember(name, title, quantity)

    # A clear title on a clipped card is sufficient. Stats are metadata, never a recognition rule.
    for line in sorted(available, key=lambda row: row.confidence, reverse=True):
        raw_name, quantity = label_quantity(line.text)
        name = catalog.exact(raw_name) or map_title(raw_name)
        if not name or line.confidence < 58 or seen(line):
            continue
        if NOISE.fullmatch(raw_name) and not any(
            catalog.exact(colored.text) == name and abs(colored.y - line.y) <= line.height
            and abs(colored.x - line.x) <= line.height * 2 for colored in colored_lines
        ):
            continue
        tags = set(catalog.tags.get(name, ()))
        if DIVINATION_CARD in tags or ("Unique" in tags and not has_unique_title_plate(image, line)):
            continue
        if tags & STACK_TAGS and name != LENS:
            capacity = DECK_CAPACITY if name == STACKED_DECK else None
            if quantity is None:
                quantity = next((amount for row in nearby_below(lines, line, 4)
                                 if (amount := stack_quantity(row.text, allow_bare=True,
                                                             expected_capacity=capacity)) is not None), None)
            if capacity is not None and quantity is not None and not 0 < quantity <= capacity:
                quantity = None
        elif quantity is None:
            quantity = 1
        if quantity is None or quantity > 0:
            remember(name, line, quantity)
    return recovered, unmatched


def scan_reliquaries(engine, image, catalog, threshold, *, arkhon_vault=False):
    located = locate_headings(engine, image)
    if len(located) == 4:
        results = [read_card(engine, image, located, Card(heading), catalog, threshold, strict=True)
                   for heading in located]
        if all(item is not None and item.quantity > 0 for item, _ in results):
            return [item for item, _ in results], [], 4

    screen_lines = join_title_fragments(engine.scan(image, threshold), catalog)
    headings = reliquary_headers([*screen_lines, *located])
    if len(headings) < 4:
        screen_lines.extend(join_title_fragments(engine.scan(image, 158), catalog))
        headings = reliquary_headers([*screen_lines, *located])
    colored_lines = []
    if len(headings) < 3:
        colored_lines = join_title_fragments(engine.scan(saturated_channels(image), 143), catalog)
        screen_lines.extend(colored_lines)
        headings = reliquary_headers([*screen_lines, *located])
    cards = [Card(heading) for heading in headings]
    items, unmatched, divination_cards = [], [], []
    for card in cards:
        item, label = read_card(engine, image, screen_lines, card, catalog, threshold,
                                divination_cards=divination_cards)
        if item and item.quantity > 0:
            items.append(item)
        elif label:
            unmatched.append(label)
    recovered, unread_titles = items_without_heading(
        screen_lines, cards, catalog, colored_lines, engine=engine, image=image,
        threshold=threshold, arkhon_vault=arkhon_vault, divination_cards=divination_cards,
    )
    items.extend(recovered)
    unmatched.extend(unread_titles)
    return items, list(dict.fromkeys(unmatched)), len(cards) + len(recovered) + len(unread_titles)


class Engine:
    """One native Tesseract engine, used by one OCR worker at a time."""
    def __init__(self, directory, library=None):
        # A single scan worker handles short text lines. OpenMP scheduling dominates these reads.
        os.environ.setdefault("OMP_THREAD_LIMIT", "1")
        directory = Path(directory).resolve()
        native = directory / "native"
        if sys.platform == "win32":
            self.search_path = os.add_dll_directory(str(native))
            library = native / "tesseract50.dll"
        elif library is None:
            bundled = native / "libtesseract.so.5"
            library = bundled if bundled.is_file() else "libtesseract.so.5"
        self.lib = c.CDLL(str(library))
        p, i, s = c.c_void_p, c.c_int, c.c_char_p
        for name, result, args in (
            ("TessBaseAPICreate", p, ()), ("TessBaseAPIDelete", None, (p,)),
            ("TessBaseAPIInit3", i, (p, s, s)), ("TessBaseAPISetPageSegMode", None, (p, i)),
            ("TessBaseAPISetVariable", i, (p, s, s)),
            ("TessBaseAPISetImage", None, (p, p, i, i, i, i)),
            ("TessBaseAPISetSourceResolution", None, (p, i)),
            ("TessBaseAPIGetTsvText", p, (p, i)), ("TessDeleteText", None, (p,)),
        ):
            function = getattr(self.lib, name)
            function.restype, function.argtypes = result, args
        self.api = self.lib.TessBaseAPICreate()
        if not self.api:
            raise RuntimeError("Could not allocate Tesseract.")
        # Relative path keeps Unicode characters in the ZIP destination out of the C API.
        original = Path.cwd()
        try:
            os.chdir(directory)
            if self.lib.TessBaseAPIInit3(self.api, b"tessdata", b"eng"):
                raise RuntimeError("Tesseract could not load bundled English language data.")
            # The input below is already dark text on a light background.
            self.lib.TessBaseAPISetVariable(self.api, b"tessedit_do_invert", b"0")
        except Exception:
            self.close()
            raise
        finally:
            os.chdir(original)
        self.panel_locator = make_panel_locator()
        self.crop_cache = OrderedDict()
        self.pixel_buffer = None

    def close(self):
        if self.api:
            self.lib.TessBaseAPIDelete(self.api)
            self.api = None

    def scan(self, image, threshold, mode=11, whitelist=None):
        key = None
        if (mode in (6, 7) or image.mode == "L") and image.width * image.height <= 400_000:
            digest = blake2b(image.tobytes(), digest_size=16).digest()
            key = image.mode, image.size, digest, threshold, mode, whitelist
            if key in self.crop_cache:
                self.crop_cache.move_to_end(key)
                return list(self.crop_cache[key])
        lines = self.recognize(image, threshold, mode, whitelist)
        if key is not None:
            self.crop_cache[key] = tuple(lines)
            if len(self.crop_cache) > 160:
                self.crop_cache.popitem(last=False)
        return lines

    def recognize(self, image, threshold, mode, whitelist):
        image = ImageOps.autocontrast(ImageOps.grayscale(image))
        if threshold:
            image = image.point(lambda value: 0 if value >= threshold else 255)
        else:
            image = ImageOps.invert(image)
        width = max(image.size)
        if mode in (6, 7):
            scale = 2
        else:
            scale = 2 if width <= 1250 else 1.5 if width <= 1750 else 1
        if scale != 1:
            image = image.resize((round(image.width * scale), round(image.height * scale)), Image.Resampling.LANCZOS)
        raw = image.tobytes()
        if self.pixel_buffer is None or len(self.pixel_buffer) < len(raw):
            self.pixel_buffer = c.create_string_buffer(len(raw))
        c.memmove(self.pixel_buffer, raw, len(raw))
        self.lib.TessBaseAPISetPageSegMode(self.api, mode)
        self.lib.TessBaseAPISetImage(self.api, c.cast(self.pixel_buffer, c.c_void_p),
                                     image.width, image.height, 1, image.width)
        self.lib.TessBaseAPISetSourceResolution(self.api, 160)
        text = None
        if whitelist:
            self.lib.TessBaseAPISetVariable(self.api, b"tessedit_char_whitelist", whitelist.encode("ascii"))
        try:
            text = self.lib.TessBaseAPIGetTsvText(self.api, 0)
            if not text:
                return []
            lines = tsv_lines(c.string_at(text).decode("utf-8", errors="replace"))
            return [Line(line.text, round(line.x / scale), round(line.y / scale), max(1, round(line.height / scale)),
                         line.confidence, max(1, round(line.width / scale))) for line in lines]
        finally:
            if text:
                self.lib.TessDeleteText(text)
            if whitelist:
                self.lib.TessBaseAPISetVariable(self.api, b"tessedit_char_whitelist", b"")
