#!/usr/bin/env python3
"""Watches Rex events and pulses Geonix Rev25 ESC over VIA Raw HID."""

from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

VIA_COMMAND_CUSTOM_SET_VALUE = 0x07
VIA_CUSTOM_CHANNEL = 0x00
REX_NOTIFY_VALUE_ID = 0x01
VIA_PACKET_SIZE = 32
HIDRAW_REPORT_ID = 0x00
RAW_HID_USAGE_PAGE = 0xFF60

SYSFS_HIDRAW_ROOT = Path("/sys/class/hidraw")
DEV_ROOT = Path("/dev")
PROC_VERSION_PATH = Path("/proc/version")
WINDOWS_HID_SCRIPT = Path(__file__).resolve().with_name("send_hid_win.ps1")
WSL_POWERSHELL_FALLBACK = Path(
    "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
)

type RgbColor = tuple[int, int, int]

COLOR_FINISHED: RgbColor = (0, 255, 0)
COLOR_BLOCKED: RgbColor = (255, 15, 0)
COLOR_FAILED: RgbColor = (255, 5, 5)

STATUS_PRIORITY: dict[str, int] = {
    "finished": 1,
    "done": 1,
    "blocked": 2,
    "notification": 2,
    "failed": 3,
    "error": 3,
}

STATUS_COLORS: dict[str, RgbColor] = {
    "finished": COLOR_FINISHED,
    "done": COLOR_FINISHED,
    "blocked": COLOR_BLOCKED,
    "notification": COLOR_BLOCKED,
    "failed": COLOR_FAILED,
    "error": COLOR_FAILED,
}

WAITING_STATUSES = frozenset({"blocked", "finished", "failed", "done", "error"})
CLEARING_STATUSES = frozenset({"working", "idle", "clear", "cleared"})
BLOCK_CLOSE_EVENTS = frozenset(
    {
        "block_closed",
        "block_removed",
        "block_deleted",
        "terminal.exited",
        "terminal.closed",
    }
)
SESSION_CLOSE_EVENTS = frozenset(
    {
        "session_closed",
        "session_removed",
        "session_destroyed",
    }
)

LOGGER = logging.getLogger("rex_notify")


def _validate_color(color: RgbColor) -> RgbColor:
    red, green, blue = color
    if not (0 <= red <= 255 and 0 <= green <= 255 and 0 <= blue <= 255):
        raise ValueError(f"RGB channels must be in 0..255, got {color}")
    return red, green, blue


def build_via_packet(active: bool, color: RgbColor | None = None) -> bytes:
    """Builds a 32-byte VIA custom-value payload for the column notification state."""
    payload = bytearray(VIA_PACKET_SIZE)
    payload[0] = VIA_COMMAND_CUSTOM_SET_VALUE
    payload[1] = VIA_CUSTOM_CHANNEL
    payload[2] = REX_NOTIFY_VALUE_ID
    payload[3] = 1 if active else 0
    if active and color is not None:
        red, green, blue = _validate_color(color)
        payload[4] = red
        payload[5] = green
        payload[6] = blue
    return bytes(payload)


def has_usage_page(descriptor: bytes, target_page: int = RAW_HID_USAGE_PAGE) -> bool:
    """Returns whether a USB HID report descriptor declares target_page."""
    index = 0
    length = len(descriptor)
    while index < length:
        header = descriptor[index]
        index += 1

        if header == 0xFE:
            if index + 2 > length:
                break
            data_size = descriptor[index]
            index += 2 + data_size
            continue

        size_code = header & 0x03
        data_size = 4 if size_code == 3 else size_code
        if index + data_size > length:
            break

        item_data = descriptor[index : index + data_size]
        index += data_size

        # Global Usage Page item has bType=1 (0x04) and bTag=0 (0x00).
        if (header & 0xFC) == 0x04 and data_size > 0:
            usage_page = int.from_bytes(item_data, "little")
            if usage_page == target_page:
                return True

    return False


