# qmk-config

QMK userspace for the Chosfox Geonix Rev25 (`chosfox/geonix_rev25/geonix40`) and Planck Rev7 (`planck/rev7`), with a custom per-key glow effect and a Rex notification indicator on the Geonix Rev25.

## How it works

When an AI CLI or long-running command in Rex needs attention, the host watcher sends a VIA Raw HID packet to the Geonix Rev25 and runs a gentle vertical wave down the rightmost column (`col 11`) colored by status (`failed`/`error` red, `blocked` orange, `finished`/`done` green) until the pane is focused, resumes, or `ESC` is tapped.

```mermaid
flowchart LR
    A[CLI emits status or notification] --> B[Rex streams server event]
    B --> C[rex_notify.py tracks waiting panes]
    C -- first pane waits --> D[Send VIA HID ON packet]
    D --> E[Geonix pulses col 11 in orange]
    C -- last pane clears --> F[Send VIA HID OFF packet]
    F --> G[Geonix stops pulse]
```

## Requirements

- GitHub Actions (`ghcr.io/qmk/qmk_cli`) or local `qmk` CLI + `arm-none-eabi-gcc` for building firmware
- Python 3 (stdlib only) for `host/rex-notify/rex_notify.py`
- `rex` CLI on `PATH`
- On WSL2: Windows `powershell.exe` and `wslpath` (built in)
- On native Linux: `udev` permission on `/dev/hidraw*`

## Building and flashing

Pushes trigger `.github/workflows/build.yml`, which compiles both `rachartier_geonix_rev25.json` (against `rachartier/qmk_firmware`) and `rachartier_planck_rev7.json` (against `qmk/qmk_firmware`) and uploads the firmware artifacts.

Download the latest Geonix Rev25 build from CI:

```bash
gh run download --name rachartier_geonix_rev25.json_rachartier -D ./firmware-out
```

Or compile locally against `rachartier/qmk_firmware`:

```bash
git clone --recurse-submodules git@github.com:rachartier/qmk_firmware.git ~/keyboard/qmk_firmware
ln -s "$PWD" ~/keyboard/qmk_firmware/users/rachartier
cd ~/keyboard/qmk_firmware
qmk compile -e "USER_NAME=rachartier" "users/rachartier/rachartier_geonix_rev25.json"
```

Enter bootloader mode on the Geonix Rev25 by holding `F` (`LT(4, KC_F)`) and pressing `Q` (`QK_BOOT`), or by holding `TAB` (`row 0, col 0`) while plugging in USB. Flash the `.bin` file with QMK Toolbox (Windows) or `qmk flash`.

## Usage

### WSL2 (Windows host)

`rex_notify.py` auto-detects WSL2 and sends HID reports through `host/rex-notify/send_hid_win.ps1` using `powershell.exe`. No `udev` rule or `usbipd` passthrough is needed.

Test the column pulse directly:

```bash
# Pulse ON with default deep orange (255, 15, 0)
/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w host/rex-notify/send_hid_win.ps1)" 1

# Pulse OFF (or tap ESC on the keyboard)
/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w host/rex-notify/send_hid_win.ps1)" 0

# Live-test another RGB color without reflashing
/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w host/rex-notify/send_hid_win.ps1)" 1 -Red 255 -Green 30 -Blue 0
```

Run the Rex watcher:

```bash
python3 host/rex-notify/rex_notify.py
```

### Native Linux

Install the `udev` rule for the Geonix Rev25 (USB VID `0x36B0`, PID `0x313C`):

```bash
sudo cp host/rex-notify/99-geonix-hidraw.rules /etc/udev/rules.d/99-geonix-hidraw.rules
sudo udevadm control --reload-rules && sudo udevadm trigger
```

Run manually:

```bash
python3 host/rex-notify/rex_notify.py
```

### Run automatically (`systemd` user service)

Works on both WSL2 (with `systemd` enabled) and native Linux. Update `ExecStart` in `host/rex-notify/rex-notify.service` if the checkout is not at `~/keyboard/qmk_keymap`, then enable it:

```bash
mkdir -p ~/.config/systemd/user
cp ~/keyboard/qmk_keymap/host/rex-notify/rex-notify.service ~/.config/systemd/user/rex-notify.service
systemctl --user daemon-reload
systemctl --user enable --now rex-notify.service
```

Check service status and logs:

```bash
systemctl --user status rex-notify.service
journalctl --user -u rex-notify.service -f
```

### CLIs without native OSC 7501 status

Claude Code and Antigravity CLI emit terminal status or desktop notifications that Rex forwards automatically. For any CLI that does not emit OSC 7501 sequences natively (such as Copilot CLI), emit `blocked` from its turn-end or notification hook:

```bash
printf '\033]7501;state=blocked\033\\'
```

Clear it when work resumes (or focus the pane in Rex):

```bash
printf '\033]7501;state=working\033\\'
```

## Configuration

Defaults in `rex_notify.c` and `rgb_matrix_user.inc`:

```c
// rex_notify.c
#define REX_NOTIFY_VIA_CHANNEL  id_custom_channel // VIA custom channel (0x00)
#define REX_NOTIFY_VIA_VALUE_ID 0x01              // Custom value ID
#define REX_NOTIFY_LED_COL      11                // Matrix column (rightmost column)
#define REX_NOTIFY_COLOR_R      255               // Default red channel
#define REX_NOTIFY_COLOR_G      15                // Default green channel
#define REX_NOTIFY_COLOR_B      0                 // Default blue channel
#define REX_NOTIFY_PERIOD_MS       2200UL             // Vertical wave cycle duration in ms
#define REX_NOTIFY_ROW_PHASE_STEP  22                 // Per-row phase lag (top-to-bottom ripple)
#define REX_NOTIFY_MIN_LEVEL       35                 // Minimum wave brightness floor
#define REX_NOTIFY_FADE_IN_MS      250UL              // Fade-in duration in ms
#define REX_NOTIFY_FADE_OUT_MS     250UL              // Fade-out duration in ms
#define REX_NOTIFY_DIM_AFTER_MS    (3UL * 60UL * 1000UL)  // Dim after 3 minutes
#define REX_NOTIFY_DIM_SCALE       90                     // Dimmed brightness scale (~35%)
#define REX_NOTIFY_TIMEOUT_MS      (15UL * 60UL * 1000UL) // Auto fade-out after 15 minutes

// rgb_matrix_user.inc (PRESS_GLOW)
#define FADE_DURATION_MS 200 // Key-release fade duration in ms
#define GLOW_COLOR_R     128 // Key-press red channel
#define GLOW_COLOR_G     0   // Key-press green channel
#define GLOW_COLOR_B     255 // Key-press blue channel
#define MAX_BRIGHTNESS   255 // Peak key-press brightness
```

See [host/rex-notify/README.md](host/rex-notify/README.md) for the VIA packet layout and watcher details.
