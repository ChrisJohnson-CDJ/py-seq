from __future__ import annotations

import math
import sys
import threading
import time
from types import SimpleNamespace

import mido
import pytest
from typing import Any, cast

from midi_output import CollectingMidiSink
from py_seq.four_channel_session import (
    CHANNEL_COUNT,
    FourChannelSession,
    MidiRoute,
    RecordingStartMode,
    RecordingStopMode,
    ResetMode,
)
from py_seq.gui_runtime import (
    FourChannelGuiRuntime,
    GuiCommandQueueFull,
    GuiIntent,
    GuiIntentKind,
    GuiNotification,
    _MidiClockTempo,
)
from py_seq.plugin_api import (
    DeleteNoteOperation,
    PluginAction,
    PluginActionRejected,
    PluginBase,
    PluginBinding,
    PluginConfiguration,
    PluginDefinition,
    PluginDescriptor,
    PluginError,
    PluginRegistry,
)
from plugins.diagnostic import DiagnosticPlugin
from py_seq.pygame_gui import parse_gui_command
from py_seq import pygame_gui
from tape import IntervalInsert

def make_session() -> tuple[
    FourChannelSession,
    tuple[
        CollectingMidiSink,
        CollectingMidiSink,
        CollectingMidiSink,
        CollectingMidiSink,
    ],
]:
    sinks = (
        CollectingMidiSink(),
        CollectingMidiSink(),
        CollectingMidiSink(),
        CollectingMidiSink(),
    )
    routes = (
        MidiRoute("OUT1", 0, sinks[0], 0),
        MidiRoute("OUT2", 1, sinks[1], 1),
        MidiRoute("OUT3", 2, sinks[2], 2),
        MidiRoute("OUT4", 3, sinks[3], 3),
    )
    return FourChannelSession((3840, 4800, 5760, 6720), 120, routes), sinks


def _intent_kind(kind: object) -> GuiIntentKind:
    if not isinstance(kind, GuiIntentKind):
        raise AssertionError(f"expected a runtime GUI intent, got {kind!r}")
    return kind


def test_two_channel_session_switch_and_navigation():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.CHANNEL_MODE, value=2), 0)
    assert runtime.session.channel_count == 2
    assert len(runtime._make_snapshot(0).channels) == 2
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.SELECT_NEXT_CHANNEL), 0)
    assert runtime.session.active_channel == 1
    runtime._apply_intent(GuiIntent(3, 0, GuiIntentKind.SELECT_NEXT_CHANNEL), 0)
    assert runtime.session.active_channel == 0
    runtime.session.set_mute_all(True)
    assert runtime.session.muted_channels == {0, 1}
    runtime.session.set_coalesce(True)
    with pytest.raises(ValueError):
        runtime.session.tape(2)
    with pytest.raises(ValueError):
        runtime._channel_index("channel-3")
    runtime.close()


def test_channel_mode_rejects_echo_routing_not_available_in_new_session():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.configure((PluginConfiguration(
        "entropy_echo", True, {"source_channel": 2, "destination_channel": 3}
    ),))
    original = runtime.session
    with pytest.raises(PluginError, match="not available"):
        runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.CHANNEL_MODE, value=2), 0)
    assert runtime.session is original
    assert runtime.plugin_host.order == ("entropy_echo",)
    runtime.close()


def test_tape_change_reports_equal_interval_replaced_with_same_id():
    session, _ = make_session()
    tape = session.tape(1)
    original = tape.insert(IntervalInsert(0, 10, 60, 100, 1))
    saved = tape.snapshot()
    changes = []

    class Observer(PluginBase):
        descriptor = PluginDescriptor("observer", "Observer", "Observes edits", "1", 1)

        def on_musical_change(self, channel, created, changed, removed):
            changes.append((channel, changed))

    registry = PluginRegistry()
    registry.register(PluginDefinition(Observer.descriptor, Observer))
    runtime = FourChannelGuiRuntime(session, plugin_registry=registry)
    runtime.plugin_host.configure((PluginConfiguration("observer", True),))
    tape.clear()
    tape.restore(saved)
    runtime._record_tape_changes(0, None)

    assert len(changes) == 1
    assert changes[0][0] == 1
    assert changes[0][1] == (original,)
    assert changes[0][1][0] is not original
    runtime.close()


def test_queued_channel_switch_publishes_two_channel_snapshot():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime._commands.put_nowait(GuiIntent(1, 0, GuiIntentKind.CHANNEL_MODE, value=2))
    runtime._process_pending()
    assert len(runtime.get_snapshot().channels) == 2
    assert any(item.kind == "command_applied" for item in runtime.drain_notifications())
    runtime.close()


def test_load_switches_channel_mode_and_failed_load_preserves_session(tmp_path, monkeypatch):
    from py_seq.session_persistence import save_session_save

    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    monkeypatch.chdir(tmp_path)
    four_path = tmp_path / "saves" / "four.session.json"
    save_session_save(session, four_path)
    two = FourChannelSession((960, 1920), 90, session.routes[:2])
    two.tape(0).insert(IntervalInsert(10, 10, 60, 90, 8))
    path = tmp_path / "saves" / "two.session.json"
    save_session_save(two, path)
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.SESSION_LOAD, value="two"), 0)
    assert runtime.session.channel_count == 2
    assert runtime.session.bpm == 90
    assert runtime.session.tape(0).intervals()[0].pitch == 60
    current = runtime.session
    bad = tmp_path / "saves" / "bad.session.json"
    bad.write_text('{"version": 4, "channels": []}', encoding="utf-8")
    with pytest.raises(ValueError):
        runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.SESSION_LOAD, value="bad"), 0)
    assert runtime.session is current
    assert runtime.session.tape(0).intervals()[0].pitch == 60
    runtime._apply_intent(GuiIntent(3, 0, GuiIntentKind.SESSION_LOAD, value="four"), 0)
    assert runtime.session.channel_count == 4
    assert runtime.session.tape(0).length_ticks == 3840
    runtime.close()


def test_undo_command_and_independent_channel_indicators():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    session.tape(0).insert(IntervalInsert(10, 10, 60, 90, 8))
    session.clear_tape(0)
    session.extend_loop(1, 10)
    snapshot = runtime._make_snapshot(0)
    assert [channel.can_undo for channel in snapshot.channels] == [True, True, False, False]
    assert session.tape(0).intervals() == ()
    session.set_mute(0, True)
    session.extend_loop(1, 10)
    assert [channel.can_undo for channel in runtime._make_snapshot(0).channels] == [
        True, True, False, False
    ]
    parsed = parse_gui_command("undo", selected_channel_id="channel-1")
    assert parsed.kind is GuiIntentKind.UNDO
    intent = GuiIntent(1, 0, GuiIntentKind.UNDO, parsed.channel_id)
    runtime._validate_intent(intent)
    runtime._commands.put_nowait(intent)
    runtime._process_pending()
    assert runtime._success_message(intent) == "Undo requested for channel-1"
    assert [channel.can_undo for channel in runtime._make_snapshot(0).channels] == [
        False, True, False, False
    ]
    assert session.tape(0).intervals()[0].gesture_id == 8
    session.invalidate_undo()
    assert not any(channel.can_undo for channel in runtime._make_snapshot(0).channels)
    runtime.close()


def test_partial_plugin_deletion_failure_stops_transport_and_reports_failure(
    monkeypatch,
):
    session, sinks = make_session()
    interval = session.tape(0).insert(IntervalInsert(0, 100, 60, 90, 1))
    session.toggle_transport()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.configure(
        (
            PluginConfiguration(
                "DIAGNOSTIC",
                True,
                {
                    "mutation_enabled": True,
                    "target_channel": 0,
                    "target_interval_id": interval.id,
                },
            ),
        )
    )
    original_delete = session.coordinator.delete_interval

    def delete_then_fail(channel, tick, interval_id):
        original_delete(channel, tick, interval_id)
        raise RuntimeError("reconciliation failed")

    monkeypatch.setattr(session.coordinator, "delete_interval", delete_then_fail)
    runtime.plugin_host.dispatch_action("DIAGNOSTIC", "test_mutation")
    runtime._drain_plugin_operations(0)

    assert session.tape(0).intervals() == ()
    assert not session.transport_running
    diagnostic = cast(
        DiagnosticPlugin,
        runtime.plugin_host._instances["DIAGNOSTIC"].plugin,
    )
    assert diagnostic.last_operation_result is not None
    assert "failed after changing musical state" in diagnostic.last_operation_result
    assert any(message.type == "note_off" for message in sinks[0].messages)
    runtime.close()


def test_core_operation_failure_without_tape_change_still_recovers_transport(
    monkeypatch,
):
    session, _ = make_session()
    interval = session.tape(0).insert(IntervalInsert(10, 100, 60, 90, 1))
    session.toggle_transport()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.configure(
        (
            PluginConfiguration(
                "DIAGNOSTIC",
                True,
                {
                    "mutation_enabled": True,
                    "target_channel": 0,
                    "target_interval_id": interval.id,
                },
            ),
        )
    )

    def fail_before_mutation(_channel, _tick, _interval_id):
        raise RuntimeError("scheduler state uncertain")

    monkeypatch.setattr(
        session.coordinator, "delete_interval", fail_before_mutation
    )
    runtime.plugin_host.dispatch_action("DIAGNOSTIC", "test_mutation")
    runtime._drain_plugin_operations(0)

    diagnostic = cast(
        DiagnosticPlugin,
        runtime.plugin_host._instances["DIAGNOSTIC"].plugin,
    )
    assert session.tape(0).intervals() == (interval,)
    assert not session.transport_running
    assert diagnostic.last_operation_result is not None
    assert "note deletion failed:" in diagnostic.last_operation_result
    runtime.close()


def test_failed_plugin_action_reports_rejection_not_success():
    class QueueOperation(PluginBase):
        descriptor = PluginDescriptor(
            "operation",
            "Operation",
            "Queues a pending operation",
            "1.0",
            1,
            actions=(PluginAction("queue", "Queue"), PluginAction("fail", "Fail")),
        )

        def on_action(self, action_id):
            if action_id == "queue":
                self.context.request_operation(DeleteNoteOperation(0, 1))
            else:
                raise RuntimeError("action failed")

    registry = PluginRegistry()
    registry.register(PluginDefinition(QueueOperation.descriptor, QueueOperation))
    session, _ = make_session()
    interval = session.tape(0).insert(IntervalInsert(10, 100, 60, 90, 1))
    runtime = FourChannelGuiRuntime(
        session,
        clock_ns=lambda: 0,
        plugin_registry=registry,
        plugin_configurations=(
            PluginConfiguration("operation", True),
        ),
    )
    runtime._initialize_plugins()
    runtime.plugin_host.dispatch_action("operation", "queue")
    runtime._commands.put_nowait(
        GuiIntent(1, 0, GuiIntentKind.PLUGIN_ACTION, "operation", "fail")
    )

    runtime._process_pending()
    notifications = runtime.drain_notifications()

    assert any(item.kind == "plugin_fault" for item in notifications)
    assert any(item.kind == "command_rejected" for item in notifications)
    assert not any(item.kind == "command_applied" for item in notifications)
    assert session.tape(0).intervals() == (interval,)
    runtime.close()


def test_diagnostic_delete_uses_manual_undo_and_releases_active_note():
    session, sinks = make_session()
    interval = session.tape(0).insert(IntervalInsert(0, 100, 60, 90, 1))
    session.toggle_transport()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.configure(
        (
            PluginConfiguration(
                "DIAGNOSTIC",
                True,
                {
                    "mutation_enabled": True,
                    "target_channel": 0,
                    "target_interval_id": interval.id,
                },
            ),
        )
    )

    runtime.plugin_host.dispatch_action("DIAGNOSTIC", "test_mutation")
    runtime._drain_plugin_operations(0)

    assert session.tape(0).intervals() == ()
    session.undo(0)
    assert session.tape(0).intervals() == (interval,)
    assert any(message.type == "note_off" for message in sinks[0].messages)
    runtime.close()


def test_rejected_diagnostic_delete_preserves_existing_undo_checkpoint():
    session, _ = make_session()
    interval = session.tape(0).insert(IntervalInsert(10, 10, 60, 90, 1))
    session.clear_tape(0)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.configure(
        (
            PluginConfiguration(
                "DIAGNOSTIC",
                True,
                {
                    "mutation_enabled": True,
                    "target_channel": 0,
                    "target_interval_id": 999,
                },
            ),
        )
    )

    runtime.plugin_host.dispatch_action("DIAGNOSTIC", "test_mutation")
    runtime._drain_plugin_operations(0)

    session.undo(0)
    assert session.tape(0).intervals() == (interval,)
    runtime.close()


def test_echo_transfer_drains_when_stopped_and_rejection_preserves_decay():
    session, _ = make_session()
    old = session.tape(1).insert(IntervalInsert(0, 100, 55, 100, 9))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.configure((PluginConfiguration("entropy_echo", True),))
    host = runtime.plugin_host
    host.observe_recurrence(1, old, 0)
    host.observe_recurrence(1, old, 4800)
    before = session.tape(1).snapshot()
    host.dispatch_action("entropy_echo", "transfer_replace")
    runtime._drain_plugin_operations(0)
    assert session.tape(1).snapshot() == before
    assert host.transform_velocity(100, 1, old) == 85
    assert any(n.severity == "error" and "empty" in n.message
               for n in runtime.drain_notifications())

    source = session.tape(0).insert(IntervalInsert(3600, 300, 60, 90, 2))
    host.dispatch_action("entropy_echo", "transfer_replace")
    runtime._drain_plugin_operations(0)
    copied = session.tape(1).intervals()
    assert [(n.start, n.duration, n.pitch, n.velocity) for n in copied] == [
        (240, 300, 60, 90)
    ]
    assert session.tape(0).intervals() == (source,)
    assert host.transform_velocity(100, 1, old) == 100
    assert _echo_feedback(runtime)["Material"] == "100% retained"
    assert session.can_undo(1)
    session.undo(1)
    assert session.tape(1).snapshot() == before
    runtime.close()


def test_echo_transfer_revalidates_destination_index_at_execution():
    from py_seq.plugin_api import TransferEchoOperation

    session, _ = make_session()
    session.tape(0).insert(IntervalInsert(0, 100, 60, 90, 1))
    before = tuple(tape.snapshot() for tape in session.tapes)

    class Requester(PluginBase):
        descriptor = PluginDescriptor(
            "requester", "Requester", "Requests transfer", "1", 1,
            actions=(PluginAction("transfer", "Transfer"),),
        )

        def on_action(self, action_id):
            self.context.request_operation(TransferEchoOperation(0, 9, 480))

    registry = PluginRegistry()
    registry.register(PluginDefinition(Requester.descriptor, Requester))
    runtime = FourChannelGuiRuntime(session, plugin_registry=registry)
    runtime.plugin_host.configure((PluginConfiguration("requester", True),))
    runtime.plugin_host.dispatch_action("requester", "transfer")
    runtime._drain_plugin_operations(0)
    assert tuple(tape.snapshot() for tape in session.tapes) == before
    assert any(n.severity == "error" for n in runtime.drain_notifications())
    runtime.close()


def test_echo_transfer_rejects_armed_destination_without_changing_undo_or_decay():
    session, _ = make_session()
    session.tape(0).insert(IntervalInsert(0, 100, 60, 90, 1))
    old = session.tape(1).insert(IntervalInsert(0, 100, 55, 100, 2))
    session.extend_loop(1, 10)
    session.select_channel(1)
    session.set_recording_armed(True)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.configure((PluginConfiguration("entropy_echo", True),))
    host = runtime.plugin_host
    host.observe_recurrence(1, old, 0)
    host.observe_recurrence(1, old, 4810)
    before = session.tape(1).snapshot()
    assert session.can_undo(1)

    host.dispatch_action("entropy_echo", "transfer_replace")
    runtime._drain_plugin_operations(0)

    assert session.tape(1).snapshot() == before
    assert session.can_undo(1)
    assert host.transform_velocity(100, 1, old) == 85
    assert any(n.severity == "error" and "recording" in n.message
               for n in runtime.drain_notifications())
    session.set_recording_armed(False)
    runtime.close()


def test_echo_transfer_releases_old_note_and_waits_for_copied_onset():
    session, sinks = make_session()
    source = session.tape(0).insert(IntervalInsert(3500, 500, 60, 90, 1))
    session.tape(1).insert(IntervalInsert(0, 1000, 55, 100, 2))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.configure((PluginConfiguration("entropy_echo", True),))
    session.toggle_transport()
    runtime._advance_to(200)
    sinks[1].messages.clear()
    runtime.plugin_host.dispatch_action("entropy_echo", "transfer_replace")
    runtime._drain_plugin_operations(200)
    assert [(m.type, m.note) for m in sinks[1].messages if m.type in ("note_on", "note_off")] == [
        ("note_off", 55)
    ]
    copied = session.tape(1).snapshot()
    session.tape(0).remove(source.id)
    assert session.tape(1).snapshot() == copied
    runtime._advance_to(3980)
    assert [m.note for m in sinks[1].messages if m.type == "note_on"] == [60]
    runtime.close()


@pytest.mark.parametrize("after_mutation", [False, True])
def test_echo_transfer_core_failure_recovers_transport(monkeypatch, after_mutation):
    session, sinks = make_session()
    session.tape(0).insert(IntervalInsert(0, 100, 60, 90, 1))
    old = session.tape(1).insert(IntervalInsert(0, 100, 55, 100, 2))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.configure((PluginConfiguration("entropy_echo", True),))
    session.toggle_transport()
    host = runtime.plugin_host
    host.observe_recurrence(1, old, 4800)
    before = session.tape(1).snapshot()
    transfer = session.transfer_echo

    def fail(source, destination, delay):
        if after_mutation:
            transfer(source, destination, delay)
        raise RuntimeError("injected transfer failure")

    monkeypatch.setattr(session, "transfer_echo", fail)
    host.dispatch_action("entropy_echo", "transfer_replace")
    runtime._drain_plugin_operations(0)
    assert not session.transport_running
    assert any(n.severity == "error" and "transfer failed" in n.message
               for n in runtime.drain_notifications())
    assert any(m.type == "note_off" for m in sinks[1].messages)
    if not after_mutation:
        assert session.tape(1).snapshot() == before
        assert host.transform_velocity(100, 1, old) == 85
    runtime.close()


