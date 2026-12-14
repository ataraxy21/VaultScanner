"""Draw the Vault Scanner emblem and render it at Windows icon sizes."""
import argparse
from pathlib import Path
from PIL import Image, ImageDraw

def make_icon(path):
    scale = 4
    image = Image.new("RGBA", (256 * scale, 256 * scale))
    draw = ImageDraw.Draw(image)

    def xy(values):
        return tuple(v * scale for v in values)

    def rounded(bbox, r, color, outline=None, width=1):
        draw.rounded_rectangle(xy(bbox), r * scale, color, outline, width * scale)

    def polygon(vertices, color):
        draw.polygon([xy(point) for point in vertices], fill=color)

    def ellipse(bbox, color):
        draw.ellipse(xy(bbox), fill=color)

    rounded((8, 10, 248, 250), 49, "#0b1118")
    rounded((8, 6, 248, 242), 49, "#1c2730", "#4b5c62", 4)
    rounded((19, 17, 237, 231), 38, "#17202a", "#293842", 2)
    gold = "#edc480"
    polygon([(48, 196), (48, 105), (59, 76), (82, 50), (128, 24),
             (174, 50), (197, 76), (208, 105), (208, 196)], "#795236")
    polygon([(48, 188), (48, 104), (60, 75), (84, 48), (128, 24),
             (172, 48), (196, 75), (208, 104), (208, 188)], gold)
    polygon([(66, 192), (66, 108), (75, 86), (97, 63), (128, 46),
             (159, 63), (181, 86), (190, 108), (190, 192)], "#10171e")
    polygon([(73, 192), (73, 111), (82, 90), (104, 68), (128, 55),
             (152, 68), (174, 90), (183, 111), (183, 192)], "#304047")
    polygon([(128, 55), (152, 68), (174, 90), (183, 111), (183, 192),
             (128, 192)], "#223039")
    rounded((121, 82, 135, 164), 4, gold)
    rounded((98, 103, 158, 118), 4, gold)
    ellipse((151, 145, 163, 157), "#d8a85f")
    polygon([(39, 183), (217, 183), (217, 196), (39, 196)], "#e2ad62")
    polygon([(30, 197), (226, 197), (226, 211), (30, 211)], "#8d6040")
    polygon([(30, 197), (226, 197), (226, 204), (30, 204)], gold)
    icon = image.resize((256, 256), Image.Resampling.LANCZOS)
    icon.save(path, format="ICO", sizes=[(i,i) for i in (16,20,24,32,40,48,64,128,256)])
    return icon

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("icon", type=Path)
    parser.add_argument("--preview", type=Path)
    args = parser.parse_args()
    icon = make_icon(args.icon)
    if args.preview:
        icon.save(args.preview)
