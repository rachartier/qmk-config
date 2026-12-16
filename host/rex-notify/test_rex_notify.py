"""Unit tests for the Rex ESC notification watcher."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from rex_notify import (
    HIDRAW_REPORT_ID,
    NotificationTracker,
    RAW_HID_USAGE_PAGE,
    REX_NOTIFY_VALUE_ID,
    VIA_COMMAND_CUSTOM_SET_VALUE,
    VIA_CUSTOM_CHANNEL,
    VIA_PACKET_SIZE,
    build_via_packet,
    find_hidraw_device,
    has_usage_page,
    process_event_stream,
    send_hidraw_packet,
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

            ok = send_hidraw_packet(True, find_device=lambda: fake_dev)

            self.assertTrue(ok)
            written = fake_dev.read_bytes()
            self.assertEqual(len(written), VIA_PACKET_SIZE + 1)
            self.assertEqual(written[0], HIDRAW_REPORT_ID)
            self.assertEqual(written[1:], build_via_packet(True))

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
        for status in ("blocked", "finished", "failed", "done", "error"):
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

        exit_code = process_event_stream(lines, send=lambda state: sent.append(state) or True)

        self.assertEqual(exit_code, 1)
        self.assertEqual(sent, [True, False])

    def test_clears_on_idle_and_block_closed(self) -> None:
        sent: list[bool] = []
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

        process_event_stream(lines, send=lambda state: sent.append(state) or True)

        self.assertEqual(sent, [True, False, True, False])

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
                        "blocks": [{"block_id": "b1"}],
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
            send=lambda state: sent.append(state) or True,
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

        exit_code = process_event_stream(lines, send=lambda state: sent.append(state) or True)

        self.assertEqual(exit_code, 1)
        self.assertEqual(sent, [True, False])

    def test_unplugged_device_keeps_watcher_running_and_retries_next_transition(self) -> None:
        attempts: list[bool] = []
        plugged = False

        def flaky_send(state: bool) -> bool:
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
            process_event_stream(lines, send=lambda state: sent.append(state) or True)

        self.assertEqual(sent, [True, False])


if __name__ == "__main__":
    unittest.main()
