from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest.mock import patch, Mock

from app import App

def icon_factory(name, image, title, menu):
    return SimpleNamespace(name=name, image=image, title=title, menu=menu, run_detached=Mock())

mock = SimpleNamespace(Icon=icon_factory, Menu=lambda *items: items,
                       MenuItem=lambda title, action, default=False: (title, action, default))
app = App.__new__(App)
app.events = Queue()
with (
    patch("app.LINUX", False),
    patch.dict("sys.modules", {"pystray": mock}),
    patch("app.ASSETS", Path(__file__).resolve().parents[1]),
):
    app.start_tray()
assert app.tray.name == "VaultScanner" and app.tray.image.size == (256, 256)
app.tray.run_detached.assert_called_once_with()
assert [item[0] for item in app.tray.menu] == ["Open dashboard", "Exit"]
assert app.tray.menu[0][2]
for item, expected in zip(app.tray.menu, ("dashboard", "quit")):
    item[1](app.tray, item)
    assert app.events.get_nowait() == (expected, None)

root = app.root = Mock()
app.hide_overlay = Mock()
root.state.return_value = "iconic"
root.after_idle.side_effect = lambda function: function()
app.on_unmap(SimpleNamespace(widget=root))
app.hide_overlay.assert_called_once()
root.withdraw.assert_called_once()
root.state.return_value = "withdrawn"
app.on_unmap(SimpleNamespace(widget=root))
root.withdraw.assert_called_once()
print("Passed tray default action, right-click Exit event, and minimize-to-tray routing.")
