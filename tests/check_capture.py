"""Verify game targeting and window-only frame handling with simulated Windows APIs."""
import ctypes
from types import SimpleNamespace
from unittest.mock import Mock, patch

import desktop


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
    assert list(image.getdata()) == [(0, 0, 0), (0, 255, 0), (255, 0, 0), (0, 0, 255)]
    control.stop.assert_called_once()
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

print("Passed Path of Exile window targeting, padded frame decoding, rejection of missing or blank windows, and cleanup.")