def make_erosion_runtime(*, seed=42, rate=0.25):
    sinks = (CollectingMidiSink(), CollectingMidiSink())
    session = FourChannelSession(
        (960, 960), 120,
        (MidiRoute("A", 0, sinks[0]), MidiRoute("B", 1, sinks[1])),
    )
    session.tape(0).insert(IntervalInsert(0, 100, 67, 90, 1))
    session.tape(1).insert(IntervalInsert(0, 960, 60, 100, 2))
    session.extend_loop(1, 240)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.configure((PluginConfiguration(
        "entropy_echo", True,
        {"erosion_enabled": True, "erosion_rate": rate, "random_seed": seed},
    ),))
    return session, sinks, runtime


def _echo_feedback(runtime):
    feedback = runtime.plugin_host.ui_state().feedback[0]
    return {item.label: item.value for item in feedback.items}


def test_seeded_erosion_is_monotonic_budgeted_and_reports_retained_gate():
    def run():
        session, sinks, runtime = make_erosion_runtime()
        host = runtime.plugin_host
        host.dispatch_action("entropy_echo", "capture_baseline")
        source = session.tape(0).snapshot()
        assert session.can_undo(1)
        session.toggle_transport()
        runtime._advance_to(720)
        assert [m.type for m in sinks[1].messages if m.type == "note_on"] == ["note_on"]
        runtime._advance_to(1200)
        assert sum(n.duration for n in session.tape(1).intervals()) == 720
        assert not session.can_undo(1)
        feedback = _echo_feedback(runtime)
        assert feedback["Epoch"] == "1"
        assert feedback["Material"] == "75% retained"
        assert feedback["Erosion status"] == "REMOVED 240 TICKS"
        occupied = [720]
        snapshots = [session.tape(1).snapshot()]
        for epoch in range(2, 31):
            runtime._advance_to(epoch * 1200)
            occupied.append(sum(n.duration for n in session.tape(1).intervals()))
            snapshots.append(session.tape(1).snapshot())
        assert occupied == sorted(occupied, reverse=True)
        assert occupied[1] == 720
        assert occupied[-1] == 0
        assert _echo_feedback(runtime)["Material"] == "0% retained"
        assert session.tape(0).snapshot() == source
        runtime.close()
        return snapshots

    assert run() == run()


def test_erosion_freeze_cancels_uncommitted_plan_and_pauses_epochs():
    session, _, runtime = make_erosion_runtime(rate=1.0)
    host = runtime.plugin_host
    host.dispatch_action("entropy_echo", "capture_baseline")
    before = session.tape(1).snapshot()
    host.observe_traversal(1, 1200)
    assert host._operations
    host.dispatch_action("entropy_echo", "toggle_freeze")
    assert not host._operations
    runtime._drain_plugin_operations(0)
    assert session.tape(1).snapshot() == before
    assert _echo_feedback(runtime)["Erosion status"] == "CANCELLED"
    session.toggle_transport()
    runtime._advance_to(2400)
    assert _echo_feedback(runtime)["Epoch"] == "1"
    host.dispatch_action("entropy_echo", "toggle_freeze")
    runtime._advance_to(3600)
    assert session.tape(1).intervals() == ()
    runtime.close()


def test_manual_destination_edit_invalidates_baseline_until_recaptured():
    session, _, runtime = make_erosion_runtime()
    host = runtime.plugin_host
    host.dispatch_action("entropy_echo", "capture_baseline")
    assert _echo_feedback(runtime)["Material"] == "100% retained"
    session.tape(1).remove(session.tape(1).intervals()[0].id)
    runtime._record_tape_changes(0, None)
    assert _echo_feedback(runtime)["Material"] == "unavailable"
    with pytest.raises(PluginActionRejected, match="no gate material"):
        host.dispatch_action("entropy_echo", "capture_baseline")
    assert host.statuses()[0][1].value == "enabled"
    runtime.close()


def test_erosion_large_advance_processes_each_loop_and_is_bounded():
    session, _, runtime = make_erosion_runtime(rate=0.0)
    session.toggle_transport()
    runtime._advance_to(5 * 1200)
    assert _echo_feedback(runtime)["Epoch"] == "5"
    with pytest.raises(RuntimeError, match="catch-up exceeded"):
        runtime._advance_to(1030 * 1200)
    assert not session.transport_running
    runtime.close()


def test_erosion_counts_traversals_before_and_at_midi_event():
    session, _, runtime = make_erosion_runtime(rate=0.0)
    session.toggle_transport()
    runtime.clock_ns = lambda: 1_250_000_000
    runtime.enqueue_midi_message(mido.Message("clock"))
    runtime._process_pending()
    assert session.current_tick == 2400
    assert _echo_feedback(runtime)["Epoch"] == "2"
    runtime.close()


def test_erosion_counts_loop_coinciding_with_automatic_reset_and_midi():
    session, _, runtime = make_erosion_runtime(rate=0.0)
    session.configure_reset(ResetMode.BEAT, interval_ticks=1200)
    session.toggle_transport()
    runtime.clock_ns = lambda: 625_000_000
    runtime.enqueue_midi_message(mido.Message("clock"))
    runtime._process_pending()
    assert _echo_feedback(runtime)["Epoch"] == "1"
    runtime.close()


def test_erosion_counts_traversals_before_and_at_manual_reset():
    session, _, runtime = make_erosion_runtime(rate=0.0)
    session.toggle_transport()
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.RESET), 2400)
    assert _echo_feedback(runtime)["Epoch"] == "2"
    runtime.close()


def test_erosion_rejects_stale_plan_without_changing_tape_or_undo():
    session, _, runtime = make_erosion_runtime(rate=1.0)
    host = runtime.plugin_host
    host.dispatch_action("entropy_echo", "capture_baseline")
    host.observe_traversal(1, 1200)
    session.tape(1).insert(IntervalInsert(1100, 10, 72, 50, 5))
    before = session.tape(1).snapshot()
    runtime._drain_plugin_operations(0)
    assert session.tape(1).snapshot() == before
    assert session.can_undo(1)
    assert any("stale" in n.message and n.severity == "error"
               for n in runtime.drain_notifications())
    runtime.close()


def test_erosion_pauses_while_destination_is_recording():
    session, _, runtime = make_erosion_runtime(rate=1.0)
    session.select_channel(1)
    session.set_recording_armed(True)
    before = session.tape(1).snapshot()
    runtime.plugin_host.observe_traversal(1, 1200)
    runtime._drain_plugin_operations(0)
    assert session.tape(1).snapshot() == before
    assert _echo_feedback(runtime)["Erosion status"] == "PAUSED: recording"
    assert _echo_feedback(runtime)["Epoch"] == "0"
    session.set_recording_armed(False)
    runtime.close()


def test_erosion_enforces_candidate_and_selection_limits():
    sinks = (CollectingMidiSink(), CollectingMidiSink())
    routes = (MidiRoute("A", 0, sinks[0]), MidiRoute("B", 1, sinks[1]))
    session = FourChannelSession((9600, 9600), 120, routes)
    session.tape(1).insert(IntervalInsert(0, 9600, 60, 100, 1))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.configure((PluginConfiguration("entropy_echo", True, {
        "erosion_enabled": True, "erosion_rate": 1.0,
        "subdivision": "1/120", "random_seed": 1,
    }),))
    runtime.plugin_host.observe_traversal(1, 9600)
    runtime._drain_plugin_operations(0)
    assert sum(n.duration for n in session.tape(1).intervals()) == 9600 - 256 * 32
    runtime.close()

    session = FourChannelSession((1_000_000, 1_000_000), 120, routes)
    session.tape(1).insert(IntervalInsert(0, 1_000_000, 60, 100, 1))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.configure((PluginConfiguration(
        "entropy_echo", True, {"erosion_enabled": True}
    ),))
    before = session.tape(1).snapshot()
    runtime.plugin_host.observe_traversal(1, 1_000_000)
    runtime._drain_plugin_operations(0)
    assert session.tape(1).snapshot() == before
    assert _echo_feedback(runtime)["Erosion status"] == "UNAVAILABLE: work limit"
    runtime.close()


def test_eroded_fragments_reset_decay_but_unaffected_interval_retains_it():
    session, _, runtime = make_erosion_runtime()
    tape = session.tape(1)
    tape.clear()
    affected = tape.insert(IntervalInsert(0, 500, 60, 100, 2))
    unaffected = tape.insert(IntervalInsert(600, 100, 64, 100, 3))
    runtime._record_tape_changes(0, None)
    host = runtime.plugin_host
    for interval in (affected, unaffected):
        host.observe_recurrence(1, interval, 0)
        host.observe_recurrence(1, interval, 1200)
    session.erode_gate(1, tape.revision, ((100, 20),))
    runtime._record_tape_changes(0, None)
    fragments = [n for n in tape.intervals() if n.pitch == 60]
    assert all(host.transform_velocity(100, 1, n) == 100 for n in fragments)
    assert tape.intervals()[-1] is unaffected
    assert host.transform_velocity(100, 1, unaffected) == 85
    runtime.close()


@pytest.mark.parametrize("after_mutation", [False, True])
def test_erosion_core_failure_stops_transport_and_releases_notes(monkeypatch, after_mutation):
    session, sinks, runtime = make_erosion_runtime(rate=1.0)
    session.toggle_transport()
    host = runtime.plugin_host
    host.dispatch_action("entropy_echo", "capture_baseline")
    host.observe_traversal(1, 1200)
    before = session.tape(1).snapshot()
    erode = session.erode_gate

    def fail(channel, revision, ranges):
        if after_mutation:
            erode(channel, revision, ranges)
        raise RuntimeError("injected erosion failure")

    monkeypatch.setattr(session, "erode_gate", fail)
    runtime._drain_plugin_operations(0)
    assert not session.transport_running
    assert any(m.type == "note_off" for m in sinks[1].messages)
    assert any("erosion failed" in n.message and n.severity == "error"
               for n in runtime.drain_notifications())
    assert (session.tape(1).snapshot() != before) is after_mutation
    runtime.close()


def test_plugin_startup_does_not_restore_independent_profile(tmp_path):
    session, _ = make_session()
    missing_startup_profile = tmp_path / "missing.json"
    runtime = FourChannelGuiRuntime(
        session, performance_profile_path=missing_startup_profile
    )
    runtime._initialize_plugins()
    assert runtime.plugin_host.order == ()
    assert runtime.drain_notifications() == ()

    runtime.close()


def test_recurrence_operations_wait_until_the_complete_scheduler_batch():
    session, _ = make_session()
    interval = session.tape(0).insert(IntervalInsert(960, 100, 60, 90, 1))
    observed_material_during_batch = []

    class Requester(PluginBase):
        descriptor = PluginDescriptor(
            "requester", "Requester", "Queues a test deletion", "1", 1
        )

        def on_recurrence(self, channel, interval, tick):
            self.context.request_operation(DeleteNoteOperation(channel, interval.id))

    class Observer(PluginBase):
        descriptor = PluginDescriptor(
            "observer", "Observer", "Observes the test batch", "1", 1
        )

        def on_recurrence(self, channel, interval, tick):
            del channel, tick
            observed_material_during_batch.append(
                session.tape(0).intervals() == (interval,)
            )

    registry = PluginRegistry()
    registry.register(PluginDefinition(Requester.descriptor, Requester))
    registry.register(PluginDefinition(Observer.descriptor, Observer))
    runtime = FourChannelGuiRuntime(session, plugin_registry=registry)
    runtime.plugin_host.configure(
        (
            PluginConfiguration("requester", True),
            PluginConfiguration("observer", True),
        )
    )
    session.toggle_transport()

    runtime._advance_to(960)

    assert observed_material_during_batch == [True]
    assert session.tape(0).intervals() == ()
    runtime.close()


def test_clear_triggers_intent_starts_pending_recording_and_updates_snapshot():
    session, _ = make_session()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        stop_mode=RecordingStopMode.NEXT_BEAT,
    )
    session.configure_reset(ResetMode.BEAT, interval_beats=1)
    session.toggle_transport()
    session.set_recording_armed(True)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    intent = GuiIntent(1, 0, GuiIntentKind.CLEAR_TRIGGERS)
    runtime._validate_intent(intent)
    runtime._commands.put_nowait(intent)
    runtime._process_pending()
    snapshot = runtime.get_snapshot()
    assert snapshot.recording_state == "RECORDING"
    assert snapshot.recording_start_mode == snapshot.recording_stop_mode == "IMMEDIATE"
    assert snapshot.reset_mode == "OFF"
    runtime.close()


def test_recording_toggle_feedback_describes_resulting_state():
    def toggle_result(session):
        runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
        previous_state = session.recording_state.name
        intent = GuiIntent(1, 0, GuiIntentKind.RECORDING_TOGGLE)
        runtime._apply_intent(intent, 0)
        result = (
            runtime._success_message(intent, previous_state),
            session.recording_state.name,
        )
        runtime.close()
        return result

    session, _ = make_session()
    assert toggle_result(session) == ("Recording started", "RECORDING")

    session, _ = make_session()
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    session.set_recording_armed(True)
    assert toggle_result(session) == ("Arming cancelled", "IDLE")

    session, _ = make_session()
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    assert toggle_result(session) == ("Recording armed", "WAITING_START")

    session, _ = make_session()
    session.set_recording_armed(True)
    assert toggle_result(session) == ("Recording stopped", "IDLE")

    session, _ = make_session()
    session.configure_recording_sync(stop_mode=RecordingStopMode.NEXT_BEAT)
    session.set_recording_armed(True)
    assert toggle_result(session) == ("Recording stop pending", "WAITING_STOP")

    session, _ = make_session()
    session.configure_recording_sync(stop_mode=RecordingStopMode.NEXT_BEAT)
    session.set_recording_armed(True)
    session.request_recording_stop()
    assert toggle_result(session) == ("Recording stop cancelled", "RECORDING")


@pytest.mark.parametrize(
    "command,expected",
    [("record erase note", "ERASE_NOTE"), ("record erase gesture", "ERASE_GESTURE"),
     ("record punch", "PUNCH"), ("record overdub", "OVERDUB")],
)
def test_record_mode_commands_select_runtime_mode(command, expected):
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    parsed = parse_gui_command(command, selected_channel_id="channel-1")
    assert isinstance(parsed.kind, GuiIntentKind)
    intent = GuiIntent(1, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value)
    runtime._apply_intent(intent, 0)
    assert runtime._make_snapshot(0).record_mode == expected
    assert session.record_armed is (expected != "OVERDUB")
    runtime.close()


def test_midi_backlog_is_processed_before_later_recording_stop():
    now = [0]
    session, _ = make_session()
    session.toggle_transport()
    session.toggle_recording()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    now[0] = 10_000_000
    for _ in range(128):
        runtime.enqueue_midi_message(mido.Message("clock"))
    runtime.enqueue_midi_message(mido.Message("note_on", note=60, velocity=90))
    runtime._commands.put_nowait(
        GuiIntent(1, 20_000_000, GuiIntentKind.RECORDING_TOGGLE)
    )
    now[0] = 30_000_000
    runtime._process_pending()

    assert session.recording_state.name == "IDLE"
    (interval,) = session.tape(0).intervals()
    assert (interval.start, interval.duration, interval.pitch) == (19, 19, 60)
    runtime.close()

def test_runtime_applies_parsed_gui_command_without_reparsing(monkeypatch):
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    parsed = parse_gui_command("clock on", selected_channel_id="channel-1")
    intent = GuiIntent(1, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value)
    monkeypatch.setattr(
        "py_seq.gui_runtime.parse_midi_output_command",
        lambda _command: pytest.fail("parsed GUI command should not be reparsed"),
    )

    runtime._apply_intent(intent, 0)

    assert runtime._midi_realtime.clock_mode.name == "ON"
    assert runtime._success_message(intent) == "MIDI clock on"
    runtime.close()

def test_phase_navigation_mixes_durations_and_cyclic_material_onsets():
    session, _ = make_session()
    tape = session.tape(0)
    tape.insert(IntervalInsert(3000, 1000, 60, 90, 1))
    tape.insert(IntervalInsert(160, 240, 62, 90, 1))
    tape.insert(IntervalInsert(800, 200, 64, 90, 2))
    tape.insert(IntervalInsert(1200, 200, 65, 90, 2))
    before = tape.snapshot()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)

    def navigate(text, expected, wrapped=False):
        parsed = parse_gui_command(text, selected_channel_id="channel-1")
        intent = GuiIntent(
            1, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value
        )
        runtime._apply_intent(intent, 0)
        assert session.phase_offset_tick(0) == expected
        assert ("wrapped" in runtime._success_message(intent)) == wrapped

    navigate("position 2n", 800)
    navigate("rewind 1n", 160)
    navigate("forward 1g", 800)
    navigate("forward 1n", 1200)
    navigate("rewind 1g", 800)
    navigate("position 1g", 800)
    navigate("position 2g", 1200)
    navigate("position 3g", 3000)
    navigate("position 4g", 800, True)
    navigate("position 1r", 400)
    navigate("forward 1r", 1000)
    navigate("rewind 1r", 400)
    navigate("rewind 1r", 1400, True)
    navigate("position 1", 960)
    navigate("rewind 1n", 800)
    navigate("forward 4n", 800, True)
    navigate("forward 8", 800, True)
    navigate("position 0", 0)
    assert tape.snapshot() == before
    navigate("position 2n", 800)
    tape.clear()
    tape.insert(IntervalInsert(2000, 100, 67, 80, 3))
    assert session.phase_offset_tick(0) == 800
    navigate("forward 1n", 2000)
    runtime.close()


def test_phase_navigation_wrap_notifications_and_rejections():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.start()
    try:
        for text, expected, severity in (
            ("position 3", 2880, "info"),
            ("forward 1", 0, "warning"),
            ("rewind 1", 2880, "warning"),
            ("forward 8", 2880, "warning"),
            ("position 10", 1920, "warning"),
            ("position 0", 0, "info"),
            ("forward 1r", 0, "warning"),
        ):
            parsed = parse_gui_command(text, selected_channel_id="channel-1")
            runtime.submit(
                _intent_kind(parsed.kind),
                channel_id=parsed.channel_id,
                value=parsed.value,
            )
            notification = wait_for_notification(runtime, "command_applied")
            assert notification.severity == severity
            assert ("wrapped" in notification.message) == (severity == "warning")
            assert session.phase_offset_tick(0) == expected

        for text in ("forward 1n", "rewind 1g"):
            parsed = parse_gui_command(text, selected_channel_id="channel-1")
            runtime.submit(
                _intent_kind(parsed.kind),
                channel_id=parsed.channel_id,
                value=parsed.value,
            )
            assert wait_for_notification(runtime, "command_rejected").severity == "error"
            assert session.phase_offset_tick(0) == 0
    finally:
        runtime.close()


