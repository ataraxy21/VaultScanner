"""Bundle an x64 Linux Python runtime, Tesseract and Vault Scanner into a tarball."""
import argparse
from pathlib import Path
import re
from shutil import copy2, copytree, ignore_patterns
import subprocess
import tarfile
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
APP_FILES = (
    "app.py", "desktop.py", "ledger.py", "linux_desktop.py", "map_rewards.py", "ocr.py",
    "panels.py", "prices.py", "items.json", "unique-bases.json", "divination-stacks.json",
    "vault.ico", "README.md", "SOURCES.md", "SECURITY.md",
)
SYSTEM_LIBRARIES = {
    "libc.so.6", "libm.so.6", "libpthread.so.0", "libdl.so.2", "librt.so.1",
    "libresolv.so.2", "libutil.so.1",
}
LAUNCHER = """#!/bin/sh
set -eu
app_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export LD_LIBRARY_PATH="$app_dir/native${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec "$app_dir/runtime/bin/python3" -E -s -B "$app_dir/app.py" "$@"
"""


def native_dependencies(library):
    result = subprocess.check_output(["ldd", str(library)], text=True)
    if "not found" in result:
        raise RuntimeError(result.strip())
    paths = {library.name: library}
    for soname, path in re.findall(r"^\s*(\S+) => (\S+)", result, re.M):
        if soname not in SYSTEM_LIBRARIES and not soname.startswith("ld-linux"):
            paths[soname] = Path(path)
    return paths


def copy_notice(library, notices):
    result = subprocess.run(["dpkg-query", "-S", str(library.resolve())],
                            text=True, capture_output=True, check=False)
    if not result.stdout:
        raise RuntimeError(f"No Debian package notice found for {library}")
    name = result.stdout.split(": ", 1)[0].split(":")[0]
    notice = Path("/usr/share/doc") / name / "copyright"
    copy2(notice, notices / (name + "-copyright"))


def package(runtime, language, library, output):
    if not (runtime / "bin/python3").is_file() or not language.is_file() or not library.is_file():
        raise FileNotFoundError("The Python runtime, eng.traineddata or Tesseract library could not be found.")
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        bundle = Path(temp) / "VaultScanner"
        native = bundle / "native"
        notices = bundle / "licenses"
        for folder in (native, notices, bundle / "tessdata"):
            folder.mkdir(parents=True, exist_ok=True)
        copytree(runtime, bundle / "runtime", symlinks=True,
                 ignore=ignore_patterns("__pycache__", "*.pyc", "*.a", "pkgconfig", "include", "man"))
        for name in APP_FILES:
            copy2(ROOT / name, bundle / name)
        copy2(language, bundle / "tessdata" / "eng.traineddata")
        for soname, source in native_dependencies(library).items():
            copy2(source, native / soname)
            copy_notice(source, notices)
        launcher = bundle / "vault-scanner"
        launcher.write_text(LAUNCHER, encoding="utf-8")
        launcher.chmod(0o755)
        with tarfile.open(output, "w:gz", compresslevel=6) as archive:
            archive.add(bundle, arcname=bundle.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("language", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--tesseract", type=Path, default=Path("/usr/lib/x86_64-linux-gnu/libtesseract.so.5"))
    args = parser.parse_args()
    package(args.runtime, args.language, args.tesseract, args.output)
