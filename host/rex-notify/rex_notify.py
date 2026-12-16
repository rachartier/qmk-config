#!/usr/bin/env python3
"""Watches Rex events and drives the Geonix Rev25 4-slot column indicator."""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

VIA_COMMAND_CUSTOM_SET_VALUE = 0x07
VIA_CUSTOM_CHANNEL = 0x00
REX_NOTIFY_SLOTS_VALUE_ID = 0x02
REX_NOTIFY_SLOT_COUNT = 4
VIA_PACKET_SIZE = 32
HIDRAW_REPORT_ID = 0x00
RAW_HID_USAGE_PAGE = 0xFF60

SYSFS_HIDRAW_ROOT = Path("/sys/class/hidraw")
DEV_ROOT = Path("/dev")
PROC_VERSION_PATH = Path("/proc/version")
WINDOWS_HID_SCRIPT = Path(__file__).resolve().with_name("send_hid_win.ps1")
WINDOWS_BRIDGE_SCRIPT = Path(__file__).resolve().with_name("watch_focus_win.ps1")
INSPECT_ALL_SESSIONS = "*"
WSL_POWERSHELL_FALLBACK = Path(
    "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
)

type RgbColor = tuple[int, int, int]
type SlotColors = tuple[RgbColor, RgbColor, RgbColor, RgbColor]

SLOT_OFF: RgbColor = (0, 0, 0)
EMPTY_SLOTS: SlotColors = (SLOT_OFF, SLOT_OFF, SLOT_OFF, SLOT_OFF)
COLOR_FINISHED: RgbColor = (0, 90, 0)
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


def build_via_slots_packet(slots: SlotColors) -> bytes:
    """Builds a 32-byte VIA custom-value payload carrying all 4 column slot RGB colors."""
    payload = bytearray(VIA_PACKET_SIZE)
    payload[0] = VIA_COMMAND_CUSTOM_SET_VALUE
    payload[1] = VIA_CUSTOM_CHANNEL
    payload[2] = REX_NOTIFY_SLOTS_VALUE_ID
    for index, color in enumerate(slots):
        red, green, blue = _validate_color(color)
        offset = 3 + index * 3
        payload[offset] = red
        payload[offset + 1] = green
        payload[offset + 2] = blue
    return bytes(payload)


def format_slots_arg(slots: SlotColors) -> str:
    """Formats 4 RGB slot tuples as semicolon-separated r,g,b triplets."""
    parts = [f"{r},{g},{b}" for r, g, b in (_validate_color(c) for c in slots)]
    return ";".join(parts)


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


def send_hidraw_slots_packet(
    slots: SlotColors,
    *,
    find_device: Callable[[], Path | None] = find_hidraw_device,
) -> bool:
    """Writes the 4-slot VIA notification packet to the Geonix hidraw device."""
    device_path = find_device()
    if device_path is None:
        LOGGER.warning("Geonix Raw HID device (usage page 0x%04X) not found", RAW_HID_USAGE_PAGE)
        return False

    # Linux hidraw requires a leading Report ID byte (0x00 for unnumbered reports).
    frame = bytes([HIDRAW_REPORT_ID]) + build_via_slots_packet(slots)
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


def send_windows_hid_slots_packet(
    slots: SlotColors,
    *,
    script_path: Path = WINDOWS_HID_SCRIPT,
    find_powershell: Callable[[], str | None] = _find_powershell,
    to_windows_path: Callable[[Path], str | None] = _to_windows_path,
    run_command: Callable[[list[str]], subprocess.CompletedProcess[str]] = _run_windows_command,
) -> bool:
    """Sends the 4-slot VIA notification packet via a one-shot Windows PowerShell helper."""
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
        "-Slots",
        format_slots_arg(slots),
    ]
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


def send_slots(
    slots: SlotColors,
    *,
    detect_wsl: Callable[[], bool] = is_wsl,
    send_linux: Callable[[SlotColors], bool] = send_hidraw_slots_packet,
    send_windows: Callable[[SlotColors], bool] = send_windows_hid_slots_packet,
) -> bool:
    """Sends all 4 column slot RGB colors via Windows HID on WSL2 or /dev/hidraw on Linux."""
    if detect_wsl():
        return send_windows(slots)
    return send_linux(slots)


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
    return _as_dict(event.get("payload")) or {}