def test_phase_navigation_uses_offset_not_playhead_and_respects_recording():
    session, _ = make_session()
    session.tape(0).insert(IntervalInsert(500, 300, 60, 90, 1))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    session.toggle_transport()
    session.advance(2000)
    intent = GuiIntent(1, 0, GuiIntentKind.PHASE_NAVIGATE, "channel-1", "forward 1n")
    runtime._apply_intent(intent, 2000)
    assert session.phase_offset_tick(0) == 500
    session.set_recording_armed(True)
    with pytest.raises(RuntimeError, match="recording"):
        runtime._apply_intent(intent, 2000)
    assert session.phase_offset_tick(0) == 500
    runtime.close()

def test_phase_navigation_resets_and_rejects_full_or_undefined_loops():
    session, _ = make_session()
    session.tape(0).insert(IntervalInsert(0, 3840, 60, 90, 1))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    session.set_phase_offset(0, 240)
    with pytest.raises(ValueError, match="rest"):
        runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.PHASE_NAVIGATE, "channel-1", "position 1r"), 0)
    assert session.phase_offset_tick(0) == 240
    session.set_phase_locked(0, True)
    session.set_phase_offset(1, 600)
    session.reset(0)
    assert session.phase_offset_tick(0) == 240
    assert session.phase_offset_tick(1) == 600
    session.set_phase_locked(0, False)
    session.reset(0, hard=True)
    assert session.phase_offset_tick(0) == 0
    assert session.phase_offset_tick(1) == 0
    session.trim_loop(1, 4800)
    with pytest.raises(RuntimeError, match="undefined"):
        runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.PHASE_NAVIGATE, "channel-2", "forward 1"), 0)
    assert session.phase_offset_tick(1) == 0
    runtime.close()


@pytest.mark.parametrize(
    ("text", "phase", "playhead"),
    [
        ("forward 2", 3, 4),
        ("forward 2 immediate", 3, 6),
        ("rewind 2", 7, 4),
        ("rewind 2 immediate", 7, 2),
        ("position 5", 5, 4),
        ("position 5 immediate", 5, 0),
        ("position 0", 0, 4),
    ],
)
@pytest.mark.parametrize("running", [False, True])
def test_phase_navigation_separates_origin_and_playhead(text, phase, playhead, running):
    session, _ = make_session()
    session.set_loop_length(0, 8 * 960)
    session.set_phase_offset(0, 960, immediate=True)
    if running:
        session.toggle_transport()
    session.advance(3 * 960)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime._apply_intent(
        GuiIntent(1, 0, GuiIntentKind.PHASE_NAVIGATE, "channel-1", text),
        session.current_tick,
    )
    assert session.phase_offset_tick(0) == phase * 960
    assert (session.current_tick - session.phase_origin_tick(0)) % (8 * 960) == playhead * 960
    runtime.close()


@pytest.mark.parametrize("immediate", [False, True])
@pytest.mark.parametrize(
    ("text", "offset"),
    [
        ("forward 1", 960),
        ("position 2n", 1200),
        ("position 2g", 1200),
        ("position 1r", 400),
    ],
)
def test_phase_navigation_units_control_only_selected_playhead(immediate, text, offset):
    session, _ = make_session()
    tape = session.tape(0)
    tape.insert(IntervalInsert(0, 400, 60, 90, 1))
    tape.insert(IntervalInsert(1200, 200, 62, 90, 2))
    before = tape.snapshot()
    session.toggle_transport()
    session.advance(200)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime._apply_intent(
        GuiIntent(1, 0, GuiIntentKind.PHASE_NAVIGATE, "channel-1", text + (" immediate" if immediate else "")),
        200,
    )
    assert session.phase_offset_tick(0) == offset
    assert (200 - session.phase_origin_tick(0)) % 3840 == (200 + (offset if immediate else 0)) % 3840
    assert session.phase_origin_tick(1) == 0
    assert tape.snapshot() == before
    runtime.close()


def test_mixed_phase_commands_preserve_progression_and_playback_articulation():
    session, sinks = make_session()
    session.tape(0).insert(IntervalInsert(0, 3840, 60, 90, 1))
    session.tape(1).insert(IntervalInsert(0, 4800, 62, 90, 2))
    session.toggle_transport()
    session.advance(100)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    before = tuple(len(sink.messages) for sink in sinks)
    for text in ("forward 3", "forward 2", "rewind 1 immediate"):
        runtime._apply_intent(
            GuiIntent(1, 0, GuiIntentKind.PHASE_NAVIGATE, "channel-1", text), 100
        )
        if text != "rewind 1 immediate":
            assert tuple(len(sink.messages) for sink in sinks) == before
            assert session.phase_origin_tick(0) == 0
    assert session.phase_offset_tick(0) == 0
    assert (100 - session.phase_origin_tick(0)) % 3840 == 2980
    assert [(m.type, m.note) for m in sinks[0].messages[before[0]:]] == [("note_off", 60)]
    assert len(sinks[1].messages) == before[1]
    session.advance(1060)
    assert (session.current_tick - session.phase_origin_tick(0)) % 3840 == 100
    runtime.close()


def test_reset_commands_keep_automatic_mode_and_hard_reset_locked_channel():
    session, _ = make_session()
    session.configure_reset(ResetMode.BEAT, interval_ticks=960)
    session.set_phase_offset(0, 240)
    session.set_phase_offset(1, 600)
    session.set_phase_locked(1, True)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    for text, expected in (("reset", 240), ("reset hard", 0)):
        parsed = parse_gui_command(text, selected_channel_id="channel-1")
        assert parsed.kind is GuiIntentKind.RESET
        runtime._apply_intent(
            GuiIntent(
                1, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value
            ),
            0,
        )
        assert session.phase_offset_tick(0) == expected
        assert session.phase_offset_tick(1) == 600
        assert session.reset_mode is ResetMode.BEAT
    runtime.close()

def test_phase_offset_stays_normalized_after_empty_loop_resizing():
    session, _ = make_session()
    session.set_phase_offset(0, 3000)
    session.set_loop_length(0, 1920)
    assert session.phase_offset_tick(0) == 1080
    session.set_loop_length(0, 3840)
    assert session.phase_offset_tick(0) == 1080
    session.close()


def test_reference_without_number_uses_selected_channel_and_rejects_stale_selection():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    session.select_channel(1)
    parsed = parse_gui_command("reference", selected_channel_id="channel-2")
    intent = GuiIntent(1, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value)

    runtime._apply_intent(intent, 0)
    assert session.reference_channel == 1

    session.select_channel(2)
    with pytest.raises(ValueError, match="selected channel changed"):
        runtime._apply_intent(intent, 0)
    assert session.reference_channel == 1

    parsed = parse_gui_command("reference", selected_channel_id="channel-3")
    runtime._apply_intent(
        GuiIntent(2, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value), 0
    )
    assert session.reference_channel == 2
    runtime.close()


def test_tuning_closes_each_note_before_the_next_and_on_cleanup():
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    channel_id = f"channel-{session.active_channel + 1}"

    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.TUNE, channel_id, 12), 0)
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.TUNE, channel_id, 24), 0)
    runtime.close()

    for sink in sinks:
        assert [(message.type, message.note) for message in sink.messages if message.type in ("note_on", "note_off")] == [
            ("note_on", 12), ("note_off", 12), ("note_on", 24), ("note_off", 24)
        ]


def test_tuning_broadcasts_once_per_active_route_and_releases_before_switching():
    messages = []

    class RecordingSink(CollectingMidiSink):
        def send(self, message: Any) -> None:
            super().send(message)
            if message.type in ("note_on", "note_off"):
                messages.append((self, message.type, message.channel, message.note))

    shared = RecordingSink()
    unassigned = RecordingSink()
    routes = (
        MidiRoute("one", 0, shared, 0),
        MidiRoute("same", 0, shared, 0),
        MidiRoute("two", 1, shared, 0),
        MidiRoute("inactive", 2, unassigned),
    )
    session = FourChannelSession((3840, 3840, 3840, 3840), 120, routes)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.TUNE, value=12), 0)
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.TUNE, value=24), 0)
    runtime._apply_intent(GuiIntent(3, 0, GuiIntentKind.TUNE), 0)

    assert messages == [
        (shared, "note_on", 0, 12), (shared, "note_on", 1, 12),
        (shared, "note_off", 0, 12), (shared, "note_off", 1, 12),
        (shared, "note_on", 0, 24), (shared, "note_on", 1, 24),
        (shared, "note_off", 0, 24), (shared, "note_off", 1, 24),
    ]
    assert unassigned.messages == []
    runtime.close()


def test_tuning_closes_other_outputs_if_one_note_off_fails():
    class FailingSink(CollectingMidiSink):
        fail_note_off = True

        def send(self, message: Any) -> None:
            if message.type == "note_off" and self.fail_note_off:
                raise RuntimeError("output unavailable")
            super().send(message)

    failing = FailingSink()
    other = CollectingMidiSink()
    routes = (
        MidiRoute("one", 0, failing, 0),
        MidiRoute("two", 1, other, 0),
        MidiRoute("none", 0, CollectingMidiSink()),
        MidiRoute("none", 0, CollectingMidiSink()),
    )
    session = FourChannelSession((3840, 3840, 3840, 3840), 120, routes)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.TUNE, value=12), 0)

    with pytest.raises(ExceptionGroup, match="failed to stop tuning notes"):
        runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.TUNE, value=24), 0)
    assert [(message.type, message.note) for message in other.messages] == [
        ("note_on", 12), ("note_off", 12)
    ]
    failing.fail_note_off = False
    runtime.close()
    assert [(message.type, message.note) for message in failing.messages
            if message.type in ("note_on", "note_off")] == [
        ("note_on", 12), ("note_off", 12)
    ]


def test_tuning_keeps_gate_open_during_playback_and_restores_output():
    session, sinks = make_session()
    session.tape(0).insert(IntervalInsert(0, 100, 12, 90, 1))
    session.tape(0).insert(IntervalInsert(200, 100, 48, 90, 2))
    session.tape(0).insert(IntervalInsert(400, 100, 60, 90, 3))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    session.toggle_transport()
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.TUNE, "channel-1", 12), 0)
    session.advance(300)
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.TUNE), 300)
    session.advance(500)

    assert [(message.type, message.note) for message in sinks[0].messages] == [
        ("note_on", 12), ("note_off", 12), ("note_on", 12),
        ("note_off", 12), ("note_on", 60), ("note_off", 60),
    ]
    runtime.close()


def test_tuning_suppresses_other_loops_sharing_the_same_midi_route():
    sink = CollectingMidiSink()
    route = MidiRoute("shared", 3, sink, 0)
    session = FourChannelSession((3840, 3840, 3840, 3840), 120, (route, route, route, route))
    session.tape(1).insert(IntervalInsert(100, 100, 48, 90, 1))
    session.tape(1).insert(IntervalInsert(300, 100, 60, 90, 2))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    session.toggle_transport()
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.TUNE, "channel-1", 12), 0)
    session.advance(200)
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.TUNE), 200)
    session.advance(400)

    assert [(message.type, message.note, message.channel) for message in sink.messages] == [
        ("note_on", 12, 3), ("note_off", 12, 3),
        ("note_on", 60, 3), ("note_off", 60, 3),
    ]
    runtime.close()


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ([*"tune ", 9, 9, 9, 9, 9, 9, 13],
         [("note_on", 12), ("note_off", 12), ("note_on", 24),
          ("note_off", 24), ("note_on", 36), ("note_off", 36),
          ("note_on", 48), ("note_off", 48), ("note_on", 60),
          ("note_off", 60), ("note_on", 12), ("note_off", 12)]),
        ([*"tune C3", 27], [("note_on", 48), ("note_off", 48)]),
        ([*"tu c2", 8, *"4", 13],
         [("note_on", 36), ("note_off", 36), ("note_on", 60), ("note_off", 60)]),
    ],
)
def test_gui_tuning_sounds_immediately_and_stops_on_exit(monkeypatch, keys, expected):
    session, sinks = make_session()
    real_runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    snapshot = real_runtime.get_snapshot()
    sink = sinks[session.active_channel]
    frames = []

    class FakeRuntime:
        lifecycle = "running"
        shutdown_timeout = 1.0

        def start(self):
            pass

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            return ()

        def submit(self, kind, **kwargs):
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"
            else:
                real_runtime._apply_intent(GuiIntent(1, 0, kind, **kwargs), 0)
            return 1

        def close(self, timeout=None):
            real_runtime.close()

    def key_event(key):
        if isinstance(key, str):
            return SimpleNamespace(type=1, key=0, unicode=key)
        return SimpleNamespace(type=1, key=key)

    events = iter([(key_event(key),) for key in [27, *keys]] + [(SimpleNamespace(type=2),)])
    fake_pygame = SimpleNamespace(
        QUIT=2, VIDEORESIZE=3, KEYDOWN=1, K_ESCAPE=27, K_r=114,
        K_SPACE=32, K_TAB=9, K_RETURN=13, K_KP_ENTER=271,
        K_BACKSPACE=8, KMOD_SHIFT=1, K_DELETE=127, K_d=100, K_UP=273, K_DOWN=274,
        K_LEFT=276, K_RIGHT=275, K_PAGEUP=280, K_PAGEDOWN=281,
        RESIZABLE=1, init=lambda: None, quit=lambda: None,
        display=SimpleNamespace(set_mode=lambda *args: object(),
                                set_caption=lambda text: None, flip=lambda: None),
        font=SimpleNamespace(SysFont=lambda *args, **kwargs: object()),
        time=SimpleNamespace(Clock=lambda: SimpleNamespace(tick=lambda fps: None)),
        event=SimpleNamespace(get=lambda: next(events, ())),
    )
    monkeypatch.setitem(sys.modules, "pygame", fake_pygame)
    monkeypatch.setattr(
        pygame_gui, "_draw_ui",
        lambda *args: frames.append((args[6], args[7],
                                    [(msg.type, msg.note) for msg in sink.messages
                                     if msg.type in ("note_on", "note_off")])),
    )
    pygame_gui.run_gui(FakeRuntime())  # pyright: ignore[reportArgumentType]

    assert frames[-1][2] == expected
    assert frames[-2][:2] == (True, "")
    assert any(frame[2] and frame[2][-1][0] == "note_on" for frame in frames[:-2])


def test_mute_toggle_mutes_and_unmutes_only_the_active_channel():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    first = session.active_channel
    second = (first + 1) % CHANNEL_COUNT

    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.MUTE_TOGGLE), 0)
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.SELECT_NEXT_CHANNEL), 0)
    runtime._apply_intent(GuiIntent(3, 0, GuiIntentKind.MUTE_TOGGLE), 0)
    assert session.muted_channels == frozenset({first, second})
    assert not session.mute_all

    runtime._apply_intent(GuiIntent(4, 0, GuiIntentKind.MUTE_TOGGLE), 0)
    assert session.muted_channels == frozenset({first})
    runtime.close()


def test_mute_all_then_toggle_unmutes_only_the_selected_channel():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    parsed = parse_gui_command("mute all", selected_channel_id="channel-1")
    runtime._apply_intent(
        GuiIntent(1, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value), 0
    )
    assert session.mute_all

    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.MUTE_TOGGLE), 0)
    assert session.muted_channels == frozenset(range(CHANNEL_COUNT)) - {session.active_channel}
    assert not session.mute_all
    runtime.close()


def test_mute_all_command_applies_without_a_channel_target():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    parsed = parse_gui_command("mute all", selected_channel_id="channel-1")

    runtime._apply_intent(
        GuiIntent(1, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value), 0
    )

    assert session.mute_all
    runtime.close()


def test_explicit_global_mute_and_unmute_are_idempotent_and_preserve_transport_phase():
    session, _ = make_session()
    session.toggle_transport()
    for channel in range(CHANNEL_COUNT):
        session.shift_phase(channel, (channel + 1) * 12)
    phases = tuple(session.phase_offset_tick(i) for i in range(CHANNEL_COUNT))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)

    for mask in range(1 << CHANNEL_COUNT):
        for channel in range(CHANNEL_COUNT):
            session.set_mute(channel, bool(mask & (1 << channel)))
        mute = GuiIntent(1, 0, GuiIntentKind.MUTE, value=True)
        runtime._apply_intent(mute, 0)
        runtime._apply_intent(mute, 0)
        assert session.muted_channels == frozenset(range(CHANNEL_COUNT))
        assert runtime._success_message(mute) == "All channels muted"

        unmute = GuiIntent(2, 0, GuiIntentKind.MUTE, value=False)
        runtime._apply_intent(unmute, 0)
        runtime._apply_intent(unmute, 0)
        assert not session.muted_channels
        assert runtime._success_message(unmute) == "All channels unmuted"

    assert session.transport_running
    assert tuple(session.phase_offset_tick(i) for i in range(CHANNEL_COUNT)) == phases
    runtime.close()


def test_channel_mute_toggle_uses_captured_channel_and_reports_result():
    session, _ = make_session()
    session.select_channel(1)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    toggle = GuiIntent(
        1, 0, GuiIntentKind.MUTE_TOGGLE, channel_id="channel-2"
    )

    runtime._apply_intent(toggle, 0)

    assert session.muted_channels == frozenset({1})
    assert runtime._success_message(toggle) == "CH 2 muted"
    runtime.close()


def test_coalesce_command_toggles_session_coalesce():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    assert not session.coalesce

    for command, expected in (("coalesce", True), ("coalesce off", False)):
        parsed = parse_gui_command(command, selected_channel_id="channel-1")
        runtime._apply_intent(
            GuiIntent(
                1, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value
            ),
            0,
        )
        assert session.coalesce is expected
    runtime.close()


def test_transport_toggle_and_next_channel_resolve_against_host_state():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    start = session.active_channel

    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.TRANSPORT_TOGGLE), 0)
    assert session.transport_running
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.TRANSPORT_TOGGLE), 0)
    assert not session.transport_running

    runtime._apply_intent(GuiIntent(3, 0, GuiIntentKind.SELECT_NEXT_CHANNEL), 0)
    assert session.active_channel == (start + 1) % 4
    runtime.close()

def test_previous_channel_navigation_wraps_and_respects_skipped_channels():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)

    runtime._apply_intent(
        GuiIntent(1, 0, GuiIntentKind.SELECT_CHANNEL, channel_id="channel-4"), 0
    )
    runtime._apply_intent(
        GuiIntent(2, 0, GuiIntentKind.SKIP_CHANNEL, channel_id="channel-4"), 0
    )
    runtime._apply_intent(
        GuiIntent(3, 0, GuiIntentKind.SELECT_CHANNEL, channel_id="channel-1"), 0
    )
    runtime._apply_intent(GuiIntent(4, 0, GuiIntentKind.SELECT_PREVIOUS_CHANNEL), 0)
    assert session.active_channel == 2

    runtime.close()


