"""Request-driven Windows Graphics Capture via PyWinRT."""
import asyncio
from concurrent.futures import Future
import ctypes
from ctypes import wintypes
from queue import Queue
from threading import Thread
import time
from uuid import UUID

from PIL import Image


def create_device():
    from winrt.windows.graphics.directx.direct3d11.interop import create_direct3d11_device_from_dxgi_device

    pointer = ctypes.c_void_p
    out = ctypes.POINTER(pointer)
    create = ctypes.WinDLL("d3d11").D3D11CreateDevice
    create.argtypes = (pointer, wintypes.UINT, wintypes.HMODULE, wintypes.UINT, pointer,
                       wintypes.UINT, wintypes.UINT, out, pointer, out)
    create.restype = ctypes.c_long
    device = pointer()
    result = create(None, 1, None, 0x20, None, 0, 7, ctypes.byref(device), None, None)
    if result < 0:
        # WARP is the Windows software driver and still supplies a D3D11 device.
        result = create(None, 5, None, 0x20, None, 0, 7, ctypes.byref(device), None, None)
    if result < 0:
        raise OSError(f"Could not create a Direct3D device (0x{result & 0xFFFFFFFF:08X}).")

    dxgi = pointer()
    iid = ctypes.create_string_buffer(UUID("54ec77fa-1377-44e6-8c32-88fd5f44c84c").bytes_le)

    def method(instance, index, return_type, *arg_types):
        table = ctypes.cast(instance, ctypes.POINTER(ctypes.POINTER(pointer)))[0]
        return ctypes.WINFUNCTYPE(return_type, pointer, *arg_types)(table[index])

    try:
        query = method(device, 0, ctypes.c_long, pointer, out)
        result = query(device, iid, ctypes.byref(dxgi))
        if result < 0:
            raise OSError(f"Could not access DXGI (0x{result & 0xFFFFFFFF:08X}).")
        return create_direct3d11_device_from_dxgi_device(dxgi.value)
    finally:
        if dxgi:
            method(dxgi, 2, wintypes.ULONG)(dxgi)
        method(device, 2, wintypes.ULONG)(device)


class FramePool:
    """Own a GPU capture session on one COM thread."""

    def __init__(self, handle):
        from winrt.windows.graphics.capture import Direct3D11CaptureFramePool
        from winrt.windows.graphics.capture.interop import create_for_window
        from winrt.windows.graphics.directx import DirectXPixelFormat

        item = create_for_window(handle)
        self.device = create_device()
        self.format = DirectXPixelFormat.B8_G8_R8_A8_UINT_NORMALIZED
        self.size = item.size
        self.pool = Direct3D11CaptureFramePool.create_free_threaded(self.device, self.format, 2, self.size)
        self.session = None
        try:
            self.session = self.pool.create_capture_session(item)
            self.session.is_cursor_capture_enabled = False
            self.session.start_capture()
        except BaseException:
            self.close()
            raise

    def close(self):
        try:
            if self.session is not None:
                self.session.close()
        finally:
            self.pool.close()

    async def read(self, earliest, deadline):
        while time.monotonic() < deadline:
            frame = self.pool.try_get_next_frame()
            if frame is None:
                await asyncio.sleep(0.005)
                continue
            try:
                content = frame.content_size
                resized = (content.width, content.height) != (self.size.width, self.size.height)
                # The WinRT TimeSpan is a QPC timestamp, projected to microseconds.
                stamp = frame.system_relative_time
                if not resized and stamp.total_seconds() * 1_000_000_000 >= earliest:
                    image = await decode_surface(frame.surface, deadline)
                    if image is not None:
                        return image
            finally:
                frame.close()
            if resized and content.width > 0 and content.height > 0:
                self.pool.recreate(self.device, self.format, 2, content)
                self.size = content
        return None


async def decode_surface(surface, deadline):
    from winrt.windows.graphics.imaging import BitmapAlphaMode, SoftwareBitmap
    from winrt.windows.storage.streams import Buffer

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    operation = SoftwareBitmap.create_copy_with_alpha_from_surface_async(surface, BitmapAlphaMode.IGNORE)
    bitmap = await asyncio.wait_for(operation, timeout=remaining)
    try:
        width, height = bitmap.pixel_width, bitmap.pixel_height
        buffer = Buffer(width * height * 4)
        buffer.length = buffer.capacity
        bitmap.copy_to_buffer(buffer)
        image = Image.frombytes("RGB", (width, height), memoryview(buffer), "raw", "BGRX")
        low, high = image.convert("L").getextrema()
        return image if high - low > 12 and high > 24 else None
    finally:
        bitmap.close()


class RequestedWindowSession:
    """Keep the PoE window pool warm and read GPU pixels only for a scan request."""

    def __init__(self, handle):
        self.handle = handle
        self.requests = Queue()
        self.thread = Thread(target=self.run, name="vault-window-capture", daemon=True)
        self.thread.start()

    def read(self, timeout):
        result = Future()
        self.requests.put((time.perf_counter_ns(), time.monotonic() + timeout, result))
        try:
            return result.result(timeout)
        except TimeoutError:
            result.cancel()
            return None

    def run(self):
        request = self.requests.get()
        if request is None:
            return
        try:
            from winrt.runtime import ApartmentType, init_apartment, uninit_apartment

            init_apartment(ApartmentType.MULTI_THREADED)
            try:
                with asyncio.Runner() as loop:
                    pool = FramePool(self.handle)
                    try:
                        while request is not None:
                            earliest, deadline, result = request
                            if result.set_running_or_notify_cancel():
                                result.set_result(loop.run(pool.read(earliest, deadline)))
                            request = self.requests.get()
                    finally:
                        pool.close()
            finally:
                uninit_apartment()
        except Exception as error:
            if request is not None:
                result = request[2]
                if result.running() or (not result.done() and result.set_running_or_notify_cancel()):
                    result.set_exception(error)

    def close(self):
        self.requests.put(None)


def capture_game(handle, timeout):
    session = RequestedWindowSession(handle)
    try:
        image = session.read(timeout)
        if image is not None:
            return image
    finally:
        session.close()
    raise RuntimeError("Path of Exile did not provide a readable window frame.")
