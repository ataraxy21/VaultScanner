"""Verify game targeting and window-only frame handling with simulated Windows APIs."""
import asyncio
import ctypes
from datetime import timedelta
import sys
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import desktop
import win32_capture


titles = {1: "Notes", 2: "Path of Exile", 3: "Path of Exile", 4: "Path of Exile (64-bit)", 5: "Path of Exile 2"}


def title(handle, buffer, _length):
    buffer.value = titles[handle]
    return len(buffer.value)


def client_rect(_handle, rect):
    rect._obj.right, rect._obj.bottom = (900, 600)
    return 1


def enumerate_windows(callback, data):
    for handle in (1, 5, 3, 2, 4):
        if not callback(handle, data):
            return 0
    return 1


def cloak(handle, _attribute, output, _size):
    output._obj.value = int(handle == 2)
    return 0


user = SimpleNamespace(
    GetForegroundWindow=Mock(return_value=1),
    GetWindowTextW=Mock(side_effect=title),
    IsWindowVisible=Mock(return_value=1),
    IsIconic=Mock(side_effect=lambda handle: handle == 3),
    GetClientRect=Mock(side_effect=client_rect),
    EnumWindows=Mock(side_effect=enumerate_windows),
)
dwmapi = SimpleNamespace(DwmGetWindowAttribute=Mock(side_effect=cloak))
with (
    patch.object(ctypes, "windll", SimpleNamespace(user32=user, dwmapi=dwmapi), create=True),
    patch.object(ctypes, "WINFUNCTYPE", getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE), create=True),
):
    assert desktop.game_window() == 4
    user.GetForegroundWindow.return_value = 4
    user.EnumWindows.reset_mock()
    assert desktop.game_window() == 4
    user.EnumWindows.assert_not_called()
    user.IsIconic.side_effect = lambda handle: handle in {3, 4}
    assert desktop.game_window() is None

# Two BGRA rows, each with eight bytes of padding.
pixels = bytes((0, 0, 0, 255, 0, 255, 0, 255)) + bytes(8)
pixels += bytes((0, 0, 255, 255, 255, 0, 0, 255)) + bytes(8)
frame = SimpleNamespace(bytes_per_row=16, buffer_view=lambda: memoryview(pixels))
control = Mock()


def capture_session(on_frame, _closed, **target):
    assert target == {"window_hwnd": 4, "cursor_capture": False}

    def start():
        on_frame(frame, 32, 2, 2, [False], 0)
        return control

    return SimpleNamespace(start_free_threaded=start)


with (
    patch("desktop.IS_32BIT", False),
    patch("desktop.game_window", return_value=4) as target,
    patch("desktop.native_capture_module", return_value=SimpleNamespace(
        NativeWindowsCapture=Mock(side_effect=capture_session),
    )) as native,
):
    image = desktop.capture_game()
    expected = [(0, 0, 0), (0, 255, 0), (255, 0, 0), (0, 0, 255)]
    assert list(image.getdata()) == expected
    control.stop.assert_called_once()

    mapped = (ctypes.c_ubyte * len(pixels)).from_buffer_copy(pixels)
    started = Event()
    closed = Event()

    def analyze(decoded):
        started.set()
        assert closed.wait(2)
        return list(decoded.getdata())

    def release_frame():
        assert started.wait(2)
        ctypes.memset(ctypes.addressof(mapped), 0, len(mapped))
        closed.set()

    frame.buffer_view = lambda: memoryview(mapped)
    control.stop.side_effect = release_frame
    try:
        assert desktop.capture_game(analyze) == expected
    finally:
        control.stop.side_effect = None

    native.reset_mock()
    target.return_value = None
    try:
        desktop.capture_game()
    except RuntimeError as exc:
        assert "restore its game window" in str(exc)
    else:
        raise AssertionError("A missing game should prevent capture")
    native.assert_not_called()
    target.return_value = 4
    control.reset_mock()
    frame.buffer_view = lambda: memoryview(bytes(32))
    with patch("desktop.FRAME_TIMEOUT", 0):
        try:
            desktop.capture_game()
        except RuntimeError as exc:
            assert "readable frame" in str(exc)
        else:
            raise AssertionError("A blank game should prevent capture")
    control.stop.assert_called_once()