def test_skip_commands_control_tab_navigation():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)

    def apply_command(text):
        selected_channel_id = f"channel-{session.active_channel + 1}"
        parsed = parse_gui_command(text, selected_channel_id=selected_channel_id)
        runtime._apply_intent(
            GuiIntent(
                1, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value
            ),
            0,
        )

    def tab():
        runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.SELECT_NEXT_CHANNEL), 0)
        return session.active_channel + 1

    apply_command("skip")
    apply_command("skip")
    assert tab() == 2
    apply_command("skip")
    assert tab() == 3
    apply_command("skip")
    assert tab() == 4
    apply_command("skip")
    assert tab() == 4
    apply_command("skip none")
    assert [tab(), tab(), tab(), tab()] == [1, 2, 3, 4]
    runtime.close()


@pytest.mark.parametrize(
    "command", ["skip 0", "skip 1", "skip 5", "skip -1", "skip all", "skip none extra"]
)
def test_skip_command_rejects_invalid_arguments(command):
    with pytest.raises(ValueError):
        parse_gui_command(command, selected_channel_id="channel-1")


def test_skip_and_tab_commands_are_processed_in_queue_order():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    parsed = parse_gui_command("skip", selected_channel_id="channel-1")
    runtime._commands.put_nowait(
        GuiIntent(1, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value)
    )
    runtime._commands.put_nowait(GuiIntent(2, 0, GuiIntentKind.SELECT_NEXT_CHANNEL))
    parsed = parse_gui_command("skip", selected_channel_id="channel-2")
    runtime._commands.put_nowait(
        GuiIntent(3, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value)
    )
    runtime._commands.put_nowait(GuiIntent(4, 0, GuiIntentKind.SELECT_NEXT_CHANNEL))

    runtime._process_pending()

    assert session.active_channel == 2
    assert runtime.get_snapshot().skipped_channel_ids == ("channel-1", "channel-2")
    assert [item.kind for item in runtime.drain_notifications()].count("command_applied") == 4
    runtime._commands.put_nowait(GuiIntent(5, 0, GuiIntentKind.SKIP_CHANNEL))
    runtime._process_pending()
    assert runtime.get_snapshot().skipped_channel_ids == ()
    runtime.close()


def test_command_backlog_is_processed_before_later_midi_start():
    now = [0]
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(
        session, clock_ns=lambda: now[0], command_capacity=256
    )
    for request_id in range(1, 129):
        runtime._commands.put_nowait(
            GuiIntent(
                request_id,
                10_000_000,
                GuiIntentKind.RECORDING_SYNC,
                value="start transport",
            )
        )
    runtime._commands.put_nowait(
        GuiIntent(129, 10_000_000, GuiIntentKind.RECORDING_TOGGLE)
    )
    now[0] = 20_000_000
    runtime.enqueue_midi_message(mido.Message("start"))
    runtime._process_pending()

    assert session.recording_state.name == "RECORDING"
    runtime.close()

def test_batch_capture_waits_for_inflight_midi_timestamp_and_enqueue():
    timestamp_started = threading.Event()
    release_timestamp = threading.Event()
    processing_done = threading.Event()

    def clock():
        if threading.current_thread().name == "midi-producer":
            timestamp_started.set()
            if not release_timestamp.wait(1):
                raise TimeoutError("MIDI timestamp was not released")
            return 10_000_000
        return 30_000_000

    session, _ = make_session()
    session.toggle_transport()
    session.toggle_recording()
    runtime = FourChannelGuiRuntime(session, clock_ns=clock)
    runtime._clock_origin_ns = 0
    runtime._commands.put_nowait(
        GuiIntent(1, 20_000_000, GuiIntentKind.RECORDING_TOGGLE)
    )
    producer = threading.Thread(
        target=runtime.enqueue_midi_message,
        args=(mido.Message("note_on", note=60, velocity=90),),
        name="midi-producer",
    )

    def process():
        runtime._process_pending()
        processing_done.set()

    worker = threading.Thread(target=process)
    producer.start()
    try:
        assert timestamp_started.wait(1)
        worker.start()
        assert not processing_done.wait(0.05)
    finally:
        release_timestamp.set()
        producer.join(1)
        if worker.ident is not None:
            worker.join(1)
    assert not producer.is_alive()
    assert not worker.is_alive()
    assert processing_done.is_set()
    (interval,) = session.tape(0).intervals()
    assert (interval.start, interval.duration) == (19, 19)
    runtime.close()

def test_arrivals_during_batch_are_not_overtaken_by_clock_advancement(monkeypatch):
    now = [0]
    session, _ = make_session()
    session.toggle_transport()
    session.toggle_recording()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    now[0] = 10_000_000
    runtime.enqueue_midi_message(mido.Message("clock"))
    original = session.process_midi_message

    def process_and_enqueue(message, tick, **kwargs):
        original(message, tick, **kwargs)
        if message.type == "clock":
            now[0] = 20_000_000
            runtime.enqueue_midi_message(
            mido.Message("note_on", note=60, velocity=90)
            )
            now[0] = 30_000_000

    monkeypatch.setattr(session, "process_midi_message", process_and_enqueue)
    runtime._process_pending()
    assert session.current_tick == 19
    runtime._process_pending()
    session.toggle_recording()
    (interval,) = session.tape(0).intervals()
    assert (interval.start, interval.duration) == (38, 19)
    runtime.close()

@pytest.mark.parametrize(("tempo", "expected"), [(119.4, 119), (120.6, 121)])
def test_midi_clock_tracks_whole_bpm_after_four_beats(tempo, expected):
    estimate = _MidiClockTempo()
    for index in range(96):
        estimate.observe(round(index * 60_000_000_000 / (24 * tempo)))
    assert estimate.bpm is None
    estimate.observe(round(96 * 60_000_000_000 / (24 * tempo)))
    assert estimate.bpm == expected
    assert isinstance(estimate.bpm, int)

def test_midi_clock_four_beat_average_suppresses_slow_callback_jitter():
    estimate = _MidiClockTempo()
    readings = []
    two_beat_readings = []
    timestamps = []
    for index in range(193):
        timestamp = round(
            index * 500_000_000 / 24
            + 12_000_000 * math.sin(2 * math.pi * index / 96)
        )
        timestamps.append(timestamp)
        estimate.observe(timestamp)
        if index >= 96:
            readings.append(estimate.bpm)
            two_beat_readings.append(
                round(120_000_000_000 / (timestamp - timestamps[index - 48]))
            )
    assert readings == [120] * 97
    assert min(two_beat_readings) < 120 < max(two_beat_readings)

def test_midi_clock_estimate_uses_callback_timestamps_without_changing_transport():
    now = [1_000_000_000]
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])

    for index in range(97):
        # Alternate callback jitter while keeping the four-beat duration exact.
        now[0] = 1_000_000_000 + round(index * 500_000_000 / 24) + (
            1_000_000 if index % 2 else 0
        )
        runtime.enqueue_midi_message(mido.Message("clock"))
        if index == 95:
            runtime._process_pending()
            assert runtime.get_snapshot().midi_in_bpm is None
    runtime._process_pending()

    snapshot = runtime.get_snapshot()
    assert snapshot.midi_in_bpm == 120
    assert not snapshot.midi_in_no_clock
    assert snapshot.transport.tempo_bpm == 120
    assert not snapshot.transport.playing
    assert session.current_tick == 0
    runtime.close()

def test_midi_clock_loss_retains_lock_and_reacquires_without_counting_gap():
    now = [0]
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    for index in range(97):
        now[0] = round(index * 500_000_000 / 24)
        runtime.enqueue_midi_message(mido.Message("clock"))
    runtime._process_pending()
    assert runtime.get_snapshot().midi_in_bpm == 120

    now[0] += 2_000_000_000
    stopped = runtime._make_snapshot(now[0])
    assert stopped.midi_in_bpm == 120
    assert stopped.midi_in_no_clock

    restart = now[0]
    for index in range(97):
        now[0] = restart + round(index * 400_000_000 / 24)
        runtime.enqueue_midi_message(mido.Message("clock"))
        if index == 0:
            runtime._process_pending()
            assert runtime.get_snapshot().midi_in_bpm == 120
            assert not runtime.get_snapshot().midi_in_no_clock
    runtime._process_pending()
    assert runtime.get_snapshot().midi_in_bpm == 150
    runtime.close()

def test_midi_clock_requires_consistent_beat_windows_before_lock():
    now = [0]
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    for index in range(97):
        now[0] = (
            round(index * 500_000_000 / 24)
            if index <= 48
            else 1_000_000_000 + round((index - 48) * 400_000_000 / 24)
        )
        runtime.enqueue_midi_message(mido.Message("clock"))
    runtime._process_pending()
    assert runtime.get_snapshot().midi_in_bpm is None
    assert not runtime.get_snapshot().midi_in_no_clock
    runtime.close()

def test_non_clock_messages_and_simultaneous_clock_bursts_do_not_create_a_lock():
    now = [0]
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    for _ in range(97):
        runtime.enqueue_midi_message(mido.Message("clock"))
    runtime.enqueue_midi_message(mido.Message("start"))
    runtime.enqueue_midi_message(mido.Message("continue"))
    runtime.enqueue_midi_message(mido.Message("stop"))
    runtime._process_pending()
    assert runtime.get_snapshot().midi_in_bpm is None
    assert not runtime.get_snapshot().midi_in_no_clock

    now[0] += 2_000_000_000
    runtime.enqueue_midi_message(mido.Message("clock"))
    runtime._process_pending()
    assert runtime.get_snapshot().midi_in_bpm is None
    assert not runtime.get_snapshot().midi_in_no_clock
    runtime.close()

def test_midi_clock_follows_tempo_changes_with_internal_transport_running():
    now = [0]
    session, _ = make_session()
    session.toggle_transport()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    for beat_duration in (500_000_000, 400_000_000):
        start = now[0]
        for index in range(1, 97):
            now[0] = start + round(index * beat_duration / 24)
            runtime.enqueue_midi_message(mido.Message("clock"))
        runtime._process_pending()
        if beat_duration == 500_000_000:
            assert runtime.get_snapshot().midi_in_bpm is None
    snapshot = runtime.get_snapshot()
    assert snapshot.midi_in_bpm == 150
    assert snapshot.transport.playing
    assert snapshot.transport.tempo_bpm == 120
    assert session.current_tick == 6912
    runtime.close()

def test_midi_clock_loss_is_published_without_further_input():
    now = [0]
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(
        session, clock_ns=lambda: now[0], snapshot_interval=0.05
    )
    for index in range(97):
        now[0] = round(index * 500_000_000 / 24)
        runtime.enqueue_midi_message(mido.Message("clock"))
    runtime.start()
    try:
        deadline = time.monotonic() + 1
        while runtime.get_snapshot().midi_in_bpm is None and time.monotonic() < deadline:
            time.sleep(0.002)
        assert runtime.get_snapshot().midi_in_bpm == 120
        now[0] += 2_000_000_000
        runtime._wake.set()
        deadline = time.monotonic() + 1
        while not runtime.get_snapshot().midi_in_no_clock and time.monotonic() < deadline:
            time.sleep(0.002)
        assert runtime.get_snapshot().midi_in_no_clock
        assert runtime.get_snapshot().midi_in_bpm == 120
    finally:
        runtime.close()

def wait_for_notification(runtime: FourChannelGuiRuntime, kind: str):
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        for notification in runtime.drain_notifications():
            if notification.kind == kind:
                return notification
        time.sleep(0.002)
    raise AssertionError(f"timed out waiting for {kind}")

def test_worker_orders_backlogged_midi_and_active_gesture_stop_command(monkeypatch):
    class ManualClock:
        def __init__(self):
            self.value = 0
            self.lock = threading.Lock()

        def __call__(self):
            with self.lock:
                return self.value

        def set(self, value):
            with self.lock:
                self.value = value

    session, _ = make_session()
    clock = ManualClock()
    entered = threading.Event()
    release = threading.Event()
    original = session.process_midi_message

    def blocked_message(message, tick, **kwargs):
        if not entered.is_set():
            entered.set()
            if not release.wait(2):
                raise TimeoutError("test did not release MIDI worker")
        original(message, tick, **kwargs)

    monkeypatch.setattr(session, "process_midi_message", blocked_message)
    runtime = FourChannelGuiRuntime(session, clock_ns=clock)
    runtime.start()
    try:
        runtime.submit(GuiIntentKind.TRANSPORT, value=True)
        wait_for_notification(runtime, "command_applied")
        runtime.submit(GuiIntentKind.RECORDING_ARM, value=True)
        wait_for_notification(runtime, "command_applied")
        clock.set(1_000_000)
        runtime.enqueue_midi_message(mido.Message("clock"))
        assert entered.wait(1)

        clock.set(10_000_000)
        for _ in range(128):
            runtime.enqueue_midi_message(mido.Message("clock"))
        runtime.enqueue_midi_message(mido.Message("note_on", note=60, velocity=90))
        clock.set(20_000_000)
        request = runtime.submit(GuiIntentKind.RECORDING_SYNC, value="stop gesture")
        clock.set(30_000_000)
        runtime.enqueue_midi_message(mido.Message("note_off", note=60))
        release.set()

        notification = wait_for_notification(runtime, "tape_changed")
        (interval,) = notification.changed_intervals
        assert (interval.start, interval.duration, interval.pitch) == (19, 38, 60)
        deadline = time.monotonic() + 1
        while (
            runtime.get_snapshot().last_processed_request_id < request
            and time.monotonic() < deadline
        ):
            time.sleep(0.002)
        snapshot = runtime.get_snapshot()
        assert snapshot.last_processed_request_id == request
        assert snapshot.recording_state == "IDLE"
        assert snapshot.transport.playing
    finally:
        release.set()
        runtime.close()

def test_gui_reconciles_real_worker_automatic_midi_transitions(monkeypatch):
    session, _ = make_session()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.MIDI_TRANSPORT,
        stop_mode=RecordingStopMode.MIDI_TRANSPORT,
    )
    session.set_recording_armed(True)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    events = iter(((), (SimpleNamespace(type=2),)))
    frames = [0]

    def wait_for_state(state):
        deadline = time.monotonic() + 1
        while (
            runtime.get_snapshot().recording_state != state
            and time.monotonic() < deadline
        ):
            time.sleep(0.002)
        assert runtime.get_snapshot().recording_state == state

    def tick(fps):
        frames[0] += 1
        if frames[0] == 1:
            wait_for_state("WAITING_START")
            runtime.enqueue_midi_message(mido.Message("start"))
            wait_for_state("RECORDING")
            runtime.enqueue_midi_message(mido.Message("stop"))
            wait_for_state("IDLE")

    fake_pygame = SimpleNamespace(
        QUIT=2, VIDEORESIZE=3, KEYDOWN=1, K_ESCAPE=27, K_q=113,
        K_r=114, K_SPACE=32, K_TAB=9, K_RETURN=13, K_KP_ENTER=271,
        K_BACKSPACE=8, K_DELETE=127, K_d=100, RESIZABLE=1,
        K_PAGEUP=280, K_PAGEDOWN=281,
        init=lambda: None,
        quit=lambda: None,
        display=SimpleNamespace(
            set_mode=lambda *args: object(), set_caption=lambda text: None,
            flip=lambda: None,
        ),
        font=SimpleNamespace(SysFont=lambda *args, **kwargs: object()),
        time=SimpleNamespace(Clock=lambda: SimpleNamespace(tick=tick)),
        event=SimpleNamespace(get=lambda: next(events, ())),
    )
    monkeypatch.setitem(sys.modules, "pygame", fake_pygame)
    monkeypatch.setattr(pygame_gui, "_draw_ui", lambda *args: None)
    pygame_gui.run_gui(runtime)
    assert runtime.get_snapshot().recording_state == "IDLE"

def test_runtime_publishes_all_four_lanes_and_transport_snapshot():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session)
    runtime.start()
    try:
        assert len(runtime.get_snapshot().channels) == 4
        assert runtime.get_snapshot().channels[2].phase_origin_tick == 0

        request_id = runtime.submit(
            GuiIntentKind.TRANSPORT,
            value=True,
        )
        notification = wait_for_notification(runtime, "command_applied")
        assert notification.request_id == request_id
        snapshot = runtime.get_snapshot()
        assert snapshot.transport.playing
        assert snapshot.transport.sampled_at_ns > 0
        assert snapshot.transport.ticks_per_beat == 960
    finally:
        runtime.close()
    assert runtime.get_snapshot().lifecycle == "stopped"

def test_runtime_snapshot_represents_uninitialized_loops():
    sinks = tuple(CollectingMidiSink() for _ in range(4))
    routes = tuple(
        MidiRoute(f"OUT{index + 1}", index, sinks[index], index)
        for index in range(4)
    )
    session = FourChannelSession(
        (0, 0, 0, 0), 120, (routes[0], routes[1], routes[2], routes[3])
    )
    runtime = FourChannelGuiRuntime(session)

    assert tuple(
        channel.loop_length_ticks
        for channel in runtime.get_snapshot().channels
    ) == (0, 0, 0, 0)

def test_runtime_snapshot_marks_a_loop_until_its_definition_is_finalized():
    sinks = tuple(CollectingMidiSink() for _ in range(4))
    routes = tuple(
        MidiRoute(f"OUT{index + 1}", index, sinks[index], index)
        for index in range(4)
    )
    session = FourChannelSession(
        (0, 0, 0, 0), 120, (routes[0], routes[1], routes[2], routes[3])
    )
    session.toggle_transport()
    session.set_recording_armed(True)
    session.advance(120)

    snapshot = FourChannelGuiRuntime(session).get_snapshot()

    assert snapshot.channels[0].loop_length_ticks == 120
    assert snapshot.channels[0].loop_definition_active
    assert not any(
        channel.loop_definition_active for channel in snapshot.channels[1:]
    )

    session.request_recording_stop()
    finalized_snapshot = FourChannelGuiRuntime(session).get_snapshot()

    assert not any(
        channel.loop_definition_active for channel in finalized_snapshot.channels
    )
    session.toggle_transport()

