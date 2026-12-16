# qmk-config

QMK userspace for the Chosfox Geonix Rev25 (`chosfox/geonix_rev25/geonix40`) and Planck Rev7 (`planck/rev7`), with a custom per-key glow effect and a Rex notification indicator on the Geonix Rev25.

## How it works

When an AI CLI or long-running command in Rex needs attention, the host watcher sends a 4-slot VIA Raw HID packet (`0x02`) to the Geonix Rev25 and runs a synchronized vertical breathing wave down the rightmost column (`col 11`: the full column lights when 1 pane waits, splitting into 1 row per pane when 2+ wait) colored by status (`failed`/`error` red, `blocked` orange, `finished`/`done` green) until the pane is focused, resumes, or dismissed with `Layer 3 + ESC` (`Layer 3 + col 11` jumps to a slot, or to the single waiting pane; `Layer 3 + Space` jumps to the highest-priority waiting pane).

```mermaid
flowchart LR
    A[CLI emits status or notification] --> B[Rex streams server event]
    B --> C[rex_notify.py tracks up to 4 slots]
    C -- slots change --> D[Send VIA HID 0x02 4-slot RGB packet]
    D --> E[Geonix animates lit col 11 slots]
    E -- Layer 3 + col 11 / Space / ESC --> F[F19-F24 jump or clear via bridge]
    F --> C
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

`rex_notify.py` auto-detects WSL2 and launches `host/rex-notify/watch_focus_win.ps1` (with `host/rex-notify/send_hid_win.ps1` as one-shot fallback) using `powershell.exe`. No `udev` rule or `usbipd` passthrough is needed.

Test the column slots directly:

```bash
# Light all 4 slots with default deep orange (255, 15, 0)
/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w host/rex-notify/send_hid_win.ps1)" 1

# Turn all 4 slots OFF (or press Layer 3 + ESC on the keyboard)
/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w host/rex-notify/send_hid_win.ps1)" 0

# Set each of the 4 slots independently (row 0..3 as r,g,b)
/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w host/rex-notify/send_hid_win.ps1)" -Slots "255,15,0;0,255,0;255,5,5;0,0,0"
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
#define REX_NOTIFY_VIA_CHANNEL        id_custom_channel // VIA custom channel (0x00)
#define REX_NOTIFY_VIA_SLOTS_VALUE_ID 0x02              // 4-slot RGB custom value ID
#define REX_NOTIFY_LED_COL            11                // Matrix column (rightmost column)
#define REX_NOTIFY_SLOTS              4                 // Rows 0..3
#define REX_NOTIFY_JUMP_LAYER         3                 // Layer held for jump/dismiss
#define REX_NOTIFY_PERIOD_MS          1900UL            // Breathing cycle duration in ms
#define REX_NOTIFY_ROW_DELAY_MS       35UL              // Per-row ripple delay in ms
#define REX_NOTIFY_SWELL_RISE_MS      420UL             // Entrance swell rise in ms
#define REX_NOTIFY_SWELL_HOLD_MS      90UL              // Entrance swell peak hold in ms
#define REX_NOTIFY_SYNC_BLEND_MS      240UL             // Blend into shared wave in ms
#define REX_NOTIFY_MIN_LEVEL          35                // Minimum wave brightness floor
#define REX_NOTIFY_FADE_OUT_MS        250UL             // Fade-out duration in ms
#define REX_NOTIFY_DIM_AFTER_MS       (3UL * 60UL * 1000UL)  // Dim after 3 minutes
#define REX_NOTIFY_DIM_SCALE          90                     // Dimmed brightness scale (~35%)
#define REX_NOTIFY_TIMEOUT_MS         (15UL * 60UL * 1000UL) // Auto fade-out after 15 minutes

// rgb_matrix_user.inc (PRESS_GLOW)
#define FADE_DURATION_MS 200 // Key-release fade duration in ms
#define GLOW_COLOR_R     128 // Key-press red channel
#define GLOW_COLOR_G     0   // Key-press green channel
#define GLOW_COLOR_B     255 // Key-press blue channel
#define MAX_BRIGHTNESS   255 // Peak key-press brightness
```

See [host/rex-notify/README.md](host/rex-notify/README.md) for the VIA packet layout and watcher details.
