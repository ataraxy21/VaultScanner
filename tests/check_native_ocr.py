"""Run the native OCR engine against synthetic vault screenshots."""
from concurrent.futures import Future
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from desktop import capture_game
from ledger import Reward, merge_scan
from ocr import Catalog, Engine, Line, divination_badge, divination_badges, read_panels, scan_reliquaries

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def main():
    assets = Path(os.environ.get("VAULT_SCANNER_OCR_ASSETS", ROOT))
    library = None if sys.platform == "win32" else os.environ.get(
        "VAULT_SCANNER_TESSERACT_LIBRARY", "libtesseract.so.5"
    )
    catalog = Catalog(
        json.loads((ROOT / "items.json").read_text(encoding="utf-8")),
        json.loads((ROOT / "unique-bases.json").read_text(encoding="utf-8")),
        json.loads((ROOT / "divination-stacks.json").read_text(encoding="utf-8")),
    )
    cases = {
        "card-fixture.png": {"Stacked Deck": 20, "Nycta's Lantern": 1},
        "orange-fixture.png": {"Emberwake": 1, "Umbilicus Immortalis": 1, "Nycta's Lantern": 1},
        "divination-fixture.png": {"The Dreamer": 1, "The Doctor": 2},
    }

    with patch("ocr.os.process_cpu_count", return_value=4, create=True):
        engine = Engine(assets, library, parallel_fallback=True)
    try:
        crop = Image.new("L", (90, 32), 23)
        expected = [Line("Cached crop")]
        background_engine = next(iter(engine.auxiliary))
        with patch.object(engine, "recognize", return_value=expected):
            assert engine.scan(crop, 0, mode=7) == expected
        with patch.object(background_engine, "recognize", return_value=[]) as recognize:
            job = engine.start_ocr_job(Engine.scan, crop, 0, 7)
            assert job.result(timeout=2) == expected
            recognize.assert_not_called()
            job = engine.start_ocr_job(Engine.scan, crop, 153, 7)
            assert job.result(timeout=2) == []
            recognize.assert_called_once_with(crop, 153, 7, None)

        for filename, expected in cases.items():
            with Image.open(FIXTURES / filename) as image:
                items, unmatched, cards = scan_reliquaries(engine, image, catalog, threshold=0)
            assert {item.name: item.quantity for item in items} == expected, items
            assert not unmatched and cards == len(items) == len(expected), (unmatched, cards)
        with Image.open(FIXTURES / "card-fixture.png") as image:
            failed_read = Future()
            failed_read.set_exception(RuntimeError("Auxiliary OCR failed"))
            with patch.object(engine, "start_ocr_job", return_value=failed_read) as background:
                items, unmatched, cards = scan_reliquaries(engine, image, catalog, threshold=0)
            assert background.called
            assert {item.name: item.quantity for item in items} == cases["card-fixture.png"]
            assert not unmatched and cards == 2
        with Image.open(FIXTURES / "clipped-stack-fixture.png") as image:
            map_only = image.copy()
            ImageDraw.Draw(map_only).rectangle((420, 0, 665, 83), fill="#221d18")
            with patch.object(engine, "scan", wraps=engine.scan) as scan:
                assert scan_reliquaries(engine, map_only, catalog, 0) == ([Reward("Shaper Guardian Map", 1)], [], 1)
                assert scan.call_args_list and all(call.args[0].size != image.size for call in scan.call_args_list)
            with patch.object(engine, "scan", wraps=engine.scan) as scan:
                assert scan_reliquaries(engine, image, catalog, 0) == (
                    [Reward("Shaper Guardian Map", 1), Reward("Bestiary Thread", 20)], [], 2,
                )
                assert any(call.args[0].size == image.size for call in scan.call_args_list)
            verified = engine.panel_locator.confirmed.copy()
            assert len(verified) == 1
            with (
                patch.object(engine.panel_locator, "candidates", return_value=verified),
                patch("ocr.verify_header_strips") as header_ocr,
                patch.object(engine, "scan", wraps=engine.scan) as scan,
            ):
                assert scan_reliquaries(engine, image, catalog, 0) == (
                    [Reward("Shaper Guardian Map", 1), Reward("Bestiary Thread", 20)], [], 2,
                )
                header_ocr.assert_not_called()
                assert any(call.args[0].size == image.size for call in scan.call_args_list)
        with Image.open(FIXTURES / "divination-fixture.png") as image:
            clipped = image.crop((140, 110, 563, 720))
            items, unmatched, cards = scan_reliquaries(engine, clipped, catalog, threshold=0)
        assert [(item.name, item.quantity) for item in items] == [("The Dreamer", 1)], items
        assert not unmatched and cards == 1, (unmatched, cards)

        assert divination_badge("I/4", 4) == (1, 4)
        assert divination_badge("12/20", 4) is None
        assert divination_badge("/4", 4) is None
        fragments = [Line("2", 16, 10, 15, 90, 8), Line("/", 27, 9, 15, 90, 5),
                     Line("4", 35, 10, 15, 91, 8)]
        assert [badge for _, badge in divination_badges(fragments, 4)] == [(2, 4)]
        with Image.open(FIXTURES / "divination-parchment-fixture.png") as parchment:
            frames = (
                (parchment, {"The Blessing of Moosh": 1, "Stacked Deck": 12}),
                (parchment.crop((1232, 303, 1579, 780)), {"The Blessing of Moosh": 1}),
            )
            for frame, expected in frames:
                items, unmatched, cards = scan_reliquaries(engine, frame, catalog, 0)
                assert {item.name: item.quantity for item in items} == expected, items
                assert not unmatched and cards == len(items) == len(expected), (unmatched, cards)
            items, unmatched, cards = scan_reliquaries(
                engine, parchment.crop((1250, 248, 1570, 513)), catalog, 0,
            )
            assert (items, unmatched, cards) == ([], ["The Blessing of Moosh · stack size unreadable"], 1)

        with (
            Image.open(FIXTURES / "orange-fixture.png") as unique,
            Image.open(FIXTURES / "divination-reward-text-fixture.png") as divination,
        ):
            emberwake = unique.crop((1140, 0, 1720, 426))
            first = Image.new("RGB", (1100, 750), "#221d18")
            first.paste(emberwake, (0, 0))
            first.paste(divination, (630, 0))
            visit = {"items": {}, "scans": 0}
            for frame, expected in (
                (first, [Reward("Emberwake", 1), Reward("The Dreamer", 1)]),
                (divination, [Reward("The Dreamer", 1)]),
                (divination.crop((0, 110, 443, 733)), [Reward("The Dreamer", 1)]),
                (divination.crop((0, 380, 443, 733)), []),
            ):
                items, unmatched, cards = scan_reliquaries(engine, frame, catalog, 0)
                assert sorted(items, key=lambda item: item.name) == expected, items
                assert not unmatched and cards == len(expected), (unmatched, cards)
                merge_scan(visit, items, unmatched)
            assert sorted((item["name"], item["quantity"]) for item in visit["items"]) == [
                ("Emberwake", 1), ("The Dreamer", 1), ("The Dreamer", 1), ("The Dreamer", 1),
            ]

            # Two visible copies are two different reliquaries, even when the titles match.
            two_uniques = Image.new("RGB", (1210, 426), "#221d18")
            two_uniques.paste(emberwake, (0, 0))
            two_uniques.paste(emberwake, (630, 0))
            assert scan_reliquaries(engine, two_uniques, catalog, 0) == ([Reward("Emberwake", 1)] * 2, [], 2)

            title_only = unique.crop((1140, 98, 1720, 136))
            ImageDraw.Draw(title_only).line((28, 6, 550, 6), fill="#8d5136", width=2)
            assert scan_reliquaries(engine, title_only, catalog, 0) == ([Reward("Emberwake", 1)], [], 1)

        gem_scene = Image.new("RGB", (2304, 800), "#1d1716")
        with Image.open(FIXTURES / "gem-quality-fixture.png") as gem:
            clipped = gem.crop((90, 0, 800, 400))
            for position in ((5, 10), (757, 52), (1492, 375)):
                gem_scene.paste(clipped, position)
        gems, unmatched, cards = scan_reliquaries(engine, gem_scene, catalog, threshold=0)
        assert gems == [Reward("Arcane Link", 1, gem_level=20, gem_quality=20)] * 3, gems
        assert not unmatched and cards == 3, (unmatched, cards)

        with Image.open(FIXTURES / "gem-corruption-fixture.png") as scene:
            corrupted = Reward("Arcane Link", 1, gem_level=20, gem_quality=20, gem_corrupted=True)
            uncorrupted = Reward("Arcane Link", 1, gem_level=20, gem_quality=20, gem_corrupted=False)
            unknown = Reward("Arcane Link", 1, gem_level=20, gem_quality=20)
            for frame, expected in (
                (scene, [corrupted, uncorrupted]),
                (scene.crop((0, 0, 710, 492)), [corrupted]),
                (scene.crop((770, 86, 1480, 568)), [uncorrupted]),
                (scene.crop((770, 0, 1480, 452)), [unknown]),
            ):
                gems, unmatched, cards = scan_reliquaries(engine, frame, catalog, threshold=0)
                assert gems == expected, gems
                assert not unmatched and cards == len(expected), (unmatched, cards)

        for filename, quality in (("exceptional-support-fixture.png", None),
                                  ("exceptional-support-quality-fixture.png", 20)):
            with Image.open(FIXTURES / filename) as scene:
                details = {}
                assert scan_reliquaries(engine, scene, catalog, 0, scan_info=details) == (
                    [Reward("Greater Spell Cascade Support", 1, gem_level=1, gem_quality=quality,
                            gem_corrupted=False)], [], 1,
                )
                assert details["path"] == "Panel crops"
        with Image.open(FIXTURES / "exceptional-support-clipped-stack-fixture.png") as scene:
            details = {}
            with patch("ocr.read_panels", wraps=read_panels) as panels:
                assert scan_reliquaries(engine, scene, catalog, 0, scan_info=details) == (
                    [Reward("Greater Spell Cascade Support", 1, gem_level=1, gem_corrupted=False),
                     Reward("Bestiary Thread", 20)], [], 2,
                )
                assert panels.called and all(not call.kwargs.get("partial") for call in panels.call_args_list)
            assert details["path"] == "Full frame"

        with Image.open(FIXTURES / "map-types-fixture.png") as maps:
            for bounds, expected in (
                ((0, 0, 1320, 760), {"Nightmare Map", "Conqueror Map (Baran)",
                                     "Elder Guardian Map (The Purifier)", "Shaper Guardian Map"}),
                ((0, 780, 1320, 1142), {"Cortex", "Augmented Distant Memory"}),
                ((0, 464, 650, 750), {"Elder Guardian Map (The Purifier)"}),
                ((0, 854, 650, 1142), {"Cortex"}),
            ):
                items, unmatched, cards = scan_reliquaries(engine, maps.crop(bounds), catalog, 0, arkhon_vault=True)
                assert {item.name for item in items if item.quantity == 1} == expected, items
                assert not unmatched and cards == len(expected), (unmatched, cards)

        with Image.open(FIXTURES / "citadel-map-fixture.png") as citadel:
            for frame in (citadel, citadel.crop((5, 115, 645, 420))):
                assert scan_reliquaries(engine, frame, catalog, 0) == (
                    [Reward("Conqueror Map (Al-Hezmin)", 1)], [], 1,
                )

        with Image.open(FIXTURES / "window-scan-fixture.png") as window:
            frames = iter((window.crop((0, 0, 562, 426)), window.crop((565, 0, 1700, 426))))
            control = Mock()

            def window_session(on_frame, _closed, *, window_hwnd, cursor_capture):
                assert window_hwnd == 123 and cursor_capture is False

                def start():
                    frame = next(frames)
                    data = frame.convert("RGBA").tobytes("raw", "BGRA")
                    mapped = SimpleNamespace(bytes_per_row=frame.width * 4, buffer_view=lambda: memoryview(data))
                    on_frame(mapped, len(data), frame.width, frame.height, [False], 0)
                    return control

                return SimpleNamespace(start_free_threaded=start)

            with (
                patch("desktop.game_window", return_value=123),
                patch("desktop.IS_32BIT", False),
                patch("desktop.native_capture_module", return_value=SimpleNamespace(NativeWindowsCapture=window_session)),
                patch("PIL.ImageGrab.grab", side_effect=AssertionError("OCR must not capture the desktop")),
            ):
                visit = {"items": {}, "scans": 0}
                for expected in (
                    {"Fury Valve": 1},
                    {"Kaom's Spirit": 1, "Facetor's Lens": 1},
                ):
                    items, unmatched, cards = scan_reliquaries(engine, capture_game(), catalog, 0)
                    assert {item.name: item.quantity for item in items} == expected, items
                    assert not unmatched and cards == len(items) == len(expected), (unmatched, cards)
                    merge_scan(visit, items, unmatched)
                assert {item["name"]: item["quantity"] for item in visit["items"]} == {
                    "Fury Valve": 1, "Kaom's Spirit": 1, "Facetor's Lens": 1,
                }
                assert control.stop.call_count == 2

        scene = Image.new("RGB", (2560, 1440), "#221d18")
        with Image.open(FIXTURES / "divination-fixture.png") as divination:
            scene.paste(divination, (0, 0))
        with Image.open(FIXTURES / "card-fixture.png") as normal:
            scene.paste(normal.crop((365, 0, 1655, 1152)), (1210, 0))
        expected = {"The Dreamer": 1, "The Doctor": 2, "Stacked Deck": 20, "Nycta's Lantern": 1}
        visit = {"items": {}, "scans": 0}
        for _ in range(2):
            with patch.object(engine, "scan", wraps=engine.scan) as scan:
                items, unmatched, cards = scan_reliquaries(engine, scene, catalog, threshold=0)
                assert scan.call_args_list and all(call.args[0].size != scene.size for call in scan.call_args_list)
            assert {item.name: item.quantity for item in items} == expected, items
            assert not unmatched and cards == 4, (unmatched, cards)
            merge_scan(visit, items, unmatched)
        assert len({item["id"] for item in visit["items"]}) == 8
        for start in (0, 4):
            assert {item["name"]: item["quantity"] for item in visit["items"][start:start + 4]} == expected
    finally:
        engine.close()
    print("Passed native OCR on vault screenshots, map types, clipped cards, gem details, and repeated scans.")


if __name__ == "__main__":
    main()
