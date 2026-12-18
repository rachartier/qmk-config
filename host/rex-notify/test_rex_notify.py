"""Unit tests for the Rex 4-slot column notification watcher."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import cast

from rex_notify import (
    COLOR_BLOCKED,
    COLOR_FAILED,
    COLOR_FINISHED,
    EMPTY_SLOTS,
    HIDRAW_REPORT_ID,
    RAW_HID_USAGE_PAGE,
    REX_NOTIFY_SLOTS_VALUE_ID,
    SLOT_OFF,
    VIA_COMMAND_CUSTOM_SET_VALUE,
    VIA_CUSTOM_CHANNEL,
    VIA_PACKET_SIZE,
    WINDOWS_BRIDGE_EXE,
    NotificationTracker,
    SlotColors,
    _make_bridge_slot_sender,
    _merge_event_streams,
    build_via_slots_packet,
    find_hidraw_device,
    format_slots_arg,
    has_usage_page,
    is_wsl,
    process_event_stream,
    send_hidraw_slots_packet,
    send_slots,
    send_windows_hid_slots_packet,
)

QMK_RAW_HID_DESCRIPTOR = bytes([0x06, 0x60, 0xFF, 0x09, 0x61, 0xA1, 0x01, 0xC0])
KEYBOARD_DESCRIPTOR = bytes([0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0xC0])


class ViaPacketTests(unittest.TestCase):
    def test_build_via_slots_packet_and_format(self) -> None:
        slots: SlotColors = (COLOR_BLOCKED, COLOR_FINISHED, COLOR_FAILED, SLOT_OFF)
        pkt = build_via_slots_packet(slots)
        self.assertEqual(len(pkt), VIA_PACKET_SIZE)
        self.assertEqual(
            list(pkt[:15]),
            [
                VIA_COMMAND_CUSTOM_SET_VALUE,
                VIA_CUSTOM_CHANNEL,
                REX_NOTIFY_SLOTS_VALUE_ID,
                *COLOR_BLOCKED,
                *COLOR_FINISHED,
                *COLOR_FAILED,
                *SLOT_OFF,
            ],
        )
        self.assertTrue(all(byte == 0 for byte in pkt[15:]))
        self.assertEqual(format_slots_arg(slots), "255,15,0;0,90,0;255,5,5;0,0,0")

    def test_rejects_out_of_range_rgb_channel(self) -> None:
        with self.assertRaises(ValueError):
            build_via_slots_packet(((256, 0, 0), SLOT_OFF, SLOT_OFF, SLOT_OFF))


class HidDescriptorAndTransportTests(unittest.TestCase):
    def test_has_usage_page_matches_qmk_raw_hid(self) -> None:
        self.assertTrue(has_usage_page(QMK_RAW_HID_DESCRIPTOR, RAW_HID_USAGE_PAGE))
        self.assertFalse(has_usage_page(KEYBOARD_DESCRIPTOR, RAW_HID_USAGE_PAGE))
        self.assertFalse(has_usage_page(b""))

    def test_find_and_write_hidraw_slots_packet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sysfs = root / "sysfs"
            dev = root / "dev"
            dev.mkdir()

            (sysfs / "hidraw0" / "device").mkdir(parents=True)
            (sysfs / "hidraw0" / "device" / "uevent").write_text(
                "HID_ID=0003:000036B0:0000313C\n", encoding="utf-8"
            )
            (sysfs / "hidraw0" / "device" / "report_descriptor").write_bytes(KEYBOARD_DESCRIPTOR)

            (sysfs / "hidraw1" / "device").mkdir(parents=True)
            (sysfs / "hidraw1" / "device" / "uevent").write_text(
                "HID_ID=0003:00001234:00005678\n", encoding="utf-8"
            )
            (sysfs / "hidraw1" / "device" / "report_descriptor").write_bytes(QMK_RAW_HID_DESCRIPTOR)

            (sysfs / "hidraw2" / "device").mkdir(parents=True)
            (sysfs / "hidraw2" / "device" / "uevent").write_text(
                "HID_ID=malformed\n", encoding="utf-8"
            )
            (sysfs / "hidraw2" / "device" / "report_descriptor").write_bytes(QMK_RAW_HID_DESCRIPTOR)

            (sysfs / "hidraw3" / "device").mkdir(parents=True)
            (sysfs / "hidraw3" / "device" / "report_descriptor").write_bytes(QMK_RAW_HID_DESCRIPTOR)

            (sysfs / "hidraw4" / "device").mkdir(parents=True)
            (sysfs / "hidraw4" / "device" / "uevent").write_text(
                "HID_ID=0003:000036B0:0000313C\n", encoding="utf-8"
            )
            (sysfs / "hidraw4" / "device" / "report_descriptor").write_bytes(QMK_RAW_HID_DESCRIPTOR)

            found = find_hidraw_device(sysfs_root=sysfs, dev_root=dev)
            self.assertEqual(found, dev / "hidraw4")

            fake_dev = dev / "hidraw4"
            fake_dev.write_bytes(b"")
            slots: SlotColors = (COLOR_BLOCKED, SLOT_OFF, SLOT_OFF, SLOT_OFF)
            self.assertTrue(send_hidraw_slots_packet(slots, find_device=lambda: fake_dev))
            self.assertEqual(
                fake_dev.read_bytes(),
                bytes([HIDRAW_REPORT_ID]) + build_via_slots_packet(slots),
            )

            with self.assertLogs("rex_notify", level="WARNING"):
                self.assertFalse(send_hidraw_slots_packet(slots, find_device=lambda: None))

    def test_is_wsl_and_send_slots_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc_v = Path(tmp) / "version"
            proc_v.write_text("Linux version 6.6.0-microsoft-standard-WSL2", encoding="utf-8")
            self.assertTrue(is_wsl(proc_v))
            proc_v.write_text("Linux version 6.8.0-generic", encoding="utf-8")
            self.assertFalse(is_wsl(proc_v))

        calls: list[str] = []
        slots: SlotColors = (COLOR_FINISHED, SLOT_OFF, SLOT_OFF, SLOT_OFF)
        send_slots(
            slots,
            detect_wsl=lambda: True,
            send_linux=lambda _s: calls.append("linux") or True,
            send_windows=lambda _s: calls.append("windows") or True,
        )
        send_slots(
            slots,
            detect_wsl=lambda: False,
            send_linux=lambda _s: calls.append("linux") or True,
            send_windows=lambda _s: calls.append("windows") or True,
        )
        self.assertEqual(calls, ["windows", "linux"])

    def test_send_windows_hid_slots_packet_helper(self) -> None:
        commands: list[list[str]] = []
        slots: SlotColors = (COLOR_BLOCKED, COLOR_FINISHED, COLOR_FAILED, SLOT_OFF)

        def fake_run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            commands.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "rex-bridge.exe"
            fake_exe.write_bytes(b"MZ")

            self.assertTrue(
                send_windows_hid_slots_packet(
                    slots,
                    bridge_exe=fake_exe,
                    run_command=fake_run,
                )
            )
            self.assertEqual(
                commands[0],
                [str(fake_exe), "--slots", "255,15,0;0,90,0;255,5,5;0,0,0"],
            )

            with self.assertLogs("rex_notify", level="WARNING"):
                self.assertFalse(
                    send_windows_hid_slots_packet(
                        slots,
                        bridge_exe=Path(tmp) / "missing.exe",
                    )
                )

    def test_windows_scripts_contain_expected_bindings(self) -> None:
        notify_dir = WINDOWS_BRIDGE_EXE.parent
        self.assertFalse((notify_dir / "watch_focus_win.ps1").exists())
        self.assertFalse((notify_dir / "send_hid_win.ps1").exists())
        self.assertFalse((notify_dir / "rex_bridge.cs").exists())
        self.assertFalse((notify_dir / "geonix_hid.cs").exists())

        bridge_c = (notify_dir / "rex_bridge.c").read_text(encoding="utf-8")
        for expected in (
            "WriteFile",
            "HidP_GetCaps",
            "0x07",
            "0x36B0",
            "0x313C",
            "0xFF60",
            "0x02",
            "--slots",
            "--state",
            "SetWinEventHook",
            "GetForegroundWindow",
            "host_app_focus",
            "RegisterHotKey",
            "PostThreadMessageW",
            "WM_QUIT",
            "VK_F19",
            "VK_F20",
            "VK_F24",
            "clear_all",
            "jump_to_slot",
            "jump_to_waiting",
            "SetForegroundWindow",
        ):
            self.assertIn(expected, bridge_c)

        build_sh = (notify_dir / "build_bridge.sh").read_text(encoding="utf-8")
        for expected in ("x86_64-w64-mingw32-gcc", "rex_bridge.c", "rex-bridge.exe"):
            self.assertIn(expected, build_sh)

    def test_bridge_slot_sender_writes_and_falls_back_on_error(self) -> None:
        slots: SlotColors = (COLOR_BLOCKED, SLOT_OFF, SLOT_OFF, SLOT_OFF)
        fallback_calls: list[SlotColors] = []

        class _FakeProc:
            def __init__(self, stdin: io.StringIO | None, alive: bool = True) -> None:
                self.stdin = stdin
                self._alive = alive

            def poll(self) -> int | None:
                return None if self._alive else 1

        buf = io.StringIO()
        sender = _make_bridge_slot_sender(
            cast("subprocess.Popen[str]", _FakeProc(buf)),
            lambda s: fallback_calls.append(s) or True,
        )
        self.assertTrue(sender(slots))
        self.assertEqual(buf.getvalue(), "slots 255,15,0;0,0,0;0,0,0;0,0,0\n")
        self.assertEqual(fallback_calls, [])

        class _BrokenStdin(io.StringIO):
            def write(self, s: str) -> int:
                raise OSError("broken pipe")

        broken_sender = _make_bridge_slot_sender(
            cast("subprocess.Popen[str]", _FakeProc(_BrokenStdin())),
            lambda s: fallback_calls.append(s) or True,
        )
        with self.assertLogs("rex_notify", level="WARNING"):
            self.assertTrue(broken_sender(slots))
        self.assertEqual(fallback_calls, [slots])

        dead_sender = _make_bridge_slot_sender(
            cast("subprocess.Popen[str]", _FakeProc(io.StringIO(), alive=False)),
            lambda s: fallback_calls.append(s) or True,
        )
        self.assertTrue(dead_sender(slots))
        self.assertEqual(len(fallback_calls), 2)

    def test_merge_event_streams_yields_lines_and_stops_on_primary_eof(self) -> None:
        primary = ["p1\n", "p2\n"]
        secondary = ["s1\n"]
        merged = list(_merge_event_streams(primary, secondary))
        self.assertIn("p1\n", merged)
        self.assertIn("p2\n", merged)
        self.assertEqual(list(_merge_event_streams(primary, None)), primary)


class NotificationTrackerTests(unittest.TestCase):
    def test_nested_session_and_block_envelopes(self) -> None:
        tracker = NotificationTracker()
        tracker.handle_event(
            {
                "type": "session_event",
                "payload": {
                    "session_id": "sess-1",
                    "event": {
                        "type": "block_event",
                        "payload": {
                            "block_id": "blk-1",
                            "creator_name": "com.superlogical.terminal",
                            "name": "program_status_changed",
                            "payload": {"record": {"state": "blocked"}},
                        },
                    },
                },
            }
        )
        self.assertEqual(
            tracker.slot_colors,
            (COLOR_BLOCKED, COLOR_BLOCKED, COLOR_BLOCKED, COLOR_BLOCKED),
        )
        self.assertEqual(tracker.waiting_slot_target(0), ("blk-1", "sess-1"))
        self.assertEqual(tracker.waiting_slot_target(3), ("blk-1", "sess-1"))

    def test_lower_priority_status_does_not_downgrade_same_block(self) -> None:
        tracker = NotificationTracker()
        tracker.handle_event(
            {"type": "terminal.desktop_notification", "block_id": "b1", "session_id": "s1"}
        )
        self.assertEqual(tracker.slot_colors[0], COLOR_BLOCKED)

        # Lower-priority finished must not overwrite orange with green.
        tracker.handle_event(
            {
                "type": "terminal.program_status_changed",
                "block_id": "b1",
                "session_id": "s1",
                "payload": {"state": "finished"},
            }
        )
        self.assertEqual(tracker.slot_colors[0], COLOR_BLOCKED)

        # Higher-priority failed upgrades in-place.
        tracker.handle_event(
            {
                "type": "terminal.program_status_changed",
                "block_id": "b1",
                "session_id": "s1",
                "payload": {"state": "failed"},
            }
        )
        self.assertEqual(tracker.slot_colors[0], COLOR_FAILED)

        # Clearing resets so the next cycle starts fresh.
        tracker.handle_event(
            {
                "type": "terminal.program_status_changed",
                "block_id": "b1",
                "session_id": "s1",
                "payload": {"state": "working"},
            }
        )
        self.assertEqual(tracker.slot_colors, EMPTY_SLOTS)

    def test_slots_compact_and_promote_overflow_while_preserving_order(self) -> None:
        tracker = NotificationTracker()
        for blk, status in (
            ("b1", "finished"),
            ("b2", "blocked"),
            ("b3", "failed"),
            ("b4", "finished"),
            ("b5", "blocked"),
        ):
            tracker.mark_waiting(blk, f"s-{blk}", status)

        self.assertEqual(
            tracker.slot_colors,
            (COLOR_FINISHED, COLOR_BLOCKED, COLOR_FAILED, COLOR_FINISHED),
        )
        # Upgrading b1 keeps it in slot 0.
        tracker.mark_waiting("b1", "s-b1", "blocked")
        self.assertEqual(tracker.waiting_slot_target(0), ("b1", "s-b1"))

        # Clearing slot 0 shifts b2->0, b3->1, b4->2 and promotes b5->3.
        tracker.clear_block("b1")
        self.assertEqual(
            tracker.slot_colors,
            (COLOR_BLOCKED, COLOR_FAILED, COLOR_FINISHED, COLOR_BLOCKED),
        )
        self.assertEqual(tracker.waiting_slot_target(0), ("b2", "s-b2"))
        self.assertEqual(tracker.waiting_slot_target(3), ("b5", "s-b5"))

    def test_single_notification_uses_full_column_and_splits_on_second(self) -> None:
        tracker = NotificationTracker()
        tracker.mark_waiting("b1", "s1", "finished")
        self.assertEqual(
            tracker.slot_colors,
            (COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED),
        )
        self.assertEqual(tracker.waiting_slot_target(2), ("b1", "s1"))

        tracker.mark_waiting("b2", "s2", "blocked")
        self.assertEqual(
            tracker.slot_colors,
            (COLOR_FINISHED, COLOR_BLOCKED, SLOT_OFF, SLOT_OFF),
        )
        self.assertIsNone(tracker.waiting_slot_target(2))

        tracker.clear_block("b1")
        self.assertEqual(
            tracker.slot_colors,
            (COLOR_BLOCKED, COLOR_BLOCKED, COLOR_BLOCKED, COLOR_BLOCKED),
        )
        self.assertEqual(tracker.waiting_slot_target(2), ("b2", "s2"))


class EventStreamTests(unittest.TestCase):
    def test_jump_to_slot_jump_to_waiting_and_clear_all(self) -> None:
        sent: list[SlotColors] = []
        focused: list[tuple[str, str | None]] = []

        events = [
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b1",
                    "session_id": "s1",
                    "payload": {"state": "finished"},
                }
            ),
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b2",
                    "session_id": "s2",
                    "payload": {"state": "blocked"},
                }
            ),
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b3",
                    "session_id": "s3",
                    "payload": {"state": "failed"},
                }
            ),
            json.dumps({"type": "jump_to_slot", "payload": {"slot": 1}}),
            json.dumps({"type": "jump_to_waiting", "payload": {}}),
            json.dumps({"type": "clear_all", "payload": {}}),
        ]

        process_event_stream(
            events,
            send_slot_colors=lambda s: sent.append(s) or True,
            focus_block=lambda b, s: focused.append((b, s)) or True,
        )

        self.assertEqual(focused, [("b2", "s2"), ("b3", "s3")])
        self.assertEqual(
            sent,
            [
                (COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED),
                (COLOR_FINISHED, COLOR_BLOCKED, SLOT_OFF, SLOT_OFF),
                (COLOR_FINISHED, COLOR_BLOCKED, COLOR_FAILED, SLOT_OFF),
                (COLOR_FINISHED, COLOR_FAILED, SLOT_OFF, SLOT_OFF),
                (COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED),
                EMPTY_SLOTS,
            ],
        )

    def test_suppresses_notification_only_when_user_is_present_in_block(self) -> None:
        sent: list[SlotColors] = []
        views: dict[str, dict[str, object]] = {
            "s1": {
                "active_window_id": "w1",
                "windows": [
                    {"window_id": "w1", "focused_block_id": "b-current"},
                    {"window_id": "w2", "focused_block_id": "b-other-tab"},
                ],
            }
        }

        events = [
            # Rex is foreground, user is on b-current -> suppressed!
            json.dumps({"type": "host_app_focus", "payload": {"focused": True}}),
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b-current",
                    "session_id": "s1",
                    "payload": {"state": "blocked"},
                }
            ),
            # Still foreground, but notification is on another tab -> shown!
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b-other-tab",
                    "session_id": "s1",
                    "payload": {"state": "finished"},
                }
            ),
            # User switches away to Chrome -> notification on b-current IS shown!
            json.dumps({"type": "host_app_focus", "payload": {"focused": False}}),
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b-current",
                    "session_id": "s1",
                    "payload": {"state": "blocked"},
                }
            ),
        ]

        process_event_stream(
            events,
            send_slot_colors=lambda s: sent.append(s) or True,
            inspect_session=lambda sid: views.get(sid),
        )

        # Last entry is EMPTY_SLOTS sent on EOF cleanup.
        self.assertEqual(
            sent,
            [
                (COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED),
                (COLOR_FINISHED, COLOR_BLOCKED, SLOT_OFF, SLOT_OFF),
                EMPTY_SLOTS,
            ],
        )

    def test_host_app_focus_clears_only_active_session_not_background_sessions(self) -> None:
        sent: list[SlotColors] = []
        views: dict[str, dict[str, object]] = {
            "s1": {"focused_block_id": "b1"},
            "s2": {"focused_block_id": "b2"},
        }
        events = [
            # User was last active in s1.
            json.dumps({"type": "session_view_changed", "session_id": "s1", "payload": {}}),
            # Both s1 and s2 have waiting blocks on their respective focused panes.
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b1",
                    "session_id": "s1",
                    "payload": {"state": "finished"},
                }
            ),
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b2",
                    "session_id": "s2",
                    "payload": {"state": "blocked"},
                }
            ),
            # Alt+Tab back to Rex -> only s1's focused block (b1) clears; s2's b2 stays lit!
            json.dumps({"type": "host_app_focus", "payload": {"focused": True}}),
        ]

        process_event_stream(
            events,
            send_slot_colors=lambda s: sent.append(s) or True,
            inspect_session=lambda sid: views.get(sid),
        )

        self.assertEqual(
            sent,
            [
                (COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED),
                (COLOR_FINISHED, COLOR_BLOCKED, SLOT_OFF, SLOT_OFF),
                (COLOR_BLOCKED, COLOR_BLOCKED, COLOR_BLOCKED, COLOR_BLOCKED),
                EMPTY_SLOTS,
            ],
        )

    def test_jump_sets_app_focused_and_preserves_block_when_focus_fails(self) -> None:
        sent: list[SlotColors] = []
        views: dict[str, dict[str, object]] = {
            "s1": {"focused_block_id": "b1"},
        }
        focus_results = iter([False, True])
        events = [
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b1",
                    "session_id": "s1",
                    "payload": {"state": "blocked"},
                }
            ),
            # First jump fails -> b1 stays active.
            json.dumps({"type": "jump_to_waiting", "payload": {}}),
            # Second jump succeeds -> clears b1 and marks app_focused=True.
            json.dumps({"type": "jump_to_waiting", "payload": {}}),
            # New notification in b1 while still focused after jump -> suppressed!
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b1",
                    "session_id": "s1",
                    "payload": {"state": "blocked"},
                }
            ),
        ]

        process_event_stream(
            events,
            send_slot_colors=lambda s: sent.append(s) or True,
            inspect_session=lambda sid: views.get(sid),
            focus_block=lambda _b, _s: next(focus_results),
        )

        self.assertEqual(
            sent,
            [
                (COLOR_BLOCKED, COLOR_BLOCKED, COLOR_BLOCKED, COLOR_BLOCKED),
                EMPTY_SLOTS,
            ],
        )

    def test_failed_hid_write_is_retried_on_next_event(self) -> None:
        attempts: list[SlotColors] = []
        results = iter([False, True, True])

        def fake_send(slots: SlotColors) -> bool:
            attempts.append(slots)
            return next(results)

        events = [
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b1",
                    "session_id": "s1",
                    "payload": {"state": "blocked"},
                }
            ),
            # Unrelated event triggers another sync attempt since the first write failed.
            json.dumps({"type": "host_app_focus", "payload": {"focused": False}}),
        ]

        process_event_stream(events, send_slot_colors=fake_send)

        expected_lit: SlotColors = (COLOR_BLOCKED, COLOR_BLOCKED, COLOR_BLOCKED, COLOR_BLOCKED)
        self.assertEqual(attempts, [expected_lit, expected_lit, EMPTY_SLOTS])

    def test_disconnect_clears_active_slots_and_ignores_malformed_json(self) -> None:
        sent: list[SlotColors] = []
        events = [
            "not-json",
            json.dumps(
                {
                    "type": "terminal.program_status_changed",
                    "block_id": "b1",
                    "session_id": "s1",
                    "payload": {"state": "done"},
                }
            ),
        ]
        with self.assertLogs("rex_notify", level="WARNING"):
            process_event_stream(events, send_slot_colors=lambda s: sent.append(s) or True)

        self.assertEqual(
            sent,
            [
                (COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED),
                EMPTY_SLOTS,
            ],
        )


if __name__ == "__main__":
    unittest.main()