def _extract_block_id(event: dict[str, object], payload: dict[str, object]) -> str | None:
    for container in (event, payload):
        block_id = _non_empty_str(container.get("block_id"))
        if block_id is not None:
            return block_id
    return None


def _extract_session_id(event: dict[str, object], payload: dict[str, object]) -> str | None:
    for container in (event, payload):
        session_id = _non_empty_str(container.get("session_id"))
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
                full_type = (
                    name if name.startswith(f"{short_creator}.") else f"{short_creator}.{name}"
                )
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
    """Tracks Rex blocks waiting for user attention across 4 compacted column slots."""

    def __init__(self) -> None:
        """Initializes an empty tracker with no waiting blocks."""
        self._waiting_blocks: dict[str, str] = {}
        self._block_sessions: dict[str, str] = {}
        self._block_seq: dict[str, int] = {}
        self._seq: int = 0
        self.app_focused: bool = False
        self.active_session_id: str | None = None

    @property
    def active(self) -> bool:
        """Whether at least one Rex block is currently waiting."""
        return bool(self._waiting_blocks)

    @property
    def slot_colors(self) -> SlotColors:
        """Full-column RGB when 1 block waits, or compacted 4-slot RGB for 2+ blocks."""
        if len(self._waiting_blocks) == 1:
            color = STATUS_COLORS.get(next(iter(self._waiting_blocks.values())), COLOR_BLOCKED)
            return (color, color, color, color)
        colors: list[RgbColor] = [
            STATUS_COLORS.get(status, COLOR_BLOCKED)
            for status in list(self._waiting_blocks.values())[:REX_NOTIFY_SLOT_COUNT]
        ]
        while len(colors) < REX_NOTIFY_SLOT_COUNT:
            colors.append(SLOT_OFF)
        return (colors[0], colors[1], colors[2], colors[3])

    @property
    def waiting_blocks(self) -> frozenset[str]:
        """Current set of block IDs waiting for attention."""
        return frozenset(self._waiting_blocks)

    @property
    def waiting_sessions(self) -> frozenset[str]:
        """Session IDs currently holding at least one waiting block."""
        return frozenset(self._block_sessions.values())

    def mark_waiting(self, block_id: str, session_id: str | None, status: str) -> None:
        """Records or upgrades a waiting block while preserving its arrival slot order."""
        current = self._waiting_blocks.get(block_id)
        if current is None or STATUS_PRIORITY.get(status, 0) >= STATUS_PRIORITY.get(current, 0):
            self._waiting_blocks[block_id] = status
            self._seq += 1
            self._block_seq[block_id] = self._seq
        if session_id is not None:
            self._block_sessions[block_id] = session_id

    def clear_block(self, block_id: str) -> None:
        """Clears a waiting block and compacts remaining slots."""
        self._waiting_blocks.pop(block_id, None)
        self._block_sessions.pop(block_id, None)
        self._block_seq.pop(block_id, None)

    def clear_all(self) -> None:
        """Clears every waiting block."""
        self._waiting_blocks.clear()
        self._block_sessions.clear()
        self._block_seq.clear()

    def clear_session(self, session_id: str) -> None:
        """Clears every waiting block belonging to session_id."""
        for block_id in [
            bid for bid, sid in self._block_sessions.items() if sid == session_id
        ]:
            self.clear_block(block_id)

    def waiting_slot_target(self, slot: int) -> tuple[str, str | None] | None:
        """Returns (block_id, session_id) for slot index (0..3), or None."""
        if not 0 <= slot < REX_NOTIFY_SLOT_COUNT:
            return None
        block_ids = list(self._waiting_blocks)
        if len(block_ids) == 1:
            block_id = block_ids[0]
            return block_id, self._block_sessions.get(block_id)
        if slot >= len(block_ids):
            return None
        block_id = block_ids[slot]
        return block_id, self._block_sessions.get(block_id)

    def next_waiting_target(self) -> tuple[str, str | None] | None:
        """Returns (block_id, session_id) for the highest-priority, most recent waiting block."""
        if not self._waiting_blocks:
            return None
        block_id, _ = max(
            self._waiting_blocks.items(),
            key=lambda item: (STATUS_PRIORITY.get(item[1], 0), self._block_seq.get(item[0], 0)),
        )
        return block_id, self._block_sessions.get(block_id)

    def apply_session_view(self, session_id: str | None, view: dict[str, object]) -> None:
        """Clears focused or closed blocks reported in a session view snapshot."""
        focused, live_blocks = _extract_focus_and_blocks(view)
        for block_id in focused:
            self.clear_block(block_id)

        if live_blocks is not None and session_id is not None:
            stale = [
                block_id
                for block_id in self._waiting_blocks
                if self._block_sessions.get(block_id) == session_id
                and block_id not in live_blocks
            ]
            for block_id in stale:
                self.clear_block(block_id)

    def handle_event(
        self,
        event: dict[str, object],
        *,
        is_block_present: Callable[[str, str | None], bool] | None = None,
    ) -> str | None:
        """Processes one Rex or Windows bridge event.

        Returns:
            A session ID to inspect (or INSPECT_ALL_SESSIONS) when focus state
            needs a snapshot query, or None otherwise.
        """
        event_type, payload, block_id, session_id = _unwrap_event(event)

        if event_type in ("terminal.program_status_changed", "program_status_changed"):
            self._handle_program_status(block_id, session_id, payload, is_block_present)
        elif event_type in ("terminal.desktop_notification", "desktop_notification"):
            if block_id is not None and not (
                is_block_present is not None and is_block_present(block_id, session_id)
            ):
                self.mark_waiting(block_id, session_id, "notification")
        elif event_type in ("terminal.program_status_removed", "program_status_removed") or (
            event_type in BLOCK_CLOSE_EVENTS
        ):
            if block_id is not None:
                self.clear_block(block_id)
        elif event_type in SESSION_CLOSE_EVENTS:
            if session_id is not None:
                self.clear_session(session_id)
        elif event_type == "session_view_changed":
            return self._handle_session_view_changed(session_id, payload)
        elif event_type in ("host_app_focus", "host_app_focused"):
            focused = payload.get("focused", True) if event_type == "host_app_focus" else True
            self.app_focused = bool(focused)
            return INSPECT_ALL_SESSIONS if (self.app_focused and self.active) else None
        elif event_type == "clear_all":
            self.clear_all()

        return None

    def _handle_program_status(
        self,
        block_id: str | None,
        session_id: str | None,
        payload: dict[str, object],
        is_block_present: Callable[[str, str | None], bool] | None,
    ) -> None:
        if block_id is None:
            return
        status = _extract_program_status(payload)
        reason = _non_empty_str(payload.get("reason"))
        if status in WAITING_STATUSES:
            if is_block_present is not None and is_block_present(block_id, session_id):
                return
            self.mark_waiting(block_id, session_id, status)
        elif status in CLEARING_STATUSES or (
            status is None and (reason in CLEARING_STATUSES or payload.get("record") is None)
        ):
            self.clear_block(block_id)

    def _handle_session_view_changed(
        self,
        session_id: str | None,
        payload: dict[str, object],
    ) -> str | None:
        if session_id is not None:
            self.active_session_id = session_id
        view = _as_dict(payload.get("view")) or payload
        focused, live_blocks = _extract_focus_and_blocks(view)
        if focused or live_blocks is not None:
            self.apply_session_view(session_id, view)
            return None
        return session_id if (self.active and session_id is not None) else None


