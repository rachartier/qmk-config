# Rex Notification Driver

Zero-dependency Python 3 watcher that listens to `rex events --all --json` and drives up to 4 per-pane notification slots on the Geonix Rev25 rightmost column (`col 11`, rows 0–3) over VIA Raw HID whenever Rex panes need attention.

## How it works

- **Adaptive 4-slot column:** when 1 pane waits, the entire column (`rows 0–3`) lights in that pane's color (and any `Layer 3 + col 11` key jumps to it); when 2+ panes wait, each occupies one row (`0–3`) in arrival order and compacts automatically as panes clear. Colors reflect status: `failed` / `error` in red `(255, 5, 5)`, `blocked` / `terminal.desktop_notification` in deep orange `(255, 15, 0)`, and `finished` / `done` in green `(0, 90, 0)`. A lower-priority status does not downgrade an already-waiting pane.
- **Clears a pane:** the pane returns to `working` / `idle`, clears status (`program_status_removed`), closes (`block_closed`), or becomes the focused block (`session_view_changed` or Alt+Tabbing back to Rex).
- **Keyboard shortcuts (`Layer 3` held):**
  - `Layer 3 + col 11` (row 0–3, when lit) sends `F20`–`F23` to focus Rex and jump directly to that slot's pane.
  - `Layer 3 + Space` sends `F24` to jump to the highest-priority, most recent waiting pane.
  - `Layer 3 + ESC` fades out all active slots immediately in firmware and sends `F19` to clear the watcher state.
- **VIA packet:** 32-byte custom value write (`0x07, 0x00, 0x02, R0, G0, B0, R1, G1, B1, R2, G2, B2, R3, G3, B3, ...`) sent over `/dev/hidraw*` (native Linux) or `watch_focus_win.ps1` / `send_hid_win.ps1` via `powershell.exe` (auto-selected on WSL2) to the Geonix Raw HID interface advertising usage page `0xFF60`. `(0, 0, 0)` turns a slot off.

## Permissions

### Native Linux (`udev`)

Install the udev rule for the Geonix Rev25 (USB VID `0x36B0`, PID `0x313C`) and reload `udev`:

```bash
sudo cp host/rex-notify/99-geonix-hidraw.rules /etc/udev/rules.d/99-geonix-hidraw.rules
sudo udevadm control --reload-rules && sudo udevadm trigger
```

Unplug and replug the keyboard if permissions do not update immediately.

### WSL2 (Windows host)

No `udev` rule or `usbipd` passthrough is needed. `rex_notify.py` auto-detects WSL2 and launches `host/rex-notify/watch_focus_win.ps1` (sharing `host/rex-notify/geonix_hid.cs` with `send_hid_win.ps1`), which sends HID slot reports, watches Windows foreground focus, and listens for the global `F19`–`F24` jump/clear hotkeys.

Test the LEDs directly from WSL2:

```bash
# Light all 4 slots in deep orange (255, 15, 0)
/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w host/rex-notify/send_hid_win.ps1)" 1

# Turn all 4 slots OFF
/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w host/rex-notify/send_hid_win.ps1)" 0

# Set each of the 4 slots independently (row 0..3 as r,g,b)
/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w host/rex-notify/send_hid_win.ps1)" -Slots "255,15,0;0,255,0;255,5,5;0,0,0"
```

## Run the watcher

### Manually

```bash
python3 host/rex-notify/rex_notify.py
```

### As a `systemd` user service

Update `ExecStart` in `host/rex-notify/rex-notify.service` if the checkout is not at `~/keyboard/qmk_keymap`, then enable and start it:

```bash
mkdir -p ~/.config/systemd/user
cp host/rex-notify/rex-notify.service ~/.config/systemd/user/rex-notify.service
systemctl --user daemon-reload
systemctl --user enable --now rex-notify.service
```

Check logs with:

```bash
journalctl --user -u rex-notify.service -f
```

## OSC 7501 hook for CLIs without native status sequences

For any CLI (such as Copilot CLI) that does not emit OSC 7501 status sequences natively, emit `blocked` (or `done`) from its post-turn or notification hook:

```bash
printf '\033]7501;state=blocked\033\\'
```

Clear it when work resumes (or focus the pane in Rex):

```bash
printf '\033]7501;state=working\033\\'
```
