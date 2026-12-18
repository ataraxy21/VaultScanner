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
WINRT_MODULES = (
    "_winrt", "_winrt_windows_foundation", "_winrt_windows_graphics",
    "_winrt_windows_graphics_capture", "_winrt_windows_graphics_capture_interop",
    "_winrt_windows_graphics_directx", "_winrt_windows_graphics_directx_direct3d11",
    "_winrt_windows_graphics_directx_direct3d11_interop", "_winrt_windows_graphics_imaging",
    "_winrt_windows_storage_streams",
)
FALLBACK_CAPTURE = ("windows_capture/windows_capture.pyd", "windows_capture-2.0.1.dist-info/METADATA",
                    "windows_capture-2.0.1.dist-info/licenses/LICENCE")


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
    platform = "win_amd64" if arch == "x64" else "win32"
    capture = [f"winrt/{module}.cp313-{platform}.pyd" for module in WINRT_MODULES]
    capture.append("typing_extensions.py")
    if arch == "x64":
        capture.extend(FALLBACK_CAPTURE)
    capture = tuple(str(Path(*SITE_PACKAGES) / path) for path in capture)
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
