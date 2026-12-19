"""Unit tests for the Rex 4-slot column notification watcher."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, cast

from rex_notify import (
    COLOR_BLOCKED,
    COLOR_FAILED,
    COLOR_FINISHED,
    EMPTY_SLOTS,
    SLOT_OFF,
    NotificationTracker,
    SlotColors,
    _make_bridge_slot_sender,
    _merge_event_streams,
    format_slots_arg,
    process_event_stream,
    send_windows_hid_slots_packet,
)

if TYPE_CHECKING:
    from collections.abc import Iterator


class SlotFormatTests(unittest.TestCase):
    def test_format_slots_arg(self) -> None:
        slots: SlotColors = (COLOR_BLOCKED, COLOR_FINISHED, COLOR_FAILED, SLOT_OFF)
        self.assertEqual(format_slots_arg(slots), "255,15,0;0,90,0;255,5,5;0,0,0")

    def test_rejects_out_of_range_rgb_channel(self) -> None:
        with self.assertRaises(ValueError):
            format_slots_arg(((256, 0, 0), SLOT_OFF, SLOT_OFF, SLOT_OFF))


class TransportTests(unittest.TestCase):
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
        got_secondary = threading.Event()
        release_secondary = threading.Event()

        def primary() -> Iterator[str]:
            self.assertTrue(got_secondary.wait(timeout=2.0))
            yield "p1\n"
            yield "p2\n"

        def secondary() -> Iterator[str]:
            yield "s1\n"
            release_secondary.wait(timeout=2.0)
            yield "after-eof\n"

        merged: list[str] = []
        try:
            for item in _merge_event_streams(primary(), secondary()):
                merged.append(item)
                if item == "s1\n":
                    got_secondary.set()
        finally:
            release_secondary.set()

        self.assertEqual(merged, ["s1\n", "p1\n", "p2\n"])
        self.assertEqual(
            list(_merge_event_streams(["p1\n", "p2\n"], None)), ["p1\n", "p2\n"]
        )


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
            {
                "type": "terminal.desktop_notification",
                "block_id": "b1",
                "session_id": "s1",
            }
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

    def test_host_app_focus_clears_only_active_session_not_background_sessions(
        self,
    ) -> None:
        sent: list[SlotColors] = []
        views: dict[str, dict[str, object]] = {
            "s1": {"focused_block_id": "b1"},
            "s2": {"focused_block_id": "b2"},
        }
        events = [
            # User was last active in s1.
            json.dumps(
                {"type": "session_view_changed", "session_id": "s1", "payload": {}}
            ),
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

        expected_lit: SlotColors = (
            COLOR_BLOCKED,
            COLOR_BLOCKED,
            COLOR_BLOCKED,
            COLOR_BLOCKED,
        )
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
            process_event_stream(
                events, send_slot_colors=lambda s: sent.append(s) or True
            )

        self.assertEqual(
            sent,
            [
                (COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED, COLOR_FINISHED),
                EMPTY_SLOTS,
            ],
        )


if __name__ == "__main__":
    unittest.main()