def find_hidraw_device(
    sysfs_root: Path = SYSFS_HIDRAW_ROOT,
    dev_root: Path = DEV_ROOT,
) -> Path | None:
    """Finds the first /dev/hidraw* node advertising the QMK Raw HID usage page."""
    try:
        entries = sorted(sysfs_root.iterdir(), key=lambda entry: entry.name)
    except OSError:
        return None

    for entry in entries:
        descriptor_path = entry / "device" / "report_descriptor"
        try:
            descriptor = descriptor_path.read_bytes()
        except OSError:
            continue

        if has_usage_page(descriptor):
            return dev_root / entry.name

    return None


def send_hidraw_packet(
    active: bool,
    color: RgbColor | None = None,
    *,
    find_device: Callable[[], Path | None] = find_hidraw_device,
) -> bool:
    """Writes the VIA notification state packet to the Geonix hidraw device."""
    device_path = find_device()
    if device_path is None:
        LOGGER.warning("Geonix Raw HID device (usage page 0x%04X) not found", RAW_HID_USAGE_PAGE)
        return False

    # Linux hidraw requires a leading Report ID byte (0x00 for unnumbered reports).
    frame = bytes([HIDRAW_REPORT_ID]) + build_via_packet(active, color)
    try:
        fd = os.open(device_path, os.O_WRONLY | os.O_NONBLOCK)
        try:
            written = os.write(fd, frame)
        finally:
            os.close(fd)
    except OSError as exc:
        LOGGER.warning("Failed to write to %s: %s", device_path, exc)
        return False

    if written != len(frame):
        LOGGER.warning("Short write to %s (%d/%d bytes)", device_path, written, len(frame))
        return False

    return True


def is_wsl(proc_version_path: Path = PROC_VERSION_PATH) -> bool:
    """Returns whether the watcher is running inside Windows Subsystem for Linux."""
    try:
        version_text = proc_version_path.read_text(encoding="utf-8")
    except OSError:
        return False
    return "microsoft" in version_text.lower()


def _find_powershell() -> str | None:
    found = shutil.which("powershell.exe")
    if found is not None:
        return found
    if WSL_POWERSHELL_FALLBACK.is_file():
        return str(WSL_POWERSHELL_FALLBACK)
    return None


