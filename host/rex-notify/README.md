# Rex ESC Notification Driver

Zero-dependency Python 3 watcher that listens to `rex events --all --json` and
pulses the Geonix Rev25 `ESC` key in soft orange over VIA Raw HID whenever one
or more Rex panes need attention.

## How it works

- **Triggers `ON`:** `terminal.program_status_changed` with status `blocked`,
  `finished`, `failed` (or OSC 7501 `done` / `error`), and
  `terminal.desktop_notification`.
- **Clears a pane:** the pane returns to `working` / `idle`, closes
  (`block_closed`), or becomes the focused block (`session_view_changed`).
- **Stays `ON`** while at least one pane is waiting; transitions `ON → OFF` when
  the last waiting pane clears or if `rex events` disconnects.
- **Local dismiss:** tapping `ESC` on the Geonix clears the active pulse
  immediately in firmware.
- **VIA packet:** 32-byte custom value write (`0x07, 0x00, 0x01, 0|1, ...`)
  sent to the first `/dev/hidraw*` node whose HID report descriptor advertises
  usage page `0xFF60`.

## 1. Non-root `/dev/hidraw*` access (`udev`)

Find the Geonix Rev25 USB vendor and product IDs with `lsusb`, substitute them
into `99-geonix-hidraw.rules`, and install the rule:

```bash
lsusb
sed 's/XXXX/<vendor_id>/; s/YYYY/<product_id>/' host/rex-notify/99-geonix-hidraw.rules \
  | sudo tee /etc/udev/rules.d/99-geonix-hidraw.rules >/dev/null
sudo udevadm control --reload-rules && sudo udevadm trigger
```

Unplug and replug the keyboard if permissions do not update immediately.

## 2. Run the watcher

### Manually

```bash
python3 host/rex-notify/rex_notify.py
```

### As a `systemd` user service

Adjust `ExecStart` in `host/rex-notify/rex-notify.service` if your checkout is
not at `~/keyboard/qmk_keymap`, then enable and start it:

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

## 3. OSC 7501 hook for CLIs without native status sequences

For any CLI (such as Copilot CLI) that does not emit OSC 7501 status sequences
natively, emit `blocked` (or `done`) from its post-turn / notification hook:

```bash
printf '\033]7501;state=blocked\033\\'
```

Clear it when work resumes (or let focusing the pane in Rex clear it):

```bash
printf '\033]7501;state=working\033\\'
```