def _run_rex_json(args: list[str]) -> dict[str, object] | None:
    try:
        result = subprocess.run(
            ["rex", *args, "--json"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        LOGGER.warning("Failed to run rex %s: %s", " ".join(args), exc)
        return None

    if result.returncode != 0:
        LOGGER.warning("rex %s exited with %d", " ".join(args), result.returncode)
        return None

    try:
        parsed = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        LOGGER.warning("Invalid JSON from rex %s: %s", " ".join(args), exc)
        return None

    return parsed if isinstance(parsed, dict) else None


def inspect_rex_session(session_id: str) -> dict[str, object] | None:
    """Queries Rex for a session's current windows and focused block."""
    return _run_rex_json(["session", "inspect", session_id])


def list_rex_sessions() -> list[str]:
    """Returns active Rex session IDs from `rex session list --json`."""
    parsed = _run_rex_json(["session", "list"])
    sessions = parsed.get("sessions") if parsed is not None else None
    if not isinstance(sessions, list):
        return []

    session_ids: list[str] = []
    for entry in sessions:
        entry_dict = _as_dict(entry)
        if entry_dict is not None:
            session_id = _non_empty_str(entry_dict.get("session_id"))
            if session_id is not None:
                session_ids.append(session_id)
    return session_ids


def _inspect_rex_block(block_id: str) -> tuple[str | None, str | None, str | None]:
    data = _run_rex_json(["block", "inspect", block_id])
    if data is None:
        return None, None, None
    block = _as_dict(data.get("block")) or {}
    return (
        _non_empty_str(data.get("session_id")),
        _non_empty_str(block.get("window_id")),
        _non_empty_str(block.get("owner")),
    )


def focus_rex_block(block_id: str, session_id: str | None = None) -> bool:
    """Switches the Rex app to the block's session/tab and focuses the block."""
    inspected_session, window_id, owner_client = _inspect_rex_block(block_id)
    resolved_session = inspected_session or session_id

    if owner_client is not None and resolved_session is not None:
        select_cmd = [
            "rex",
            "-C",
            owner_client,
            "do",
            "session.select",
            f"session_id={resolved_session}",
        ]
        if window_id is not None:
            select_cmd.append(f"window_id={window_id}")
        try:
            subprocess.run(
                select_cmd,
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            LOGGER.warning("Failed to select Rex session %s: %s", resolved_session, exc)

    cmd = ["rex", "focus"]
    if resolved_session is not None:
        cmd.extend(["-s", resolved_session])
    if window_id is not None:
        cmd.extend(["-w", window_id])
    cmd.append(block_id)

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        LOGGER.warning("Failed to focus Rex block %s: %s", block_id, exc)
        return False

    if result.returncode != 0:
        LOGGER.warning("rex focus %s exited with %d", block_id, result.returncode)
        return False

    LOGGER.info(
        "Focused waiting block %s (session=%s, window=%s)",
        block_id,
        resolved_session,
        window_id,
    )
    return True


def _start_windows_bridge(
    *,
    detect_wsl: Callable[[], bool] = is_wsl,
    script_path: Path = WINDOWS_BRIDGE_SCRIPT,
    find_powershell: Callable[[], str | None] = _find_powershell,
    to_windows_path: Callable[[Path], str | None] = _to_windows_path,
) -> subprocess.Popen[str] | None:
    if not detect_wsl() or not script_path.is_file():
        return None

    powershell = find_powershell()
    if powershell is None:
        return None

    win_script = to_windows_path(script_path)
    if win_script is None:
        return None

    cmd = [
        powershell,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        win_script,
    ]
    try:
        return subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
    except OSError as exc:
        LOGGER.warning("Failed to launch Windows bridge: %s", exc)
        return None


def _make_bridge_slot_sender(
    bridge_proc: subprocess.Popen[str] | None,
    fallback: Callable[[SlotColors], bool],
) -> Callable[[SlotColors], bool]:
    def _send(slots: SlotColors) -> bool:
        if bridge_proc is not None and bridge_proc.poll() is None and bridge_proc.stdin is not None:
            try:
                bridge_proc.stdin.write(f"slots {format_slots_arg(slots)}\n")
                bridge_proc.stdin.flush()
                return True
            except OSError as exc:
                LOGGER.warning("Windows bridge stdin write failed, falling back: %s", exc)
        return fallback(slots)

    return _send


def _merge_event_streams(
    primary: Iterable[str],
    secondary: Iterable[str] | None,
) -> Iterable[str]:
    """Yields lines from primary and optional secondary until primary reaches EOF."""
    if secondary is None:
        yield from primary
        return

    merged: queue.Queue[str | None] = queue.Queue()

    def _pump(stream: Iterable[str], *, send_eof: bool) -> None:
        try:
            for item in stream:
                merged.put(item)
        finally:
            if send_eof:
                merged.put(None)

    threading.Thread(target=_pump, args=(primary,), kwargs={"send_eof": True}, daemon=True).start()
    threading.Thread(
        target=_pump, args=(secondary,), kwargs={"send_eof": False}, daemon=True
    ).start()

    while True:
        item = merged.get()
        if item is None:
            return
        yield item


def _stop_process(proc: subprocess.Popen[str] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _is_user_present_in_block(
    block_id: str,
    session_id: str | None,
    tracker: NotificationTracker,
    inspect_session: Callable[[str], dict[str, object] | None],
) -> bool:
    if not tracker.app_focused or session_id is None:
        return False
    if tracker.active_session_id is not None and session_id != tracker.active_session_id:
        return False
    if tracker.active_session_id is None and bool(tracker.waiting_sessions - {session_id}):
        return False
    view = inspect_session(session_id)
    if view is None:
        return False
    focused, _ = _extract_focus_and_blocks(view)
    return block_id in focused


def _handle_jump_event(
    event_type: str,
    event: dict[str, object],
    tracker: NotificationTracker,
    focus_block: Callable[[str, str | None], bool],
) -> bool:
    if event_type == "jump_to_waiting":
        target = tracker.next_waiting_target()
    elif event_type == "jump_to_slot":
        slot = _extract_payload(event).get("slot")
        target = (
            tracker.waiting_slot_target(slot)
            if isinstance(slot, int) and not isinstance(slot, bool)
            else None
        )
    else:
        return False

    if target is not None:
        target_block, target_session = target
        if focus_block(target_block, target_session):
            tracker.app_focused = True
            if target_session is not None:
                tracker.active_session_id = target_session
            tracker.clear_block(target_block)
    return True


def _inspect_and_apply(
    session_to_inspect: str,
    tracker: NotificationTracker,
    inspect_session: Callable[[str], dict[str, object] | None],
    list_sessions: Callable[[], list[str]],
) -> None:
    if session_to_inspect == INSPECT_ALL_SESSIONS:
        if tracker.active_session_id is not None:
            session_ids = [tracker.active_session_id]
        else:
            candidates = sorted(tracker.waiting_sessions) or list_sessions()
            session_ids = candidates if len(candidates) == 1 else []
    else:
        session_ids = [session_to_inspect]
    for sid in session_ids:
        view = inspect_session(sid)
        if view is not None:
            tracker.apply_session_view(sid, view)


def process_event_stream(
    lines: Iterable[str],
    *,
    send_slot_colors: Callable[[SlotColors], bool] = send_slots,
    inspect_session: Callable[[str], dict[str, object] | None] = inspect_rex_session,
    list_sessions: Callable[[], list[str]] = list_rex_sessions,
    focus_block: Callable[[str, str | None], bool] = focus_rex_block,
) -> int:
    """Consumes newline-delimited Rex JSON events until EOF and clears on disconnect."""
    tracker = NotificationTracker()
    last_sent: SlotColors = EMPTY_SLOTS

    def _sync_leds() -> None:
        nonlocal last_sent
        current = tracker.slot_colors
        if current != last_sent and send_slot_colors(current):
            last_sent = current

    def _check_present(block_id: str, session_id: str | None) -> bool:
        return _is_user_present_in_block(block_id, session_id, tracker, inspect_session)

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

        if _handle_jump_event(_normalize_event_type(event), event, tracker, focus_block):
            _sync_leds()
            continue

        session_to_inspect = tracker.handle_event(event, is_block_present=_check_present)
        if session_to_inspect is not None:
            _inspect_and_apply(session_to_inspect, tracker, inspect_session, list_sessions)
        _sync_leds()

    if last_sent != EMPTY_SLOTS:
        send_slot_colors(EMPTY_SLOTS)

    return 1


def run_rex_events(
    *,
    send_slot_colors: Callable[[SlotColors], bool] = send_slots,
    inspect_session: Callable[[str], dict[str, object] | None] = inspect_rex_session,
) -> int:
    """Streams `rex events --all --json` and updates the Geonix 4-slot column indicator."""
    stop_requested = False
    stop_signal: int | None = None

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

    bridge_proc = _start_windows_bridge()

    def _handle_stop(signum: int, _frame: object) -> None:
        nonlocal stop_requested, stop_signal
        stop_requested = True
        stop_signal = signum
        proc.terminate()

    prev_sigint = signal.signal(signal.SIGINT, _handle_stop)
    prev_sigterm = signal.signal(signal.SIGTERM, _handle_stop)

    try:
        if proc.stdout is None:
            return 1
        stream = _merge_event_streams(
            proc.stdout,
            bridge_proc.stdout if bridge_proc is not None else None,
        )
        sender = (
            _make_bridge_slot_sender(bridge_proc, send_slot_colors)
            if send_slot_colors is send_slots
            else send_slot_colors
        )
        exit_code = process_event_stream(
            stream,
            send_slot_colors=sender,
            inspect_session=inspect_session,
        )
        if stop_signal is not None:
            LOGGER.info("Received signal %d, shutting down", stop_signal)
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)
        _stop_process(proc)
        _stop_process(bridge_proc)

    return 0 if stop_requested else exit_code


def main() -> int:
    """Configures logging and runs the Rex notification watcher."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    return run_rex_events()


if __name__ == "__main__":
    sys.exit(main())
