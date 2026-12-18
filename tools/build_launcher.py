"""Build the native Windows launcher and append the Vault Scanner Python app."""
import argparse
import io
import os
from pathlib import Path
from shutil import copyfile
import struct
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

ENTRY = """import logging
import sys

if __name__ == "__main__":
    if sys.stderr is not None:
        logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
        logging.info("Importing the Vault Scanner application")

    from app import main

    main()
"""


def executable_stub(launcher_path, icon_path):
    import lief

    binary = lief.PE.parse(str(launcher_path))
    ico = icon_path.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", ico)
    if reserved or kind != 1 or not count:
        raise ValueError("Expected a Windows .ico file.")

    resources = binary.resources
    if resources is None:
        binary.set_resources(lief.PE.ResourceDirectory())
        resources = binary.resources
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


def build(source, destination, *, arch="x64", go="go"):
    with io.BytesIO() as data:
        with ZipFile(data, "w", ZIP_DEFLATED) as archive:
            archive.writestr("__main__.py", ENTRY)
            for name in ("app.py", "desktop.py", "ledger.py", "linux_desktop.py", "map_rewards.py",
                         "ocr.py", "panels.py", "prices.py", "win32_capture.py"):
                archive.write(source / name, name)
        payload = data.getvalue()
    with TemporaryDirectory(dir=destination.parent) as work:
        executable = Path(work) / "launcher.exe"
        subprocess.run(
            [go, "build", "-trimpath", "-ldflags=-H windowsgui -s -w", "-o", str(executable),
             str(Path(__file__).with_name("windows_launcher.go"))],
            check=True,
            env={**os.environ, "GOOS": "windows", "GOARCH": {"x64": "amd64", "x86": "386"}[arch],
                 "CGO_ENABLED": "0"},
        )
        launcher = executable_stub(executable, destination.parent / "vault.ico")
    destination.write_bytes(launcher + payload)
    goroot = Path(subprocess.check_output([go, "env", "GOROOT"], text=True).strip())
    for name in ("LICENSE", "PATENTS"):
        copyfile(goroot / name, destination.parent / f"go-{name}.txt")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--arch", choices=("x64", "x86"), default="x64")
    parser.add_argument("--go", default="go")
    args = parser.parse_args()
    build(args.source, args.destination, arch=args.arch, go=args.go)