def test_host_worker_schedules_tape_without_gui_frame_updates():
    class ManualClock:
        def __init__(self) -> None:
            self.value = 1_000_000_000
            self.lock = threading.Lock()

        def __call__(self) -> int:
            with self.lock:
                return self.value

        def advance(self, nanoseconds: int) -> None:
            with self.lock:
                self.value += nanoseconds

    session, sinks = make_session()
    session.tape(0).insert(IntervalInsert(10, 10, 64, 90, 1))
    clock = ManualClock()
    runtime = FourChannelGuiRuntime(
        session,
        clock_ns=clock,
        snapshot_interval=1,
    )
    runtime.start()
    try:
        runtime.submit(GuiIntentKind.TRANSPORT, value=True)
        wait_for_notification(runtime, "command_applied")
        clock.advance(6_000_000)
        deadline = time.monotonic() + 1
        while not any(
            getattr(message, "type") == "note_on" for message in sinks[0].messages
        ) and time.monotonic() < deadline:
            time.sleep(0.002)
        assert any(
            getattr(message, "type") == "note_on" for message in sinks[0].messages
        )

        clock.advance(5_000_000)
        deadline = time.monotonic() + 1
        while not any(
            getattr(message, "type") == "note_off" for message in sinks[0].messages
        ) and time.monotonic() < deadline:
            time.sleep(0.002)
        assert any(
            getattr(message, "type") == "note_off" for message in sinks[0].messages
        )
    finally:
        runtime.close()

def test_recorder_edits_publish_tape_changes_for_recent_note_feedback():
    class ManualClock:
        def __init__(self) -> None:
            self.value = 2_000_000_000
            self.lock = threading.Lock()

        def __call__(self) -> int:
            with self.lock:
                return self.value

        def advance(self, nanoseconds: int) -> None:
            with self.lock:
                self.value += nanoseconds

    session, _ = make_session()
    clock = ManualClock()
    runtime = FourChannelGuiRuntime(session, clock_ns=clock)
    runtime.start()
    try:
        runtime.submit(GuiIntentKind.RECORDING_ARM, value=True)
        wait_for_notification(runtime, "command_applied")
        runtime.submit(GuiIntentKind.TRANSPORT, value=True)
        wait_for_notification(runtime, "command_applied")

        clock.advance(50_000_000)
        runtime.enqueue_midi_message(
            mido.Message("note_on", channel=0, note=60, velocity=90)
        )
        time.sleep(0.02)
        clock.advance(50_000_000)
        runtime.enqueue_midi_message(
            mido.Message("note_off", channel=0, note=60, velocity=0)
        )
        notification = wait_for_notification(runtime, "tape_changed")

        assert notification.channel_id == "channel-1"
        assert len(notification.changed_intervals) == 1
        interval = notification.changed_intervals[0]
        assert interval.pitch == 60
        assert interval.duration > 0
        assert {interval_id for interval_id, _ in notification.changed_occurrences} == {
            interval.id
        }
        channel = runtime.get_snapshot().channels[0]
        assert channel.intervals == (interval,)
        assert channel.tape_revision == notification.tape_revision
    finally:
        runtime.close()

def test_queued_midi_transport_messages_trigger_recording_with_internal_ticks():
    class ManualClock:
        def __init__(self) -> None:
            self.value = 2_000_000_000
            self.lock = threading.Lock()

        def __call__(self) -> int:
            with self.lock:
                return self.value

        def advance(self, nanoseconds: int) -> None:
            with self.lock:
                self.value += nanoseconds

    session, _ = make_session()
    clock = ManualClock()
    runtime = FourChannelGuiRuntime(session, clock_ns=clock)
    runtime.start()
    try:
        for kind, value in (
            (GuiIntentKind.RECORDING_SYNC, "start transport"),
            (GuiIntentKind.RECORDING_SYNC, "stop transport"),
            (GuiIntentKind.TRANSPORT, True),
            (GuiIntentKind.RECORDING_ARM, True),
        ):
            runtime.submit(kind, value=value)
            wait_for_notification(runtime, "command_applied")
        assert runtime.get_snapshot().recording_state == "WAITING_START"

        clock.advance(50_000_000)
        runtime.enqueue_midi_message(mido.Message("start"))
        deadline = time.monotonic() + 1
        while (
            runtime.get_snapshot().recording_state != "RECORDING"
            and time.monotonic() < deadline
        ):
            time.sleep(0.002)
        assert runtime.get_snapshot().recording_state == "RECORDING"

        clock.advance(10_000_000)
        runtime.enqueue_midi_message(mido.Message("note_on", note=60, velocity=90))
        deadline = time.monotonic() + 1
        while (
            runtime.get_snapshot().channels[0].live_pitch != 60
            and time.monotonic() < deadline
        ):
            time.sleep(0.002)
        assert runtime.get_snapshot().channels[0].live_pitch == 60
        clock.advance(40_000_000)
        runtime.enqueue_midi_message(mido.Message("stop"))
        notification = wait_for_notification(runtime, "tape_changed")
        (interval,) = notification.changed_intervals
        assert (interval.start, interval.duration) == (115, 77)
        assert runtime.get_snapshot().recording_state == "IDLE"
        assert runtime.get_snapshot().transport.playing
    finally:
        runtime.close()

def test_queued_transport_reset_command_aligns_recording_and_emits_auto_start():
    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime._apply_intent(
        GuiIntent(1, 0, GuiIntentKind.RESET_CONFIG, value="reset transport"), 0
    )
    runtime._apply_intent(
        GuiIntent(2, 0, GuiIntentKind.RECORDING_SYNC, value="start transport"), 0
    )
    runtime._apply_intent(GuiIntent(3, 0, GuiIntentKind.TRANSPORT, value=True), 0)
    runtime._apply_intent(
        GuiIntent(4, 0, GuiIntentKind.MIDI_OUTPUT, value="transport auto"), 0
    )
    runtime._apply_intent(GuiIntent(5, 0, GuiIntentKind.RECORDING_ARM, value=True), 0)
    now[0] = 50_000_000
    runtime._process_pending()
    assert sinks[0].messages == [mido.Message("start")]
    now[0] = 100_000_000
    runtime.enqueue_midi_message(mido.Message("start"))
    runtime._process_pending()

    snapshot = runtime._make_snapshot(now[0])
    assert snapshot.reset_mode == "TRANSPORT"
    assert snapshot.recording_state == "RECORDING"
    assert snapshot.transport.position_ticks == 0
    assert tuple(session.phase_origin_tick(i) for i in range(4)) == (192,) * 4
    assert sinks[0].messages == [mido.Message("start")] * 2
    runtime.close()

def test_runtime_serializes_recording_overwrite_selection_and_clear():
    session, _ = make_session()
    session.tape(0).insert(IntervalInsert(0, 120, 60, 90, 1))
    removed = session.tape(1).insert(IntervalInsert(240, 120, 62, 80, 2))
    runtime = FourChannelGuiRuntime(session)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.OVERWRITE,
            channel_id="channel-1",
            value=True,
        )
        wait_for_notification(runtime, "command_applied")
        assert runtime.get_snapshot().recording_armed
        assert runtime.get_snapshot().overwrite_channel_id == "channel-1"

        runtime.submit(
            GuiIntentKind.RECORDING_ARM,
            value=False,
        )
        wait_for_notification(runtime, "command_applied")
        assert not runtime.get_snapshot().recording_armed
        assert runtime.get_snapshot().overwrite_channel_id is None

        runtime.submit(
            GuiIntentKind.OVERWRITE,
            channel_id="channel-1",
            value=True,
        )
        wait_for_notification(runtime, "command_applied")
        assert runtime.get_snapshot().recording_armed
        assert runtime.get_snapshot().overwrite_channel_id == "channel-1"

        runtime.submit(
            GuiIntentKind.SELECT_CHANNEL,
            channel_id="channel-2",
        )
        wait_for_notification(runtime, "command_applied")
        snapshot = runtime.get_snapshot()
        assert snapshot.selected_channel_id == "channel-2"
        assert snapshot.recording_armed
        assert snapshot.overwrite_channel_id is None

        runtime.submit(
            GuiIntentKind.CLEAR_TAPE,
            channel_id="channel-2",
        )
        notifications = []
        deadline = time.monotonic() + 1
        while (
            {item.kind for item in notifications}
            < {"tape_changed", "command_applied"}
            and time.monotonic() < deadline
        ):
            notifications.extend(runtime.drain_notifications())
            time.sleep(0.002)
        tape_change = next(
            item for item in notifications if item.kind == "tape_changed"
        )
        assert any(item.kind == "command_applied" for item in notifications)
        assert tape_change.channel_id == "channel-2"
        assert tape_change.removed_interval_ids == (removed.id,)
        assert tape_change.tape_revision == 2
        assert not session.tape(1).intervals()
        assert session.tape(0).intervals()
    finally:
        runtime.close()


def test_pitch_replace_toggle_and_snapshot_follow_selection():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    toggle = GuiIntent(1, 0, GuiIntentKind.PITCH_REPLACE_TOGGLE)
    runtime._apply_intent(toggle, 0)
    assert runtime._success_message(toggle) == "Pitch replace enabled"
    assert runtime._make_snapshot(0).pitch_replace_channel_id == "channel-1"
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.SELECT_NEXT_CHANNEL), 0)
    assert runtime._make_snapshot(0).pitch_replace_channel_id == "channel-2"
    runtime._apply_intent(toggle, 0)
    assert runtime._success_message(toggle) == "Pitch replace disabled"
    assert runtime._make_snapshot(0).pitch_replace_channel_id is None
    runtime.close()


@pytest.mark.parametrize(
    "kind", [GuiIntentKind.PITCH_REPLACE_TOGGLE, GuiIntentKind.OVERWRITE_TOGGLE]
)
def test_toggling_record_mode_off_continues_recording_new_notes(kind):
    session, _ = make_session()
    session.tape(0).insert(IntervalInsert(100, 40, 60, 90, 1))
    session.toggle_transport()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    intent = GuiIntent(1, 0, kind)

    runtime._apply_intent(intent, 0)
    runtime._apply_intent(intent, 0)
    snapshot = runtime._make_snapshot(0)
    assert snapshot.record_mode == "OVERDUB"
    assert snapshot.recording_state == "RECORDING"
    assert snapshot.recording_armed
    assert snapshot.pitch_replace_channel_id is None
    assert snapshot.overwrite_channel_id is None

    session.process_midi_message(mido.Message("note_on", note=67, velocity=100), 10)
    session.process_midi_message(mido.Message("note_off", note=67), 20)
    assert [(n.start, n.duration, n.pitch) for n in session.tape(0).intervals()] == [
        (10, 10, 67), (100, 40, 60)
    ]
    runtime.close()


def test_record_mode_hotkeys_are_exclusive_and_rearm_when_disarmed():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    overwrite = GuiIntent(1, 0, GuiIntentKind.OVERWRITE_TOGGLE)
    pitch_replace = GuiIntent(2, 0, GuiIntentKind.PITCH_REPLACE_TOGGLE)
    for intent, expected in (
        (overwrite, "OVERWRITE"),
        (pitch_replace, "REPLACE_PITCH"),
        (overwrite, "OVERWRITE"),
        (overwrite, "OVERDUB"),
        (pitch_replace, "REPLACE_PITCH"),
        (pitch_replace, "OVERDUB"),
    ):
        runtime._apply_intent(intent, 0)
        assert session.mode.name == expected
        assert all(recorder.mode.name == expected for recorder in session.recorders)
        assert runtime._make_snapshot(0).record_mode == expected
        assert session.record_armed

    runtime._apply_intent(pitch_replace, 0)
    session.set_recording_armed(False)
    snapshot = runtime._make_snapshot(0)
    assert snapshot.record_mode == "REPLACE_PITCH"
    assert snapshot.pitch_replace_channel_id is None
    runtime._apply_intent(pitch_replace, 0)
    assert session.mode.name == "REPLACE_PITCH"
    assert session.record_armed

    runtime._apply_intent(overwrite, 0)
    session.set_recording_armed(False)
    assert runtime._make_snapshot(0).record_mode == "OVERWRITE"
    runtime._apply_intent(overwrite, 0)
    assert session.mode.name == "OVERWRITE"
    assert session.record_armed
    runtime.close()


def test_record_mode_cycle_advances_through_requested_modes():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    cycle = GuiIntent(1, 0, GuiIntentKind.RECORD_MODE_CYCLE)

    for expected in (
        "REPLACE_PITCH",
        "PUNCH",
        "ERASE_NOTE",
        "ERASE_GESTURE",
        "OVERDUB",
    ):
        runtime._apply_intent(cycle, 0)
        assert session.mode.name == expected

    assert session.record_armed
    runtime.close()


def test_pitch_replace_recording_toggle_sequence_updates_channel_status():
    session, _ = make_session()
    session.toggle_transport()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    replace = GuiIntent(1, 0, GuiIntentKind.PITCH_REPLACE_TOGGLE)
    record = GuiIntent(2, 0, GuiIntentKind.RECORDING_TOGGLE)
    overwrite = GuiIntent(3, 0, GuiIntentKind.OVERWRITE_TOGGLE)

    runtime._apply_intent(replace, 0)
    snapshot = runtime._make_snapshot(0)
    assert snapshot.recording_state == "RECORDING"
    assert snapshot.pitch_replace_channel_id == "channel-1"
    assert snapshot.overwrite_channel_id is None

    runtime._apply_intent(record, 0)
    snapshot = runtime._make_snapshot(0)
    assert not snapshot.recording_armed
    assert snapshot.recording_state == "IDLE"
    assert snapshot.pitch_replace_channel_id is None
    assert snapshot.record_mode == "REPLACE_PITCH"

    runtime._apply_intent(replace, 0)
    runtime._apply_intent(replace, 0)
    snapshot = runtime._make_snapshot(0)
    assert snapshot.recording_armed
    assert snapshot.recording_state == "RECORDING"
    assert snapshot.record_mode == "OVERDUB"
    assert snapshot.pitch_replace_channel_id is None
    runtime._apply_intent(record, 0)
    assert not runtime._make_snapshot(0).recording_armed

    runtime._apply_intent(overwrite, 0)
    assert runtime._make_snapshot(0).overwrite_channel_id == "channel-1"
    runtime._apply_intent(replace, 0)
    snapshot = runtime._make_snapshot(0)
    assert snapshot.recording_armed
    assert snapshot.overwrite_channel_id is None
    assert snapshot.pitch_replace_channel_id == "channel-1"
    runtime.close()

def test_runtime_applies_sync_configuration_and_reports_armed_state():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.RECORDING_SYNC,
            value="start beat",
        )
        wait_for_notification(runtime, "command_applied")
        runtime.submit(GuiIntentKind.RECORDING_TOGGLE)
        wait_for_notification(runtime, "command_applied")

        snapshot = runtime.get_snapshot()
        assert snapshot.recording_start_mode == "NEXT_BEAT"
        assert snapshot.recording_state == "WAITING_START"
        assert snapshot.recording_armed
        assert not session.recorder(0).record_armed
    finally:
        runtime.close()

def test_runtime_applies_counted_recording_and_fractional_reset_configuration():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.RECORDING_SYNC,
            value="start beat 3",
        )
        notification = wait_for_notification(runtime, "command_applied")
        assert notification.message == "Start NEXT_BEAT 3; stop IMMEDIATE"
        assert runtime.get_snapshot().recording_start_beat_count == 3

        runtime.submit(
            GuiIntentKind.RESET_CONFIG,
            value="reset beat 3+3/16",
        )
        wait_for_notification(runtime, "command_applied")
        snapshot = runtime.get_snapshot()
        assert snapshot.reset_mode == ResetMode.BEAT.name
        assert snapshot.reset_interval_beats == 3.75
        assert session.reset_interval_beats == 3.75
    finally:
        runtime.close()

def test_runtime_applies_stop_after_and_publishes_duration():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.RECORDING_SYNC,
            value="stop after 4+3/16",
        )
        notification = wait_for_notification(runtime, "command_applied")

        assert notification.message == "Start IMMEDIATE; stop AFTER_DURATION 4.75"
        assert (
            runtime.get_snapshot().recording_stop_after_ticks
            == 4 * 960 + 3 * 4 * 960 // 16
        )
    finally:
        runtime.close()

def test_runtime_applies_counted_gesture_sync_and_publishes_snapshot():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.RECORDING_SYNC,
            value="start gesture 3",
        )
        notification = wait_for_notification(runtime, "command_applied")

        assert notification.message == "Start NEXT_GESTURE 3; stop IMMEDIATE"
        assert runtime.get_snapshot().recording_start_gesture_count == 3

        runtime.submit(
            GuiIntentKind.RECORDING_SYNC,
            value="stop gesture",
        )
        notification = wait_for_notification(runtime, "command_applied")

        assert notification.message == "Start NEXT_GESTURE 3; stop NEXT_GESTURE 1"
        snapshot = runtime.get_snapshot()
        assert snapshot.recording_start_gesture_count == 3
        assert snapshot.recording_stop_gesture_count == 1
    finally:
        runtime.close()

def test_runtime_reports_self_reference_arm_as_an_error():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.RECORDING_SYNC,
            value="reference 1",
        )
        wait_for_notification(runtime, "command_applied")
        runtime.submit(
            GuiIntentKind.RECORDING_SYNC,
            value="start loop",
        )
        wait_for_notification(runtime, "command_applied")

        runtime.submit(GuiIntentKind.RECORDING_TOGGLE)
        notification = wait_for_notification(runtime, "command_rejected")

        assert notification.severity == "error"
        assert notification.message == (
            "recording channel cannot use itself as the reference channel"
        )
        snapshot = runtime.get_snapshot()
        assert not snapshot.recording_armed
        assert snapshot.recording_state == "IDLE"
        assert snapshot.recording_reference_channel_id == "channel-1"
        assert snapshot.recording_start_mode == "NEXT_REFERENCE_LOOP_START"
    finally:
        runtime.close()

def test_runtime_reset_intents_preserve_automatic_mode_and_publish_musical_position():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.RESET_CONFIG,
            value="reset beat 2",
        )
        wait_for_notification(runtime, "command_applied")
        runtime.submit(GuiIntentKind.TRANSPORT, value=True)
        wait_for_notification(runtime, "command_applied")

        runtime.submit(GuiIntentKind.RESET)
        notification = wait_for_notification(runtime, "command_applied")

        assert notification.message == "Musical position reset"
        snapshot = runtime.get_snapshot()
        assert snapshot.transport.position_ticks == 0
        assert snapshot.reset_mode == ResetMode.BEAT.name
        assert snapshot.reset_interval_beats == 2
        assert tuple(channel.phase_origin_tick for channel in snapshot.channels) == (
            0,
            0,
            0,
            0,
        )
        assert snapshot.transport.playing
    finally:
        runtime.close()

