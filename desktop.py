"""Find the Path of Exile client and capture only its window on Windows."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import ctypes
from ctypes import wintypes
from functools import lru_cache
from importlib.metadata import distribution
from importlib.util import module_from_spec, spec_from_file_location
import struct
import sys
from threading import Event, Lock, Timer, current_thread
import time

from PIL import Image


GAME_TITLES = {"path of exile", "path of exile (64-bit)"}
DWMWA_CLOAKED = 14
FRAME_TIMEOUT = 2.0
WARM_IDLE = 45.0
WARM_START_TIMEOUT = 0.65
WARM_FRAME_TIMEOUT = 0.25
WARM_RETRY = 6.0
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


def decode_frame(frame, size, width, height):
    stride = int(frame.bytes_per_row)
    if width <= 0 or height <= 0 or stride < width * 4 or size != stride * height:
        raise ValueError("The game returned an invalid capture frame.")
    image = Image.frombytes("RGB", (width, height), frame.buffer_view(), "raw", "BGRX", stride, 1)
    low, high = image.convert("L").getextrema()
    return image if high - low > 12 and high > 24 else None


class ReusableWindowCapture:
    """Keep the PoE window session ready briefly, decoding frames only on request."""
    def __init__(self):
        self.lock = Lock()
        self.session = None
        self.timer = None
        self.retry_after = 0.0

    def read(self, handle):
        with self.lock:
            if time.monotonic() < self.retry_after:
                return None
            if self.session and self.session.handle != handle:
                self._close()
            if self.timer is not None:
                self.timer.cancel()
                self.timer = None
            was_warm = self.session is not None
            if not was_warm:
                from win32_capture import RequestedWindowSession

                self.session = RequestedWindowSession(handle)
            try:
                image = self.session.read(WARM_FRAME_TIMEOUT if was_warm else WARM_START_TIMEOUT)
            except Exception:
                image = None
            if image is None:
                self._close()
                self.retry_after = time.monotonic() + WARM_RETRY
            else:
                self.timer = Timer(WARM_IDLE, self._expire)
                self.timer.daemon = True
                self.timer.start()
            return image

    def _expire(self):
        with self.lock:
            if self.timer is current_thread():
                self._close()

    def _close(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        session, self.session = self.session, None
        if session is not None:
            try:
                session.close()
            except Exception:
                pass  # The native capture may have closed the window already.

    def close(self):
        with self.lock:
            self._close()


def capture_game(analyze=None, *, reuse=None):
    """Decode one fresh game frame and optionally analyze it during capture shutdown."""
    handle = game_window()
    if not handle:
        if reuse is not None:
            reuse.close()
        raise RuntimeError("Open Path of Exile 1 and restore its game window before scanning.")
    if reuse is not None and (image := reuse.read(handle)) is not None:
        return analyze(image) if analyze is not None else image

    if IS_32BIT:
        from win32_capture import capture_game as capture_x86

        image = capture_x86(handle, FRAME_TIMEOUT)
        return analyze(image) if analyze is not None else image

    finished = Event()
    image = error = None

    def on_frame(frame, size, width, height, _stop, _time):
        nonlocal image, error
        if finished.is_set():
            return
        try:
            image = decode_frame(frame, size, width, height)
            if image is not None:
                finished.set()
        except Exception as exc:
            error = exc
            finished.set()

    executor = (ThreadPoolExecutor(max_workers=1, thread_name_prefix="vault-frame-ocr")
                if analyze is not None else nullcontext())
    with executor as worker:
        analysis = None
        try:
            session = native_capture_module().NativeWindowsCapture(on_frame, finished.set, cursor_capture=False,
                                                                  window_hwnd=handle)
            control = session.start_free_threaded()
            try:
                finished.wait(FRAME_TIMEOUT)
                finished.set()
                if worker is not None and image is not None:
                    # Pillow owns the decoded RGB pixels. Windows can release its frame in parallel.
                    analysis = worker.submit(analyze, image)
            finally:
                finished.set()
                control.stop()
        except Exception as exc:
            raise RuntimeError("Windows could not capture the Path of Exile window. Try Windowed Fullscreen.") from exc
        if error is not None:
            raise error
        if image is None:
            raise RuntimeError("Path of Exile did not provide a readable frame. Restore the game window and try again.")
        return analysis.result() if analysis is not None else image