with (
    patch("desktop.IS_32BIT", True),
    patch("desktop.game_window", return_value=21),
    patch("win32_capture.capture_game", return_value=image) as capture_x86,
):
    assert desktop.capture_game() is image
    capture_x86.assert_called_once_with(21, desktop.FRAME_TIMEOUT)


def check_reused_window():
    sessions = []

    def create(handle):
        session = SimpleNamespace(handle=handle, read=Mock(return_value=image), close=Mock())
        sessions.append(session)
        return session

    reuse = desktop.ReusableWindowCapture()
    try:
        with (
            patch("desktop.IS_32BIT", False),
            patch("desktop.game_window", return_value=4) as window,
            patch("win32_capture.RequestedWindowSession", side_effect=create),
            patch("desktop.native_capture_module", return_value=SimpleNamespace(
                NativeWindowsCapture=capture_session,
            )),
        ):
            assert desktop.capture_game(reuse=reuse) is image
            sessions[0].read.assert_called_once_with(desktop.WARM_START_TIMEOUT)
            assert desktop.capture_game(reuse=reuse) is image
            sessions[0].read.assert_called_with(desktop.WARM_FRAME_TIMEOUT)
            assert len(sessions) == 1

            window.return_value = 22
            assert desktop.capture_game(reuse=reuse) is image
            assert [session.handle for session in sessions] == [4, 22]
            sessions[0].close.assert_called_once()
            assert reuse.timer.interval == desktop.WARM_IDLE

            window.return_value = 4
            assert desktop.capture_game(reuse=reuse) is image
            sessions[1].close.assert_called_once()
            sessions[2].read.return_value = None
            frame.buffer_view = lambda: memoryview(pixels)
            assert list(desktop.capture_game(reuse=reuse).getdata()) == expected
            sessions[2].close.assert_called_once()
            assert reuse.timer is None and reuse.session is None
            assert reuse.retry_after > desktop.time.monotonic()
    finally:
        reuse.close()


def check_frame_pool():
    size = SimpleNamespace(width=2, height=2)
    resized = SimpleNamespace(width=3, height=3)
    stale = SimpleNamespace(content_size=size, system_relative_time=timedelta(microseconds=100),
                            surface="stale", close=Mock())
    changed = SimpleNamespace(content_size=resized, system_relative_time=timedelta(microseconds=220),
                              surface="wrong size", close=Mock())
    fresh = SimpleNamespace(content_size=resized, system_relative_time=timedelta(microseconds=300),
                            surface="requested", close=Mock())
    pool = object.__new__(win32_capture.FramePool)
    pool.device, pool.format, pool.size = object(), object(), size
    pool.pool = SimpleNamespace(try_get_next_frame=Mock(side_effect=[stale, changed, fresh]), recreate=Mock())

    async def decode(surface, _deadline):
        assert surface == "requested"
        return image

    with patch("win32_capture.decode_surface", side_effect=decode) as read_pixels:
        assert asyncio.run(pool.read(150_000, win32_capture.time.monotonic() + 1)) is image
        assert read_pixels.call_count == 1
        pool.pool.recreate.assert_called_once_with(pool.device, pool.format, 2, resized)
        for frame in (stale, changed, fresh):
            frame.close.assert_called_once()


def check_capture_thread():
    runtime = SimpleNamespace(ApartmentType=SimpleNamespace(MULTI_THREADED=1),
                              init_apartment=Mock(), uninit_apartment=Mock())
    pool = SimpleNamespace(read=Mock(), close=Mock())

    async def read(_earliest, _deadline):
        return image

    pool.read.side_effect = read
    with patch.dict(sys.modules, {"winrt.runtime": runtime}),          patch.object(win32_capture, "FramePool", return_value=pool) as open_pool:
        session = win32_capture.RequestedWindowSession(4)
        assert not open_pool.called
        try:
            assert session.read(1) is image
            assert session.read(1) is image
            assert pool.read.call_count == 2
            open_pool.assert_called_once_with(4)
        finally:
            session.close()
            session.thread.join(1)
        assert not session.thread.is_alive()
        pool.close.assert_called_once()
        runtime.init_apartment.assert_called_once_with(1)
        runtime.uninit_apartment.assert_called_once()


check_reused_window()
check_frame_pool()
check_capture_thread()
print("Passed window targeting, padded frame decoding, requested-frame reuse, resize, fallback, and cleanup.")
