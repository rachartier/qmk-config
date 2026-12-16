"""Unit tests for the Rex ESC notification watcher."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from rex_notify import (
    COLOR_BLOCKED,
    COLOR_FAILED,
    COLOR_FINISHED,
    HIDRAW_REPORT_ID,
    RAW_HID_USAGE_PAGE,
    REX_NOTIFY_VALUE_ID,
    VIA_COMMAND_CUSTOM_SET_VALUE,
    VIA_CUSTOM_CHANNEL,
    VIA_PACKET_SIZE,
    WINDOWS_HID_SCRIPT,
    NotificationTracker,
    RgbColor,
    build_via_packet,
    find_hidraw_device,
    has_usage_page,
    is_wsl,
    process_event_stream,
    send_hidraw_packet,
    send_notification,
    send_windows_hid_packet,
)

# Minimal QMK Raw HID report descriptor: Usage Page (0xFF60), Usage (0x61), Collection (Application), End Collection.
QMK_RAW_HID_DESCRIPTOR = bytes([0x06, 0x60, 0xFF, 0x09, 0x61, 0xA1, 0x01, 0xC0])
# Standard keyboard descriptor: Usage Page (Generic Desktop 0x01), Usage (Keyboard 0x06).
KEYBOARD_DESCRIPTOR = bytes([0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0xC0])


def _jsonl(*events: dict[str, object]) -> list[str]:
    return [json.dumps(event) for event in events]


class ViaPacketTest(unittest.TestCase):
    def test_build_via_packet_on_and_off(self) -> None:
        on_packet = build_via_packet(True)
        off_packet = build_via_packet(False)

        self.assertEqual(len(on_packet), VIA_PACKET_SIZE)
        self.assertEqual(
            list(on_packet[:4]),
            [VIA_COMMAND_CUSTOM_SET_VALUE, VIA_CUSTOM_CHANNEL, REX_NOTIFY_VALUE_ID, 1],
        )
        self.assertEqual(on_packet[4:], bytes(VIA_PACKET_SIZE - 4))

        self.assertEqual(len(off_packet), VIA_PACKET_SIZE)
        self.assertEqual(
            list(off_packet[:4]),
            [VIA_COMMAND_CUSTOM_SET_VALUE, VIA_CUSTOM_CHANNEL, REX_NOTIFY_VALUE_ID, 0],
        )
        self.assertEqual(off_packet[4:], bytes(VIA_PACKET_SIZE - 4))

    def test_build_via_packet_encodes_rgb_color_and_rejects_out_of_range(self) -> None:
        colored = build_via_packet(True, COLOR_FAILED)
        self.assertEqual(list(colored[4:7]), [255, 5, 5])
        self.assertEqual(colored[7:], bytes(VIA_PACKET_SIZE - 7))

        off_with_color = build_via_packet(False, COLOR_FINISHED)
        self.assertEqual(off_with_color[4:], bytes(VIA_PACKET_SIZE - 4))

        with self.assertRaises(ValueError):
            build_via_packet(True, (256, 0, 0))
        with self.assertRaises(ValueError):
            build_via_packet(True, (0, -1, 0))


class HidDescriptorTest(unittest.TestCase):
    def test_has_usage_page_matches_qmk_raw_hid(self) -> None:
        self.assertTrue(has_usage_page(QMK_RAW_HID_DESCRIPTOR, RAW_HID_USAGE_PAGE))
        self.assertFalse(has_usage_page(KEYBOARD_DESCRIPTOR, RAW_HID_USAGE_PAGE))

    def test_has_usage_page_ignores_bytes_inside_long_item(self) -> None:
        # Long item (0xFE) with 3 bytes of payload containing 0x06 0x60 0xFF must not match.
        descriptor = bytes([0xFE, 0x03, 0x00, 0x06, 0x60, 0xFF]) + KEYBOARD_DESCRIPTOR
        self.assertFalse(has_usage_page(descriptor, RAW_HID_USAGE_PAGE))

    def test_has_usage_page_handles_truncated_descriptor(self) -> None:
        self.assertFalse(has_usage_page(bytes([0x06, 0x60]), RAW_HID_USAGE_PAGE))
        self.assertFalse(has_usage_page(bytes([0xFE, 0x05]), RAW_HID_USAGE_PAGE))

    def test_find_hidraw_device_picks_matching_interface(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sysfs = root / "sysfs"
            dev = root / "dev"
            (sysfs / "hidraw0" / "device").mkdir(parents=True)
            (sysfs / "hidraw1" / "device").mkdir(parents=True)
            (sysfs / "hidraw0" / "device" / "report_descriptor").write_bytes(KEYBOARD_DESCRIPTOR)
            (sysfs / "hidraw1" / "device" / "report_descriptor").write_bytes(QMK_RAW_HID_DESCRIPTOR)

            found = find_hidraw_device(sysfs_root=sysfs, dev_root=dev)
            self.assertEqual(found, dev / "hidraw1")

    def test_find_hidraw_device_returns_none_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does-not-exist"
            self.assertIsNone(find_hidraw_device(sysfs_root=missing, dev_root=Path(tmp)))


class HidrawSinkTest(unittest.TestCase):
    def test_send_hidraw_packet_writes_report_id_plus_32_byte_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_dev = Path(tmp) / "hidraw1"
            fake_dev.touch()

            ok = send_hidraw_packet(True, COLOR_FINISHED, find_device=lambda: fake_dev)

            self.assertTrue(ok)
            written = fake_dev.read_bytes()
            self.assertEqual(len(written), VIA_PACKET_SIZE + 1)
            self.assertEqual(written[0], HIDRAW_REPORT_ID)
            self.assertEqual(written[1:], build_via_packet(True, COLOR_FINISHED))

    def test_send_hidraw_packet_handles_missing_device_without_crashing(self) -> None:
        with self.assertLogs("rex_notify", level="WARNING"):
            ok = send_hidraw_packet(True, find_device=lambda: None)
        self.assertFalse(ok)

    def test_send_hidraw_packet_handles_unplugged_device_oserror(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_node = Path(tmp) / "hidraw9"
            with self.assertLogs("rex_notify", level="WARNING"):
                ok = send_hidraw_packet(True, find_device=lambda: missing_node)
            self.assertFalse(ok)

    def test_send_hidraw_packet_handles_unwritable_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory_not_file = Path(tmp) / "hidraw_dir"
            os.mkdir(directory_not_file)
            with self.assertLogs("rex_notify", level="WARNING"):
                ok = send_hidraw_packet(True, find_device=lambda: directory_not_file)
            self.assertFalse(ok)


class NotificationTrackerTest(unittest.TestCase):
    def test_transitions_on_for_all_waiting_statuses_and_desktop_notification(self) -> None:
        expected_colors = {
            "blocked": COLOR_BLOCKED,
            "finished": COLOR_FINISHED,
            "done": COLOR_FINISHED,
            "failed": COLOR_FAILED,
            "error": COLOR_FAILED,
        }
        for status, expected_color in expected_colors.items():
            with self.subTest(status=status):
                tracker = NotificationTracker()
                transition, _ = tracker.handle_event(
                    {
                        "type": "terminal.program_status_changed",
                        "block_id": "b1",
                        "payload": {"record": {"state": status}},
                    }
                )
                self.assertIs(transition, True)
                self.assertTrue(tracker.active)
                self.assertEqual(tracker.color, expected_color)

        tracker = NotificationTracker()
        transition, _ = tracker.handle_event(
            {
                "type": "com.superlogical.terminal.desktop_notification",
                "block_id": "b2",
                "payload": {"title": "Done", "body": "Ready"},
            }
        )
        self.assertIs(transition, True)
        self.assertTrue(tracker.active)
        self.assertEqual(tracker.color, COLOR_BLOCKED)

    def test_color_priority_escalates_and_deescalates_across_waiting_panes(self) -> None:
        sent: list[tuple[bool, RgbColor | None]] = []
        lines = _jsonl(
            {
                "type": "terminal.program_status_changed",
                "block_id": "b1",
                "payload": {"record": {"state": "finished"}},
            },
            {
                "type": "terminal.program_status_changed",
                "block_id": "b2",
                "payload": {"record": {"state": "blocked"}},
            },
            {
                "type": "terminal.program_status_changed",
                "block_id": "b3",
                "payload": {"record": {"state": "failed"}},
            },
            # Lower-priority pane arriving while failed is active should not re-send.
            {
                "type": "terminal.program_status_changed",
                "block_id": "b4",
                "payload": {"record": {"state": "done"}},
            },
            # Clearing failed pane drops back to blocked (orange).
            {
                "type": "terminal.program_status_changed",
                "block_id": "b3",
                "payload": {"record": {"state": "working"}},
            },
            # Clearing blocked pane drops back to finished (green).
            {
                "type": "terminal.program_status_changed",
                "block_id": "b2",
                "payload": {"record": {"state": "idle"}},
            },
            # Clearing remaining finished panes turns OFF.
            {
                "type": "block_closed",
                "block_id": "b1",
            },
            {
                "type": "block_closed",
                "block_id": "b4",
            },
        )

        process_event_stream(
            lines,
            send=lambda state, color: sent.append((state, color)) or True,
        )

        self.assertEqual(
            sent,
            [
                (True, COLOR_FINISHED),
                (True, COLOR_BLOCKED),
                (True, COLOR_FAILED),
                (True, COLOR_BLOCKED),
                (True, COLOR_FINISHED),
                (False, None),
            ],
        )

    def test_multiple_waiting_panes_stay_on_until_last_clears(self) -> None:
        sent: list[bool] = []
        lines = _jsonl(
            {
                "type": "terminal.program_status_changed",
                "block_id": "b1",
                "session_id": "s1",
                "payload": {"record": {"state": "blocked"}},
            },
            {
                "type": "terminal.desktop_notification",
                "block_id": "b2",
                "session_id": "s1",
                "payload": {"title": "Agent", "body": "Finished"},
            },
            # b1 resumes working, but b2 is still waiting -> stays ON.
            {
                "type": "terminal.program_status_changed",
                "block_id": "b1",
                "session_id": "s1",
                "payload": {"record": {"state": "working"}},
            },
            # b2 becomes focused -> last waiting block clears -> ON -> OFF.
            {
                "type": "session_view_changed",
                "session_id": "s1",
                "payload": {"focused_block_id": "b2"},
            },
        )

        exit_code = process_event_stream(
            lines, send=lambda state, _color: sent.append(state) or True
        )

        self.assertEqual(exit_code, 1)
        self.assertEqual(sent, [True, False])

    def test_clears_on_idle_and_block_closed(self) -> None:
        sent: list[tuple[bool, RgbColor | None]] = []
        lines = _jsonl(
            {
                "type": "terminal.program_status_changed",
                "block_id": "b1",
                "payload": {"record": {"state": "finished"}},
            },
            {
                "type": "terminal.program_status_changed",
                "block_id": "b1",
                "payload": {"record": {"state": "idle"}},
            },
            {
                "type": "terminal.program_status_changed",
                "block_id": "b2",
                "payload": {"record": {"state": "failed"}},
            },
            {
                "type": "block_closed",
                "block_id": "b2",
                "payload": {"reason": "exit"},
            },
        )

        process_event_stream(lines, send=lambda state, color: sent.append((state, color)) or True)

        self.assertEqual(
            sent,
            [(True, COLOR_FINISHED), (False, None), (True, COLOR_FAILED), (False, None)],
        )

    def test_session_view_changed_falls_back_to_session_inspect(self) -> None:
        sent: list[bool] = []
        inspected: list[str] = []

        def fake_inspect(session_id: str) -> dict[str, object]:
            inspected.append(session_id)
            return {
                "active_window_id": "w1",
                "windows": [
                    {
                        "window_id": "w1",
                        "focused_block_id": "b1",
                        "layers": [
                            {
                                "layer_id": "l1",
                                "blocks": [{"block_id": "b1"}],
                            }
                        ],
                    }
                ],
            }

        lines = _jsonl(
            # When nothing is waiting, session_view_changed should not call inspect.
            {"type": "session_view_changed", "session_id": "s1", "payload": {"revision": 1}},
            {
                "type": "terminal.program_status_changed",
                "block_id": "b1",
                "session_id": "s1",
                "payload": {"record": {"state": "blocked"}},
            },
            {"type": "session_view_changed", "session_id": "s1", "payload": {"revision": 2}},
        )

        process_event_stream(
            lines,
            send=lambda state, _color: sent.append(state) or True,
            inspect_session=fake_inspect,
        )

        self.assertEqual(inspected, ["s1"])
        self.assertEqual(sent, [True, False])

    def test_disconnect_clears_active_pulse_and_exits_nonzero(self) -> None:
        sent: list[bool] = []
        lines = _jsonl(
            {
                "type": "terminal.program_status_changed",
                "block_id": "b1",
                "payload": {"record": {"state": "blocked"}},
            }
        )

        exit_code = process_event_stream(
            lines, send=lambda state, _color: sent.append(state) or True
        )

        self.assertEqual(exit_code, 1)
        self.assertEqual(sent, [True, False])

    def test_unplugged_device_keeps_watcher_running_and_retries_next_transition(self) -> None:
        attempts: list[bool] = []
        plugged = False

        def flaky_send(state: bool, _color: RgbColor | None) -> bool:
            attempts.append(state)
            return plugged

        lines = _jsonl(
            {
                "type": "terminal.program_status_changed",
                "block_id": "b1",
                "payload": {"record": {"state": "blocked"}},
            },
            {
                "type": "terminal.program_status_changed",
                "block_id": "b1",
                "payload": {"record": {"state": "working"}},
            },
        )
        # First transition fails (unplugged); second transition still runs cleanly.
        exit_code = process_event_stream(lines, send=flaky_send)

        self.assertEqual(exit_code, 1)
        self.assertEqual(attempts, [True, False])

    def test_unwraps_rex_session_event_and_block_event_envelopes(self) -> None:
        sent: list[bool] = []
        lines = _jsonl(
            {
                "type": "session_event",
                "payload": {
                    "session_id": "s1",
                    "event": {
                        "type": "block_event",
                        "payload": {
                            "block_id": "b1",
                            "creator_name": "com.superlogical.terminal",
                            "name": "program_status_changed",
                            "payload": {"id": "claude", "record": {"state": "blocked"}},
                        },
                    },
                },
            },
            {
                "type": "block_event",
                "payload": {
                    "block_id": "b2",
                    "session_id": "s1",
                    "creator_name": "com.superlogical.terminal",
                    "name": "desktop_notification",
                    "payload": {"title": "Agent", "body": "Ready"},
                },
            },
            {
                "type": "session_event",
                "payload": {
                    "session_id": "s1",
                    "event": {
                        "type": "block_closed",
                        "block_id": "b1",
                        "payload": {"reason": "exit"},
                    },
                },
            },
            {
                "type": "session_event",
                "payload": {
                    "session_id": "s1",
                    "event": {
                        "type": "session_view_changed",
                        "payload": {"focused_block_id": "b2"},
                    },
                },
            },
        )

        exit_code = process_event_stream(
            lines, send=lambda state, _color: sent.append(state) or True
        )

        self.assertEqual(exit_code, 1)
        self.assertEqual(sent, [True, False])

    def test_program_status_removed_clears_waiting_block(self) -> None:
        sent: list[bool] = []
        lines = _jsonl(
            {
                "type": "block_event",
                "payload": {
                    "block_id": "b1",
                    "creator_name": "com.superlogical.terminal",
                    "name": "program_status_changed",
                    "payload": {"id": "claude", "record": {"state": "blocked"}},
                },
            },
            {
                "type": "block_event",
                "payload": {
                    "block_id": "b1",
                    "creator_name": "com.superlogical.terminal",
                    "name": "program_status_removed",
                    "payload": {"id": "claude", "reason": "clear"},
                },
            },
            {
                "type": "terminal.program_status_changed",
                "block_id": "b2",
                "payload": {"record": {"state": "finished"}},
            },
            {
                "type": "terminal.program_status_removed",
                "block_id": "b2",
                "payload": {"id": "codex"},
            },
        )

        process_event_stream(lines, send=lambda state, _color: sent.append(state) or True)

        self.assertEqual(sent, [True, False, True, False])

    def test_session_inspect_prunes_closed_blocks_from_window_layers(self) -> None:
        sent: list[bool] = []

        def fake_inspect(_session_id: str) -> dict[str, object]:
            return {
                "active_window_id": "w1",
                "windows": [
                    {
                        "window_id": "w1",
                        "focused_block_id": "b_other",
                        "layers": [
                            {
                                "layer_id": "l1",
                                "blocks": [{"block_id": "b_other"}],
                            }
                        ],
                    }
                ],
            }

        lines = _jsonl(
            {
                "type": "session_event",
                "payload": {
                    "session_id": "s1",
                    "event": {
                        "type": "block_event",
                        "payload": {
                            "block_id": "b_closed",
                            "creator_name": "com.superlogical.terminal",
                            "name": "program_status_changed",
                            "payload": {"id": "claude", "record": {"state": "blocked"}},
                        },
                    },
                },
            },
            {
                "type": "session_event",
                "payload": {
                    "session_id": "s1",
                    "event": {
                        "type": "session_view_changed",
                        "payload": {"revision": 2},
                    },
                },
            },
            # Re-triggering another block proves b_closed cleared on session_view_changed, not EOF.
            {
                "type": "session_event",
                "payload": {
                    "session_id": "s1",
                    "event": {
                        "type": "block_event",
                        "payload": {
                            "block_id": "b_other",
                            "creator_name": "com.superlogical.terminal",
                            "name": "program_status_changed",
                            "payload": {"id": "claude", "record": {"state": "blocked"}},
                        },
                    },
                },
            },
        )

        process_event_stream(
            lines,
            send=lambda state, _color: sent.append(state) or True,
            inspect_session=fake_inspect,
        )

        self.assertEqual(sent, [True, False, True, False])

    def test_program_status_record_id_is_not_used_as_block_id(self) -> None:
        tracker = NotificationTracker()
        transition, _ = tracker.handle_event(
            {
                "type": "terminal.program_status_changed",
                "payload": {"id": "claude", "record": {"state": "blocked"}},
            }
        )

        self.assertIsNone(transition)
        self.assertFalse(tracker.active)
        self.assertEqual(tracker.waiting_blocks, frozenset())

    def test_malformed_json_and_blank_lines_are_ignored(self) -> None:
        sent: list[bool] = []
        lines = [
            "",
            "   ",
            "{not valid json",
            '["not", "an", "object"]',
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b1",
                    "payload": {"record": {"state": "blocked"}},
                }
            ),
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b1",
                    "payload": {"record": {"state": "idle"}},
                }
            ),
        ]

        with self.assertLogs("rex_notify", level="WARNING"):
            process_event_stream(lines, send=lambda state, _color: sent.append(state) or True)

        self.assertEqual(sent, [True, False])


class WindowsHidBackendTest(unittest.TestCase):
    def test_is_wsl_detects_microsoft_kernel_and_handles_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wsl_version = root / "wsl_version"
            wsl_version.write_text("Linux version 6.6.87.2-microsoft-standard-WSL2", encoding="utf-8")
            linux_version = root / "linux_version"
            linux_version.write_text("Linux version 6.12.0-generic", encoding="utf-8")

            self.assertTrue(is_wsl(wsl_version))
            self.assertFalse(is_wsl(linux_version))
            self.assertFalse(is_wsl(root / "missing"))

    def test_send_notification_routes_to_windows_on_wsl_and_hidraw_on_linux(self) -> None:
        calls: list[tuple[str, bool, RgbColor | None]] = []

        ok_wsl = send_notification(
            True,
            COLOR_FAILED,
            detect_wsl=lambda: True,
            send_linux=lambda active, color: calls.append(("linux", active, color)) or True,
            send_windows=lambda active, color: calls.append(("windows", active, color)) or True,
        )
        ok_linux = send_notification(
            False,
            None,
            detect_wsl=lambda: False,
            send_linux=lambda active, color: calls.append(("linux", active, color)) or True,
            send_windows=lambda active, color: calls.append(("windows", active, color)) or True,
        )

        self.assertTrue(ok_wsl)
        self.assertTrue(ok_linux)
        self.assertEqual(calls, [("windows", True, COLOR_FAILED), ("linux", False, None)])

    def test_send_windows_hid_packet_invokes_powershell_and_handles_errors(self) -> None:
        commands: list[list[str]] = []

        def fake_run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            commands.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        self.assertTrue(
            send_windows_hid_packet(
                True,
                COLOR_FINISHED,
                find_powershell=lambda: "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
                to_windows_path=lambda _p: r"\\wsl.localhost\Ubuntu\host\rex-notify\send_hid_win.ps1",
                run_command=fake_run,
            )
        )
        self.assertEqual(
            commands[0],
            [
                "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                r"\\wsl.localhost\Ubuntu\host\rex-notify\send_hid_win.ps1",
                "1",
                "-Red",
                "0",
                "-Green",
                "255",
                "-Blue",
                "0",
            ],
        )

        with self.assertLogs("rex_notify", level="WARNING"):
            self.assertFalse(send_windows_hid_packet(False, find_powershell=lambda: None))

        def failing_run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="Geonix not found")

        with self.assertLogs("rex_notify", level="WARNING"):
            self.assertFalse(
                send_windows_hid_packet(
                    False,
                    find_powershell=lambda: "powershell.exe",
                    to_windows_path=lambda _p: r"C:\send_hid_win.ps1",
                    run_command=failing_run,
                )
            )

        def timeout_run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            raise subprocess.TimeoutExpired(cmd, timeout=10)

        with self.assertLogs("rex_notify", level="WARNING"):
            self.assertFalse(
                send_windows_hid_packet(
                    True,
                    find_powershell=lambda: "powershell.exe",
                    to_windows_path=lambda _p: r"C:\send_hid_win.ps1",
                    run_command=timeout_run,
                )
            )

    def test_windows_helper_script_declares_geonix_ids_and_via_command(self) -> None:
        script = WINDOWS_HID_SCRIPT.read_text(encoding="utf-8")
        for expected in ("0x36B0", "0x313C", "0xFF60", "0x07", "0x00", "0x01"):
            self.assertIn(expected, script)
        # PowerShell reserves $PID as a read-only automatic variable.
        self.assertNotIn("$Pid", script)
        self.assertIn("[return: MarshalAs(UnmanagedType.U1)]", script)


if __name__ == "__main__":
    unittest.main()
