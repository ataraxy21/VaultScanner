"""Use an X server to test game-window isolation and Linux global shortcuts."""
from queue import Queue
from threading import Event, Thread

from Xlib import X, XK, display
from Xlib.ext import composite, xtest

from linux_desktop import capture_game, listen_hotkey


def main():
    server = display.Display()
    game = cover = None
    stop = Event()
    listener = None
    try:
        screen = server.screen()
        root = screen.root
        game = root.create_window(10, 10, 420, 300, 0, screen.root_depth, X.InputOutput,
                                  X.CopyFromParent, background_pixel=0xDD3300)
        game.set_wm_name("Path of Exile")
        game.composite_redirect_window(composite.RedirectAutomatic)
        game.map()
        gc = game.create_gc(foreground=0x00CC77)
        game.fill_rectangle(gc, 0, 0, 210, 300)
        cover = root.create_window(20, 20, 120, 110, 0, screen.root_depth, X.InputOutput,
                                   X.CopyFromParent, background_pixel=0x2244FF)
        cover.set_wm_name("Vault Scanner overlay")
        cover.map()
        server.sync()
        image = capture_game()
        assert image.size == (420, 300)
        assert image.getpixel((40, 40)) == (0, 204, 119)
        assert image.getpixel((300, 40)) == (221, 51, 0)

        events = Queue()
        listener = Thread(target=listen_hotkey, args=(events, "Ctrl+Shift+F8", "Ctrl+Shift+F9", stop), daemon=True)
        listener.start()
        assert events.get(timeout=3) == ("hotkeys", {"scan": True, "dashboard": True})
        for function_key, action in (("F8", "scan"), ("F9", "dashboard")):
            keys = [server.keysym_to_keycode(XK.string_to_keysym(name))
                    for name in ("Control_L", "Shift_L", function_key)]
            for key in keys:
                xtest.fake_input(server, X.KeyPress, key)
            for key in reversed(keys):
                xtest.fake_input(server, X.KeyRelease, key)
            server.sync()
            assert events.get(timeout=3)[0] == action
    finally:
        stop.set()
        if listener is not None:
            listener.join(timeout=3)
        if cover is not None:
            cover.destroy()
        if game is not None:
            game.destroy()
        server.close()
    print("Passed XComposite window isolation and both X11 global shortcuts.")


if __name__ == "__main__":
    main()