def test_runtime_snapshot_rezeros_beat_position_and_loop_phases_after_resets():
    session, _ = make_session()
    session.toggle_transport()
    session.advance(200)
    session.reset(200)
    snapshot = FourChannelGuiRuntime(session).get_snapshot()
    assert snapshot.transport.position_ticks == 0
    assert tuple(channel.phase_origin_tick for channel in snapshot.channels) == (
        0,
        0,
        0,
        0,
    )

    session.configure_reset(ResetMode.BEAT, interval_ticks=3240)
    session.advance(200 + 3240)
    snapshot = FourChannelGuiRuntime(session).get_snapshot()
    assert snapshot.transport.position_ticks == 0
    assert tuple(channel.phase_origin_tick for channel in snapshot.channels) == (
        0,
        0,
        0,
        0,
    )

    session.advance(200 + 2 * 3240)
    snapshot = FourChannelGuiRuntime(session).get_snapshot()
    assert snapshot.transport.position_ticks == 0
    assert tuple(channel.phase_origin_tick for channel in snapshot.channels) == (
        0,
        0,
        0,
        0,
    )
    session.close()

def test_runtime_loop_length_command_updates_only_its_channel():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.LOOP_LENGTH,
            channel_id="channel-2",
            value="length 3+3/16",
        )
        notification = wait_for_notification(runtime, "command_applied")

        assert notification.message == "Loop length set to 3600 ticks"
        snapshot = runtime.get_snapshot()
        assert tuple(channel.loop_length_ticks for channel in snapshot.channels) == (
            3840,
            3600,
            5760,
            6720,
        )
    finally:
        runtime.close()


def test_runtime_trim_command_truncates_wrapped_note_at_new_loop_boundary():
    session, _ = make_session()
    session.set_loop_length(0, 3840)
    session.tape(0).insert(IntervalInsert(3800, 100, 60, 90, 1))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.TRIM_TAPE,
            channel_id="channel-1",
            value="trim 1/8",
        )
        notification = wait_for_notification(runtime, "command_applied")

        assert notification.message == "Loop trimmed to 3360 ticks"
        assert session.tape(0).length_ticks == 3360
        interval, = session.tape(0).intervals()
        assert (interval.start, interval.duration) == (0, 60)
    finally:
        runtime.close()


@pytest.mark.parametrize("edge", ["start", "end", "both"])
def test_runtime_content_trim_targets_selected_channel(edge):
    session, _ = make_session()
    session.tape(1).insert(IntervalInsert(480, 120, 64, 83, 12))
    session.tape(1).insert(IntervalInsert(1440, 240, 67, 101, 13))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.start()
    try:
        parsed = parse_gui_command(
            f"trim {edge}", selected_channel_id="channel-2"
        )
        assert isinstance(parsed.kind, GuiIntentKind)
        assert parsed.channel_id == "channel-2"
        runtime.submit(
            _intent_kind(parsed.kind),
            channel_id=parsed.channel_id,
            value=parsed.value,
        )
        notification = wait_for_notification(runtime, "command_applied")

        assert notification.message.startswith("Loop trimmed to ")
        if edge == "start":
            assert session.tape(1).length_ticks == 4320
            assert [item.start for item in session.tape(1).intervals()] == [0, 960]
        elif edge == "end":
            assert session.tape(1).length_ticks == 1680
            assert [item.start for item in session.tape(1).intervals()] == [480, 1440]
        else:
            assert session.tape(1).length_ticks == 1200
            assert [item.start for item in session.tape(1).intervals()] == [0, 960]
        assert session.tape(0).length_ticks == 3840
        assert session.tape(0).intervals() == ()
    finally:
        runtime.close()


def test_runtime_extend_start_moves_material_and_reports_new_extent():
    session, _ = make_session()
    session.tape(0).insert(IntervalInsert(10, 20, 60, 90, 1))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.EXTEND_TAPE,
            channel_id="channel-1",
            value="extend 1/8 start",
        )
        notification = wait_for_notification(runtime, "command_applied")

        assert notification.message == "Loop extended to 4320 ticks"
        interval, = session.tape(0).intervals()
        assert (interval.start, interval.duration) == (490, 20)
    finally:
        runtime.close()


def test_runtime_absolute_extend_and_trim_set_the_requested_loop_length():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.EXTEND_TAPE,
            channel_id="channel-1",
            value="extend =8",
        )
        notification = wait_for_notification(runtime, "command_applied")
        assert notification.message == "Loop length set to 7680 ticks"

        runtime.submit(
            GuiIntentKind.TRIM_TAPE,
            channel_id="channel-1",
            value="trim =4",
        )
        notification = wait_for_notification(runtime, "command_applied")
        assert notification.message == "Loop length set to 3840 ticks"
    finally:
        runtime.close()


def test_runtime_rejects_absolute_trim_that_requires_extension():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.TRIM_TAPE,
            channel_id="channel-1",
            value="trim =5",
        )
        notification = wait_for_notification(runtime, "command_rejected")

        assert "use extend instead" in notification.message
        assert session.tape(0).length_ticks == 3840
    finally:
        runtime.close()


def test_runtime_trim_note_count_then_retain_absolute_start_count():
    session, _ = make_session()
    session.tape(0).insert(IntervalInsert(480, 100, 60, 90, 1))
    session.tape(0).insert(IntervalInsert(960, 100, 62, 90, 2))
    session.tape(0).insert(IntervalInsert(1920, 100, 64, 90, 3))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.TRIM_TAPE,
            channel_id="channel-1",
            value="trim 1n",
        )
        notification = wait_for_notification(runtime, "command_applied")
        assert notification.message == "Loop trimmed to 1920 ticks"
        assert [item.start for item in session.tape(0).intervals()] == [480, 960]

        runtime.submit(
            GuiIntentKind.TRIM_TAPE,
            channel_id="channel-1",
            value="trim =1n start discard",
        )
        notification = wait_for_notification(runtime, "command_applied")
        assert notification.message == "Loop retains up to 1 note; length is 960 ticks"
        remaining, = session.tape(0).intervals()
        assert (remaining.start, remaining.pitch) == (0, 62)
    finally:
        runtime.close()


def test_bpm_command_preserves_loops_and_changes_subsequent_playback_rate():
    now = [0]
    session, sinks = make_session()
    session.tape(0).insert(IntervalInsert(720, 120, 60, 90, 1))
    session.tape(1).insert(IntervalInsert(720, 120, 62, 90, 2))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    before = tuple(tape.snapshot() for tape in session.tapes)
    phases = tuple(scheduler.phase_origin_tick for scheduler in session.schedulers)
    runtime._commands.put_nowait(GuiIntent(1, 0, GuiIntentKind.TRANSPORT, value=True))
    runtime._commands.put_nowait(
        GuiIntent(2, 250_000_000, GuiIntentKind.TRANSPORT, value=False)
    )
    runtime._commands.put_nowait(
        GuiIntent(3, 300_000_000, GuiIntentKind.BPM_CHANGE, value="bpm 60")
    )
    runtime._commands.put_nowait(
        GuiIntent(4, 400_000_000, GuiIntentKind.TRANSPORT, value=True)
    )
    now[0] = 650_000_000
    runtime._process_pending()

    snapshot = runtime.get_snapshot()
    assert snapshot.transport.tempo_bpm == 60
    assert session.current_tick == 720
    assert tuple(tape.snapshot() for tape in session.tapes) == before
    assert tuple(scheduler.phase_origin_tick for scheduler in session.schedulers) == phases
    assert mido.Message("note_on", channel=0, note=60, velocity=90) in sinks[0].messages
    assert mido.Message("note_on", channel=1, note=62, velocity=90) in sinks[1].messages
    assert any(
        notice.request_id == 3 and notice.message == "Tempo set to 60 BPM"
        for notice in runtime.drain_notifications()
    )
    runtime.close()

@pytest.mark.parametrize("state", ["RECORDING", "WAITING_STOP"])
def test_bpm_command_rejects_active_recording(state):
    session, _ = make_session()
    if state == "RECORDING":
        session.set_recording_armed(True)
    else:
        session.configure_recording_sync(stop_mode=RecordingStopMode.NEXT_BEAT)
        session.toggle_transport()
        session.set_recording_armed(True)
        session.advance(10)
        session.request_recording_stop()
        session.toggle_transport()
    assert session.recording_state.name == state
    assert not session.transport_running
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime._commands.put_nowait(
        GuiIntent(1, 0, GuiIntentKind.BPM_CHANGE, value="tempo 60")
    )
    runtime._process_pending()
    (notification,) = runtime.drain_notifications()
    assert notification.kind == "command_rejected"
    assert "Cannot change BPM" in notification.message
    assert runtime.get_snapshot().transport.tempo_bpm == 120
    assert session.bpm == 120
    runtime.close()


def test_bpm_change_while_running_preserves_notes_and_playhead():
    now = [0]
    session, sinks = make_session()
    tape = session.tape(0)
    tape.insert(IntervalInsert(0, 1440, 60, 90, 1))
    before = tape.snapshot()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime._commands.put_nowait(GuiIntent(1, 0, GuiIntentKind.TRANSPORT, value=True))
    runtime._commands.put_nowait(GuiIntent(2, 250_000_000, GuiIntentKind.BPM_CHANGE, value="bpm 60"))
    now[0] = 750_000_000
    runtime._process_pending()
    assert session.current_tick == 960
    assert session.bpm == 60
    assert [(m.type, m.note) for m in sinks[0].messages if m.type in ("note_on", "note_off")] == [("note_on", 60)]
    assert tape.snapshot() == before
    now[0] = 1_250_000_000
    runtime._process_pending()
    assert [(m.type, m.note) for m in sinks[0].messages if m.type in ("note_on", "note_off")] == [("note_on", 60), ("note_off", 60)]
    runtime.close()


@pytest.mark.parametrize(("target", "midpoint"), [(180, 150), (60, 90)])
@pytest.mark.parametrize("running", [False, True])
def test_bpm_transition_steps_in_wall_time(target, midpoint, running):
    now = [0]
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    if running:
        runtime._commands.put_nowait(GuiIntent(1, 0, GuiIntentKind.TRANSPORT, value=True))
    runtime._commands.put_nowait(GuiIntent(2, 0, GuiIntentKind.BPM_CHANGE, value=f"bpm {target} 2"))
    runtime._process_pending()
    assert session.bpm == 120
    now[0] = 1_000_000_000
    runtime._process_pending()
    assert session.bpm == midpoint
    now[0] = 2_000_000_000
    runtime._process_pending()
    assert session.bpm == target
    assert runtime._tempo_transition is None
    if not running:
        assert session.current_tick == 0
    runtime.close()


def test_new_bpm_command_replaces_running_transition():
    now = [0]
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime._commands.put_nowait(GuiIntent(1, 0, GuiIntentKind.BPM_CHANGE, value="bpm 180 2"))
    runtime._commands.put_nowait(GuiIntent(2, 1_000_000_000, GuiIntentKind.BPM_CHANGE, value="bpm 90 2"))
    now[0] = 1_000_000_000
    runtime._process_pending()
    assert session.bpm == 150
    now[0] = 2_000_000_000
    runtime._process_pending()
    assert session.bpm == 120
    runtime._commands.put_nowait(GuiIntent(3, 2_000_000_000, GuiIntentKind.BPM_CHANGE, value="bpm 80"))
    runtime._process_pending()
    now[0] = 4_000_000_000
    runtime._process_pending()
    assert session.bpm == 80
    runtime.close()


def test_transition_pauses_between_automatic_recording_boundaries():
    now = [0]
    session, _ = make_session()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        stop_mode=RecordingStopMode.AFTER_DURATION,
        stop_after_ticks=960,
    )
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime._commands.put_nowait(GuiIntent(1, 0, GuiIntentKind.TRANSPORT, value=True))
    runtime._commands.put_nowait(GuiIntent(2, 0, GuiIntentKind.RECORDING_ARM, value=True))
    runtime._commands.put_nowait(GuiIntent(3, 0, GuiIntentKind.BPM_CHANGE, value="bpm 180 4"))
    runtime._process_pending()
    assert session.recording_state.name == "WAITING_START"
    now[0] = 2_000_000_000
    runtime._process_pending()
    assert session.recording_state.name == "IDLE"
    assert session.bpm == pytest.approx(142.5)
    now[0] = 4_500_000_000
    runtime._process_pending()
    assert session.bpm == 180
    runtime.close()


def test_transition_pauses_for_recording_and_rejects_new_tempo():
    now = [0]
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime._commands.put_nowait(GuiIntent(1, 0, GuiIntentKind.TRANSPORT, value=True))
    runtime._commands.put_nowait(GuiIntent(2, 0, GuiIntentKind.BPM_CHANGE, value="bpm 180 4"))
    runtime._process_pending()
    now[0] = 1_000_000_000
    runtime._process_pending()
    assert session.bpm == 135
    runtime._commands.put_nowait(GuiIntent(3, now[0], GuiIntentKind.RECORDING_ARM, value=True))
    runtime._process_pending()
    now[0] = 2_000_000_000
    runtime._commands.put_nowait(GuiIntent(4, now[0], GuiIntentKind.BPM_CHANGE, value="bpm 60"))
    runtime._process_pending()
    assert session.bpm == 135
    assert any(n.request_id == 4 and n.kind == "command_rejected" for n in runtime.drain_notifications())
    now[0] = 3_000_000_000
    runtime._commands.put_nowait(GuiIntent(5, now[0], GuiIntentKind.RECORDING_ARM, value=False))
    runtime._process_pending()
    assert session.bpm == 135
    now[0] = 4_000_000_000
    runtime._process_pending()
    assert session.bpm == 150
    now[0] = 6_000_000_000
    runtime._process_pending()
    assert session.bpm == 180
    runtime.close()


def test_bpm_transition_preserves_continuous_midi_clock_while_stopped():
    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime._commands.put_nowait(GuiIntent(1, 0, GuiIntentKind.MIDI_OUTPUT, value="clock on"))
    runtime._commands.put_nowait(GuiIntent(2, 0, GuiIntentKind.BPM_CHANGE, value="bpm 60 2"))
    runtime._process_pending()
    for step in range(1, 201):
        now[0] = step * 10_000_000
        runtime._process_pending()
    assert session.bpm == 60
    assert 71 <= len(sinks[0].messages) <= 73
    assert all(message.type == "clock" for message in sinks[0].messages)
    runtime.close()


def test_gui_transition_keeps_playback_articulation_across_tempo_steps():
    now = [0]
    session, sinks = make_session()
    session.tape(0).insert(IntervalInsert(0, 480, 60, 90, 1))
    session.tape(0).insert(IntervalInsert(480, 480, 62, 90, 2))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    parsed = parse_gui_command("bpm 180 1", selected_channel_id="channel-1")
    assert parsed.kind is GuiIntentKind.BPM_CHANGE
    runtime._commands.put_nowait(GuiIntent(1, 0, GuiIntentKind.TRANSPORT, value=True))
    runtime._commands.put_nowait(
        GuiIntent(
            2, 0, _intent_kind(parsed.kind), parsed.channel_id, parsed.value
        )
    )
    runtime._process_pending()
    for step in range(1, 21):
        now[0] = step * 10_000_000
        runtime._process_pending()
    assert [(m.type, m.note) for m in sinks[0].messages if m.type in ("note_on", "note_off")] == [("note_on", 60)]
    for step in range(21, 41):
        now[0] = step * 10_000_000
        runtime._process_pending()
    assert [(m.type, m.note) for m in sinks[0].messages if m.type in ("note_on", "note_off")] == [
        ("note_on", 60), ("note_off", 60), ("note_on", 62),
    ]
    runtime.close()

def test_bpm_command_preserves_continuous_midi_clock_phase():
    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime._apply_intent(
        GuiIntent(1, 0, GuiIntentKind.MIDI_OUTPUT, value="clock on"), 0
    )
    runtime._commands.put_nowait(
        GuiIntent(2, 10_000_000, GuiIntentKind.BPM_CHANGE, value="bpm 60")
    )
    now[0] = 20_000_000
    runtime._process_pending()
    assert not sinks[0].messages
    now[0] = 31_666_666
    runtime._process_pending()
    assert not sinks[0].messages
    now[0] = 31_666_667
    runtime._process_pending()
    assert sinks[0].messages == [mido.Message("clock")]
    assert runtime.get_snapshot().midi_clock_active
    runtime.close()

def test_bpm_command_updates_auto_clock_when_transport_resumes():
    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime._commands.put_nowait(
        GuiIntent(1, 0, GuiIntentKind.MIDI_OUTPUT, value="clock auto")
    )
    runtime._commands.put_nowait(
        GuiIntent(2, 0, GuiIntentKind.BPM_CHANGE, value="tempo 60")
    )
    runtime._commands.put_nowait(
        GuiIntent(3, 0, GuiIntentKind.TRANSPORT, value=True)
    )
    runtime._process_pending()
    now[0] = 41_666_666
    runtime._process_pending()
    assert not sinks[0].messages
    now[0] = 41_666_667
    runtime._process_pending()
    assert sinks[0].messages == [mido.Message("clock")]
    runtime.close()

def test_gui_routes_bpm_and_tempo_commands(monkeypatch):
    session, _ = make_session()
    real_runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    snapshot = real_runtime.get_snapshot()
    submitted = []

    class FakeRuntime:
        lifecycle = "running"
        shutdown_timeout = 1.0

        def start(self):
            pass

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            return ()

        def submit(self, kind, **kwargs):
            submitted.append((kind, kwargs))
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"
            return len(submitted)

        def close(self, timeout=None):
            pass

    def command_events(text):
        return (
            *(SimpleNamespace(type=1, key=0, unicode=char) for char in text),
            SimpleNamespace(type=1, key=13),
        )

    events = iter((
        (SimpleNamespace(type=1, key=27), *command_events("bpm 120.5")),
        command_events("te 60"),
        command_events("t 60"),
        (*(SimpleNamespace(type=1, key=0, unicode=char) for char in "bpm 30"),
         SimpleNamespace(type=1, key=27)),
        (SimpleNamespace(type=1, key=27),),
        (SimpleNamespace(type=2),),
    ))
    displayed = []
    fake_pygame = SimpleNamespace(
        QUIT=2, VIDEORESIZE=3, KEYDOWN=1, K_ESCAPE=27, K_q=113,
        K_r=114, K_SPACE=32, K_TAB=9, K_RETURN=13, K_KP_ENTER=271,
        K_BACKSPACE=8, K_DELETE=127, K_d=100, K_UP=273, K_DOWN=274,
        K_LEFT=276, K_RIGHT=275, K_PAGEUP=280, K_PAGEDOWN=281,
        RESIZABLE=1, init=lambda: None, quit=lambda: None,
        display=SimpleNamespace(
            set_mode=lambda *args: object(), set_caption=lambda text: None,
            flip=lambda: None,
        ),
        font=SimpleNamespace(SysFont=lambda *args, **kwargs: object()),
        time=SimpleNamespace(Clock=lambda: SimpleNamespace(tick=lambda fps: None)),
        event=SimpleNamespace(get=lambda: next(events, ())),
    )
    monkeypatch.setitem(sys.modules, "pygame", fake_pygame)
    monkeypatch.setattr(pygame_gui, "_draw_ui", lambda *args: displayed.append((args[6], args[7])))
    pygame_gui.run_gui(FakeRuntime())  # pyright: ignore[reportArgumentType]
    bpm_commands = [
        kwargs["value"] for kind, kwargs in submitted if kind is GuiIntentKind.BPM_CHANGE
    ]
    assert bpm_commands == [120.5, 60.0]
    assert displayed[:5] == [(True, "")] * 4 + [(False, "")]
    real_runtime.close()

