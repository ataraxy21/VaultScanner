"""Find the Path of Exile client and capture only its window on Windows."""
import ctypes
from ctypes import wintypes
from functools import lru_cache
from importlib.metadata import distribution
from importlib.util import module_from_spec, spec_from_file_location
import struct
from threading import Event

from PIL import Image


GAME_TITLES = {"path of exile", "path of exile (64-bit)"}
DWMWA_CLOAKED = 14
FRAME_TIMEOUT = 2.0
IS_32BIT = struct.calcsize("P") == 4


def game_window():
    user = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.GetForegroundWindow.restype = wintypes.HWND
    user.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    user.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.IsWindowVisible.argtypes = user.IsIconic.argtypes = (wintypes.HWND,)
    user.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    dwm_attribute = ctypes.windll.dwmapi.DwmGetWindowAttribute
    dwm_attribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
    title = ctypes.create_unicode_buffer(256)

    def is_game(handle):
        if not handle or not user.IsWindowVisible(handle) or user.IsIconic(handle):
            return False
        if not user.GetWindowTextW(handle, title, len(title)) or title.value.strip().casefold() not in GAME_TITLES:
            return False
        cloaked = wintypes.DWORD()
        if dwm_attribute(handle, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
            return False
        rect = wintypes.RECT()
        return bool(user.GetClientRect(handle, ctypes.byref(rect)) and rect.right > 0 and rect.bottom > 0)

    foreground = user.GetForegroundWindow()
    if is_game(foreground):
        return foreground
    found = None

    @callback_type
    def collect(handle, _data):
        nonlocal found
        if is_game(handle):
            found = handle
            return False
        return True

    user.EnumWindows(collect, 0)
    return found


@lru_cache(maxsize=1)
def native_capture_module():
    # The wheel's convenience wrapper imports OpenCV and NumPy. The native
    # module supplies the mapped frame directly to Pillow.
    binary = distribution("windows-capture").locate_file("windows_capture/windows_capture.pyd")
    spec = spec_from_file_location("windows_capture.windows_capture", binary)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def capture_game():
    handle = game_window()
    if not handle:
        raise RuntimeError("Open Path of Exile 1 and restore its game window before scanning.")
    if IS_32BIT:
        from win32_capture import capture_game as capture_x86

        return capture_x86(handle, FRAME_TIMEOUT)

    finished = Event()
    image = error = None

    def on_frame(frame, size, width, height, _stop, _time):
        nonlocal image, error
        if finished.is_set():
            return
        try:
            stride = int(frame.bytes_per_row)
            if width <= 0 or height <= 0 or stride < width * 4 or size != stride * height:
                raise ValueError("The game returned an invalid capture frame.")
            screen = Image.frombytes("RGB", (width, height), bytes(frame.buffer_view()), "raw", "BGRX", stride, 1)
            low, high = screen.convert("L").getextrema()
            if high - low > 12 and high > 24:
                image = screen
                finished.set()
        except Exception as exc:
            error = exc
            finished.set()

    try:
        session = native_capture_module().NativeWindowsCapture(on_frame, finished.set, cursor_capture=False,
                                                               window_hwnd=handle)
        control = session.start_free_threaded()
        try:
            finished.wait(FRAME_TIMEOUT)
        finally:
            finished.set()
            control.stop()
    except Exception as exc:
        raise RuntimeError("Windows could not capture the Path of Exile window. Try Windowed Fullscreen.") from exc
    if error is not None:
        raise error
    if image is None:
        raise RuntimeError("Path of Exile did not provide a readable frame. Restore the game window and try again.")
    return image
