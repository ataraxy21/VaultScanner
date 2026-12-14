"""X11 game-window capture and global shortcuts for Vault Scanner."""
from contextlib import contextmanager
import select
import time

from PIL import Image
from Xlib import X, XK, display, error
from Xlib.ext import composite


GAME_TITLES = {"path of exile", "path of exile (64-bit)"}
MODIFIERS = {"Ctrl": X.ControlMask, "Shift": X.ShiftMask, "Alt": X.Mod1Mask, "Win": X.Mod4Mask}
SPECIAL_KEYS = {"Backspace": "BackSpace", "Enter": "Return", "Space": "space",
                "Page Up": "Prior", "Page Down": "Next"}


@contextmanager
def connection():
    try:
        server = display.Display()
    except error.DisplayConnectionError as exc:
        raise RuntimeError("Vault Scanner needs an X11 or XWayland display.") from exc
    try:
        yield server
    finally:
        server.close()


def find_game(server):
    root = server.screen().root
    listed = root.get_full_property(server.intern_atom("_NET_CLIENT_LIST_STACKING"), X.AnyPropertyType)
    active = root.get_full_property(server.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
    candidates = ([server.create_resource_object("window", int(wid)) for wid in reversed(listed.value)]
                  if listed is not None else root.query_tree().children)
    if active is not None and len(active.value) and active.value[0]:
        candidates.insert(0, server.create_resource_object("window", int(active.value[0])))
    title_atom = server.intern_atom("_NET_WM_NAME")
    for window in candidates:
        try:
            title = window.get_full_property(title_atom, X.AnyPropertyType)
            text = bytes(title.value).decode("utf-8", errors="replace") if title is not None else window.get_wm_name()
            if isinstance(text, bytes):
                text = text.decode("utf-8", errors="replace")
            if text and text.strip().casefold() in GAME_TITLES and window.get_attributes().map_state == X.IsViewable:
                return window
        except error.XError:
            continue
    raise RuntimeError("Restore the Path of Exile 1 window on this X11 or XWayland display.")


def capture_game():
    with connection() as server:
        if not server.has_extension("Composite"):
            raise RuntimeError("This X11 display does not support window-only capture through XComposite.")
        version = server.composite_query_version()
        if (version.major_version, version.minor_version) < (0, 2):
            raise RuntimeError("This X11 display needs XComposite 0.2 or newer for window capture.")
        window = find_game(server)
        redirect_error = error.CatchError()
        window.composite_redirect_window(composite.RedirectAutomatic, onerror=redirect_error)
        server.sync()
        try:
            attrs = window.get_attributes()
            pixmap = window.composite_name_window_pixmap()
            try:
                geometry = pixmap.get_geometry()
                info = server.display.info
                pixels = next(fmt for fmt in info.pixmap_formats if fmt.depth == geometry.depth)
                visual = next(v for depth in server.screen().allowed_depths for v in depth.visuals
                              if v.visual_id == attrs.visual)
                if (pixels.bits_per_pixel != 32
                        or (visual.red_mask, visual.green_mask, visual.blue_mask) != (0xFF0000, 0xFF00, 0xFF)):
                    raise RuntimeError("Window capture needs a standard 24-bit or 32-bit X11 display.")
                order = "BGRX" if info.image_byte_order == X.LSBFirst else "XRGB"
                size = (geometry.width, geometry.height)
                for attempt in range(3):
                    data = pixmap.get_image(0, 0, *size, X.ZPixmap, 0xFFFFFFFF)
                    image = Image.frombytes("RGB", size, data.data, "raw", order)
                    low, high = image.convert("L").getextrema()
                    if high - low > 12 and high > 24:
                        return image
                    if attempt < 2:
                        time.sleep(0.10)
                raise RuntimeError("Path of Exile did not provide a readable window frame.")
            finally:
                pixmap.free(onerror=error.CatchError())
        except error.XError as exc:
            raise RuntimeError("X11 could not capture the Path of Exile window. Restore it and try again.") from exc
        finally:
            if redirect_error.get_error() is None:
                window.composite_unredirect_window(composite.RedirectAutomatic, onerror=error.CatchError())


def shortcut_for_event(event):
    if event.keysym in {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Super_L", "Super_R"}:
        return None
    aliases = {symbol: label for label, symbol in SPECIAL_KEYS.items()}
    key = aliases.get(event.keysym, event.keysym.upper() if len(event.keysym) == 1 else event.keysym)
    parts = [name for name, mask in MODIFIERS.items() if event.state & mask]
    return "+".join((*parts, key))


def grab_shortcuts(server, shortcuts):
    root = server.screen().root
    ignored = X.LockMask
    lock_keys = {server.keysym_to_keycode(XK.string_to_keysym(name)) for name in ("Num_Lock", "Scroll_Lock")}
    lock_keys.discard(0)
    for index, keycodes in enumerate(server.get_modifier_mapping()):
        if lock_keys.intersection(keycodes):
            ignored |= 1 << index
    lock_bits = [1 << index for index in range(8) if ignored & (1 << index)]
    combinations = [0]
    for bit in lock_bits:
        combinations += [mask | bit for mask in combinations]

    registered, status = {}, {}
    for action, shortcut in shortcuts.items():
        *modifiers, key = shortcut.split("+")
        symbol = XK.string_to_keysym(SPECIAL_KEYS.get(key, key.lower() if len(key) == 1 else key))
        code = server.keysym_to_keycode(symbol)
        mask = sum(MODIFIERS[part] for part in modifiers)
        if not code:
            status[action] = False
            continue
        caught = error.CatchError()
        for locks in combinations:
            root.grab_key(code, mask | locks, False, X.GrabModeAsync, X.GrabModeAsync, onerror=caught)
        server.sync()
        status[action] = caught.get_error() is None
        if status[action]:
            registered[(code, mask)] = action
        else:
            for locks in combinations:
                root.ungrab_key(code, mask | locks, onerror=error.CatchError())
            server.sync()
    return registered, status, ignored


def check_hotkey_availability(shortcuts):
    with connection() as server:
        _, status, _ = grab_shortcuts(server, dict(enumerate(shortcuts)))
        for index, available in status.items():
            if not available:
                raise ValueError(f"{shortcuts[index]} is unavailable. Choose another shortcut.")


def listen_hotkey(events, scan_key, dashboard_key, stop):
    try:
        with connection() as server:
            registered, status, ignored = grab_shortcuts(server, {"scan": scan_key, "dashboard": dashboard_key})
            events.put(("hotkeys", status))
            held, released = set(), {}
            while not stop.is_set():
                if not server.pending_events():
                    select.select([server.fileno()], [], [], 0.05)
                    continue
                event = server.next_event()
                if event.type == X.KeyRelease:
                    held.discard(event.detail)
                    released[event.detail] = event.time
                elif event.type == X.KeyPress:
                    action = registered.get((event.detail, event.state & ~ignored))
                    repeated = event.detail in held or released.get(event.detail) == event.time
                    if action and not repeated:
                        events.put((action, time.perf_counter()))
                    held.add(event.detail)
    except (RuntimeError, error.XError, OSError):
        events.put(("hotkeys", {"scan": False, "dashboard": False}))