def test_gui_backspace_deletes_characters_or_shift_deletes_tokens(monkeypatch):
    session, _ = make_session()
    real_runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    snapshot = real_runtime.get_snapshot()
    submitted = []
    notifications = []

    class FakeRuntime:
        lifecycle = "running"
        shutdown_timeout = 1.0

        def start(self):
            pass

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            result = tuple(notifications)
            notifications.clear()
            return result

        def submit(self, kind, **kwargs):
            submitted.append((kind, kwargs))
            request_id = len(submitted)
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"
            else:
                notifications.append(GuiNotification(request_id, "command_applied", "Applied"))
            return request_id

        def close(self, timeout=None):
            pass

    def key(code, text="", mod=0):
        return SimpleNamespace(type=1, key=code, unicode=text, mod=mod)

    def text_events(text):
        return tuple(key(0, char) for char in text)

    events = iter((
        (
            key(8),
            key(117, "u"),
            key(117, "U", mod=1),
            key(27),
            *text_events("bpm 120"),
            key(13),
        ),
        (key(273), key(8)),
        (key(8, mod=1),),
        (*text_events("60"), key(13)),
        (*text_events("midi label Soft Pad  "), key(8)),
        (key(8, mod=1),),
        (key(8, mod=1),),
        (key(8, mod=1), key(8, mod=1), key(8, mod=1), key(8)),
        (*text_events("p007:042"), key(8)),
        (key(8, mod=1),),
        (SimpleNamespace(type=2),),
    ))
    displayed = []
    fake_pygame = SimpleNamespace(
        QUIT=2, VIDEORESIZE=3, KEYDOWN=1, K_ESCAPE=27, K_q=113,
        K_r=114, K_SPACE=32, K_TAB=9, K_RETURN=13, K_KP_ENTER=271,
        K_BACKSPACE=8, K_BACKSLASH=92, KMOD_SHIFT=1, K_DELETE=127, K_d=100, K_UP=273, K_DOWN=274,
        K_LEFT=276, K_RIGHT=275, K_PAGEUP=280, K_PAGEDOWN=281,
        RESIZABLE=1, init=lambda: None, quit=lambda: None,
        display=SimpleNamespace(
            set_mode=lambda *args: object(), set_caption=lambda text: None,
            flip=lambda: None,
        ),
        font=SimpleNamespace(SysFont=lambda *args, **kwargs: object()),
        time=SimpleNamespace(Clock=lambda: SimpleNamespace(tick=lambda fps: None)),
        event=SimpleNamespace(get=lambda: next(events, ())),
    )
    monkeypatch.setitem(sys.modules, "pygame", fake_pygame)
    monkeypatch.setattr(pygame_gui, "_draw_ui", lambda *args: displayed.append(args[7]))
    pygame_gui.run_gui(FakeRuntime())  # pyright: ignore[reportArgumentType]

    assert displayed[1:10] == [
        "bpm 12", "bpm ", "", "midi label Soft Pad ", "midi label Soft ",
        "midi label ", "", "p007:04", "",
    ]
    assert [kind for kind, _ in submitted].count(GuiIntentKind.OVERWRITE_TOGGLE) == 1
    assert (
        GuiIntentKind.RECORD_MODE,
        {"channel_id": "channel-1", "value": "overdub"},
    ) in submitted
    assert (GuiIntentKind.COALESCE, {"value": True}) in submitted
    assert [
        kwargs["value"] for kind, kwargs in submitted if kind is GuiIntentKind.BPM_CHANGE
    ] == [120.0, 60.0]
    real_runtime.close()

def test_gui_escape_exits_command_mode_with_ready_status(monkeypatch):
    session, _ = make_session()
    real_runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    snapshot = real_runtime.get_snapshot()
    submitted = []

    class FakeRuntime:
        lifecycle = "running"
        shutdown_timeout = 1.0

        def start(self):
            pass

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            return ()

        def submit(self, kind, **kwargs):
            submitted.append(kind)
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"
            return len(submitted)

        def close(self, timeout=None):
            pass

    def key(code, text=""):
        return SimpleNamespace(type=1, key=code, unicode=text)

    events = iter((
        (key(27),),
        (key(27),),
        (SimpleNamespace(type=2),),
    ))
    displayed = []
    fake_pygame = SimpleNamespace(
        QUIT=2, VIDEORESIZE=3, KEYDOWN=1, K_ESCAPE=27, K_q=113,
        K_r=114, K_SPACE=32, K_TAB=9, K_RETURN=13, K_KP_ENTER=271,
        K_BACKSPACE=8, K_DELETE=127, K_d=100, K_UP=273, K_DOWN=274,
        K_LEFT=276, K_RIGHT=275, K_PAGEUP=280, K_PAGEDOWN=281,
        K_PLUS=43, K_KP_PLUS=270, K_EQUALS=61, K_MINUS=45, K_KP_MINUS=269,
        RESIZABLE=1, init=lambda: None, quit=lambda: None,
        display=SimpleNamespace(
            set_mode=lambda *args: object(), set_caption=lambda text: None,
            flip=lambda: None,
        ),
        font=SimpleNamespace(SysFont=lambda *args, **kwargs: object()),
        time=SimpleNamespace(Clock=lambda: SimpleNamespace(tick=lambda fps: None)),
        event=SimpleNamespace(get=lambda: next(events, ())),
    )
    monkeypatch.setitem(sys.modules, "pygame", fake_pygame)
    monkeypatch.setattr(
        pygame_gui,
        "_draw_ui",
        lambda *args: displayed.append((args[6], args[7], args[8])),
    )

    pygame_gui.run_gui(FakeRuntime())  # pyright: ignore[reportArgumentType]

    assert displayed == [
        (True, "", "Ready"),
        (False, "", "Ready"),
        (False, "", "Ready"),
    ]
    real_runtime.close()


def test_plugin_function_keys_ignore_command_mode_and_key_repeat(monkeypatch):
    session, _ = make_session()
    real_runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    real_runtime.plugin_host.apply_configuration(
        (PluginConfiguration("DIAGNOSTIC", True),),
        (PluginBinding("F1", "DIAGNOSTIC", "toggle_enabled"),),
    )
    submitted = []

    class FakeRuntime:
        lifecycle = "running"
        shutdown_timeout = 1.0

        def start(self):
            pass

        def get_snapshot(self):
            return real_runtime._make_snapshot(0)

        def drain_notifications(self):
            return ()

        def submit(self, kind, **kwargs):
            submitted.append((kind, kwargs))
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"
            else:
                real_runtime._apply_intent(
                    GuiIntent(len(submitted), 0, kind, **kwargs), 0
                )
            return len(submitted)

        def close(self, timeout=None):
            pass

    def key(code, text="", *, repeat=False):
        return SimpleNamespace(type=1, key=code, unicode=text, repeat=repeat)

    events = iter(
        (
            (key(282),),
            (key(27),),
            (key(282),),
            (key(27),),
            (key(282),),
            (key(282, repeat=True),),
            (SimpleNamespace(type=2),),
        )
    )
    fake_pygame = SimpleNamespace(
        QUIT=2, VIDEORESIZE=3, KEYDOWN=1, K_ESCAPE=27, K_q=113,
        K_r=114, K_SPACE=32, K_TAB=9, K_RETURN=13, K_KP_ENTER=271,
        K_BACKSPACE=8, K_DELETE=127, K_d=100, K_UP=273, K_DOWN=274,
        K_LEFT=276, K_RIGHT=275, K_PAGEUP=280, K_PAGEDOWN=281,
        K_PLUS=43, K_KP_PLUS=270, K_EQUALS=61, K_MINUS=45, K_KP_MINUS=269,
        K_F1=282,
        RESIZABLE=1, init=lambda: None, quit=lambda: None,
        display=SimpleNamespace(
            set_mode=lambda *args: object(), set_caption=lambda text: None,
            flip=lambda: None,
        ),
        font=SimpleNamespace(SysFont=lambda *args, **kwargs: object()),
        time=SimpleNamespace(Clock=lambda: SimpleNamespace(tick=lambda fps: None)),
        event=SimpleNamespace(get=lambda: next(events, ())),
    )
    monkeypatch.setitem(sys.modules, "pygame", fake_pygame)
    monkeypatch.setattr(pygame_gui, "_draw_ui", lambda *args: None)

    try:
        pygame_gui.run_gui(FakeRuntime())  # pyright: ignore[reportArgumentType]
    finally:
        real_runtime.close()

    actions = [item for item in submitted if item[0] is GuiIntentKind.PLUGIN_ACTION]
    assert len(actions) == 2
    assert all(
        kwargs == {"channel_id": "DIAGNOSTIC", "value": "toggle_enabled"}
        for _, kwargs in actions
    )
    assert submitted[-1][0] is GuiIntentKind.SHUTDOWN


def test_gui_channel_navigation_keys_work_in_and_out_of_command_mode(monkeypatch):
    session, _ = make_session()
    real_runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    submitted = []

    class FakeRuntime:
        lifecycle = "running"
        shutdown_timeout = 1.0

        def start(self):
            pass

        def get_snapshot(self):
            return real_runtime._make_snapshot(0)

        def drain_notifications(self):
            return ()

        def submit(self, kind, **kwargs):
            submitted.append(kind)
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"
            else:
                real_runtime._apply_intent(
                    GuiIntent(len(submitted), 0, kind, **kwargs), 0
                )
            return len(submitted)

        def close(self, timeout=None):
            real_runtime.close()

    def key(code):
        return SimpleNamespace(type=1, key=code, unicode="")

    events = iter(
        [
            (key(9),),
            (key(281),),
            (key(280),),
            (key(27),),
            (key(281),),
            (key(280),),
            (key(27),),
            (SimpleNamespace(type=2),),
        ]
    )
    displayed = []
    fake_pygame = SimpleNamespace(
        QUIT=2, VIDEORESIZE=3, KEYDOWN=1, K_ESCAPE=27, K_q=113,
        K_r=114, K_SPACE=32, K_TAB=9, K_RETURN=13, K_KP_ENTER=271,
        K_BACKSPACE=8, K_DELETE=127, K_d=100, K_UP=273, K_DOWN=274,
        K_LEFT=276, K_RIGHT=275, K_PAGEUP=280, K_PAGEDOWN=281,
        K_PLUS=43, K_KP_PLUS=270, K_EQUALS=61, K_MINUS=45, K_KP_MINUS=269,
        RESIZABLE=1, init=lambda: None, quit=lambda: None,
        display=SimpleNamespace(
            set_mode=lambda *args: object(), set_caption=lambda text: None,
            flip=lambda: None,
        ),
        font=SimpleNamespace(SysFont=lambda *args, **kwargs: object()),
        time=SimpleNamespace(Clock=lambda: SimpleNamespace(tick=lambda fps: None)),
        event=SimpleNamespace(get=lambda: next(events, ())),
    )
    monkeypatch.setitem(sys.modules, "pygame", fake_pygame)
    monkeypatch.setattr(
        pygame_gui,
        "_draw_ui",
        lambda *args: displayed.append(
            (
                args[6],
                args[3].selected_channel_id,
                pygame_gui._footer_lines(
                    args[3], args[4], args[6], args[7], args[8]
                )[1],
            )
        ),
    )

    pygame_gui.run_gui(FakeRuntime())  # pyright: ignore[reportArgumentType]

    assert submitted == [
        GuiIntentKind.SELECT_NEXT_CHANNEL,
        GuiIntentKind.SELECT_NEXT_CHANNEL,
        GuiIntentKind.SELECT_PREVIOUS_CHANNEL,
        GuiIntentKind.SELECT_NEXT_CHANNEL,
        GuiIntentKind.SELECT_PREVIOUS_CHANNEL,
        GuiIntentKind.SHUTDOWN,
    ]
    assert [frame for frame in displayed if frame[0]] == [
        (True, "channel-2", "CHAN 2> "),
        (True, "channel-2", "CHAN 2> "),
        (True, "channel-3", "CHAN 3> "),
    ]

def test_gui_quit_completion_only_submits_in_command_mode(monkeypatch):
    session, _ = make_session()
    real_runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    snapshot = real_runtime.get_snapshot()
    submitted = []

    class FakeRuntime:
        lifecycle = "running"
        shutdown_timeout = 1.0

        def start(self):
            pass

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            return ()

        def submit(self, kind, **kwargs):
            submitted.append(kind)
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"
            return len(submitted)

        def close(self, timeout=None):
            pass

    def key(code, text=""):
        return SimpleNamespace(type=1, key=code, unicode=text)

    events = iter((
        (key(27), key(113, "q"), key(0, "u"), key(9)),
        (key(13),),
        (SimpleNamespace(type=2),),
    ))
    displayed = []
    fake_pygame = SimpleNamespace(
        QUIT=2, VIDEORESIZE=3, KEYDOWN=1, K_ESCAPE=27, K_q=113,
        K_r=114, K_SPACE=32, K_TAB=9, K_RETURN=13, K_KP_ENTER=271,
        K_BACKSPACE=8, K_BACKSLASH=92, K_DELETE=127, K_u=117, K_d=100, K_m=109, K_p=112, K_c=99, K_UP=273, K_DOWN=274,
        K_LEFT=276, K_RIGHT=275, K_PAGEUP=280, K_PAGEDOWN=281,
        K_PLUS=43, K_KP_PLUS=270, K_EQUALS=61, K_MINUS=45, K_KP_MINUS=269,
        RESIZABLE=1, init=lambda: None, quit=lambda: None,
        display=SimpleNamespace(
            set_mode=lambda *args: object(), set_caption=lambda text: None,
            flip=lambda: None,
        ),
        font=SimpleNamespace(SysFont=lambda *args, **kwargs: object()),
        time=SimpleNamespace(Clock=lambda: SimpleNamespace(tick=lambda fps: None)),
        event=SimpleNamespace(get=lambda: next(events, ())),
    )
    monkeypatch.setitem(sys.modules, "pygame", fake_pygame)
    monkeypatch.setattr(pygame_gui, "_draw_ui", lambda *args: displayed.append((args[6], args[7])))
    pygame_gui.run_gui(FakeRuntime())  # pyright: ignore[reportArgumentType]

    assert displayed == [(True, "qu"), (False, "")]
    assert submitted == [GuiIntentKind.SHUTDOWN]
    real_runtime.close()

def test_gui_completion_preview_commit_cancel_and_submit(monkeypatch):
    session, _ = make_session()
    real_runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    snapshot = real_runtime.get_snapshot()
    submitted = []
    notifications = []

    class FakeRuntime:
        lifecycle = "running"
        shutdown_timeout = 1.0

        def start(self):
            pass

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            result = tuple(notifications)
            notifications.clear()
            return result

        def submit(self, kind, **kwargs):
            submitted.append((kind, kwargs))
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"
            else:
                notifications.append(GuiNotification(len(submitted), "command_applied", "Applied"))
            return len(submitted)

        def close(self, timeout=None):
            pass

    def key(code, text="", mod=0):
        return SimpleNamespace(type=1, key=code, unicode=text, mod=mod)

    def text_events(text):
        return tuple(key(0, char) for char in text)

    events = iter((
        (key(27), key(9)),
        (*text_events("mi"), key(9)),
        (key(275), *text_events("l"), key(9)),
        (key(275), *text_events("cl"), key(9)),
        (key(276),),
        (key(9), key(13)),
        (*text_events("stop g"), key(9), key(13)),
        (*text_events("sta"), key(9), key(13)),
        (*text_events("midi out 3 "), key(9)),
        (key(9),),
        (key(276),),
        (key(9), key(13)),
        (key(273), key(9)),
        (key(8, mod=1),),
        (*text_events("mi"), key(9)),
        (*text_events("x"),),
        (SimpleNamespace(type=2),),
    ))
    displayed = []
    fake_pygame = SimpleNamespace(
        QUIT=2, VIDEORESIZE=3, KEYDOWN=1, K_ESCAPE=27, K_q=113,
        K_r=114, K_SPACE=32, K_TAB=9, K_RETURN=13, K_KP_ENTER=271,
        K_BACKSPACE=8, KMOD_SHIFT=1, K_DELETE=127, K_d=100, K_UP=273, K_DOWN=274,
        K_LEFT=276, K_RIGHT=275, K_PAGEUP=280, K_PAGEDOWN=281,
        RESIZABLE=1, init=lambda: None, quit=lambda: None,
        display=SimpleNamespace(
            set_mode=lambda *args: object(), set_caption=lambda text: None,
            flip=lambda: None,
        ),
        font=SimpleNamespace(SysFont=lambda *args, **kwargs: object()),
        time=SimpleNamespace(Clock=lambda: SimpleNamespace(tick=lambda fps: None)),
        event=SimpleNamespace(get=lambda: next(events, ())),
    )
    monkeypatch.setitem(sys.modules, "pygame", fake_pygame)
    monkeypatch.setattr(pygame_gui.mido, "get_output_names", lambda: ["First Device", "Second Device"])
    monkeypatch.setattr(pygame_gui, "_draw_ui", lambda *args: displayed.append((args[7], args[10])))
    pygame_gui.run_gui(FakeRuntime())  # pyright: ignore[reportArgumentType]

    assert displayed[:6] == [
        ("", None),
        ("mi", "midi"),
        ("midi l", "midi label"),
        ("midi label cl", "midi label clear"),
        ("midi label cl", None),
        ("", None),
    ]
    assert displayed[8:12] == [
        ("midi out 3 ", "midi out 3 First Device"),
        ("midi out 3 ", "midi out 3 Second Device"),
        ("midi out 3 ", None),
        ("", None),
    ]
    assert displayed[12:16] == [
        ("midi out 3 First Device", "midi out 3 First Device"),
        ("midi out 3 First ", None),
        ("midi out 3 First mi", "midi out 3 First Device"),
        ("midi out 3 First Device x", None),
    ]
    assert [kind for kind, _ in submitted] == [
        GuiIntentKind.MIDI_CONFIG,
        GuiIntentKind.RECORDING_SYNC,
        GuiIntentKind.MIDI_CONFIG,
        GuiIntentKind.SHUTDOWN,
    ]
    assert submitted[0][1]["value"].value == ""
    assert submitted[2][1]["value"].value == "First Device"
    real_runtime.close()