def _to_windows_path(path: Path) -> str | None:
    try:
        result = subprocess.run(
            ["wslpath", "-w", str(path)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        LOGGER.warning("Failed to convert %s with wslpath: %s", path, exc)
        return None

    win_path = result.stdout.strip()
    if result.returncode != 0 or not win_path:
        LOGGER.warning("wslpath -w %s exited with %d", path, result.returncode)
        return None
    return win_path


def _run_windows_command(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


def send_windows_hid_packet(
    active: bool,
    color: RgbColor | None = None,
    *,
    script_path: Path = WINDOWS_HID_SCRIPT,
    find_powershell: Callable[[], str | None] = _find_powershell,
    to_windows_path: Callable[[Path], str | None] = _to_windows_path,
    run_command: Callable[[list[str]], subprocess.CompletedProcess[str]] = _run_windows_command,
) -> bool:
    """Sends the VIA notification state packet through Windows HID via powershell.exe."""
    powershell = find_powershell()
    if powershell is None:
        LOGGER.warning("powershell.exe not found; cannot reach Windows HID from WSL2")
        return False

    win_script = to_windows_path(script_path)
    if win_script is None:
        return False

    cmd = [
        powershell,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        win_script,
        "1" if active else "0",
    ]
    if active and color is not None:
        red, green, blue = _validate_color(color)
        cmd.extend(["-Red", str(red), "-Green", str(green), "-Blue", str(blue)])
    try:
        result = run_command(cmd)
    except (OSError, subprocess.SubprocessError) as exc:
        LOGGER.warning("Failed to run Windows HID helper: %s", exc)
        return False

    if result.returncode != 0:
        detail = result.stderr.strip() or f"exit code {result.returncode}"
        LOGGER.warning("Windows HID helper failed: %s", detail)
        return False

    return True


def send_notification(
    active: bool,
    color: RgbColor | None = None,
    *,
    detect_wsl: Callable[[], bool] = is_wsl,
    send_linux: Callable[[bool, RgbColor | None], bool] = send_hidraw_packet,
    send_windows: Callable[[bool, RgbColor | None], bool] = send_windows_hid_packet,
) -> bool:
    """Sends the column pulse state using the Windows HID helper on WSL2 or /dev/hidraw on Linux."""
    if detect_wsl():
        return send_windows(active, color)
    return send_linux(active, color)


def _non_empty_str(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _as_dict(value: object) -> dict[str, object] | None:
    if isinstance(value, dict):
        return value
    return None


def _normalize_event_type(event: dict[str, object]) -> str:
    raw = _non_empty_str(event.get("type"))
    if raw is None:
        return ""
    return raw.removeprefix("com.superlogical.")


def _extract_payload(event: dict[str, object]) -> dict[str, object]:
    payload = _as_dict(event.get("payload"))
    return payload if payload is not None else event


def _extract_block_id(event: dict[str, object], payload: dict[str, object]) -> str | None:
    for candidate in (event.get("block_id"), payload.get("block_id")):
        block_id = _non_empty_str(candidate)
        if block_id is not None:
            return block_id
    return None


def _extract_session_id(event: dict[str, object], payload: dict[str, object]) -> str | None:
    for candidate in (event.get("session_id"), payload.get("session_id")):
        session_id = _non_empty_str(candidate)
        if session_id is not None:
            return session_id
    return None


def _unwrap_event(
    event: dict[str, object],
) -> tuple[str, dict[str, object], str | None, str | None]:
    """Unwraps Rex session_event and block_event envelopes into a flat event tuple."""
    current = event
    session_id: str | None = None
    block_id: str | None = None

    while True:
        event_type = _normalize_event_type(current)
        payload = _extract_payload(current)
        session_id = _extract_session_id(current, payload) or session_id
        block_id = _extract_block_id(current, payload) or block_id

        if event_type == "session_event":
            inner = _as_dict(payload.get("event"))
            if inner is None:
                return "", {}, block_id, session_id
            current = inner
            continue

        if event_type == "block_event":
            creator = _non_empty_str(payload.get("creator_name"))
            name = _non_empty_str(payload.get("name"))
            inner_payload = _as_dict(payload.get("payload")) or {}
            if name is None:
                return "", inner_payload, block_id, session_id
            if creator is not None:
                short_creator = creator.removeprefix("com.superlogical.")
                if name.startswith(f"{short_creator}."):
                    full_type = name
                else:
                    full_type = f"{short_creator}.{name}"
            else:
                full_type = name.removeprefix("com.superlogical.")
            return full_type, inner_payload, block_id, session_id

        return event_type, payload, block_id, session_id


def _extract_program_status(payload: dict[str, object]) -> str | None:
    record = _as_dict(payload.get("record"))
    candidates: tuple[object, ...] = (
        record.get("state") if record is not None else None,
        record.get("status") if record is not None else None,
        payload.get("state"),
        payload.get("status"),
    )
    for candidate in candidates:
        status = _non_empty_str(candidate)
        if status is not None:
            return status.lower()
    return None


def _collect_block_ids(blocks: object, target: set[str]) -> bool:
    if not isinstance(blocks, list):
        return False
    for block in blocks:
        if isinstance(block, str) and block:
            target.add(block)
        elif isinstance(block, dict):
            block_id = _non_empty_str(block.get("block_id")) or _non_empty_str(block.get("id"))
            if block_id is not None:
                target.add(block_id)
    return True


def _extract_focus_and_blocks(view: dict[str, object]) -> tuple[set[str], set[str] | None]:
    """Extracts focused block IDs and, when listed, all live block IDs in a view."""
    focused: set[str] = set()
    for key in ("focused_block_id", "active_block_id"):
        block_id = _non_empty_str(view.get(key))
        if block_id is not None:
            focused.add(block_id)

    windows = view.get("windows")
    if not isinstance(windows, list):
        return focused, None

    active_window_id = _non_empty_str(view.get("active_window_id"))
    live_blocks: set[str] = set()
    saw_block_lists = False

    for window in windows:
        window_dict = _as_dict(window)
        if window_dict is None:
            continue

        window_id = _non_empty_str(window_dict.get("window_id")) or _non_empty_str(
            window_dict.get("id")
        )
        window_focused = _non_empty_str(window_dict.get("focused_block_id"))
        if window_focused is not None and (
            active_window_id is None or window_id == active_window_id
        ):
            focused.add(window_focused)

        layers = window_dict.get("layers")
        if isinstance(layers, list):
            for layer in layers:
                layer_dict = _as_dict(layer)
                if layer_dict is not None and _collect_block_ids(
                    layer_dict.get("blocks"), live_blocks
                ):
                    saw_block_lists = True

        if _collect_block_ids(window_dict.get("blocks"), live_blocks):
            saw_block_lists = True

    return focused, (live_blocks if saw_block_lists else None)


class NotificationTracker:
    """Tracks Rex blocks waiting for user attention and reports state/color transitions."""

    def __init__(self) -> None:
        self._waiting_blocks: dict[str, str] = {}
        self._block_sessions: dict[str, str] = {}
        self._active_color: RgbColor | None = None

    @property
    def active(self) -> bool:
        """Whether at least one Rex block is currently waiting."""
        return self._active_color is not None

    @property
    def color(self) -> RgbColor | None:
        """RGB color for the highest-priority waiting block, or None when inactive."""
        return self._active_color

    @property
    def waiting_blocks(self) -> frozenset[str]:
        """Current set of block IDs waiting for attention."""
        return frozenset(self._waiting_blocks)

    def _highest_priority_color(self) -> RgbColor | None:
        if not self._waiting_blocks:
            return None
        top_status = max(
            self._waiting_blocks.values(),
            key=lambda status: STATUS_PRIORITY.get(status, 0),
        )
        return STATUS_COLORS.get(top_status, COLOR_BLOCKED)

    def _transition(self) -> bool | None:
        next_color = self._highest_priority_color()
        if next_color == self._active_color:
            return None
        self._active_color = next_color
        return self._active_color is not None

    def _mark_waiting(
        self,
        block_id: str,
        session_id: str | None,
        status: str,
    ) -> bool | None:
        self._waiting_blocks[block_id] = status
        if session_id is not None:
            self._block_sessions[block_id] = session_id
        return self._transition()

    def _clear_block(self, block_id: str) -> bool | None:
        self._waiting_blocks.pop(block_id, None)
        self._block_sessions.pop(block_id, None)
        return self._transition()

    def apply_session_view(
        self,
        session_id: str | None,
        view: dict[str, object],
    ) -> bool | None:
        """Clears focused or closed blocks reported in a session view snapshot."""
        focused, live_blocks = _extract_focus_and_blocks(view)
        for block_id in focused:
            self._waiting_blocks.pop(block_id, None)
            self._block_sessions.pop(block_id, None)

        if live_blocks is not None and session_id is not None:
            stale = [
                block_id
                for block_id in self._waiting_blocks
                if self._block_sessions.get(block_id) == session_id
                and block_id not in live_blocks
            ]
            for block_id in stale:
                self._waiting_blocks.pop(block_id, None)
                self._block_sessions.pop(block_id, None)

        return self._transition()

    def handle_event(self, event: dict[str, object]) -> tuple[bool | None, str | None]:
        """Processes one Rex event.

        Returns:
            A tuple of (transition, session_to_inspect). transition is True on
            OFF->ON or active color change, False on ON->OFF, or None when
            unchanged. session_to_inspect is a session ID when
            session_view_changed lacked inline focus fields while notifications
            are active.
        """
        event_type, payload, block_id, session_id = _unwrap_event(event)

        if event_type in ("terminal.program_status_changed", "program_status_changed"):
            if block_id is None:
                return None, None
            status = _extract_program_status(payload)
            reason = _non_empty_str(payload.get("reason"))
            if status in WAITING_STATUSES:
                return self._mark_waiting(block_id, session_id, status), None
            if status in CLEARING_STATUSES or (
                status is None and (reason in CLEARING_STATUSES or payload.get("record") is None)
            ):
                return self._clear_block(block_id), None
            return None, None

        if event_type in ("terminal.program_status_removed", "program_status_removed"):
            if block_id is None:
                return None, None
            return self._clear_block(block_id), None

        if event_type in ("terminal.desktop_notification", "desktop_notification"):
            if block_id is None:
                return None, None
            return self._mark_waiting(block_id, session_id, "notification"), None

        if event_type in BLOCK_CLOSE_EVENTS:
            if block_id is None:
                return None, None
            return self._clear_block(block_id), None

        if event_type in SESSION_CLOSE_EVENTS:
            if session_id is None:
                return None, None
            to_clear = [
                waiting_id
                for waiting_id in self._waiting_blocks
                if self._block_sessions.get(waiting_id) == session_id
            ]
            for waiting_id in to_clear:
                self._waiting_blocks.pop(waiting_id, None)
                self._block_sessions.pop(waiting_id, None)
            return self._transition(), None

        if event_type == "session_view_changed":
            view = _as_dict(payload.get("view")) or payload
            focused, live_blocks = _extract_focus_and_blocks(view)
            if focused or live_blocks is not None:
                return self.apply_session_view(session_id, view), None
            if self.active and session_id is not None:
                return None, session_id
            return None, None

        return None, None


def inspect_rex_session(session_id: str) -> dict[str, object] | None:
    """Queries Rex for a session's current windows and focused block."""
    try:
        result = subprocess.run(
            ["rex", "session", "inspect", session_id, "--json"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        LOGGER.warning("Failed to inspect Rex session %s: %s", session_id, exc)
        return None

    if result.returncode != 0:
        LOGGER.warning("rex session inspect %s exited with %d", session_id, result.returncode)
        return None

    try:
        parsed = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        LOGGER.warning("Invalid JSON from rex session inspect %s: %s", session_id, exc)
        return None

    return parsed if isinstance(parsed, dict) else None


def process_event_stream(
    lines: Iterable[str],
    *,
    send: Callable[[bool, RgbColor | None], bool] = send_notification,
    inspect_session: Callable[[str], dict[str, object] | None] = inspect_rex_session,
) -> int:
    """Consumes newline-delimited Rex JSON events until EOF and clears on disconnect."""
    tracker = NotificationTracker()

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            LOGGER.warning("Ignoring malformed JSON event: %s", exc)
            continue

        if not isinstance(event, dict):
            LOGGER.warning("Ignoring non-object JSON event")
            continue

        transition, session_to_inspect = tracker.handle_event(event)
        if session_to_inspect is not None:
            view = inspect_session(session_to_inspect)
            if view is not None:
                transition = tracker.apply_session_view(session_to_inspect, view)

        if transition is not None:
            send(transition, tracker.color)

    if tracker.active:
        send(False, None)

    return 1


def run_rex_events(
    *,
    send: Callable[[bool, RgbColor | None], bool] = send_notification,
    inspect_session: Callable[[str], dict[str, object] | None] = inspect_rex_session,
) -> int:
    """Streams `rex events --all --json` and updates the Geonix ESC indicator."""
    stop_requested = False

    try:
        proc = subprocess.Popen(
            ["rex", "events", "--all", "--json"],
            stdout=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
    except OSError as exc:
        LOGGER.error("Failed to launch rex events: %s", exc)
        return 1

    def _handle_stop(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True
        LOGGER.info("Received signal %d, shutting down", signum)
        proc.terminate()

    prev_sigint = signal.signal(signal.SIGINT, _handle_stop)
    prev_sigterm = signal.signal(signal.SIGTERM, _handle_stop)

    try:
        if proc.stdout is None:
            return 1
        exit_code = process_event_stream(
            proc.stdout,
            send=send,
            inspect_session=inspect_session,
        )
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    if stop_requested:
        return 0
    return exit_code


def main() -> int:
    """Configures logging and runs the Rex notification watcher."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    return run_rex_events()


if __name__ == "__main__":
    sys.exit(main())
