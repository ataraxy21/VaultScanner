"""Package the Windows runtime for offline use, omitting unused wheel extras."""
import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


SITE_PACKAGES = ("runtime", "Lib", "site-packages")
BUILD_FOLDERS = {"Scripts", "include", "libs"}
REQUIRED_FILES = (
    "VaultScanner.exe",
    "runtime/pythonw.exe",
    "runtime/python313.dll",
    "runtime/DLLs/_tkinter.pyd",
    "runtime/Lib/site-packages/PIL/ImageChops.py",
    "native/tesseract50.dll",
    "native/leptonica-1.82.0.dll",
    "tessdata/eng.traineddata",
    "items.json",
    "divination-stacks.json",
    "unique-bases.json",
    "vault.ico",
)
CAPTURE_FILES = {
    "x64": ("windows_capture/windows_capture.pyd", "windows_capture-2.0.1.dist-info/METADATA",
            "windows_capture-2.0.1.dist-info/licenses/LICENCE"),
    "x86": ("winrt/_winrt.cp313-win32.pyd", "winrt/_winrt_windows_graphics_capture.cp313-win32.pyd",
            "winrt/_winrt_windows_graphics_capture_interop.cp313-win32.pyd",
            "winrt/_winrt_windows_graphics_imaging.cp313-win32.pyd"),
}


def keep(path):
    parts = path.parts
    if "__pycache__" in parts or path.suffix.lower() in {".bat", ".cmd", ".pyc", ".pyo", ".whl"}:
        return False
    if parts[0] != "runtime":
        return parts[0] != "exports"
    if len(parts) > 1 and (parts[1] in BUILD_FOLDERS or path.suffix.lower() == ".pyi"):
        return False
    if parts[:3] != SITE_PACKAGES or len(parts) < 4:
        return True

    package = parts[3]
    if package in {"pip", "bin", "cv2", "numpy", "numpy.libs"} or package.startswith(("pip-", "numpy-", "opencv_python")):
        return False
    if package == "PIL":
        return not (path.name.startswith("_avif.") and path.suffix.lower() == ".pyd")
    return True


def package(bundle, output, *, arch="x64"):
    bundle, output = bundle.resolve(), output.resolve()
    if output.is_relative_to(bundle):
        raise ValueError("Choose a ZIP destination outside the bundle folder.")
    capture = tuple(str(Path(*SITE_PACKAGES) / path) for path in CAPTURE_FILES[arch])
    for name in (*REQUIRED_FILES, *capture):
        if not (bundle / name).is_file():
            raise FileNotFoundError(f"Portable bundle is missing {name}")

    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w", ZIP_DEFLATED, compresslevel=9, strict_timestamps=False) as archive:
        for file in sorted(bundle.rglob("*")):
            relative = file.relative_to(bundle)
            if file.is_file() and keep(relative):
                archive.write(file, Path("VaultScanner") / relative)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--arch", choices=("x64", "x86"), default="x64")
    args = parser.parse_args()
    package(args.bundle, args.output, arch=args.arch)