def test_runtime_displays_error_when_clearing_loop_reset_reference():
    session, _ = make_session()
    session.configure_recording_sync(reference_channel=0)
    session.configure_reset(ResetMode.LOOP)
    runtime = FourChannelGuiRuntime(session)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.CLEAR_TAPE,
            channel_id="channel-1",
        )
        notification = wait_for_notification(runtime, "reset_disabled")

        assert notification.severity == "error"
        assert session.reset_mode is ResetMode.OFF
        assert runtime.get_snapshot().reset_mode == ResetMode.OFF.name
    finally:
        runtime.close()

def test_bank_program_sends_cc0_then_program_change_without_cc32():
    session, sinks = make_session()
    session.select_channel(2)
    session.change_bank_program(7, 42)

    messages = sinks[2].messages
    assert [
        (
            getattr(message, "type"),
            getattr(message, "channel"),
            getattr(message, "control", None),
        )
        for message in messages
    ] == [
        ("control_change", 2, 0),
        ("program_change", 2, None),
    ]
    assert [getattr(message, "value", None) for message in messages] == [7, None]
    assert [getattr(message, "program", None) for message in messages] == [None, 42]
    assert session.bank_msbs[2] == 7
    assert session.programs[2] == 42
    session.close()

def test_bank_program_intent_is_acknowledged_and_program_only_retains_bank():
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.BANK_PROGRAM,
            channel_id="channel-1",
            value=42,
            bank_msb=7,
        )
        wait_for_notification(runtime, "command_applied")
        runtime.submit(
            GuiIntentKind.PROGRAM,
            channel_id="channel-1",
            value=43,
        )
        wait_for_notification(runtime, "command_applied")

        assert [
            getattr(message, "type") for message in sinks[0].messages
        ] == ["control_change", "program_change", "program_change"]
        assert [getattr(message, "control", None) for message in sinks[0].messages] == [
            0,
            None,
            None,
        ]
        snapshot = runtime.get_snapshot().channels[0]
        assert snapshot.bank_msb == 7
        assert snapshot.program == 43
    finally:
        runtime.close()

def test_program_intent_rejects_unrouted_output_instead_of_claiming_success():
    sink = CollectingMidiSink()
    routes = (
        MidiRoute("NO OUT", 0, sink),
        MidiRoute("NO OUT", 1, CollectingMidiSink()),
        MidiRoute("NO OUT", 2, CollectingMidiSink()),
        MidiRoute("NO OUT", 3, CollectingMidiSink()),
    )
    session = FourChannelSession((3840, 4800, 5760, 6720), 120, routes)
    runtime = FourChannelGuiRuntime(session)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.PROGRAM,
            channel_id="channel-1",
            value=42,
        )
        notification = wait_for_notification(runtime, "command_rejected")
        assert notification.message == "selected channel has no MIDI output route"
        assert session.programs[0] == 0
        assert not sink.messages
    finally:
        runtime.close()

class BlockingSink(CollectingMidiSink):
    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def send(self, message: mido.Message) -> None:
        if getattr(message, "type") == "program_change":
            self.entered.set()
            self.release.wait(1)
        super().send(message)

def test_full_command_queue_rejects_instead_of_dropping():
    sink = BlockingSink()
    other_sinks = (
        CollectingMidiSink(),
        CollectingMidiSink(),
        CollectingMidiSink(),
    )
    routes = (
        MidiRoute("OUT1", 0, sink, 0),
        MidiRoute("OUT2", 1, other_sinks[0], 1),
        MidiRoute("OUT3", 2, other_sinks[1], 2),
        MidiRoute("OUT4", 3, other_sinks[2], 3),
    )
    session = FourChannelSession((3840, 3840, 3840, 3840), 120, routes)
    runtime = FourChannelGuiRuntime(session, command_capacity=1)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.PROGRAM,
            channel_id="channel-1",
            value=12,
        )
        assert sink.entered.wait(1)
        runtime.submit(
            GuiIntentKind.PROGRAM,
            channel_id="channel-1",
            value=13,
        )
        with pytest.raises(GuiCommandQueueFull, match="was not accepted"):
            runtime.submit(
                GuiIntentKind.PROGRAM,
                channel_id="channel-1",
                value=14,
            )
    finally:
        sink.release.set()
        runtime.close()

def test_notification_overflow_remains_visible_in_latest_snapshot():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, notification_capacity=1)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.SELECT_CHANNEL,
            channel_id="channel-2",
        )
        runtime.submit(
            GuiIntentKind.SELECT_CHANNEL,
            channel_id="channel-3",
        )
        deadline = time.monotonic() + 1
        while (
            runtime.get_snapshot().notification_overflow_count == 0
            and time.monotonic() < deadline
        ):
            time.sleep(0.005)
        assert runtime.get_snapshot().notification_overflow_count == 1
    finally:
        runtime.close()

def test_midi_input_queue_overflow_terminates_host_and_is_visible():
    session, _ = make_session()
    runtime = FourChannelGuiRuntime(session, input_capacity=1)
    runtime.enqueue_midi_message(
            mido.Message("note_on", channel=0, note=60, velocity=90)
    )
    runtime.enqueue_midi_message(
            mido.Message("note_off", channel=0, note=60, velocity=0)
    )
    runtime.start()
    try:
        deadline = time.monotonic() + 1
        while runtime.lifecycle != "failed" and time.monotonic() < deadline:
            time.sleep(0.002)
        snapshot = runtime.get_snapshot()
        assert snapshot.lifecycle == "failed"
        assert snapshot.midi_input_overflow_count == 1
        assert "queue overflow" in (snapshot.terminal_message or "")
    finally:
        runtime.close()

def test_shutdown_panics_and_closes_each_unique_sink():
    class ClosingSink(CollectingMidiSink):
        def __init__(self):
            super().__init__()
            self.closed = False

        def close(self):
            self.closed = True

    sink = ClosingSink()
    routes = (
        MidiRoute("R0", 0, sink, 0),
        MidiRoute("R1", 1, sink, 1),
        MidiRoute("R2", 2, sink, 2),
        MidiRoute("R3", 3, sink, 3),
    )
    session = FourChannelSession((3840, 3840, 3840, 3840), 120, routes)
    runtime = FourChannelGuiRuntime(session, output_sinks=(sink, sink))
    runtime.start()
    runtime.close()

    panic_messages = [
        message
        for message in sink.messages
        if getattr(message, "type") == "control_change"
        and getattr(message, "control") == 123
    ]
    assert len(panic_messages) == 4
    assert sink.closed
    assert runtime.get_snapshot().lifecycle == "stopped"

def test_shutdown_cleanup_failure_is_reported_in_terminal_snapshot():
    class FailingCloseSink(CollectingMidiSink):
        def close(self):
            raise RuntimeError("port close failed")

    sink = FailingCloseSink()
    routes = tuple(
        MidiRoute(f"OUT{index + 1}", index, sink, index)
        for index in range(4)
    )
    session = FourChannelSession(
        (3840, 3840, 3840, 3840), 120, (routes[0], routes[1], routes[2], routes[3])
    )
    runtime = FourChannelGuiRuntime(session, output_sinks=(sink,))
    runtime.start()
    runtime.close()

    snapshot = runtime.get_snapshot()
    assert snapshot.lifecycle == "failed"
    assert "MIDI output close: port close failed" in (
        snapshot.terminal_message or ""
    )

def test_runtime_midi_output_defaults_off_and_routes_realtime_once_per_sink():
    sink = CollectingMidiSink()
    routes = (
        MidiRoute("OUT1", 0, sink, 0),
        MidiRoute("OUT2", 1, sink, 0),
        MidiRoute("OUT3", 2, sink, 0),
        MidiRoute("OUT4", 3, sink, 0),
    )
    session = FourChannelSession((3840, 4800, 5760, 6720), 120, routes)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)

    snapshot = runtime.get_snapshot()
    assert snapshot.midi_transport_mode == "OFF"
    assert snapshot.midi_clock_mode == "OFF"
    assert not snapshot.midi_transport_active
    assert not snapshot.midi_clock_active

    runtime._apply_intent(
        GuiIntent(1, 0, GuiIntentKind.MIDI_OUTPUT, value="trans on"), 0
    )
    assert sink.messages == [mido.Message("start")]
    assert runtime._make_snapshot(0).midi_transport_mode == "ON"
    assert runtime._make_snapshot(0).midi_transport_active

def test_runtime_auto_transport_emits_starts_for_recurring_resets():
    session, sinks = make_session()
    session.configure_reset(ResetMode.BEAT, interval_ticks=40)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)

    runtime._apply_intent(
        GuiIntent(1, 0, GuiIntentKind.TRANSPORT, value=True), 0
    )
    runtime._apply_intent(
        GuiIntent(2, 0, GuiIntentKind.MIDI_OUTPUT, value="transport auto"), 0
    )
    assert runtime._make_snapshot(0).midi_transport_start_pending

    runtime._advance_to(120)
    assert sinks[0].messages == [mido.Message("start")] * 3
    assert not runtime._make_snapshot(0).midi_transport_start_pending

    runtime._advance_to(121)
    runtime._apply_intent(GuiIntent(3, 0, GuiIntentKind.RESET), 121)
    assert sinks[0].messages == [mido.Message("start")] * 4

    runtime._apply_intent(
        GuiIntent(4, 0, GuiIntentKind.TRANSPORT, value=False), 121
    )
    assert sinks[0].messages[-1] == mido.Message("stop")

def test_runtime_auto_transport_does_not_start_for_a_stopped_reset():
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime._apply_intent(
        GuiIntent(1, 0, GuiIntentKind.MIDI_OUTPUT, value="transport auto"), 0
    )
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.RESET), 0)

    assert sinks[0].messages == [mido.Message("stop")]

def test_runtime_sends_due_clock_before_note_on_at_shared_ppqn_boundary():
    now = [0]
    session, sinks = make_session()
    session.tape(0).insert(IntervalInsert(40, 20, 60, 90, 1))
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])

    runtime._apply_intent(
        GuiIntent(1, 0, GuiIntentKind.TRANSPORT, value=True), 0
    )
    runtime._apply_intent(
        GuiIntent(2, 0, GuiIntentKind.MIDI_OUTPUT, value="clock on"), 0
    )
    now[0] = round(60_000_000_000 / (24 * session.bpm))
    runtime._process_pending()

    assert sinks[0].messages == [
        mido.Message("clock"),
        mido.Message("note_on", channel=0, note=60, velocity=90),
    ]

# MIDI-Assisted Transposition Tests


def test_midi_assisted_transpose_plus_direction_armed():
    from py_seq.recording_commands import TransposeCommand

    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime.start()
    try:
        # Arm positive transpose on channel 1
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="+"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        # Check pending state
        snapshot = runtime.get_snapshot()
        assert snapshot.channels[0].pending_transpose_direction == "+"
    finally:
        runtime.close()


def test_midi_assisted_transpose_minus_direction_armed():
    from py_seq.recording_commands import TransposeCommand

    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime.start()
    try:
        # Arm negative transpose on channel 1
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="-"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        # Check pending state
        snapshot = runtime.get_snapshot()
        assert snapshot.channels[0].pending_transpose_direction == "-"
    finally:
        runtime.close()


def test_midi_note_selection_with_plus_direction():
    from py_seq.recording_commands import TransposeCommand

    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime.start()
    try:
        # Arm positive transpose
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="+"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        # Submit MIDI NoteOn for E (pitch 64, note_class 4)
        runtime.enqueue_midi_message(mido.Message("note_on", note=64, velocity=90))
        now[0] += 10_000_000
        runtime._process_pending()

        # E should give offset +4
        assert session.transpose_offset(0) == 4
    finally:
        runtime.close()


def test_midi_note_selection_with_minus_direction():
    from py_seq.recording_commands import TransposeCommand

    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime.start()
    try:
        # Arm negative transpose
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="-"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        # Submit MIDI NoteOn for D (pitch 62, note_class 2)
        runtime.enqueue_midi_message(mido.Message("note_on", note=62, velocity=90))
        now[0] += 10_000_000
        runtime._process_pending()

        # D with - should give offset -2
        assert session.transpose_offset(0) == -2
    finally:
        runtime.close()


def test_midi_note_selection_c_resets_offset():
    from py_seq.recording_commands import TransposeCommand

    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime.start()
    try:
        # Set initial offset
        session.set_transpose_offset(0, 7)

        # Arm positive transpose
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="+"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        # Submit MIDI NoteOn for C (pitch 60, note_class 0)
        runtime.enqueue_midi_message(mido.Message("note_on", note=60, velocity=90))
        now[0] += 10_000_000
        runtime._process_pending()

        # C should reset offset to 0 regardless of direction
        assert session.transpose_offset(0) == 0
    finally:
        runtime.close()


def test_transpose_cancel_via_escape():
    from py_seq.recording_commands import TransposeCommand

    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime.start()
    try:
        # Arm positive transpose
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="+"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        # Verify pending
        snapshot = runtime.get_snapshot()
        assert snapshot.channels[0].pending_transpose_direction == "+"

        # Cancel transpose
        runtime.submit(GuiIntentKind.TRANSPOSE_CANCEL, channel_id="channel-1")
        now[0] += 10_000_000
        runtime._process_pending()

        # Verify no longer pending
        snapshot = runtime.get_snapshot()
        assert snapshot.channels[0].pending_transpose_direction is None
    finally:
        runtime.close()


def test_channel_change_cancels_pending_transpose():
    from py_seq.recording_commands import TransposeCommand

    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime.start()
    try:
        # Arm positive transpose on channel 1
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="+"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        # Verify pending
        snapshot = runtime.get_snapshot()
        assert snapshot.channels[0].pending_transpose_direction == "+"

        # Change to channel 2
        runtime.submit(GuiIntentKind.SELECT_CHANNEL, channel_id="channel-2")
        now[0] += 10_000_000
        runtime._process_pending()

        # Verify pending cancelled on channel 1
        snapshot = runtime.get_snapshot()
        assert snapshot.channels[0].pending_transpose_direction is None
    finally:
        runtime.close()


def test_direction_change_while_pending():
    from py_seq.recording_commands import TransposeCommand

    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime.start()
    try:
        # Arm positive transpose
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="+"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        # Verify pending
        snapshot = runtime.get_snapshot()
        assert snapshot.channels[0].pending_transpose_direction == "+"

        # Change to negative direction
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="-"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        # Verify direction changed
        snapshot = runtime.get_snapshot()
        assert snapshot.channels[0].pending_transpose_direction == "-"
    finally:
        runtime.close()


def test_midi_note_selection_b_with_negative_direction():
    from py_seq.recording_commands import TransposeCommand

    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime.start()
    try:
        # Arm negative transpose
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="-"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        # Submit MIDI NoteOn for B (pitch 71, note_class 11)
        runtime.enqueue_midi_message(mido.Message("note_on", note=71, velocity=90))
        now[0] += 10_000_000
        runtime._process_pending()

        # B with - should give offset -11
        assert session.transpose_offset(0) == -11
    finally:
        runtime.close()


def test_transpose_offset_visibility_while_pending():
    from py_seq.recording_commands import TransposeCommand

    now = [0]
    session, sinks = make_session()
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime.start()
    try:
        # Set initial offset
        session.set_transpose_offset(0, 5)

        # Arm positive transpose
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="+"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        # Verify offset is still visible while pending
        snapshot = runtime.get_snapshot()
        assert snapshot.channels[0].transpose_offset == 5
        assert snapshot.channels[0].pending_transpose_direction == "+"
    finally:
        runtime.close()


def test_midi_assisted_transpose_note_off_consumed(monkeypatch):
    from py_seq.recording_commands import TransposeCommand

    now = [0]
    session, _ = make_session()
    received = []
    original = session.process_midi_message

    def record(message, tick, **kwargs):
        received.append(message)
        original(message, tick, **kwargs)

    monkeypatch.setattr(session, "process_midi_message", record)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="+"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        runtime.enqueue_midi_message(mido.Message("note_on", note=64, velocity=90))
        now[0] += 10_000_000
        runtime._process_pending()
        assert session.transpose_offset(0) == 4

        runtime.enqueue_midi_message(mido.Message("note_off", note=64, velocity=0))
        now[0] += 10_000_000
        runtime._process_pending()

        assert received == []
    finally:
        runtime.close()


def test_note_off_passes_through_after_selection_completes(monkeypatch):
    from py_seq.recording_commands import TransposeCommand

    now = [0]
    session, _ = make_session()
    received = []
    original = session.process_midi_message

    def record(message, tick, **kwargs):
        received.append((message.type, message.note))
        original(message, tick, **kwargs)

    monkeypatch.setattr(session, "process_midi_message", record)
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: now[0])
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=TransposeCommand(offset=None, direction="-"),
        )
        now[0] += 10_000_000
        runtime._process_pending()

        # Selection NoteOn is left unreleased; a fresh strike of the same
        # pitch must pass through, and so must its NoteOff.
        runtime.enqueue_midi_message(mido.Message("note_on", note=62, velocity=90))
        now[0] += 10_000_000
        runtime._process_pending()
        assert session.transpose_offset(0) == -2

        runtime.enqueue_midi_message(mido.Message("note_on", note=62, velocity=90))
        runtime.enqueue_midi_message(mido.Message("note_off", note=62, velocity=0))
        now[0] += 10_000_000
        runtime._process_pending()

        assert received == [("note_on", 62), ("note_off", 62)]
    finally:
        runtime.close()


def test_numerical_transpose_zero_resets_offset_and_reports_status():
    from py_seq.recording_commands import parse_transpose_command

    session, _sinks = make_session()
    runtime = FourChannelGuiRuntime(session)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=parse_transpose_command("+3"),
        )
        applied = wait_for_notification(runtime, "command_applied")
        assert applied.message == "channel-1 transpose +3"
        assert session.transpose_offset(0) == 3

        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=parse_transpose_command("-0"),
        )
        applied = wait_for_notification(runtime, "command_applied")
        assert applied.message == "channel-1 transpose +0"
        assert session.transpose_offset(0) == 0
    finally:
        runtime.close()


def test_hotkey_transpose_arming_reports_pending_status():
    from py_seq.recording_commands import parse_transpose_command

    session, _sinks = make_session()
    runtime = FourChannelGuiRuntime(session)
    runtime.start()
    try:
        runtime.submit(
            GuiIntentKind.TRANSPOSE,
            channel_id="channel-1",
            value=parse_transpose_command("-"),
        )
        applied = wait_for_notification(runtime, "command_applied")
        assert applied.message == "Transpose -: play a note (Esc cancels)"
    finally:
        runtime.close()
