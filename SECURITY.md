# Data handling and release security

Vault Scanner runs with the signed-in user's permissions. It reads the selected `Client.txt` in read-only mode. A scan captures the Path of Exile window through Windows Graphics Capture or XComposite on Linux and processes the image in memory.

The app stores preferences in `%LOCALAPPDATA%\VaultScanner\settings.json` on Windows and `${XDG_CONFIG_HOME:-$HOME/.config}/VaultScanner/settings.json` on Linux. With **Save vault tracking data** enabled, it saves visit history in `state.json` in the same folder and refreshes `Vault Scanner.json` and `Vault Scanner.xlsx` in the chosen export folder. Those two export filenames are reserved for the app. With tracking paused, current scan results stay in memory and saved exports retain their data.

The optional **Check prices on poe.ninja** setting downloads public economy summaries over HTTPS. Requests contain the league and market category. Screenshots, logs, local item lists, and visit history stay on the PC. The price cache is held in memory.

On Windows, the launcher records startup diagnostics locally. It discards the temporary log after a normal exit and retains it when startup or the application fails.
