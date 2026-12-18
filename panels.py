"""Use the reliquary's bright header text on a dark plaque to locate OCR crops."""
from collections import OrderedDict
from dataclasses import dataclass
import re

from PIL import Image, ImageChops, ImageOps


BRIGHT = [0] * 108 + [255] * 148
CONTRAST = [0] * 34 + [255] * 222
PALE = [255] * 28 + [0] * 228
INK_RUN = re.compile(rb"\xff+")


@dataclass(frozen=True)
class HeaderCrop:
    left: int
    top: int
    right: int
    bottom: int
    score: float

    @property
    def box(self):
        return self.left, self.top, self.right, self.bottom

    def overlaps(self, other):
        center = (self.left + self.right) / 2
        other_center = (other.left + other.right) / 2
        y = (self.top + self.bottom) / 2
        other_y = (other.top + other.bottom) / 2
        return (
            abs(y - other_y) <= min(self.bottom - self.top, other.bottom - other.top) * 0.6
            and abs(center - other_center) <= min(self.right - self.left, other.right - other.left) * 0.25
        )


@dataclass(slots=True)
class Region:
    left: int
    top: int
    right: int
    bottom: int
    parent: "Region | None" = None

    def root(self):
        while self.parent is not None:
            if self.parent.parent is not None:
                self.parent = self.parent.parent
            self = self.parent
        return self

    def include(self, left, top, right, bottom):
        self.left = min(self.left, left)
        self.top = min(self.top, top)
        self.right = max(self.right, right)
        self.bottom = max(self.bottom, bottom)


def connected_boxes(mask, bridge):
    """Join glyphs across a small horizontal gap and return their connected bounds."""
    data = mask.tobytes()
    width, height = mask.size
    regions, previous = [], []
    for y in range(height):
        offset = y * width
        spans = []
        for pixels in INK_RUN.finditer(data, offset, offset + width):
            left = max(0, pixels.start() - offset - bridge)
            right = min(width, pixels.end() - offset + bridge)
            if spans and left <= spans[-1][1]:
                spans[-1] = spans[-1][0], right
            else:
                spans.append((left, right))

        current = []
        first = 0
        for left, right in spans:
            while first < len(previous) and previous[first][1] < left:
                first += 1
            region = None
            index = first
            while index < len(previous) and previous[index][0] <= right:
                other = previous[index][2].root()
                if region is None:
                    region = other
                elif region is not other:
                    region.include(other.left, other.top, other.right, other.bottom)
                    other.parent = region
                index += 1
            if region is None:
                region = Region(left, y, right, y + 1)
                regions.append(region)
            else:
                region.include(left, y, right, y + 1)
            current.append((left, right, region))
        previous = current
    for region in regions:
        if region.parent is None:
            yield region.left, region.top, region.right, region.bottom


def extrema_filter(image, select, border):
    """Apply a 5 by 5 min or max filter using two separable passes."""
    filtered = ImageOps.expand(image, border=2, fill=border)
    for dx, dy in ((1, 0), (0, 1)):
        pairs = select(filtered, ImageChops.offset(filtered, dx, dy))
        groups = select(pairs, ImageChops.offset(pairs, 2 * dx, 2 * dy))
        filtered = select(ImageChops.offset(groups, -2 * dx, -2 * dy),
                          ImageChops.offset(filtered, 2 * dx, 2 * dy))
    return filtered.crop((2, 2, image.width + 2, image.height + 2))


@dataclass(frozen=True)
class PanelFrame:
    image: Image.Image
    channels: tuple[Image.Image, ...]
    ratio: float


def panel_frame(image):
    ratio = min(1, 1500 / max(image.size))
    size = max(1, round(image.width * ratio)), max(1, round(image.height * ratio))
    frame = image if image.mode == "RGB" else image.convert("RGB")
    if frame.size != size:
        frame = frame.resize(size, Image.Resampling.BOX)
    return PanelFrame(frame, frame.split(), ratio)


class PanelLocator:
    def __init__(self):
        self.size = None
        self.confirmed = []
        self.header_reads = OrderedDict()

    def candidates(self, image, view=None):
        view = view if view is not None else panel_frame(image)
        frame = view.image
        if self.size != image.size:
            self.size = image.size
            self.confirmed = []
            self.bridge = max(9, round(min(frame.size) * 0.014)) // 2

        gray = frame.convert("L")
        red, green, blue = view.channels
        background = extrema_filter(gray, ImageChops.darker, 255)
        background = extrema_filter(background, ImageChops.lighter, 0)
        contrast = ImageChops.subtract(gray, background)
        warm = ImageChops.subtract(red, ImageChops.darker(green, blue))
        ink = ImageChops.darker(gray.point(BRIGHT), contrast.point(CONTRAST))
        ink = ImageChops.darker(ink, warm.point(PALE))
        scale_x = image.width / frame.width
        scale_y = image.height / frame.height
        found = []
        for box in connected_boxes(ink, self.bridge):
            x, y, right, bottom = box
            w, h = right - x, bottom - y
            if not (6 <= h <= 34 and 6.5 <= w / h <= 23 and w >= 42):
                continue
            area = w * h
            histogram = gray.crop(box).histogram()
            darkness = sum(level * count for level, count in enumerate(histogram)) / area
            density = ink.crop(box).histogram()[255] / area
            if darkness > 130 or not 0.08 <= density <= 0.67 or sum(histogram[:45]) < area / 4:
                continue
            score = 1 - abs(w / h - 13) / 13 + (130 - darkness) / 130
            found.append(HeaderCrop(
                max(0, round((x - h * 0.25) * scale_x)), max(0, round((y - h * 0.42) * scale_y)),
                min(image.width, round((x + w + h * 0.25) * scale_x)),
                min(image.height, round((y + h * 1.42) * scale_y)), score,
            ))
        # Previously verified coordinates are checked against pixels again on this scan.
        ranked = sorted(found, key=lambda proposal: proposal.score, reverse=True)
        selected = [next((crop for crop in ranked if crop.overlaps(previous)), previous)
                    for previous in self.confirmed]
        for crop in ranked:
            if not any(crop.overlaps(other) for other in selected):
                selected.append(crop)
            if len(selected) >= 16:
                break
        return selected

    def remember(self, verified):
        self.confirmed = verified[:4]


def make_panel_locator():
    return PanelLocator()
