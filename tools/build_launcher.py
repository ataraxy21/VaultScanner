"""Assemble the Vault Scanner GUI launcher using pip's vendored distlib."""
import argparse
import io
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from pip._vendor import distlib

ENTRY = """import ctypes
import traceback

from app import main

if __name__ == "__main__":
    try:
        main()
    except Exception:
        ctypes.windll.user32.MessageBoxW(None, traceback.format_exc(), "Vault Scanner startup error", 0x10)
        raise
"""


def executable_stub(launcher_path, icon_path):
    import lief

    binary = lief.PE.parse(str(launcher_path))
    ico = icon_path.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", ico)
    if reserved or kind != 1 or not count:
        raise ValueError("Expected a Windows .ico file.")

    resources = binary.resources
    resources.delete_child(3)
    resources.delete_child(14)
    icons = resources.add_child(lief.PE.ResourceDirectory(3))
    groups = resources.add_child(lief.PE.ResourceDirectory(14))
    group = bytearray(ico[:6])

    def add_resource(directory, identifier, content):
        entry = directory.add_child(lief.PE.ResourceDirectory(identifier))
        entry.add_child(lief.PE.ResourceData(list(content)))

    for index in range(count):
        raw = ico[6 + index * 16:22 + index * 16]
        size, offset = struct.unpack_from("<II", raw, 8)
        identifier = index + 1
        add_resource(icons, identifier, ico[offset:offset + size])
        group.extend(raw[:12] + struct.pack("<H", identifier))
    add_resource(groups, 101, group)

    with TemporaryDirectory() as work:
        temp = Path(work) / "launcher.exe"
        binary.write(temp)
        return temp.read_bytes()


def build(source, destination, *, arch="x64"):
    distlib_dir = Path(distlib.__file__).parent
    with io.BytesIO() as data:
        with ZipFile(data, "w", ZIP_DEFLATED) as archive:
            archive.writestr("__main__.py", ENTRY)
            for name in ("app.py", "desktop.py", "ledger.py", "linux_desktop.py", "map_rewards.py",
                         "ocr.py", "panels.py", "prices.py", "win32_capture.py"):
                archive.write(source / name, name)
        payload = data.getvalue()
    launcher = executable_stub(distlib_dir / {"x64": "w64.exe", "x86": "w32.exe"}[arch],
                               destination.parent / "vault.ico")
    shebang = b"#!<launcher_dir>\\runtime\\pythonw.exe -I -B\n"
    destination.write_bytes(launcher + shebang + payload)
    (destination.parent / "distlib-LICENSE.txt").write_bytes((distlib_dir / "LICENSE.txt").read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--arch", choices=("x64", "x86"), default="x64")
    args = parser.parse_args()
    build(args.source, args.destination, arch=args.arch)
