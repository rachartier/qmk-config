# Rex Notification Driver

Zero-dependency Python 3 watcher that listens to `rex events --all --json` and pulses the Geonix Rev25 rightmost column (`col 11`) in deep orange over VIA Raw HID whenever one or more Rex panes need attention.

## How it works

- **Triggers `ON` (by priority):** `failed` / `error` in red `(255, 5, 5)`, `blocked` / `terminal.desktop_notification` in deep orange `(255, 15, 0)`, and `finished` / `done` in green `(0, 255, 0)`.
- **Clears a pane:** the pane returns to `working` / `idle`, clears status (`program_status_removed`), closes (`block_closed`), or becomes the focused block (`session_view_changed`).
- **Stays `ON`** while at least one pane is waiting; transitions `ON -> OFF` when the last waiting pane clears or if `rex events` disconnects.
- **Local dismiss:** tapping `ESC` on the Geonix fades out the active notification immediately in firmware.
- **VIA packet:** 32-byte custom value write (`0x07, 0x00, 0x01, 0|1, R, G, B, ...`) sent over `/dev/hidraw*` (native Linux) or `send_hid_win.ps1` via `powershell.exe` (auto-selected on WSL2) to the Geonix Raw HID interface advertising usage page `0xFF60`. Non-zero `R, G, B` bytes override the default color (`255, 15, 0`) in RAM without reflashing.

## Permissions

### Native Linux (`udev`)

Install the udev rule for the Geonix Rev25 (USB VID `0x36B0`, PID `0x313C`) and reload `udev`:

```bash
sudo cp host/rex-notify/99-geonix-hidraw.rules /etc/udev/rules.d/99-geonix-hidraw.rules
sudo udevadm control --reload-rules && sudo udevadm trigger
```

Unplug and replug the keyboard if permissions do not update immediately.

### WSL2 (Windows host)

No `udev` rule or `usbipd` passthrough is needed. `rex_notify.py` auto-detects WSL2 and writes through `host/rex-notify/send_hid_win.ps1` using `powershell.exe`, keeping the keyboard attached to Windows.

Test the LED directly from WSL2:

```bash
# Pulse ON (default RGB 255, 15, 0)
/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w host/rex-notify/send_hid_win.ps1)" 1

# Pulse OFF
/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w host/rex-notify/send_hid_win.ps1)" 0

# Override color live without reflashing
/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w host/rex-notify/send_hid_win.ps1)" 1 -Red 255 -Green 15 -Blue 0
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
