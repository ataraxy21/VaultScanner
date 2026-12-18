# Vault Scanner v1.1.0

Vault Scanner is a portable OCR overlay for Path of Exile 1 Templar Vaults. It reads visible rewards, tracks visits from `Client.txt`, and can show poe.ninja market estimates. The portable releases include Python, Pillow, Tesseract, and English OCR data.

## Windows release

1. Download the x64 or x86 Windows ZIP for Windows 10 version 2004 or newer. Extract it to a writable folder and run `VaultScanner.exe`. The dashboard opens at launch. Minimize it to run in the system tray.
2. In **Options**, choose the game's `logs\Client.txt` file location. Play in windowed or borderless mode with English reward text.
3. Press **Ctrl+Shift+F8** while the rewards are visible in the Path of Exile window. OCR uses Windows Graphics Capture for that window. The capture session stays ready briefly between scans and copies a fresh game frame when requested. If Windows cannot provide a game frame, restore the client or switch to Windowed Fullscreen and try again.
4. The results window shows capture-to-frame, OCR, and total scan times along with the scan path. Clear reward panels can be scanned from cropped images, and verified headers can be reused when the crop pixels match. Clipped or ambiguous panels use the full-frame scan. On multicore systems, the scanner can run multiple OCR passes on the same captured frame. Move and scan again for cases that were out of view. Each detected reward gets its own row, including duplicate names. A stack keeps its scanned quantity on one row. Double-click a row to edit it, or use its **×** to remove it.
5. Press **Ctrl+Shift+F9** to open the dashboard. Change either shortcut by clicking its field in **Options** and pressing the new keys. The tray icon opens the dashboard or exits the app.

If the Windows app exits with an error, the launcher shows the path to its diagnostic log. The default location is `%LOCALAPPDATA%\VaultScanner\startup-error.log`.

## Use the Linux release

Extract the Linux x86-64 tarball and run `./VaultScanner/vault-scanner` from its parent directory. It requires glibc 2.38 or newer and an X11 or XWayland Path of Exile window. Choose the game's `Client.txt` inside your Steam Proton or Wine installation in **Options**. Linux captures the game through XComposite, uses the same shortcuts, and uses the desktop's normal minimize behavior.

## Tracking and prices

- **Save vault tracking data** is on by default. Items scanned inside a vault are saved to Excel and JSON in the `exports` folder in the same directory as the app on exiting the vault. Excel uses one row per visit with four item columns. If a visit has more than four rewards, additional entries appear on separate lines in the last item cell. JSON stores each detected reward as its own entry. Double-click a saved visit in the dashboard to review it.
- Maps use their titles, influence lines, and guardian names to distinguish Nightmare, Conqueror, Elder, Shaper, Cortex, and Distant Memory rewards. In a vault, an unidentified, corrupted tier 16 map with visible unique rarity is treated as Cortex when the tooltip gives no more specific identity.
- Turning tracking off keeps new scans in memory for the current vault. Existing history is available for read-only review. Re-enabling tracking resumes saved history and records subsequent scans.
- **Check prices on poe.ninja** is off by default. Turn it on independently of tracking to see market estimates. Leave the league field blank to use poe.ninja's current trade league, or enter a name such as `Standard`.
- **Market value** uses the lowest matching poe.ninja estimate and multiplies it by the stack quantity. Gem level must match exactly. Readable gem quality and corruption status must also match. An asterisk marks estimates that assume 0% quality or uncorrupted status when either detail is unreadable. A dash means the app had no matching estimate. A `+ ?` means some rewards in the total had no estimate. Prices are fetched in the background and kept in memory.

- [Data handling and release security](SECURITY.md)
- [Sources and attribution](SOURCES.md)
