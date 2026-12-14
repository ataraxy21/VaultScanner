"""Windows Graphics Capture via PyWinRT for the 32-bit Windows release."""
import asyncio
import ctypes
from ctypes import wintypes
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


async def capture_window(handle, timeout):
    from winrt.windows.graphics.capture import Direct3D11CaptureFramePool
    from winrt.windows.graphics.capture.interop import create_for_window
    from winrt.windows.graphics.directx import DirectXPixelFormat
    from winrt.windows.graphics.imaging import BitmapAlphaMode, SoftwareBitmap
    from winrt.windows.storage.streams import Buffer

    item = create_for_window(handle)
    device = create_device()
    pool = Direct3D11CaptureFramePool.create_free_threaded(
        device, DirectXPixelFormat.B8_G8_R8_A8_UINT_NORMALIZED, 2, item.size,
    )
    try:
        session = pool.create_capture_session(item)
        try:
            session.is_cursor_capture_enabled = False
            session.start_capture()
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                frame = pool.try_get_next_frame()
                if frame is None:
                    await asyncio.sleep(0.02)
                    continue
                try:
                    operation = SoftwareBitmap.create_copy_with_alpha_from_surface_async(
                        frame.surface, BitmapAlphaMode.IGNORE,
                    )
                    bitmap = await asyncio.wait_for(operation, timeout=max(0.05, deadline - time.monotonic()))
                    try:
                        width, height = bitmap.pixel_width, bitmap.pixel_height
                        buffer = Buffer(width * height * 4)
                        buffer.length = buffer.capacity
                        bitmap.copy_to_buffer(buffer)
                        image = Image.frombytes("RGB", (width, height), bytes(memoryview(buffer)), "raw", "BGRX")
                    finally:
                        bitmap.close()
                    content = frame.content_size
                    image = image.crop((0, 0, min(content.width, width), min(content.height, height)))
                    low, high = image.convert("L").getextrema()
                    if high - low > 12 and high > 24:
                        return image
                finally:
                    frame.close()
        finally:
            session.close()
    finally:
        pool.close()
    raise RuntimeError("Path of Exile did not provide a readable window frame.")


def capture_game(handle, timeout):
    from winrt.runtime import ApartmentType, init_apartment, uninit_apartment

    init_apartment(ApartmentType.MULTI_THREADED)
    try:
        return asyncio.run(capture_window(handle, timeout))
    finally:
        uninit_apartment()
