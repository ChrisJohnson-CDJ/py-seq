import mido
import pytest
from typing import Any, cast

from interval_resolver import RecordMode
from midi_output import CollectingMidiSink
from pre_processor.core import VoiceEvent, VoiceEventType
from py_seq.four_channel_session import (
    FourChannelSession,
    MidiRoute,
    RecordingStartMode,
    RecordingState,
    RecordingStopMode,
    ResetMode,
    TICKS_PER_BEAT,
)
from tape import IntervalInsert


def make_session(
    lengths: tuple[int, int, int, int] | None = None,
) -> tuple[
    FourChannelSession,
    tuple[CollectingMidiSink, CollectingMidiSink, CollectingMidiSink, CollectingMidiSink],
]:
    sinks = (
        CollectingMidiSink(),
        CollectingMidiSink(),
        CollectingMidiSink(),
        CollectingMidiSink(),
    )
    routes = (
        MidiRoute("PORT1", 0, sinks[0], 0),
        MidiRoute("PORT2", 1, sinks[1], 1),
        MidiRoute("PORT3", 2, sinks[2], 2),
        MidiRoute("PORT4", 3, sinks[3], 3),
    )
    session = FourChannelSession(
        lengths
        if lengths is not None
        else (
            16 * TICKS_PER_BEAT,
            16 * TICKS_PER_BEAT,
            16 * TICKS_PER_BEAT,
            16 * TICKS_PER_BEAT,
        ),
        120,
        routes,
    )
    return session, sinks


@pytest.mark.parametrize("start_mode", [
    RecordingStartMode.NEXT_BEAT,
    RecordingStartMode.NEXT_GESTURE,
    RecordingStartMode.NEXT_REFERENCE_LOOP_START,
    RecordingStartMode.MIDI_TRANSPORT,
])
@pytest.mark.parametrize("playing", [False, True])
def test_clear_triggers_starts_pending_recording(start_mode, playing):
    session, _ = make_session((0, 1000, 1000, 1000))
    session.configure_recording_sync(
        start_mode=start_mode, stop_mode=RecordingStopMode.AFTER_DURATION,
        stop_after_ticks=100, reference_channel=1,
    )
    session.configure_reset(ResetMode.BEAT, interval_beats=1)
    if playing:
        session.toggle_transport()
        session.advance(20)
    session.set_recording_armed(True)
    assert session.recording_state is RecordingState.WAITING_START
    origin = session.position_origin_tick
    session.clear_triggers()
    assert session.recording_state is RecordingState.RECORDING
    assert session.record_armed and session.recorder(0).record_armed
    assert session.start_mode is RecordingStartMode.IMMEDIATE
    assert session.stop_mode is RecordingStopMode.IMMEDIATE
    assert session.reset_mode is ResetMode.OFF
    assert session.position_origin_tick == origin
    assert session.transport_running is playing
    if not playing:
        session.toggle_transport()
    tick = session.current_tick
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), tick + 10)
    session.process_midi_message(mido.Message("note_off", note=60), tick + 20)
    session.advance(tick + 150)
    assert session.recording_state is RecordingState.RECORDING
    session.set_recording_armed(False)
    assert session.can_undo(0)
    session.undo(0)
    assert session.tape(0).length_ticks == 0
    session.close()


@pytest.mark.parametrize("cycle", [False, True])
def test_clear_triggers_cancels_pending_stop_and_keeps_recording(cycle):
    session, _ = make_session((1000, 1000, 1000, 1000))
    if cycle:
        session.configure_recording_sync(
            stop_mode=RecordingStopMode.NEXT_GESTURE, stop_gesture_cycle=True
        )
    else:
        session.configure_recording_sync(stop_mode=RecordingStopMode.NEXT_BEAT)
    session.configure_reset(ResetMode.BEAT, interval_beats=2)
    session.toggle_transport()
    session.set_recording_armed(True)
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 10)
    session.process_midi_message(mido.Message("note_off", note=60), 20)
    if not cycle:
        session.request_recording_stop()
    assert session.recording_state is RecordingState.WAITING_STOP
    session.clear_triggers()
    session.process_midi_message(mido.Message("note_on", note=62, velocity=90), 30)
    session.process_midi_message(mido.Message("note_off", note=62), 40)
    session.advance(2000)
    assert session.recording_state is RecordingState.RECORDING
    assert session.stop_mode is RecordingStopMode.IMMEDIATE
    assert session.reset_mode is ResetMode.OFF
    session.set_recording_armed(False)
    assert len(session.tape(0).intervals()) == 2
    session.undo(0)
    assert session.tape(0).intervals() == ()
    session.close()


def test_clear_triggers_while_idle_preserves_phase_and_loop():
    session, _ = make_session((100, 100, 100, 100))
    session.tape(0).insert(IntervalInsert(10, 10, 60, 90, 1))
    session.extend_loop(0, 10)
    session.shift_phase(0, 25)
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        stop_mode=RecordingStopMode.NEXT_GESTURE,
    )
    session.configure_reset(ResetMode.BEAT, interval_beats=1)
    before = session.tape(0).snapshot(), session.phase_origin_tick(0)
    session.clear_triggers()
    assert (session.tape(0).snapshot(), session.phase_origin_tick(0)) == before
    assert session.phase_offset_tick(0) == 25 and session.can_undo(0)
    assert session.start_mode is RecordingStartMode.IMMEDIATE
    assert session.stop_mode is RecordingStopMode.IMMEDIATE
    assert session.reset_mode is ResetMode.OFF


def test_clear_triggers_cancels_active_duration_stop_without_interrupting_recording():
    session, _ = make_session((1000, 1000, 1000, 1000))
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.AFTER_DURATION, stop_after_ticks=100,
        reference_channel=1,
    )
    session.configure_reset(ResetMode.LOOP)
    session.toggle_transport()
    session.set_recording_armed(True)
    session.advance(20)
    session.clear_triggers()
    session.advance(1200)
    assert session.current_tick == 1200
    assert session.position_origin_tick == 0
    assert session.recording_state is RecordingState.RECORDING
    assert session.stop_after_ticks is None
    assert session.reset_mode is ResetMode.OFF
    session.set_recording_armed(False)
    session.close()


def test_undo_is_independent_single_level_and_preserves_noops():
    session, _ = make_session((100, 100, 100, 100))
    for channel in (0, 1):
        session.tape(channel).insert(IntervalInsert(10, 10, 60 + channel, 90, 7))
        session.clear_tape(channel)
    assert session.can_undo(0) and session.can_undo(1)
    session.extend_loop(0, 20)
    session.extend_loop(0, 0)
    with pytest.raises(ValueError):
        session.trim_loop(0, 0)
    session.undo(0)
    assert session.tape(0).length_ticks == 100
    assert not session.tape(0).intervals()
    session.undo(0)
    assert not session.tape(0).intervals()
    session.undo(1)
    assert session.tape(1).intervals()[0].gesture_id == 7
    assert not session.can_undo(0) and not session.can_undo(1)


@pytest.mark.parametrize("operation", ["trim", "extend", "copy", "clear"])
def test_undo_restores_exact_tape_snapshot(operation):
    session, _ = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    tape.insert(IntervalInsert(20, 10, 60, 90, 12))
    tape.insert(IntervalInsert(30, 10, 62, 80, 12))
    original = tape.snapshot()
    session.tape(1).insert(IntervalInsert(50, 10, 65, 80, 23))
    if operation == "trim":
        session.trim_loop(0, 10, "start")
    elif operation == "extend":
        session.extend_loop(0, 20, "start")
    elif operation == "copy":
        session.copy_loop(1, 0)
    else:
        session.clear_tape(0)
    assert session.can_undo(0)
    session.undo(0)
    assert tape.snapshot() == original


@pytest.mark.parametrize("mode", ["overdub", "overwrite", "erase", "pitch"])
def test_recording_pass_is_one_undo_transaction(mode):
    session, _ = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    tape.insert(IntervalInsert(10, 15, 60, 90, 11))
    tape.insert(IntervalInsert(30, 15, 62, 80, 11))
    original = tape.snapshot()
    session.toggle_transport()
    if mode == "overwrite":
        session.toggle_mode()
    elif mode == "erase":
        session.set_subtractive_mode(RecordMode.ERASE_NOTE)
    elif mode == "pitch":
        session.toggle_pitch_replace()
    else:
        session.set_recording_armed(True)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=100), 12)
    session.process_midi_message(mido.Message("note_off", note=70), 18)
    session.process_midi_message(mido.Message("note_on", note=72, velocity=100), 32)
    session.process_midi_message(mido.Message("note_off", note=72), 38)
    with pytest.raises(RuntimeError):
        session.undo(0)
    session.set_recording_armed(False)
    assert tape.snapshot() != original
    session.undo(0)
    assert tape.snapshot() == original
    session.close()


def test_initial_recording_and_noop_pass_keep_expected_checkpoint():
    session, _ = make_session((0, 100, 100, 100))
    session.toggle_transport()
    session.set_recording_armed(True)
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 10)
    session.process_midi_message(mido.Message("note_off", note=60), 20)
    session.advance(30)
    session.set_recording_armed(False)
    assert session.can_undo(0)
    session.set_subtractive_mode(RecordMode.ERASE_NOTE)
    session.set_recording_armed(False)
    session.undo(0)
    assert session.tape(0).length_ticks == 0
    assert session.tape(0).intervals() == ()
    session.close()


def test_undo_during_playback_reconciles_notes_and_preserves_performance_state():
    session, sinks = make_session((100, 100, 100, 100))
    session.tape(0).insert(IntervalInsert(0, 50, 60, 90, 1))
    session.tape(1).insert(IntervalInsert(0, 50, 65, 90, 2))
    session.toggle_transport()
    session.advance(10)
    session.clear_tape(0)
    session.shift_phase(0, 5)
    session.set_mute(0, True)
    before_other = list(sinks[1].messages)
    session.undo(0)
    assert session.transport_running and session.current_tick == 10
    assert session.phase_offset_tick(0) == 5 and session.is_muted(0)
    assert sinks[1].messages == before_other
    assert [(m.type, m.note) for m in sinks[0].messages] == [
        ("note_on", 60), ("note_off", 60)
    ]
    session.set_mute(0, False)
    session.advance(60)
    assert [(m.type, m.note) for m in sinks[0].messages][-2:] == [
        ("note_on", 60), ("note_off", 60)
    ]
    session.close()


def test_undo_reset_commits_pending_recorded_note():
    session, _ = make_session((100, 100, 100, 100))
    session.toggle_transport()
    session.set_recording_armed(True)
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 10)
    session.advance(20)
    session.reset(session.current_tick)
    assert session.can_undo(0)
    session.undo(0)
    assert session.tape(0).intervals() == ()
    session.close()


def test_undo_failed_restore_keeps_checkpoint(monkeypatch):
    session, _ = make_session((100, 100, 100, 100))
    session.extend_loop(0, 10)
    def fail(*args):
        raise RuntimeError("restore failed")
    monkeypatch.setattr(session.coordinator, "restore_tape", fail)
    with pytest.raises(RuntimeError, match="restore failed"):
        session.undo(0)
    assert session.can_undo(0)


def test_undo_retargets_equal_sounding_interval_identity():
    session, sinks = make_session((100, 100, 100, 100))
    session.tape(0).insert(IntervalInsert(0, 40, 60, 90, 1))
    session.tape(1).insert(IntervalInsert(0, 40, 60, 90, 2))
    original = session.tape(0).intervals()[0]
    session.copy_loop(1, 0)
    session.toggle_transport()
    session.undo(0)
    assert session.articulators[0].playback_interval == original
    session.advance(40)
    assert [(m.type, m.note) for m in sinks[0].messages] == [
        ("note_on", 60), ("note_off", 60)
    ]
    session.close()


def test_undo_other_channel_during_recording():
    session, _ = make_session((100, 100, 100, 100))
    session.extend_loop(1, 20)
    session.toggle_transport()
    session.set_recording_armed(True)
    session.undo(1)
    assert session.tape(1).length_ticks == 100
    assert session.record_armed
    session.set_recording_armed(False)
    session.close()


def test_undo_loop_length_normalizes_later_phase_without_resetting_transport():
    session, _ = make_session((100, 100, 100, 100))
    session.toggle_transport()
    session.advance(35)
    session.extend_loop(0, 100)
    session.shift_phase(0, 130)
    phase_before = (
        session.current_tick - session.phase_origin_tick(0)
    ) % session.tape(0).length_ticks
    session.undo(0)
    assert session.tape(0).length_ticks == 100
    assert session.phase_offset_tick(0) == 30
    assert (session.current_tick - session.phase_origin_tick(0)) % 100 == phase_before % 100
    assert session.transport_running and session.current_tick == 35
    session.close()


def test_noop_pitch_replacement_keeps_prior_checkpoint():
    session, _ = make_session((100, 100, 100, 100))
    session.tape(0).insert(IntervalInsert(10, 20, 60, 90, 1))
    session.extend_loop(0, 20)
    session.toggle_transport()
    session.toggle_pitch_replace()
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 15)
    session.process_midi_message(mido.Message("note_off", note=60), 20)
    session.set_recording_armed(False)
    session.undo(0)
    assert session.tape(0).length_ticks == 100
    session.close()


@pytest.mark.parametrize("pitch,velocity", [(0, 1), (127, 127)])
def test_erase_note_uses_each_raw_note_on_and_splits_gesture(pitch, velocity):
    session, sinks = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    for start in (10, 20, 30, 50):
        tape.insert(IntervalInsert(start, 10, 60 + start // 10, 90, 7))
    session.toggle_transport()
    session.set_subtractive_mode(RecordMode.ERASE_NOTE)
    session.process_midi_message(mido.Message("note_on", note=pitch, velocity=velocity), 25)
    remaining = tape.intervals()
    assert [(n.start, n.duration) for n in remaining] == [(10, 10), (30, 10), (50, 10)]
    assert remaining[0].gesture_id == remaining[2].gesture_id == 7
    assert remaining[1].gesture_id != 7
    session.process_midi_message(mido.Message("note_on", note=pitch, velocity=velocity), 35)
    assert [n.start for n in tape.intervals()] == [10, 50]
    session.process_midi_message(mido.Message("note_off", note=pitch), 55)
    session.process_midi_message(mido.Message("note_on", note=pitch, velocity=0), 56)
    assert [n.start for n in tape.intervals()] == [10, 50]
    assert not any(m.type == "note_on" and m.note == pitch for m in sinks[0].messages)
    assert tape.length_ticks == 100
    session.close()


def test_erase_gesture_is_contiguous_and_rest_is_a_noop():
    session, _ = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    for start in (10, 20, 30, 60):
        tape.insert(IntervalInsert(start, 10, 60, 90, 7))
    session.toggle_transport()
    session.set_subtractive_mode(RecordMode.ERASE_GESTURE)
    session.process_midi_message(mido.Message("note_on", note=1, velocity=1), 5)
    assert len(tape.intervals()) == 4
    session.process_midi_message(mido.Message("note_on", note=2, velocity=2), 25)
    assert [n.start for n in tape.intervals()] == [60]
    assert tape.length_ticks == 100
    session.close()


def test_erase_gesture_across_tape_origin():
    session, _ = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    tape.insert(IntervalInsert(90, 20, 60, 90, 7))
    tape.insert(IntervalInsert(10, 10, 62, 90, 7))
    tape.insert(IntervalInsert(30, 10, 64, 90, 7))
    session.toggle_transport()
    session.set_subtractive_mode(RecordMode.ERASE_GESTURE)
    session.process_midi_message(mido.Message("note_on", note=1, velocity=1), 5)
    assert [(n.start, n.duration) for n in tape.intervals()] == [(30, 10)]
    session.close()


@pytest.mark.parametrize(
    "mode", [RecordMode.ERASE_NOTE, RecordMode.ERASE_GESTURE, RecordMode.PUNCH]
)
def test_subtractive_note_on_at_playback_onset_does_not_retrigger(mode):
    session, sinks = make_session((100, 100, 100, 100))
    session.tape(0).insert(IntervalInsert(20, 20, 60, 90, 1))
    session.toggle_transport()
    session.set_subtractive_mode(mode)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), 20)
    assert sinks[0].messages == []
    session.close()


@pytest.mark.parametrize(
    "mode", [RecordMode.ERASE_NOTE, RecordMode.ERASE_GESTURE, RecordMode.PUNCH]
)
def test_control_note_while_waiting_passes_through_and_does_not_suppress_playback_onset(mode):
    session, sinks = make_session((3840, 100, 100, 100))
    session.tape(0).insert(IntervalInsert(20, 20, 60, 90, 1))
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    session.toggle_transport()
    session.set_subtractive_mode(mode)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), 10)
    session.process_midi_message(mido.Message("note_off", note=70), 15)
    session.advance(20)
    assert session.recording_state is RecordingState.WAITING_START
    assert [(m.type, m.note) for m in sinks[0].messages] == [
        ("note_on", 70), ("note_off", 70), ("note_on", 60)
    ]
    session.close()


@pytest.mark.parametrize(
    "mode", [RecordMode.ERASE_NOTE, RecordMode.ERASE_GESTURE, RecordMode.PUNCH]
)
def test_gesture_triggered_start_passes_through_the_triggering_gesture(mode):
    session, sinks = make_session((100, 100, 100, 100))
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_GESTURE)
    session.toggle_transport()
    session.set_subtractive_mode(mode)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), 20)
    session.process_midi_message(mido.Message("note_off", note=70), 30)
    assert session.recording_state is RecordingState.RECORDING
    assert session.tape(0).intervals() == ()
    assert [(m.type, m.note) for m in sinks[0].messages] == [
        ("note_on", 70), ("note_off", 70)
    ]
    session.close()


def test_scheduled_recording_stop_passes_through_input_after_boundary():
    session, sinks = make_session((100, 100, 100, 100))
    session.tape(0).insert(IntervalInsert(20, 20, 60, 90, 1))
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.AFTER_DURATION, stop_after_ticks=20
    )
    session.toggle_transport()
    session.set_subtractive_mode(RecordMode.ERASE_NOTE)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), 20)
    assert session.recording_state is RecordingState.IDLE
    assert len(session.tape(0).intervals()) == 1
    assert ("note_on", 70) in [(m.type, m.note) for m in sinks[0].messages]
    session.close()


def test_erasure_does_not_suppress_other_channel_playback():
    session, sinks = make_session((100, 100, 100, 100))
    session.tape(0).insert(IntervalInsert(20, 20, 60, 90, 1))
    session.tape(1).insert(IntervalInsert(20, 20, 62, 90, 2))
    session.toggle_transport()
    session.set_subtractive_mode(RecordMode.ERASE_NOTE)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), 20)
    assert sinks[0].messages == []
    assert [(m.type, m.note) for m in sinks[1].messages] == [("note_on", 62)]
    session.close()


@pytest.mark.parametrize("stop", [False, True])
def test_punch_silences_immediately_and_rearticulates_surviving_suffix(stop):
    session, sinks = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    tape.insert(IntervalInsert(10, 50, 60, 90, 1))
    session.toggle_transport()
    session.set_subtractive_mode(RecordMode.PUNCH)
    session.process_midi_message(mido.Message("note_on", note=99, velocity=80), 20)
    assert [(m.type, m.note) for m in sinks[0].messages] == [
        ("note_on", 60), ("note_off", 60)
    ]
    session.advance(25)
    session.advance(30)
    if stop:
        session.set_recording_armed(False)
    else:
        session.process_midi_message(mido.Message("note_off", note=99), 30)
    notes = tape.intervals()
    assert [(n.start, n.duration) for n in notes] == [(10, 10), (30, 30)]
    assert notes[0].gesture_id == 1
    assert notes[1].gesture_id != 1
    assert [(m.type, m.note) for m in sinks[0].messages] == [
        ("note_on", 60), ("note_off", 60), ("note_on", 60)
    ]
    session.advance(60)
    assert [(m.type, m.note) for m in sinks[0].messages][-1] == ("note_off", 60)
    assert tape.length_ticks == 100
    session.close()


def test_punch_aggregate_gate_across_origin_and_full_traversal():
    session, _ = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    tape.insert(IntervalInsert(90, 20, 60, 90, 4))
    tape.insert(IntervalInsert(10, 10, 62, 90, 4))
    tape.insert(IntervalInsert(40, 20, 64, 90, 5))
    session.toggle_transport()
    session.set_subtractive_mode(RecordMode.PUNCH)
    session.process_midi_message(mido.Message("note_on", note=50, velocity=1), 95)
    session.process_midi_message(mido.Message("note_on", note=51, velocity=1), 100)
    session.process_midi_message(mido.Message("note_off", note=50), 105)
    session.process_midi_message(mido.Message("note_off", note=51), 115)
    remaining = tape.intervals()
    assert [(n.start, n.duration) for n in remaining] == [
        (15, 5), (40, 20), (90, 5)
    ]
    assert remaining[2].gesture_id == 4
    assert remaining[0].gesture_id != 4
    session.process_midi_message(mido.Message("note_on", note=52, velocity=1), 120)
    session.process_midi_message(mido.Message("note_off", note=52), 330)
    assert tape.intervals() == ()
    assert tape.length_ticks == 100
    session.close()


@pytest.mark.parametrize(
    "start,end,expected",
    [(10, 20, [(20, 40)]), (20, 30, [(10, 10), (30, 30)]),
     (50, 60, [(10, 40)]), (10, 60, [])],
)
def test_punch_note_edges_preserve_every_other_tick(start, end, expected):
    session, _ = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    tape.insert(IntervalInsert(10, 50, 60, 90, 1))
    session.toggle_transport()
    session.set_subtractive_mode(RecordMode.PUNCH)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), start)
    session.process_midi_message(mido.Message("note_off", note=70), end)
    assert [(n.start, n.duration) for n in tape.intervals()] == expected
    session.close()


def test_punch_duplicate_ons_and_multiple_intervals_use_aggregate_gate():
    session, _ = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    tape.insert(IntervalInsert(10, 60, 60, 90, 1))
    session.toggle_transport()
    session.set_subtractive_mode(RecordMode.PUNCH)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), 20)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), 25)
    session.process_midi_message(mido.Message("note_off", note=70), 30)
    session.process_midi_message(mido.Message("note_off", note=70), 40)
    session.process_midi_message(mido.Message("note_on", note=71, velocity=1), 50)
    session.process_midi_message(mido.Message("note_on", note=71, velocity=0), 55)
    assert [(n.start, n.duration) for n in tape.intervals()] == [
        (10, 10), (40, 10), (55, 15)
    ]
    session.close()


def test_punch_across_notes_gestures_and_rests_keeps_unaffected_material():
    session, _ = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    for start, duration, gesture in [(10, 20, 1), (30, 10, 1), (50, 20, 2), (80, 10, 3)]:
        tape.insert(IntervalInsert(start, duration, 60, 90, gesture))
    session.toggle_transport()
    session.set_subtractive_mode(RecordMode.PUNCH)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), 20)
    session.process_midi_message(mido.Message("note_off", note=70), 60)
    assert [(n.start, n.duration, n.gesture_id) for n in tape.intervals()] == [
        (10, 10, 1), (60, 10, 2), (80, 10, 3)
    ]
    session.close()


def test_punch_input_replacement_clears_the_aggregate_gate():
    session, _ = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    tape.insert(IntervalInsert(0, 100, 60, 90, 1))
    session.toggle_transport()
    session.set_subtractive_mode(RecordMode.PUNCH)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), 10)
    session.advance(20)
    session.replace_input()
    session.process_midi_message(mido.Message("note_on", note=71, velocity=1), 30)
    session.process_midi_message(mido.Message("note_off", note=71), 40)
    session.advance(50)
    assert [(n.start, n.duration) for n in tape.intervals()] == [
        (0, 10), (20, 10), (40, 60)
    ]
    session.close()


def test_reset_finishes_locked_channel_punch_and_resumes_survivor():
    session, sinks = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    tape.insert(IntervalInsert(0, 100, 60, 90, 1))
    session.toggle_transport()
    session.set_phase_locked(0, True)
    session.set_subtractive_mode(RecordMode.PUNCH)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), 10)
    session.reset(20)
    assert session.recording_state is RecordingState.IDLE
    assert [(m.type, m.note) for m in sinks[0].messages] == [
        ("note_on", 60), ("note_off", 60), ("note_on", 60)
    ]
    session.advance(30)
    assert [(n.start, n.duration) for n in tape.intervals()] == [(0, 10), (20, 80)]
    session.close()


def test_subtractive_mode_waits_for_recording_start_and_stops_at_boundary():
    session, sinks = make_session((3840, 100, 100, 100))
    tape = session.tape(0)
    tape.insert(IntervalInsert(0, 3000, 60, 90, 1))
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        stop_mode=RecordingStopMode.AFTER_DURATION,
        stop_after_ticks=480,
    )
    session.toggle_transport()
    session.advance(100)
    session.set_subtractive_mode(RecordMode.PUNCH)
    session.process_midi_message(mido.Message("note_on", note=90, velocity=1), 200)
    session.process_midi_message(mido.Message("note_off", note=90), 300)
    assert [(n.start, n.duration) for n in tape.intervals()] == [(0, 3000)]
    assert any(m.type == "note_on" and m.note == 90 for m in sinks[0].messages)
    assert any(m.type == "note_off" and m.note == 90 for m in sinks[0].messages)
    session.process_midi_message(mido.Message("note_on", note=91, velocity=1), 1000)
    session.advance(1500)
    assert session.recording_state is RecordingState.IDLE
    assert [(n.start, n.duration) for n in tape.intervals()] == [
        (0, 1000), (1440, 1560)
    ]
    session.process_midi_message(mido.Message("note_off", note=91), 1600)
    session.advance(2000)
    assert [(n.start, n.duration) for n in tape.intervals()] == [
        (0, 1000), (1440, 1560)
    ]
    session.close()


def test_punch_gesture_stop_waits_for_all_repeated_note_offs():
    session, _ = make_session((100, 100, 100, 100))
    tape = session.tape(0)
    tape.insert(IntervalInsert(0, 100, 60, 90, 1))
    session.configure_recording_sync(stop_mode=RecordingStopMode.NEXT_GESTURE)
    session.toggle_transport()
    session.set_subtractive_mode(RecordMode.PUNCH)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), 10)
    session.process_midi_message(mido.Message("note_on", note=70, velocity=1), 20)
    session.process_midi_message(mido.Message("note_off", note=70), 30)
    assert session.recording_state is RecordingState.RECORDING
    session.process_midi_message(mido.Message("note_off", note=70), 40)
    assert session.recording_state is RecordingState.IDLE
    assert [(n.start, n.duration) for n in tape.intervals()] == [(0, 10), (40, 60)]
    session.close()


def test_session_limits_initial_and_updated_bpm_to_300():
    session, _ = make_session()
    session.set_bpm(300)
    assert session.bpm == 300
    with pytest.raises(ValueError, match="300"):
        session.set_bpm(300.001)
    assert session.bpm == 300
    with pytest.raises(ValueError, match="300"):
        FourChannelSession((960, 960, 960, 960), 300.001, session.routes)
    session.close()


def test_output_route_updates_adapter_but_label_only_keeps_it():
    session, _ = make_session()
    replacement_sink = CollectingMidiSink()
    replacement_route = MidiRoute("NEW", 7, replacement_sink, 4)
    original_output = session.coordinator.channels[0].output

    session.replace_output_route(0, replacement_route)

    assert session.routes[0] is replacement_route
    output = session.coordinator.channels[0].output
    assert output is not original_output
    assert output.sink is replacement_sink
    assert output.channel == 7

    session.set_output_label(0, "LABEL")

    assert session.routes[0].label == "LABEL"
    assert session.routes[0].sink is replacement_sink
    assert session.routes[0].port_index == 4
    assert session.coordinator.channels[0].output is output
    session.close()


def test_midi_transport_starts_and_commits_recording_at_message_ticks():
    session, _ = make_session((0, 960, 960, 960))
    session.configure_recording_sync(
        start_mode=RecordingStartMode.MIDI_TRANSPORT,
        stop_mode=RecordingStopMode.MIDI_TRANSPORT,
    )
    session.toggle_transport()
    session.advance(20)
    session.toggle_recording()
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 30)
    session.process_midi_message(mido.Message("note_off", note=60), 40)
    session.process_midi_message(mido.Message.from_bytes([0xFA]), 100)
    assert session.recording_state is RecordingState.RECORDING
    assert session.phase_origin_tick(0) == 100
    assert tuple(session.phase_origin_tick(i) for i in range(1, 4)) == (0,) * 3
    session.process_midi_message(mido.Message("note_on", note=62, velocity=90), 120)
    session.process_midi_message(mido.Message("start"), 130)
    session.process_midi_message(mido.Message.from_bytes([0xFC]), 160)

    assert session.recording_state is RecordingState.IDLE
    assert session.transport_running
    assert session.tape(0).length_ticks == 60
    (interval,) = session.tape(0).intervals()
    assert (interval.start, interval.duration, interval.pitch) == (20, 40, 62)
    session.close()


def test_transport_reset_rephases_before_starting_armed_recording():
    session, sinks = make_session((0, 1000, 1200, 800))
    session.tape(1).insert(IntervalInsert(0, 300, 64, 80, 1))
    session.tape(2).insert(IntervalInsert(100, 100, 65, 80, 2))
    session.configure_recording_sync(
        start_mode=RecordingStartMode.MIDI_TRANSPORT,
        stop_mode=RecordingStopMode.MIDI_TRANSPORT,
    )
    session.configure_reset(ResetMode.TRANSPORT)
    session.toggle_transport()
    session.advance(100)
    session.toggle_recording()
    resets = []

    session.process_midi_message(mido.Message("start"), 1000, on_reset=resets.append)

    assert resets == [1000]
    assert session.recording_state is RecordingState.RECORDING
    assert session.record_armed and session.recorder(0).record_armed
    assert session.musical_tick == 0
    assert tuple(session.phase_origin_tick(i) for i in range(4)) == (1000,) * 4
    assert [getattr(message, "type") for message in sinks[1].messages] == [
        "note_on", "note_off", "note_on",
    ]
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 1020)
    session.process_midi_message(mido.Message("stop"), 1100)
    assert session.tape(0).length_ticks == 100
    (interval,) = session.tape(0).intervals()
    assert (interval.start, interval.duration) == (20, 80)
    session.close()


def test_transport_reset_only_triggers_on_start_and_works_while_paused():
    session, _ = make_session()
    session.configure_reset(ResetMode.TRANSPORT)
    session.configure_recording_sync(start_mode=RecordingStartMode.MIDI_TRANSPORT)
    session.toggle_transport()
    session.advance(100)
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message("clock"), 100)
    session.process_midi_message(mido.Message("continue"), 100)
    session.process_midi_message(mido.Message("stop"), 100)
    assert session.position_origin_tick == 0
    session.process_midi_message(mido.Message("start"), 100)
    assert not session.transport_running
    assert session.position_origin_tick == 100
    assert tuple(session.phase_origin_tick(i) for i in range(4)) == (100,) * 4
    assert session.recording_state is RecordingState.RECORDING
    assert session.reset_mode is ResetMode.TRANSPORT
    session.configure_reset(ResetMode.OFF)
    session.process_midi_message(mido.Message("start"), 100)
    assert session.recording_state is RecordingState.RECORDING
    session.close()


def test_transport_reset_commits_active_recording_and_cancels_other_waits():
    session, _ = make_session((0, 960, 960, 960))
    session.configure_reset(ResetMode.TRANSPORT)
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 10)
    session.process_midi_message(mido.Message("start"), 100)
    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == 100
    (interval,) = session.tape(0).intervals()
    assert (interval.start, interval.duration) == (10, 90)
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_GESTURE)
    session.toggle_recording()
    session.process_midi_message(mido.Message("start"), 120)
    assert session.recording_state is RecordingState.IDLE
    assert not session.record_armed
    assert session.position_origin_tick == 120
    session.close()


def test_midi_start_works_while_playback_is_stopped_without_starting_playback():
    session, _ = make_session()
    session.configure_recording_sync(start_mode=RecordingStartMode.MIDI_TRANSPORT)
    session.toggle_recording()
    session.process_midi_message(mido.Message("start"), 0)
    assert session.recording_state is RecordingState.RECORDING
    assert not session.transport_running
    session.toggle_transport()
    assert session.recording_state is RecordingState.RECORDING
    session.close()


def test_midi_stop_while_playback_is_stopped_does_not_start_playback():
    session, _ = make_session()
    session.configure_recording_sync(stop_mode=RecordingStopMode.MIDI_TRANSPORT)
    session.toggle_recording()
    session.process_midi_message(mido.Message("stop"), 0)
    assert session.recording_state is RecordingState.IDLE
    assert not session.transport_running
    session.close()


def test_midi_start_and_beat_stop_are_independently_configurable():
    session, _ = make_session()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.MIDI_TRANSPORT,
        stop_mode=RecordingStopMode.NEXT_BEAT,
    )
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message("start"), 10)
    session.toggle_recording()
    session.process_midi_message(mido.Message("stop"), 20)
    assert session.recording_state is RecordingState.WAITING_STOP
    session.advance(TICKS_PER_BEAT)
    assert session.recording_state is RecordingState.IDLE
    session.close()


def test_beat_start_and_midi_stop_are_independently_configurable():
    session, _ = make_session()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        stop_mode=RecordingStopMode.MIDI_TRANSPORT,
    )
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message("start"), 10)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(TICKS_PER_BEAT)
    assert session.recording_state is RecordingState.RECORDING
    session.process_midi_message(mido.Message("stop"), TICKS_PER_BEAT + 10)
    assert session.recording_state is RecordingState.IDLE
    session.close()


def test_midi_start_waiting_across_playback_restart_and_enter_cancels():
    session, _ = make_session()
    session.configure_recording_sync(start_mode=RecordingStartMode.MIDI_TRANSPORT)
    session.toggle_recording()
    session.toggle_transport()
    assert session.recording_state is RecordingState.WAITING_START
    session.toggle_transport()
    session.toggle_transport()
    assert session.recording_state is RecordingState.WAITING_START
    session.toggle_recording()
    session.process_midi_message(mido.Message("start"), 0)
    assert session.recording_state is RecordingState.IDLE
    assert not session.record_armed
    session.close()


def test_enter_commits_midi_stop_recording_immediately():
    session, _ = make_session((0, 960, 960, 960))
    session.configure_recording_sync(stop_mode=RecordingStopMode.MIDI_TRANSPORT)
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 10)
    session.advance(50)
    session.toggle_recording()
    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == 50
    (interval,) = session.tape(0).intervals()
    assert (interval.start, interval.duration) == (10, 40)
    session.close()


@pytest.mark.parametrize("status", [0xF8, 0xFB, 0xFC])
def test_other_realtime_messages_do_not_start_transport_recording(status):
    session, _ = make_session()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.MIDI_TRANSPORT,
        stop_mode=RecordingStopMode.MIDI_TRANSPORT,
    )
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message.from_bytes([status]), 10)
    assert session.recording_state is RecordingState.WAITING_START
    session.process_midi_message(mido.Message("start"), 20)
    if status != 0xFC:
        session.process_midi_message(mido.Message.from_bytes([status]), 30)
        assert session.recording_state is RecordingState.RECORDING
    session.close()


@pytest.mark.parametrize("stop_mode", [RecordingStopMode.IMMEDIATE, RecordingStopMode.NEXT_BEAT])
def test_midi_stop_does_not_override_other_stop_modes(stop_mode):
    session, _ = make_session()
    session.configure_recording_sync(stop_mode=stop_mode)
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message("stop"), 10)
    assert session.recording_state is RecordingState.RECORDING
    if stop_mode is RecordingStopMode.NEXT_BEAT:
        session.toggle_recording()
        session.process_midi_message(mido.Message("stop"), 20)
        assert session.recording_state is RecordingState.WAITING_STOP
    assert session.transport_running
    session.close()


def test_midi_start_does_not_override_another_start_mode():
    session, _ = make_session()
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_GESTURE)
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message("start"), 10)
    assert session.recording_state is RecordingState.WAITING_START
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 20)
    assert session.recording_state is RecordingState.RECORDING
    session.close()


def test_midi_stop_respects_stop_mode_changed_during_recording():
    session, _ = make_session()
    session.toggle_transport()
    session.toggle_recording()
    session.configure_recording_sync(stop_mode=RecordingStopMode.MIDI_TRANSPORT)
    session.process_midi_message(mido.Message("stop"), 10)
    assert session.recording_state is RecordingState.IDLE

    session.toggle_recording()
    session.configure_recording_sync(stop_mode=RecordingStopMode.NEXT_GESTURE)
    session.process_midi_message(mido.Message("stop"), 20)
    assert session.recording_state is RecordingState.RECORDING
    session.close()


def test_clearing_reference_does_not_cancel_transport_start():
    session, _ = make_session((960, 960, 960, 960))
    session.configure_recording_sync(
        start_mode=RecordingStartMode.MIDI_TRANSPORT, reference_channel=1
    )
    session.toggle_transport()
    session.toggle_recording()
    session.clear_tape(1)
    assert session.recording_state is RecordingState.WAITING_START
    session.process_midi_message(mido.Message("start"), 10)
    assert session.recording_state is RecordingState.RECORDING
    session.close()


def test_four_channel_coordinator_runs_all_loops_on_shared_transport():
    session, sinks = make_session((960, 1920, 2880, 3840))
    for index in range(4):
        session.tape(index).insert(IntervalInsert(0, 240, 60 + index, 90, index + 1))

    session.toggle_transport()
    session.advance(240)

    for index, sink in enumerate(sinks):
        assert [
            (getattr(message, "type"), getattr(message, "note"))
            for message in sink.messages
        ] == [
            ("note_on", 60 + index),
            ("note_off", 60 + index),
        ]
    assert tuple(scheduler.current_tick for scheduler in session.schedulers) == (
        240,
        240,
        240,
        240,
    )
    session.close()

def test_zero_length_loop_is_defined_by_first_recording_pass_relative_to_arm():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.advance(100)
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=64, velocity=100), 110
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=64, velocity=0), 130
    )
    session.advance(160)
    session.set_recording_armed(False)

    interval, = session.tape(0).intervals()
    assert session.tape(0).length_ticks == 60
    assert (interval.start, interval.duration, interval.pitch) == (10, 20, 64)
    assert session.phase_origin_tick(0) == 100
    session.close()

def test_zero_length_recording_finalizes_on_stop_without_extending_after_restart():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.set_recording_armed(True)
    session.advance(120)
    session.toggle_transport()

    assert session.tape(0).length_ticks == 120
    assert session.record_armed

    session.toggle_transport()
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=67, velocity=90), 125
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=67, velocity=0), 135
    )
    session.advance(200)
    assert session.tape(0).length_ticks == 120
    assert [
        (interval.start, interval.duration, interval.pitch)
        for interval in session.tape(0).intervals()
    ] == [(5, 10, 67)]
    session.close()

def test_zero_tick_recording_pass_does_not_define_loop():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.set_recording_armed(True)
    session.set_recording_armed(False)

    assert session.tape(0).length_ticks == 0
    session.close()

def test_channel_change_finalizes_old_pass_and_starts_new_zero_loop_pass():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    session.advance(100)
    session.select_channel(1)
    session.advance(150)

    assert session.tape(0).length_ticks == 100
    interval, = session.tape(0).intervals()
    assert (interval.start, interval.duration, interval.pitch) == (10, 90, 60)
    assert session.tape(1).length_ticks == 50
    assert session.phase_origin_tick(0) == 0
    assert session.phase_origin_tick(1) == 100
    session.close()


def test_clearing_active_tape_stops_sounding_note_immediately():
    session, sinks = make_session((100, 0, 0, 0))
    session.tape(0).insert(IntervalInsert(10, 30, 60, 90, 1))
    session.toggle_transport()
    session.advance(10)

    session.clear_active_tape()

    assert [
        (message.type, message.note)
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == [("note_on", 60), ("note_off", 60)]

    session.advance(40)

    assert [
        (message.type, message.note)
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == [("note_on", 60), ("note_off", 60)]
    session.close()


def test_clear_nonempty_loop_retains_length_then_empty_loop_resets_length():
    session, _ = make_session((100, 0, 0, 0))
    session.tape(0).insert(IntervalInsert(10, 20, 60, 90, 1))
    session.toggle_transport()

    session.clear_active_tape()
    assert session.tape(0).intervals() == ()
    assert session.tape(0).length_ticks == 100

    session.clear_tape(0)
    assert session.tape(0).length_ticks == 0
    assert session.schedulers[0].running
    session.close()


def test_set_loop_length_resizes_only_empty_channel_and_preserves_phase_origin():
    session, _ = make_session((100, 200, 300, 400))
    session.reset(50)
    session.advance(100)

    session.set_loop_length(0, 3900)

    assert session.tape(0).length_ticks == 3900
    assert session.tape(0).revision == 1
    assert tuple(session.tape(index).length_ticks for index in range(1, 4)) == (
        200,
        300,
        400,
    )
    assert session.current_tick == 100
    assert session.phase_origin_tick(0) == 50
    assert session.recorder(0).phase_origin_tick == 50
    assert session.schedulers[0].phase_origin_tick == 50
    assert tuple(session.phase_origin_tick(index) for index in range(1, 4)) == (
        50,
        50,
        50,
    )
    session.close()


def test_set_loop_length_rejects_unsupported_changes_without_mutation():
    occupied, _ = make_session((100, 0, 0, 0))
    occupied.tape(0).insert(IntervalInsert(10, 20, 60, 90, 1))
    with pytest.raises(ValueError, match="empty channel"):
        occupied.set_loop_length(0, 200)
    assert occupied.tape(0).length_ticks == 100
    assert occupied.phase_origin_tick(0) == 0
    occupied.close()

    running, _ = make_session((0, 0, 0, 0))
    running.toggle_transport()
    with pytest.raises(RuntimeError, match="transport is stopped"):
        running.set_loop_length(0, 200)
    assert running.tape(0).length_ticks == 0
    running.close()

    recording, _ = make_session((0, 0, 0, 0))
    recording.set_recording_armed(True)
    with pytest.raises(RuntimeError, match="recording"):
        recording.set_loop_length(0, 200)
    assert recording.tape(0).length_ticks == 0
    recording.set_recording_armed(False)
    recording.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    recording.set_recording_armed(True)
    assert recording.recording_state is RecordingState.WAITING_START
    with pytest.raises(RuntimeError, match="recording"):
        recording.set_loop_length(0, 200)
    assert recording.tape(0).length_ticks == 0
    recording.close()


def test_trimming_running_loop_keeps_active_note_until_new_boundary():
    session, sinks = make_session((100, 200, 300, 400))
    session.tape(0).insert(IntervalInsert(10, 70, 60, 90, 1))
    session.reset(5)
    session.toggle_transport()
    session.advance(25)

    assert session.trim_loop(0, 30) == 70
    assert session.tape(0).intervals()[0].duration == 60
    assert session.phase_origin_tick(0) == 5
    assert [
        (message.type, message.note)
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == [("note_on", 60)]

    session.advance(74)
    assert [
        message.type
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == ["note_on"]
    session.advance(75)
    assert [
        (message.type, message.note)
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == [("note_on", 60), ("note_off", 60)]
    session.close()


def test_trimming_running_loop_preserves_playhead_phase_after_iterations():
    session, _ = make_session((80, 200, 300, 400))
    session.reset(0)
    session.toggle_transport()
    session.advance(470)

    assert session.trim_loop(0, 20) == 60
    assert session.phase_origin_tick(0) == 460
    assert (470 - session.phase_origin_tick(0)) % 60 == 10
    session.close()


@pytest.mark.parametrize(
    "advance_ticks,old_phase",
    [(0, 10), (20, 30)],
)
def test_content_trim_rebases_phase_in_removed_and_surviving_space(
    advance_ticks, old_phase
):
    session, _ = make_session((100, 200, 300, 400))
    session.tape(0).insert(IntervalInsert(20, 10, 64, 83, 12))
    session.tape(0).insert(IntervalInsert(60, 10, 67, 101, 13))
    session.shift_phase(0, 10)
    if advance_ticks:
        session.advance(advance_ticks)

    old_origin = session.phase_origin_tick(0)
    old_offset = session.phase_offset_tick(0)
    assert (session.current_tick - old_origin) % 100 == old_phase

    assert session.trim_loop_content(0, "start") == 80
    expected_phase = (old_phase - 20) % 80
    assert (session.current_tick - session.phase_origin_tick(0)) % 80 == expected_phase
    assert session.phase_offset_tick(0) == old_offset
    assert [interval.start for interval in session.tape(0).intervals()] == [0, 40]
    session.close()


def test_content_trim_during_playback_keeps_surviving_active_note_sounding():
    session, sinks = make_session((100, 200, 300, 400))
    session.tape(0).insert(IntervalInsert(20, 20, 60, 90, 1))
    session.reset(0)
    session.toggle_transport()
    session.advance(25)

    assert session.trim_loop_content(0, "start") == 80
    assert session.phase_origin_tick(0) == 20
    assert [
        message.type
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == ["note_on"]

    session.advance(40)
    assert [
        message.type
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == ["note_on", "note_off"]
    session.close()


def test_extending_running_loop_at_start_keeps_active_note_sounding():
    session, sinks = make_session((100, 200, 300, 400))
    session.tape(0).insert(IntervalInsert(10, 40, 60, 90, 1))
    session.reset(0)
    session.toggle_transport()
    session.advance(15)

    assert session.extend_loop(0, 10, "start") == 110
    interval, = session.tape(0).intervals()
    assert (interval.start, interval.duration) == (20, 40)
    assert session.phase_origin_tick(0) == -10

    session.advance(49)
    assert [
        message.type
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == ["note_on"]
    session.advance(50)
    assert [
        message.type
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == ["note_on", "note_off"]
    session.close()


def test_phase_locked_channel_keeps_origin_and_sounding_note_across_reset():
    session, sinks = make_session((100, 200, 300, 400))
    session.tape(0).insert(IntervalInsert(10, 70, 60, 90, 1))
    session.reset(0)
    session.toggle_transport()
    session.set_phase_locked(0, True)
    session.advance(25)

    session.reset(35)
    assert session.phase_locked(0)
    assert session.phase_origin_tick(0) == 0
    assert session.recorder(0).phase_origin_tick == 0
    assert session.phase_origin_tick(1) == 35
    assert [
        (message.type, message.note)
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == [("note_on", 60)]

    session.advance(79)
    assert [
        message.type
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == ["note_on"]
    session.advance(80)
    assert [
        (message.type, message.note)
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == [("note_on", 60), ("note_off", 60)]
    session.close()


def test_trimming_at_least_loop_length_empties_loop_and_disables_loop_reset():
    session, _ = make_session((100, 200, 300, 400))
    session.tape(0).insert(IntervalInsert(10, 20, 60, 90, 1))
    session.configure_recording_sync(reference_channel=0)
    session.configure_reset(ResetMode.LOOP)

    assert session.trim_loop(0, 100) == 0
    assert session.tape(0).intervals() == ()
    assert session.reset_mode is ResetMode.OFF
    session.close()


def test_synchronized_start_excludes_waiting_time_and_captures_held_voice_at_zero():
    session, sinks = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.advance(200)
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    session.set_recording_armed(True)
    assert session.recording_state is RecordingState.WAITING_START
    assert not session.recorder(0).record_armed

    session.process_midi_message(
        mido.Message("note_on", channel=0, note=64, velocity=100), 500
    )
    session.advance(TICKS_PER_BEAT)
    assert session.recording_state is RecordingState.RECORDING
    session.advance(TICKS_PER_BEAT + 40)
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=64, velocity=0),
        TICKS_PER_BEAT + 40,
    )
    assert sum(getattr(message, "type") == "note_on" for message in sinks[0].messages) == 1
    session.set_recording_armed(False)

    interval, = session.tape(0).intervals()
    assert session.tape(0).length_ticks == 40
    assert (interval.start, interval.duration, interval.pitch) == (0, 40, 64)
    session.close()

def test_waiting_start_does_not_apply_overwrite_silence_early():
    session, _ = make_session((1000, 1000, 0, 0))
    original = session.tape(0).insert(IntervalInsert(0, 800, 60, 90, 1))
    session.toggle_transport()
    session.set_recording_armed(True)
    session.toggle_mode()
    session.set_recording_armed(False)
    session.advance(100)
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    session.set_recording_armed(True)
    session.advance(500)

    assert session.recording_state is RecordingState.WAITING_START
    assert session.tape(0).intervals() == (original,)

    session.toggle_recording()
    session.close()

def test_gesture_start_records_triggering_gesture_once():
    session, sinks = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_GESTURE
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=67, velocity=90), 100
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=67, velocity=0), 140
    )
    assert sum(getattr(message, "type") == "note_on" for message in sinks[0].messages) == 1
    session.set_recording_armed(False)

    interval, = session.tape(0).intervals()
    assert session.tape(0).length_ticks == 40
    assert (interval.start, interval.duration, interval.pitch) == (0, 40, 67)
    session.close()


@pytest.mark.parametrize("gesture_count", (1, 2, 4))
def test_gesture_start_accepts_first_second_and_nth_gesture(gesture_count):
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_GESTURE,
        start_gesture_count=gesture_count,
    )
    session.set_recording_armed(True)

    for gesture_index in range(gesture_count):
        start_tick = 10 + gesture_index * 20
        session.process_midi_message(
            mido.Message(
                "note_on", channel=0, note=60 + gesture_index, velocity=90
            ),
            start_tick,
        )
        if gesture_index < gesture_count - 1:
            assert session.recording_state is RecordingState.WAITING_START
        else:
            assert session.recording_state is RecordingState.RECORDING
        session.process_midi_message(
            mido.Message(
                "note_off", channel=0, note=60 + gesture_index, velocity=0
            ),
            start_tick + 10,
        )

    session.set_recording_armed(False)
    interval, = session.tape(0).intervals()
    assert session.phase_origin_tick(0) == 10 + (gesture_count - 1) * 20
    assert (interval.start, interval.duration) == (0, 10)
    session.close()


def test_counted_gesture_start_includes_trigger_and_ignores_voice_changes():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_GESTURE,
        start_gesture_count=2,
    )
    session.set_recording_armed(True)

    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=62, velocity=90), 15
    )
    assert session.recording_state is RecordingState.WAITING_START
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 20
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=62, velocity=0), 25
    )
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=64, velocity=90), 30
    )
    assert session.recording_state is RecordingState.RECORDING
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=64, velocity=0), 50
    )
    session.set_recording_armed(False)

    interval, = session.tape(0).intervals()
    assert session.phase_origin_tick(0) == 30
    assert session.tape(0).length_ticks == 20
    assert (interval.start, interval.duration, interval.pitch) == (0, 20, 64)
    session.close()


def test_gesture_start_ignores_gesture_already_active_when_armed():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_GESTURE
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=62, velocity=90), 15
    )
    assert session.recording_state is RecordingState.WAITING_START

    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 20
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=62, velocity=0), 25
    )
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=64, velocity=90), 30
    )
    assert session.recording_state is RecordingState.RECORDING
    session.set_recording_armed(False)
    session.close()


def test_counted_gesture_stop_automatically_stops_on_nth_voice_end():
    session, sinks = make_session((0, 1000, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE,
        stop_gesture_count=2,
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 20
    )
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=62, velocity=90), 30
    )
    assert session.recording_state is RecordingState.RECORDING
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=62, velocity=0), 40
    )

    assert session.recording_state is RecordingState.IDLE
    assert tuple(
        (interval.start, interval.duration, interval.pitch)
        for interval in session.tape(0).intervals()
    ) == ((10, 10, 60), (30, 10, 62))
    assert session.tape(0).length_ticks == 40
    assert not session.record_armed
    assert [
        (getattr(message, "type"), getattr(message, "note"))
        for message in sinks[0].messages
        if getattr(message, "type") in ("note_on", "note_off")
    ] == [
        ("note_on", 60),
        ("note_off", 60),
        ("note_on", 62),
        ("note_off", 62),
    ]
    session.close()


def test_configuring_gesture_stop_during_recording_counts_held_gesture_end():
    session, _ = make_session((0, 1000, 0, 0))
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 10)
    session.configure_recording_sync(stop_mode=RecordingStopMode.NEXT_GESTURE)
    session.process_midi_message(mido.Message("note_off", note=60), 20)
    assert session.recording_state is RecordingState.IDLE
    (interval,) = session.tape(0).intervals()
    assert (interval.start, interval.duration) == (10, 10)
    session.close()


def test_reconfiguring_gesture_count_restarts_counter_but_unrelated_changes_do_not():
    session, _ = make_session()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE, stop_gesture_count=3
    )
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 10)
    session.process_midi_message(mido.Message("note_off", note=60), 20)
    session.configure_recording_sync(reference_channel=1)
    session.process_midi_message(mido.Message("note_on", note=62, velocity=90), 30)
    session.process_midi_message(mido.Message("note_off", note=62), 40)
    assert session.recording_state is RecordingState.RECORDING
    session.configure_recording_sync(stop_gesture_count=2, stop_gesture_cycle=True)
    session.process_midi_message(mido.Message("note_on", note=64, velocity=90), 50)
    session.process_midi_message(mido.Message("note_off", note=64), 60)
    assert session.recording_state is RecordingState.RECORDING
    session.process_midi_message(mido.Message("note_on", note=65, velocity=90), 70)
    session.process_midi_message(mido.Message("note_off", note=65), 80)
    assert session.recording_state is RecordingState.WAITING_STOP
    session.process_midi_message(mido.Message("note_on", note=67, velocity=90), 90)
    assert session.recording_state is RecordingState.IDLE
    session.close()


def test_unrelated_reconfiguration_preserves_gesture_stop_progress():
    session, _ = make_session()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE, stop_gesture_count=2
    )
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 10)
    session.process_midi_message(mido.Message("note_off", note=60), 20)
    session.configure_recording_sync(reference_channel=1, stop_gesture_cycle=True)
    session.process_midi_message(mido.Message("note_on", note=62, velocity=90), 30)
    session.process_midi_message(mido.Message("note_off", note=62), 40)
    assert session.recording_state is RecordingState.WAITING_STOP
    session.process_midi_message(mido.Message("note_on", note=64, velocity=90), 50)
    assert session.recording_state is RecordingState.IDLE
    session.close()


def test_switching_away_and_back_to_gesture_stop_starts_a_fresh_count():
    session, _ = make_session()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE, stop_gesture_count=2
    )
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 10)
    session.process_midi_message(mido.Message("note_off", note=60), 20)
    session.configure_recording_sync(stop_mode=RecordingStopMode.IMMEDIATE)
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE, stop_gesture_count=2
    )
    session.process_midi_message(mido.Message("note_on", note=62, velocity=90), 30)
    session.process_midi_message(mido.Message("note_off", note=62), 40)
    assert session.recording_state is RecordingState.RECORDING
    session.process_midi_message(mido.Message("note_on", note=64, velocity=90), 50)
    session.process_midi_message(mido.Message("note_off", note=64), 60)
    assert session.recording_state is RecordingState.IDLE
    session.close()


def test_cycle_gesture_stop_commits_at_next_start_and_keeps_trigger_live():
    session, sinks = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE,
        stop_gesture_count=1,
        stop_gesture_cycle=True,
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 20
    )

    assert session.recording_state is RecordingState.WAITING_STOP
    assert session.record_armed
    session.advance(70)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=67, velocity=100), 80
    )

    assert session.recording_state is RecordingState.IDLE
    assert not session.record_armed
    assert session.tape(0).length_ticks == 80
    assert tuple(
        (interval.start, interval.duration, interval.pitch)
        for interval in session.tape(0).intervals()
    ) == ((10, 10, 60),)
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=67, velocity=0), 90
    )
    assert [
        (getattr(message, "type"), getattr(message, "note"))
        for message in sinks[0].messages
        if getattr(message, "type") in ("note_on", "note_off")
    ] == [
        ("note_on", 60),
        ("note_off", 60),
        ("note_on", 67),
        ("note_off", 67),
    ]
    assert tuple(
        (interval.start, interval.duration, interval.pitch)
        for interval in session.tape(0).intervals()
    ) == ((10, 10, 60),)
    session.close()


def test_enter_commits_cycle_wait_at_current_tick():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE,
        stop_gesture_count=1,
        stop_gesture_cycle=True,
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 20
    )
    session.advance(70)

    session.toggle_recording()

    assert session.recording_state is RecordingState.IDLE
    assert not session.record_armed
    assert session.tape(0).length_ticks == 70
    assert tuple(
        (interval.start, interval.duration, interval.pitch)
        for interval in session.tape(0).intervals()
    ) == ((10, 10, 60),)
    session.close()


def test_reference_tape_clear_does_not_cancel_cycle_wait():
    session, _ = make_session((0, 1000, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE,
        stop_gesture_cycle=True,
        reference_channel=1,
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 20
    )
    assert session.recording_state is RecordingState.WAITING_STOP

    session.clear_tape(1)

    assert session.recording_state is RecordingState.WAITING_STOP
    assert session.record_armed
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=67, velocity=90), 30
    )
    assert session.recording_state is RecordingState.IDLE
    session.close()


def test_enter_commits_cycle_recording_immediately_before_gesture_end():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE,
        stop_gesture_count=2,
        stop_gesture_cycle=True,
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )

    session.advance(15)
    session.toggle_recording()

    assert session.recording_state is RecordingState.IDLE
    assert not session.record_armed
    assert session.tape(0).length_ticks == 15
    interval, = session.tape(0).intervals()
    assert (interval.start, interval.duration, interval.pitch) == (10, 5, 60)
    session.close()


@pytest.mark.parametrize("gesture_count", (1, 2, 4))
def test_gesture_stop_counts_complete_gestures(gesture_count):
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE,
        stop_gesture_count=gesture_count,
    )
    session.set_recording_armed(True)

    for gesture_index in range(gesture_count):
        start_tick = 10 + gesture_index * 20
        session.process_midi_message(
            mido.Message(
                "note_on", channel=0, note=60 + gesture_index, velocity=90
            ),
            start_tick,
        )
        session.process_midi_message(
            mido.Message(
                "note_off", channel=0, note=60 + gesture_index, velocity=0
            ),
            start_tick + 10,
        )
        expected_state = (
            RecordingState.IDLE
            if gesture_index == gesture_count - 1
            else RecordingState.RECORDING
        )
        assert session.recording_state is expected_state
    session.close()


def test_gesture_active_before_recording_activation_counts_on_voice_end():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE
    )
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 20
    )

    assert session.recording_state is RecordingState.IDLE
    session.close()


def test_immediate_gesture_stop_counts_voice_ends_while_transport_is_stopped():
    session, _ = make_session((0, 0, 0, 0))
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE,
        stop_gesture_count=2,
    )
    session.set_recording_armed(True)

    for gesture_index in range(2):
        start_tick = 10 + gesture_index * 20
        session.process_midi_message(
            mido.Message(
                "note_on", channel=0, note=60 + gesture_index, velocity=90
            ),
            start_tick,
        )
        session.process_midi_message(
            mido.Message(
                "note_off", channel=0, note=60 + gesture_index, velocity=0
            ),
            start_tick + 10,
        )

    assert session.recording_state is RecordingState.IDLE
    assert not session.record_armed
    session.close()


def test_start_trigger_gesture_counts_toward_gesture_stop():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_GESTURE,
        stop_mode=RecordingStopMode.NEXT_GESTURE,
        stop_gesture_count=2,
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    assert session.recording_state is RecordingState.RECORDING

    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 20
    )
    assert session.recording_state is RecordingState.RECORDING
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=62, velocity=90), 30
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=62, velocity=0), 40
    )

    assert session.recording_state is RecordingState.IDLE
    assert tuple(
        (interval.start, interval.duration, interval.pitch)
        for interval in session.tape(0).intervals()
    ) == ((0, 10, 60), (20, 10, 62))
    session.close()


def test_start_trigger_counts_toward_gesture_stop_without_manual_request():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_GESTURE,
        stop_mode=RecordingStopMode.NEXT_GESTURE,
        stop_gesture_count=1,
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 20
    )

    assert session.recording_state is RecordingState.IDLE
    session.close()


def test_gesture_stop_counts_voice_end_once_after_voice_changes():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE
    )
    session.set_recording_armed(True)

    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=62, velocity=90), 15
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=62, velocity=0), 20
    )
    assert session.recording_state is RecordingState.RECORDING
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 30
    )

    assert session.recording_state is RecordingState.IDLE
    assert tuple(
        (interval.start, interval.duration, interval.pitch)
        for interval in session.tape(0).intervals()
    ) == ((10, 5, 60), (15, 5, 62), (20, 10, 60))
    session.close()


def test_beat_start_can_stop_after_a_complete_gesture():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        stop_mode=RecordingStopMode.NEXT_GESTURE,
    )
    session.set_recording_armed(True)
    session.advance(TICKS_PER_BEAT)

    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90),
        TICKS_PER_BEAT + 10,
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0),
        TICKS_PER_BEAT + 20,
    )

    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == 20
    session.close()


def test_gesture_end_started_before_beat_recording_activation_counts():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        stop_mode=RecordingStopMode.NEXT_GESTURE,
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    session.advance(TICKS_PER_BEAT)
    assert session.recording_state is RecordingState.RECORDING

    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0),
        TICKS_PER_BEAT + 10,
    )

    assert session.recording_state is RecordingState.IDLE
    interval, = session.tape(0).intervals()
    assert (interval.start, interval.duration, interval.pitch) == (0, 10, 60)
    session.close()


def test_gesture_start_can_stop_at_reference_loop_boundary():
    session, _ = make_session((0, 960, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_GESTURE,
        stop_mode=RecordingStopMode.NEXT_REFERENCE_LOOP_START,
        reference_channel=1,
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 10
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 20
    )
    session.request_recording_stop()
    session.advance(959)
    assert session.recording_state is RecordingState.WAITING_STOP

    session.advance(960)

    assert session.recording_state is RecordingState.IDLE
    session.close()


def test_reference_loop_start_can_stop_after_a_complete_gesture():
    session, _ = make_session((0, 960, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_REFERENCE_LOOP_START,
        stop_mode=RecordingStopMode.NEXT_GESTURE,
        reference_channel=1,
    )
    session.set_recording_armed(True)
    session.advance(960)
    assert session.recording_state is RecordingState.RECORDING

    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 970
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 980
    )

    assert session.recording_state is RecordingState.IDLE
    session.close()


def test_gesture_stop_completes_after_recorded_gesture_crosses_loop_boundary():
    session, _ = make_session((100, 960, 0, 0))
    session.toggle_transport()
    session.advance(80)
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 90
    )
    session.advance(109)
    assert session.recording_state is RecordingState.RECORDING
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 110
    )

    assert session.recording_state is RecordingState.IDLE
    assert sum(
        interval.duration for interval in session.tape(0).intervals()
    ) == 20
    session.close()


def test_playback_onsets_do_not_count_as_recording_gestures():
    session, _ = make_session((0, 1000, 0, 0))
    session.tape(1).insert(IntervalInsert(10, 10, 60, 90, 1))
    session.toggle_transport()
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_GESTURE
    )
    session.set_recording_armed(True)

    session.advance(10)

    assert session.recording_state is RecordingState.WAITING_START
    assert session.tape(1).intervals()
    session.set_recording_armed(False)
    session.close()


def test_synchronized_stop_closes_held_recording_at_boundary_without_silencing_live_voice():
    session, sinks = make_session((0, 1000, 0, 0))
    session.toggle_transport()
    session.advance(200)
    session.configure_recording_sync(stop_mode=RecordingStopMode.NEXT_BEAT)
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 300
    )
    session.toggle_recording()
    assert session.recording_state is RecordingState.WAITING_STOP

    session.advance(1000)
    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == 760
    interval, = session.tape(0).intervals()
    assert (interval.start, interval.duration, interval.pitch) == (100, 660, 60)
    assert session.articulators[0].live_voice is not None
    assert not any(
        getattr(message, "type") == "note_off" and getattr(message, "note") == 60
        for message in sinks[0].messages
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 1010
    )
    session.close()

def test_note_on_at_stop_boundary_is_excluded_from_half_open_recording_window():
    session, _ = make_session((0, 1000, 0, 0))
    session.toggle_transport()
    session.advance(200)
    session.configure_recording_sync(stop_mode=RecordingStopMode.NEXT_BEAT)
    session.set_recording_armed(True)
    session.toggle_recording()

    session.process_midi_message(
        mido.Message("note_on", channel=0, note=62, velocity=100),
        TICKS_PER_BEAT,
    )

    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == TICKS_PER_BEAT - 200
    assert session.tape(0).intervals() == ()
    session.close()

def test_pending_start_cancel_and_pending_stop_cancel_preserve_state():
    session, _ = make_session((0, 1000, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    session.set_recording_armed(True)
    session.toggle_recording()
    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == 0

    session.configure_recording_sync(start_mode=RecordingStartMode.IMMEDIATE)
    session.set_recording_armed(True)
    session.configure_recording_sync(stop_mode=RecordingStopMode.NEXT_BEAT)
    session.toggle_recording()
    assert session.recording_state is RecordingState.WAITING_STOP
    session.toggle_recording()
    assert session.recording_state is RecordingState.RECORDING
    assert session.record_armed
    session.set_recording_armed(False)
    session.close()

def test_reference_loop_start_uses_actual_phase_wrap_and_rejects_undefined_loop():
    session, _ = make_session((0, 1200, 0, 0))
    session.toggle_transport()
    session.advance(150)
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_REFERENCE_LOOP_START,
        reference_channel=1,
    )
    session.set_recording_armed(True)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(1200)
    assert session.recording_state is RecordingState.RECORDING
    assert session.phase_origin_tick(0) == 1200
    session.set_recording_armed(False)
    session.close()

    undefined, _ = make_session((0, 0, 0, 0))
    undefined.toggle_transport()
    undefined.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_REFERENCE_LOOP_START,
        reference_channel=1,
    )
    with pytest.raises(ValueError, match="no defined loop"):
        undefined.set_recording_armed(True)
    assert not undefined.record_armed
    undefined.close()

def test_reference_loop_stop_uses_selected_loop_wrap():
    session, _ = make_session((0, 1200, 0, 0))
    session.toggle_transport()
    session.advance(200)
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_REFERENCE_LOOP_START,
        reference_channel=1,
    )
    session.set_recording_armed(True)
    session.toggle_recording()
    assert session.recording_state is RecordingState.WAITING_STOP

    session.advance(1200)

    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == 1000
    session.close()

def test_request_on_exact_beat_waits_for_the_next_occurrence():
    session, _ = make_session((0, 1000, 0, 0))
    session.toggle_transport()
    session.advance(TICKS_PER_BEAT)
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    session.set_recording_armed(True)

    session.advance(TICKS_PER_BEAT)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(2 * TICKS_PER_BEAT)

    assert session.recording_state is RecordingState.RECORDING
    assert session.phase_origin_tick(0) == 2 * TICKS_PER_BEAT
    session.set_recording_armed(False)
    session.close()


def test_counted_start_beat_aligns_then_waits_complete_beats():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.advance(2 * TICKS_PER_BEAT + 400)
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        start_beat_count=2,
    )
    session.set_recording_armed(True)

    trigger_tick = 5 * TICKS_PER_BEAT
    session.advance(trigger_tick - 1)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(trigger_tick)

    assert session.recording_state is RecordingState.RECORDING
    assert session.phase_origin_tick(0) == trigger_tick
    session.set_recording_armed(False)
    session.close()


def test_stop_beat_uses_next_eligible_boundary_without_count():
    session, _ = make_session((0, 1000, 0, 0))
    session.toggle_transport()
    session.advance(2 * TICKS_PER_BEAT + 400)
    session.configure_recording_sync(
        start_mode=RecordingStartMode.IMMEDIATE,
        stop_mode=RecordingStopMode.NEXT_BEAT,
    )
    session.set_recording_armed(True)
    session.request_recording_stop()

    trigger_tick = 3 * TICKS_PER_BEAT
    session.advance(trigger_tick - 1)
    assert session.recording_state is RecordingState.WAITING_STOP
    session.advance(trigger_tick)

    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == trigger_tick - (
        2 * TICKS_PER_BEAT + 400
    )
    session.close()


def test_stop_after_measures_duration_from_actual_recording_start_tick():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.advance(137)
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.AFTER_DURATION,
        stop_after_ticks=4 * TICKS_PER_BEAT,
    )
    session.set_recording_armed(True)
    assert session.current_tick == 137
    assert session.recording_state is RecordingState.RECORDING

    session.advance(137 + 4 * TICKS_PER_BEAT - 1)
    assert session.recording_state is RecordingState.RECORDING
    session.advance(137 + 4 * TICKS_PER_BEAT)

    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == 4 * TICKS_PER_BEAT
    session.close()


def test_stop_after_fractional_duration_uses_exact_ticks():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.advance(137)
    duration_ticks = 4 * TICKS_PER_BEAT + 3 * TICKS_PER_BEAT // 8
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.AFTER_DURATION,
        stop_after_ticks=duration_ticks,
    )
    session.set_recording_armed(True)

    session.advance(137 + duration_ticks - 1)
    assert session.recording_state is RecordingState.RECORDING
    session.advance(137 + duration_ticks)

    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == duration_ticks
    session.close()


def test_stop_after_reconfiguration_uses_original_recording_start_tick():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.advance(100)
    session.set_recording_armed(True)
    session.advance(110)
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.AFTER_DURATION,
        stop_after_ticks=20,
    )

    session.advance(119)
    assert session.recording_state is RecordingState.RECORDING
    session.advance(120)

    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == 20
    session.close()


def test_stop_after_timer_starts_when_synchronized_recording_begins():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.advance(137)
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        stop_mode=RecordingStopMode.AFTER_DURATION,
        stop_after_ticks=TICKS_PER_BEAT // 4,
    )
    session.set_recording_armed(True)

    session.advance(TICKS_PER_BEAT - 1)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(TICKS_PER_BEAT)
    assert session.recording_state is RecordingState.RECORDING

    stop_tick = TICKS_PER_BEAT + TICKS_PER_BEAT // 4
    session.advance(stop_tick - 1)
    assert session.recording_state is RecordingState.RECORDING
    session.advance(stop_tick)

    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == TICKS_PER_BEAT // 4
    session.close()


def test_stop_after_from_gesture_start_ignores_waiting_time():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.advance(137)
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_GESTURE,
        stop_mode=RecordingStopMode.AFTER_DURATION,
        stop_after_ticks=25,
    )
    session.set_recording_armed(True)
    session.advance(200)
    assert session.recording_state is RecordingState.WAITING_START

    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 300
    )
    assert session.recording_state is RecordingState.RECORDING
    session.advance(324)
    assert session.recording_state is RecordingState.RECORDING
    session.advance(325)

    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == 25
    session.close()


def test_stop_after_from_reference_loop_start_uses_boundary_tick():
    session, _ = make_session((0, 960, 0, 0))
    session.toggle_transport()
    session.advance(137)
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_REFERENCE_LOOP_START,
        stop_mode=RecordingStopMode.AFTER_DURATION,
        reference_channel=1,
        stop_after_ticks=25,
    )
    session.set_recording_armed(True)
    session.advance(959)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(960)
    assert session.recording_state is RecordingState.RECORDING

    session.advance(984)
    assert session.recording_state is RecordingState.RECORDING
    session.advance(985)

    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == 25
    session.close()


def test_stop_after_automatically_disarms_without_silencing_live_note():
    session, sinks = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.advance(100)
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.AFTER_DURATION,
        stop_after_ticks=20,
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 110
    )

    session.advance(120)

    assert session.recording_state is RecordingState.IDLE
    assert not session.record_armed
    assert session.articulators[0].live_voice is not None
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 130
    )
    assert session.articulators[0].live_voice is None
    assert [
        (getattr(message, "type"), getattr(message, "note"))
        for message in sinks[0].messages
        if getattr(message, "type") in ("note_on", "note_off")
    ] == [("note_on", 60), ("note_off", 60)]
    interval, = session.tape(0).intervals()
    assert (interval.start, interval.duration, interval.pitch) == (10, 10, 60)
    session.close()


@pytest.mark.parametrize(
    ("beat_count", "trigger_beat"),
    [(None, 8), (1, 9), (2, 10)],
)
def test_stopped_unprocessed_boundary_aligns_counted_start(
    beat_count, trigger_beat
):
    stopped, _ = make_session((0, 0, 0, 0))
    stopped.advance(8 * TICKS_PER_BEAT)
    stopped.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        start_beat_count=beat_count,
    )
    stopped.set_recording_armed(True)
    stopped.toggle_transport()

    trigger_tick = trigger_beat * TICKS_PER_BEAT
    if beat_count is None:
        assert stopped.recording_state is RecordingState.RECORDING
    else:
        assert stopped.recording_state is RecordingState.WAITING_START
        stopped.advance(trigger_tick - 1)
        assert stopped.recording_state is RecordingState.WAITING_START
        stopped.advance(trigger_tick)
        assert stopped.recording_state is RecordingState.RECORDING
    assert stopped.phase_origin_tick(0) == trigger_tick
    stopped.set_recording_armed(False)
    stopped.close()


def test_stopped_half_beat_excludes_partial_beat_from_counted_start():
    session, _ = make_session((0, 0, 0, 0))
    session.advance(8 * TICKS_PER_BEAT + TICKS_PER_BEAT // 2)
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        start_beat_count=1,
    )
    session.set_recording_armed(True)
    session.toggle_transport()

    trigger_tick = 10 * TICKS_PER_BEAT
    session.advance(trigger_tick - 1)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(trigger_tick)
    assert session.recording_state is RecordingState.RECORDING
    assert session.phase_origin_tick(0) == trigger_tick
    session.set_recording_armed(False)
    session.close()


def test_counted_start_pauses_while_transport_is_stopped():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.advance(200)
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        start_beat_count=2,
    )
    session.set_recording_armed(True)
    scheduled_tick = 3 * TICKS_PER_BEAT

    session.toggle_transport()
    assert session.recording_state is RecordingState.WAITING_START
    stopped_tick = session.current_tick
    session.toggle_transport()
    assert session.current_tick == stopped_tick
    session.advance(scheduled_tick - 1)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(scheduled_tick)
    assert session.recording_state is RecordingState.RECORDING
    assert session.phase_origin_tick(0) == scheduled_tick
    session.set_recording_armed(False)
    session.close()


def test_start_beat_does_not_repeat_a_boundary_processed_before_stop():
    processed, _ = make_session((0, 0, 0, 0))
    processed.toggle_transport()
    processed.advance(8 * TICKS_PER_BEAT)
    processed.toggle_transport()
    processed.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    processed.set_recording_armed(True)
    processed.toggle_transport()

    assert processed.recording_state is RecordingState.WAITING_START
    processed.advance(9 * TICKS_PER_BEAT - 1)
    assert processed.recording_state is RecordingState.WAITING_START
    processed.advance(9 * TICKS_PER_BEAT)
    assert processed.recording_state is RecordingState.RECORDING
    processed.set_recording_armed(False)
    processed.close()

def test_next_beat_boundary_is_not_missed_by_large_tick_advance():
    session, _ = make_session((0, 0, 0, 0))
    session.toggle_transport()
    session.advance(100)
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    session.set_recording_armed(True)

    session.advance(TICKS_PER_BEAT + 25)

    assert session.recording_state is RecordingState.RECORDING
    assert session.phase_origin_tick(0) == TICKS_PER_BEAT
    assert session.tape(0).length_ticks == 25
    session.set_recording_armed(False)
    session.close()

def test_pending_start_freezes_across_transport_stop_and_uses_next_future_boundary():
    session, _ = make_session((0, 1000, 0, 0))
    session.toggle_transport()
    session.advance(200)
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    session.set_recording_armed(True)
    session.advance(500)
    session.toggle_transport()
    assert session.recording_state is RecordingState.WAITING_START

    session.toggle_transport()
    session.advance(TICKS_PER_BEAT)
    assert session.recording_state is RecordingState.RECORDING
    assert session.phase_origin_tick(0) == TICKS_PER_BEAT
    session.set_recording_armed(False)
    session.close()

def test_pending_stop_freezes_across_transport_stop_and_resumes_to_scheduled_boundary():
    session, _ = make_session((0, 1000, 0, 0))
    session.toggle_transport()
    session.advance(200)
    session.configure_recording_sync(stop_mode=RecordingStopMode.NEXT_BEAT)
    session.set_recording_armed(True)
    session.advance(500)
    session.toggle_recording()
    assert session.recording_state is RecordingState.WAITING_STOP

    session.toggle_transport()
    session.toggle_transport()
    session.advance(TICKS_PER_BEAT)

    assert session.recording_state is RecordingState.IDLE
    assert session.tape(0).length_ticks == TICKS_PER_BEAT - 200
    session.close()

def test_reference_loop_change_cancels_pending_start():
    session, _ = make_session((0, 1000, 0, 0))
    session.toggle_transport()
    session.advance(100)
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_REFERENCE_LOOP_START,
        reference_channel=1,
    )
    session.set_recording_armed(True)
    session.clear_tape(1)

    assert session.recording_state is RecordingState.IDLE
    assert not session.record_armed
    session.close()

def test_recording_is_global_focused_and_overwrite_resets_before_channel_change():
    session, _ = make_session()
    session.toggle_mode()
    assert session.mode is RecordMode.OVERWRITE
    assert session.record_armed
    assert session.recorder(0).mode is RecordMode.OVERWRITE
    assert session.recorder(0).record_armed

    session.select_channel(1)
    assert session.active_channel == 1
    assert session.mode is RecordMode.OVERDUB
    assert session.recorder(0).mode is RecordMode.OVERDUB
    assert not session.recorder(0).record_armed
    assert session.recorder(1).record_armed
    assert not session.recorder(2).record_armed

    session.toggle_recording()
    assert not session.record_armed
    assert not session.recorder(1).record_armed
    session.close()


def test_pitch_replace_preserves_mode_on_channel_change_and_does_not_define_empty_loop():
    session, sinks = make_session((0, 0, 100, 100))
    session.toggle_transport()
    session.toggle_pitch_replace()
    assert session.record_armed and session.mode is RecordMode.REPLACE_PITCH
    session.process_midi_message(mido.Message("note_on", note=64, velocity=100), 10)
    session.process_midi_message(mido.Message("note_off", note=64), 20)
    assert session.tape(0).length_ticks == 0
    assert session.tape(0).intervals() == ()
    assert sinks[0].messages == [
        mido.Message("note_on", channel=0, note=64, velocity=100),
        mido.Message("note_off", channel=0, note=64, velocity=0),
    ]
    session.select_channel(1)
    assert session.mode is RecordMode.REPLACE_PITCH
    assert session.record_armed and session.recorder(1).record_armed
    session.toggle_pitch_replace()
    assert session.mode is RecordMode.OVERDUB
    session.process_midi_message(mido.Message("note_on", note=67, velocity=100), 30)
    session.process_midi_message(mido.Message("note_off", note=67), 40)
    session.toggle_recording()
    assert [(n.start, n.duration, n.pitch) for n in session.tape(1).intervals()] == [
        (10, 10, 67)
    ]
    session.close()


def test_pitch_replace_respects_delayed_recording_start():
    session, _ = make_session((1000, 1000, 1000, 1000))
    session.tape(0).insert(IntervalInsert(0, 800, 60, 90, 1))
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_GESTURE)
    session.toggle_transport()
    session.process_midi_message(mido.Message("note_on", note=62, velocity=100), 10)
    session.toggle_pitch_replace()
    session.process_midi_message(mido.Message("note_on", note=64, velocity=100), 20)
    assert session.tape(0).intervals()[0].pitch == 60
    session.process_midi_message(mido.Message("note_off", note=64), 30)
    session.process_midi_message(mido.Message("note_off", note=62), 40)
    session.process_midi_message(mido.Message("note_on", note=65, velocity=100), 50)
    assert session.tape(0).intervals()[0].pitch == 65
    session.close()


def test_switching_from_loop_definition_to_pitch_replace_commits_prior_recording():
    session, _ = make_session((0, 100, 100, 100))
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(mido.Message("note_on", note=60, velocity=90), 10)
    session.advance(30)
    session.toggle_pitch_replace()
    assert session.loop_definition_channel is None
    assert session.tape(0).length_ticks == 30
    assert [(n.start, n.duration, n.pitch) for n in session.tape(0).intervals()] == [
        (10, 20, 60)
    ]
    session.close()

def test_channel_change_preserves_recording_sync_settings_and_reference():
    session, _ = make_session()
    session.select_channel(1)
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_REFERENCE_LOOP_START,
        reference_channel=0,
    )
    session.set_recording_armed(True)
    session.select_channel(2)

    assert session.active_channel == 2
    assert session.record_armed
    assert session.start_mode is RecordingStartMode.IMMEDIATE
    assert session.stop_mode is RecordingStopMode.NEXT_REFERENCE_LOOP_START
    assert session.reference_channel == 0
    assert session.recording_state is RecordingState.RECORDING

    session.close()


@pytest.mark.parametrize(
    ("start_mode", "stop_mode"),
    [
        (
            RecordingStartMode.NEXT_REFERENCE_LOOP_START,
            RecordingStopMode.IMMEDIATE,
        ),
        (
            RecordingStartMode.IMMEDIATE,
            RecordingStopMode.NEXT_REFERENCE_LOOP_START,
        ),
    ],
)
def test_arming_rejects_self_reference_boundaries_without_changing_state(
    start_mode, stop_mode
):
    session, _ = make_session()
    session.configure_recording_sync(
        start_mode=start_mode,
        stop_mode=stop_mode,
        reference_channel=0,
    )

    with pytest.raises(
        ValueError,
        match="recording channel cannot use itself as the reference channel",
    ):
        session.set_recording_armed(True)

    assert not session.record_armed
    assert session.recording_state is RecordingState.IDLE
    session.close()


def test_armed_channel_change_rejects_a_self_referencing_target():
    session, _ = make_session()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_REFERENCE_LOOP_START,
        reference_channel=0,
    )
    session.select_channel(1)
    session.set_recording_armed(True)

    with pytest.raises(ValueError, match="cannot use itself as the reference channel"):
        session.select_channel(0)

    assert session.active_channel == 1
    assert session.record_armed
    assert session.recording_state is RecordingState.RECORDING
    session.close()


def test_sync_configuration_cannot_make_an_active_recording_self_referential():
    session, _ = make_session()
    session.set_recording_armed(True)

    with pytest.raises(ValueError, match="cannot use itself as the reference channel"):
        session.configure_recording_sync(
            stop_mode=RecordingStopMode.NEXT_REFERENCE_LOOP_START,
            reference_channel=0,
        )

    assert session.stop_mode is RecordingStopMode.IMMEDIATE
    assert session.reference_channel is None
    assert session.record_armed
    session.close()

def test_four_channel_focus_change_does_not_change_other_channel_playback():
    session, sinks = make_session()
    session.tape(2).insert(IntervalInsert(120, 240, 72, 90, 7))
    session.toggle_transport()
    session.advance(120)
    session.select_channel(3)
    session.advance(360)

    assert [
        (getattr(message, "type"), getattr(message, "note"))
        for message in sinks[2].messages
    ] == [
        ("note_on", 72),
        ("note_off", 72),
    ]
    assert session.active_channel == 3
    session.close()

def test_input_from_any_midi_channel_records_only_on_selected_loop():
    session, sinks = make_session()
    session.toggle_transport()
    session.toggle_recording()
    session.process_midi_message(
        mido.Message("note_on", channel=7, note=64, velocity=100), 0
    )
    session.process_midi_message(
        mido.Message("note_off", channel=7, note=64, velocity=0), 480
    )

    intervals = session.tape(0).intervals()
    assert [(item.start, item.duration, item.pitch) for item in intervals] == [
        (0, 480, 64)
    ]
    assert [
        (getattr(message, "type"), getattr(message, "channel"))
        for message in sinks[0].messages
    ] == [
        ("note_on", 0),
        ("note_off", 0),
    ]
    assert all(not sink.messages for sink in sinks[1:])
    session.close()


def test_reset_rephases_all_loops_and_only_retriggers_phase_zero_onsets():
    session, sinks = make_session((1000, 1200, 600, 800))
    onset = session.tape(0).insert(IntervalInsert(0, 800, 60, 90, 1))
    spanning = session.tape(1).insert(IntervalInsert(1100, 200, 64, 80, 2))
    session.toggle_transport()
    session.advance(500)

    session.reset(500)

    assert session.current_tick == 500
    assert session.musical_tick == 0
    assert tuple(session.phase_origin_tick(index) for index in range(4)) == (
        500,
        500,
        500,
        500,
    )
    assert tuple(session.tape(index).length_ticks for index in range(4)) == (
        1000,
        1200,
        600,
        800,
    )
    assert session.tape(0).intervals() == (onset,)
    assert session.tape(1).intervals() == (spanning,)
    assert session.transport_running
    assert [
        (getattr(message, "type"), getattr(message, "note"))
        for message in sinks[0].messages
    ] == [
        ("note_on", 60),
        ("note_off", 60),
        ("note_on", 60),
    ]
    assert not any(getattr(message, "type") == "note_on" for message in sinks[1].messages)
    session.close()


def test_reset_rephases_free_recorded_loop_and_beat_synchronization():
    session, _ = make_session((0, 960, 600, 800))
    session.tape(1).insert(IntervalInsert(25, 50, 64, 80, 1))
    session.toggle_transport()
    session.advance(TICKS_PER_BEAT // 2)
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90),
        TICKS_PER_BEAT // 2 + 20,
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0),
        TICKS_PER_BEAT // 2 + 70,
    )
    session.advance(1680)
    session.set_recording_armed(False)

    original_lengths = tuple(session.tape(i).length_ticks for i in range(4))
    original_intervals = tuple(session.tape(i).intervals() for i in range(4))
    assert session.phase_origin_tick(0) == TICKS_PER_BEAT // 2
    assert original_lengths[0] == 1200
    assert original_intervals[0][0].start == 20

    session.reset(2000)

    assert session.musical_tick == 0
    assert tuple(session.phase_origin_tick(i) for i in range(4)) == (2000,) * 4
    assert tuple(session.tape(i).length_ticks for i in range(4)) == original_lengths
    assert tuple(session.tape(i).intervals() for i in range(4)) == original_intervals

    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_BEAT,
        stop_mode=RecordingStopMode.NEXT_BEAT,
    )
    session.set_recording_armed(True)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(2000 + TICKS_PER_BEAT - 1)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(2000 + TICKS_PER_BEAT)
    assert session.recording_state is RecordingState.RECORDING
    session.request_recording_stop()
    assert session.recording_state is RecordingState.WAITING_STOP
    session.advance(2000 + 2 * TICKS_PER_BEAT)
    assert session.recording_state is RecordingState.IDLE
    assert session.current_tick == 2000 + 2 * TICKS_PER_BEAT
    session.close()


def test_reset_while_paused_keeps_transport_stopped_and_live_note_state():
    session, sinks = make_session()
    session.tape(0).insert(IntervalInsert(0, 100, 60, 90, 1))
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=67, velocity=88), 0
    )

    session.reset(0)

    assert not session.transport_running
    assert session.articulators[0].live_voice is not None
    assert [
        (getattr(message, "type"), getattr(message, "note"))
        for message in sinks[0].messages
    ] == [("note_on", 67)]
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=67, velocity=0), 0
    )
    assert [
        (getattr(message, "type"), getattr(message, "note"))
        for message in sinks[0].messages
    ] == [("note_on", 67), ("note_off", 67)]
    session.close()


def test_immediate_reset_coincident_with_processed_automatic_reset_is_coalesced():
    session, sinks = make_session()
    session.tape(0).insert(IntervalInsert(0, 200, 60, 90, 1))
    session.configure_reset(ResetMode.BEAT, interval_beats=1)
    session.toggle_transport()
    session.advance(500)

    session.advance(TICKS_PER_BEAT)
    note_ons_before_manual_reset = sum(
        getattr(message, "type") == "note_on" for message in sinks[0].messages
    )
    session.reset(TICKS_PER_BEAT)

    assert session.musical_tick == 0
    assert sum(
        getattr(message, "type") == "note_on" for message in sinks[0].messages
    ) == note_ons_before_manual_reset
    session.close()


def test_reset_cancels_pending_start_and_commits_active_and_pending_stop_recording():
    pending, _ = make_session((0, 1000, 0, 0))
    pending.toggle_transport()
    pending.advance(100)
    pending.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    pending.set_recording_armed(True)
    pending.reset(200)
    assert pending.recording_state is RecordingState.IDLE
    assert not pending.record_armed
    assert pending.tape(0).length_ticks == 0
    pending.close()

    for stop_mode in (RecordingStopMode.IMMEDIATE, RecordingStopMode.NEXT_BEAT):
        session, _ = make_session((0, 1000, 0, 0))
        session.toggle_transport()
        session.set_recording_armed(True)
        session.process_midi_message(
            mido.Message("note_on", channel=0, note=60, velocity=90), 100
        )
        if stop_mode is RecordingStopMode.NEXT_BEAT:
            session.configure_recording_sync(stop_mode=stop_mode)
            session.request_recording_stop()
            assert session.recording_state is RecordingState.WAITING_STOP

        session.reset(300)

        assert session.recording_state is RecordingState.IDLE
        assert not session.record_armed
        (interval,) = session.tape(0).intervals()
        assert (interval.start, interval.duration) == (100, 200)
        session.close()


def test_automatic_reset_wins_when_recording_start_is_due_at_the_same_tick():
    session, _ = make_session((0, 960, 0, 0))
    session.configure_reset(ResetMode.BEAT, interval_beats=1)
    session.toggle_transport()
    session.configure_recording_sync(start_mode=RecordingStartMode.NEXT_BEAT)
    session.set_recording_armed(True)

    session.advance(TICKS_PER_BEAT)

    assert session.current_tick == TICKS_PER_BEAT
    assert session.position_origin_tick == TICKS_PER_BEAT
    assert session.recording_state is RecordingState.IDLE
    assert not session.record_armed
    assert not session.recorder(0).record_armed
    assert session.tape(0).length_ticks == 0
    session.close()


def test_reset_during_cycle_stop_wait_commits_and_clears_recording_request():
    session, _ = make_session((0, 960, 0, 0))
    session.toggle_transport()
    session.configure_recording_sync(
        stop_mode=RecordingStopMode.NEXT_GESTURE,
        stop_gesture_cycle=True,
    )
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", note=60, velocity=90), 10
    )
    session.process_midi_message(mido.Message("note_off", note=60), 20)
    assert session.recording_state is RecordingState.WAITING_STOP

    session.reset(30)

    assert session.recording_state is RecordingState.IDLE
    assert not session.record_armed
    assert session.tape(0).length_ticks == 30
    (interval,) = session.tape(0).intervals()
    assert (interval.start, interval.duration, interval.pitch) == (10, 10, 60)
    session.close()


def test_reset_commits_actual_duration_of_a_new_loop_definition():
    session, _ = make_session((0, 1000, 0, 0))
    session.toggle_transport()
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=62, velocity=80), 100
    )

    session.reset(300)

    assert session.tape(0).length_ticks == 300
    (interval,) = session.tape(0).intervals()
    assert (interval.start, interval.duration) == (100, 200)
    assert session.loop_definition_channel is None
    session.close()


def test_recurring_beat_reset_survives_large_advances_and_transport_pause():
    session, _ = make_session()
    session.configure_reset(ResetMode.BEAT, interval_beats=1)
    session.toggle_transport()
    session.advance(500)
    session.toggle_transport()
    session.advance(500)
    assert session.musical_tick == 500

    session.toggle_transport()
    session.advance(2500)

    assert session.current_tick == 2500
    assert session.musical_tick == 580
    assert session.phase_origin_tick(0) == 1920
    assert session.reset_mode is ResetMode.BEAT
    session.close()


def test_manual_reset_restarts_beat_reset_schedule_from_new_origin():
    session, _ = make_session()
    session.configure_reset(ResetMode.BEAT, interval_beats=1)
    session.toggle_transport()
    session.advance(500)
    session.reset(500)
    session.advance(500 + TICKS_PER_BEAT - 1)

    assert session.musical_tick == TICKS_PER_BEAT - 1
    assert session.reset_mode is ResetMode.BEAT
    session.advance(500 + TICKS_PER_BEAT)
    assert session.musical_tick == 0
    assert session.reset_mode is ResetMode.BEAT
    session.reset(1500)
    session.advance(1500 + TICKS_PER_BEAT - 1)
    assert session.musical_tick == TICKS_PER_BEAT - 1
    session.advance(1500 + TICKS_PER_BEAT)
    assert session.musical_tick == 0
    session.configure_reset(ResetMode.OFF)
    session.close()


def test_fractional_beat_reset_uses_multiples_from_its_origin():
    session, _ = make_session()
    interval_ticks = 3 * TICKS_PER_BEAT + 3 * TICKS_PER_BEAT // 8
    session.toggle_transport()
    session.configure_reset(ResetMode.BEAT, interval_ticks=interval_ticks)

    session.advance(interval_ticks - 1)
    assert session.musical_tick == interval_ticks - 1
    session.advance(interval_ticks)
    assert session.musical_tick == 0
    assert session.phase_origin_tick(0) == interval_ticks

    session.advance(2 * interval_ticks)
    assert session.musical_tick == 0
    assert session.phase_origin_tick(0) == 2 * interval_ticks
    session.close()


def test_fractional_reset_alignment_uses_the_next_origin_relative_multiple():
    session, _ = make_session()
    interval_ticks = 3 * TICKS_PER_BEAT + 3 * TICKS_PER_BEAT // 8
    session.toggle_transport()
    session.advance(10 * TICKS_PER_BEAT + TICKS_PER_BEAT // 2)
    session.configure_reset(ResetMode.BEAT, interval_ticks=interval_ticks)

    next_multiple = 4 * interval_ticks
    session.advance(next_multiple - 1)
    assert session.musical_tick == next_multiple - 1
    session.advance(next_multiple)
    assert session.musical_tick == 0
    assert session.phase_origin_tick(0) == next_multiple
    session.close()


def test_changing_reset_interval_selects_next_origin_relative_multiple():
    session, _ = make_session()
    session.toggle_transport()
    session.advance(10 * TICKS_PER_BEAT + TICKS_PER_BEAT // 2)
    session.configure_reset(ResetMode.BEAT, interval_ticks=4 * TICKS_PER_BEAT)
    session.advance(12 * TICKS_PER_BEAT - 1)
    assert session.musical_tick == 12 * TICKS_PER_BEAT - 1
    session.advance(12 * TICKS_PER_BEAT)
    assert session.musical_tick == 0
    session.close()


def test_manual_reset_coincident_with_automatic_boundary_runs_once():
    session, sinks = make_session()
    session.tape(0).insert(IntervalInsert(0, 200, 60, 90, 1))
    session.configure_reset(ResetMode.BEAT, interval_beats=1)
    session.toggle_transport()
    session.advance(500)

    session.reset(TICKS_PER_BEAT)
    session.advance(TICKS_PER_BEAT)

    assert sum(
        getattr(message, "type") == "note_on" for message in sinks[0].messages
    ) == 2
    assert sum(
        getattr(message, "type") == "note_off" for message in sinks[0].messages
    ) == 1
    assert session.musical_tick == 0
    session.close()


def test_loop_reset_repeats_at_reference_wraps_and_reference_changes_reschedule():
    session, _ = make_session((1000, 1200, 600, 800))
    session.configure_recording_sync(reference_channel=0)
    session.configure_reset(ResetMode.LOOP)
    session.toggle_transport()
    session.advance(400)
    session.configure_recording_sync(reference_channel=1)
    session.advance(1000)
    assert session.musical_tick == 1000
    assert session.phase_origin_tick(0) == 0

    session.advance(2500)
    assert session.current_tick == 2500
    assert session.musical_tick == 100
    assert session.phase_origin_tick(0) == 2400
    assert session.phase_origin_tick(1) == 2400
    assert session.reset_mode is ResetMode.LOOP
    session.close()


def test_loop_reset_waits_for_future_wrap_after_paused_transport_resumes():
    session, _ = make_session((1000, 1200, 600, 800))
    session.configure_recording_sync(reference_channel=0)
    session.configure_reset(ResetMode.LOOP)
    session.toggle_transport()
    session.advance(400)
    session.toggle_transport()
    session.toggle_transport()
    session.advance(999)

    assert session.musical_tick == 999
    session.advance(1000)

    assert session.musical_tick == 0
    assert session.phase_origin_tick(0) == 1000
    session.close()


def test_loop_reset_accepts_empty_defined_reference_and_disables_when_cleared():
    session, _ = make_session((1000, 0, 600, 800))
    session.configure_recording_sync(reference_channel=0)
    session.configure_reset(ResetMode.LOOP)
    assert session.reset_mode is ResetMode.LOOP

    session.clear_tape(0)

    assert session.reset_mode is ResetMode.OFF
    session.close()


def test_transpose_offset_initialization_and_retrieval():
    session, _ = make_session()
    for channel in range(4):
        assert session.transpose_offset(channel) == 0
    session.close()


def test_transpose_offset_set_and_persist_per_channel():
    session, _ = make_session()
    session.set_transpose_offset(0, 5)
    session.set_transpose_offset(1, -3)
    session.set_transpose_offset(2, 12)

    assert session.transpose_offset(0) == 5
    assert session.transpose_offset(1) == -3
    assert session.transpose_offset(2) == 12
    assert session.transpose_offset(3) == 0
    session.close()


def test_transpose_offset_adjust_delta():
    session, _ = make_session()
    assert session.adjust_transpose_offset(0, 7) == 7
    assert session.adjust_transpose_offset(0, -3) == 4
    assert session.adjust_transpose_offset(0, -4) == 0
    assert session.adjust_transpose_offset(0, 1) == 1
    assert session.transpose_offset(0) == 1
    session.close()


def test_transpose_offset_syncs_to_articulator():
    session, _ = make_session()
    session.set_transpose_offset(0, 5)

    assert session.articulators[0].transpose_offset == 5

    session.set_transpose_offset(0, -7)
    assert session.articulators[0].transpose_offset == -7
    session.close()


def test_transpose_offset_validation():
    session, _ = make_session()

    with pytest.raises(TypeError):
        session.set_transpose_offset(0, cast(Any, "5"))

    with pytest.raises(TypeError):
        session.adjust_transpose_offset(0, cast(Any, 3.5))

    session.close()


def _note_ons(sink: CollectingMidiSink) -> list[int]:
    return [message.note for message in sink.messages if message.type == "note_on"]


def test_copy_loop_copies_length_notes_origin_and_transpose():
    session, _ = make_session((960, 480, 960, 960))
    session.tape(1).insert(IntervalInsert(0, 240, 60, 90, 1))
    session.tape(1).insert(IntervalInsert(240, 120, 64, 70, 2))
    session.advance(300)
    session.coordinator.set_phase_origin(1, 300, 200)
    session.set_transpose_offset(1, 3)

    session.copy_loop(1, 0)

    destination = session.tape(0)
    assert destination.length_ticks == 480
    assert [
        (i.start, i.duration, i.pitch, i.velocity) for i in destination.intervals()
    ] == [(0, 240, 60, 90), (240, 120, 64, 70)]
    assert {i.gesture_id for i in destination.intervals()}.isdisjoint({1, 2})
    assert session.phase_origin_tick(0) == session.phase_origin_tick(1) == 200
    assert session.transpose_offset(0) == 3
    assert [i.gesture_id for i in session.tape(1).intervals()] == [1, 2]
    session.close()


def test_transfer_echo_replaces_with_shifted_circular_snapshot_and_manual_undo():
    session, _ = make_session((960, 480, 960, 960))
    for data in ((100, 50, 60, 90, 7), (150, 50, 62, 80, 7),
                 (600, 200, 65, 70, 8)):
        session.tape(0).insert(IntervalInsert(*data))
    previous = session.tape(1).insert(IntervalInsert(0, 20, 50, 60, 12))
    source = session.tape(0).snapshot()
    before = session.tape(1).snapshot()
    session.advance(300)
    session.coordinator.set_phase_origin(0, 300, 180)
    session.set_phase_offset(0, 200)
    session.set_transpose_offset(0, 5)
    session.set_transpose_offset(1, -2)

    session.transfer_echo(0, 1, 300)

    copied = session.tape(1).intervals()
    assert session.tape(0).snapshot() == source
    assert session.tape(1).length_ticks == 960
    assert [(n.start, n.duration, n.pitch, n.velocity) for n in copied] == [
        (400, 50, 60, 90), (450, 50, 62, 80), (900, 200, 65, 70)
    ]
    assert copied[0].gesture_id == copied[1].gesture_id != copied[2].gesture_id
    assert {item.gesture_id for item in copied}.isdisjoint({7, 8, 12})
    assert all(item.id > previous.id for item in copied)
    assert session.phase_origin_tick(1) == session.phase_origin_tick(0) == 180
    assert session.phase_offset_tick(1) == session.phase_offset_tick(0) == 200
    assert session.transpose_offset(1) == -2
    assert session.can_undo(1)
    session.undo(1)
    assert session.tape(1).snapshot() == before
    session.close()


def test_transfer_echo_allows_recording_source_but_rejects_recording_destination():
    from py_seq.four_channel_session import SessionOperationRejected

    session, _ = make_session((960, 960, 960, 960))
    session.tape(0).insert(IntervalInsert(0, 100, 60, 90, 1))
    session.set_recording_armed(True)
    session.transfer_echo(0, 1, 240)
    assert session.tape(1).intervals()[0].start == 240
    with pytest.raises(SessionOperationRejected, match="recording"):
        session.transfer_echo(1, 0, 240)
    session.set_recording_armed(False)
    session.close()


def test_transfer_echo_snapshots_committed_source_while_note_is_pending():
    session, _ = make_session((960, 960, 960, 960))
    session.tape(0).insert(IntervalInsert(100, 50, 60, 90, 7))
    session.toggle_transport()
    session.set_recording_armed(True)
    session.process_midi_message(mido.Message("note_on", note=64, velocity=80), 10)
    session.transfer_echo(0, 1, 240)
    copied = session.tape(1).snapshot()
    assert [(n.start, n.pitch) for n in copied.intervals] == [(340, 60)]

    session.process_midi_message(mido.Message("note_off", note=64), 20)
    assert len(session.tape(0).intervals()) == 2
    assert session.tape(1).snapshot() == copied
    assert copied.intervals[0].gesture_id not in {
        item.gesture_id for item in session.tape(0).intervals()
    }
    session.set_recording_armed(False)
    session.close()


def test_transfer_echo_keeps_transport_running_when_source_is_suspended():
    session, _ = make_session((960, 960, 960, 960))
    session.tape(0).insert(IntervalInsert(0, 100, 60, 90, 1))
    session.toggle_transport()
    for channel in (0, 2, 3):
        session.coordinator.suspend_playback(channel, 0)
    session.transfer_echo(0, 1, 240)
    assert session.transport_running
    assert session.schedulers[1].running
    session.close()


def test_erode_gate_splits_gesture_without_retriggering_surviving_material():
    session, sinks = make_session((960, 960, 960, 960))
    original = session.tape(1).insert(IntervalInsert(0, 800, 60, 90, 7))
    session.toggle_transport()
    session.advance(100)
    removed = session.erode_gate(1, session.tape(1).revision, ((240, 240),))
    intervals = session.tape(1).intervals()
    assert removed == 240
    assert [(n.start, n.duration) for n in intervals] == [(0, 240), (480, 320)]
    assert intervals[0].id == original.id
    assert intervals[0].gesture_id != intervals[1].gesture_id
    assert [(m.type, m.note) for m in sinks[1].messages if m.type in ("note_on", "note_off")] == [
        ("note_on", 60)
    ]
    session.advance(480)
    assert [(m.type, m.note) for m in sinks[1].messages if m.type in ("note_on", "note_off")] == [
        ("note_on", 60), ("note_off", 60), ("note_on", 60)
    ]
    session.close()


def test_erode_gate_rejects_stale_or_unoccupied_plan_and_preserves_undo():
    from py_seq.four_channel_session import SessionOperationRejected

    session, _ = make_session((960, 960, 960, 960))
    tape = session.tape(1)
    tape.insert(IntervalInsert(0, 240, 60, 90, 7))
    session.extend_loop(1, 10)
    before = tape.snapshot()
    assert session.can_undo(1)
    with pytest.raises(SessionOperationRejected, match="stale"):
        session.erode_gate(1, tape.revision - 1, ((0, 10),))
    with pytest.raises(SessionOperationRejected, match="occupied"):
        session.erode_gate(1, tape.revision, ((230, 20),))
    assert tape.snapshot() == before
    assert session.can_undo(1)
    session.erode_gate(1, tape.revision, ((20, 10),))
    assert not session.can_undo(1)
    session.close()


def test_erode_gate_handles_wrap_and_single_tick_holes():
    session, _ = make_session((960, 960, 960, 960))
    tape = session.tape(1)
    tape.insert(IntervalInsert(800, 300, 60, 90, 7))
    assert session.erode_gate(1, tape.revision, ((100, 20), (800, 1))) == 21
    intervals = tape.intervals()
    assert sum(n.duration for n in intervals) == 279
    assert all((n.pitch, n.velocity) == (60, 90) for n in intervals)
    assert tape.at(100) is None and tape.at(800) is None
    assert tape.at(99) is not None and tape.at(801) is not None
    session.close()


def test_copy_preserves_distinct_stored_phase_and_playhead():
    session, _ = make_session((960, 960, 960, 960))
    session.advance(300)
    session.set_phase_offset(1, 200)
    session.copy_loop(1, 0)
    assert session.phase_offset_tick(0) == 200
    assert session.phase_origin_tick(0) == session.phase_origin_tick(1) == 0
    session.reset(300)
    assert (300 - session.phase_origin_tick(0)) % 960 == 200
    assert (300 - session.phase_origin_tick(1)) % 960 == 200
    session.close()


def test_copy_loop_rejects_same_channel_and_busy_recording():
    session, _ = make_session()
    with pytest.raises(ValueError):
        session.copy_loop(0, 0)
    session.set_recording_armed(True)
    with pytest.raises(RuntimeError):
        session.copy_loop(1, 0)
    session.set_recording_armed(False)
    session.close()


def test_copy_loop_from_empty_source_clears_destination():
    session, _ = make_session((960, 480, 960, 960))
    session.tape(0).insert(IntervalInsert(0, 100, 60, 90, 1))

    session.copy_loop(1, 0)

    assert session.tape(0).intervals() == ()
    assert session.tape(0).length_ticks == 480
    session.close()


def test_copy_loop_mid_note_while_running_waits_for_next_note_start():
    session, sinks = make_session((960, 960, 960, 960))
    session.tape(1).insert(IntervalInsert(0, 480, 64, 80, 1))
    session.toggle_transport()
    session.advance(100)

    session.copy_loop(1, 0)
    session.advance(959)
    assert _note_ons(sinks[0]) == []

    session.advance(960)
    assert _note_ons(sinks[0]) == [64]
    session.close()


def test_shift_phase_is_cumulative_wraps_and_leaves_tapes_and_other_channels_unchanged():
    session, _ = make_session((960, 960, 960, 960))
    session.tape(0).insert(IntervalInsert(0, 240, 60, 90, 1))
    session.tape(1).insert(IntervalInsert(100, 100, 62, 90, 2))
    session.advance(1000)
    tapes_before = tuple(tape.snapshot() for tape in session.tapes)
    other_origins = tuple(session.phase_origin_tick(i) for i in (1, 2, 3))

    session.shift_phase(0, 240)
    assert session.phase_origin_tick(0) == -240
    session.shift_phase(0, -480)
    assert session.phase_origin_tick(0) == 240
    session.shift_phase(0, 2160)
    assert session.phase_origin_tick(0) == -1920

    assert tuple(tape.snapshot() for tape in session.tapes) == tapes_before
    assert tuple(session.phase_origin_tick(i) for i in (1, 2, 3)) == other_origins
    session.close()


def test_shift_phase_reconciles_running_note_without_retrigger():
    session, sinks = make_session((960, 960, 960, 960))
    session.tape(0).insert(IntervalInsert(0, 480, 60, 90, 1))
    session.tape(0).insert(IntervalInsert(480, 480, 62, 90, 2))
    session.toggle_transport()
    session.advance(1000)
    seen = len(sinks[0].messages)

    session.shift_phase(0, 400)
    assert len(sinks[0].messages) == seen

    session.shift_phase(0, 100)
    messages = [
        (m.type, m.note)
        for m in sinks[0].messages[seen:]
        if m.type in ("note_on", "note_off")
    ]
    assert messages == [("note_off", 60)]

    session.advance(1901)
    assert [m.note for m in sinks[0].messages[seen:] if m.type == "note_on"] == [60, 62]
    session.close()

def test_phase_offset_reschedules_copy_deferred_playback():
    session, sinks = make_session((960, 960, 960, 960))
    session.tape(0).insert(IntervalInsert(0, 480, 60, 90, 1))
    session.toggle_transport()
    session.advance(100)
    session.copy_loop(0, 1)
    assert not session.schedulers[1].running
    session.set_phase_offset(1, 200, immediate=True)
    session.advance(759)
    assert _note_ons(sinks[1]) == []
    session.advance(760)
    assert _note_ons(sinks[1]) == [60]
    session.close()


def test_shift_phase_rejects_undefined_loop_and_recording_channels():
    session, _ = make_session((0, 960, 960, 960))
    with pytest.raises(RuntimeError):
        session.shift_phase(0, 240)

    session, _ = make_session((960, 960, 960, 960))
    session.set_recording_armed(True)
    with pytest.raises(RuntimeError):
        session.shift_phase(session.active_channel, 240)
    session.set_recording_armed(False)
    session.close()


def test_global_reset_preserves_phase_displacements():
    session, _ = make_session((960, 960, 960, 960))
    session.advance(1000)
    session.shift_phase(0, 240)
    session.shift_phase(1, -120)

    session.reset(1000)

    assert tuple(session.phase_origin_tick(i) for i in range(4)) == (760, 160, 1000, 1000)
    assert tuple(session.phase_offset_tick(i) for i in range(4)) == (240, 840, 0, 0)
    session.close()


@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize("hard", [False, True])
def test_reset_moves_only_unlocked_playheads_and_preserves_locked_articulation(running, hard):
    session, sinks = make_session((960, 960, 960, 960))
    for channel, pitch in ((0, 60), (1, 62)):
        session.tape(channel).insert(IntervalInsert(0, 960, pitch, 90, channel + 1))
        session.set_phase_offset(channel, 240)
    session.set_phase_locked(1, True)
    if running:
        session.toggle_transport()
    session.advance(100)
    before = [len(sink.messages) for sink in sinks]
    session.reset(100, hard=hard)
    assert session.phase_offset_tick(0) == (0 if hard else 240)
    assert session.phase_offset_tick(1) == 240
    assert (100 - session.phase_origin_tick(0)) % 960 == (0 if hard else 240)
    assert (100 - session.phase_origin_tick(1)) % 960 == 100
    if running:
        assert any(m.type == "note_off" for m in sinks[0].messages[before[0]:])
        assert len(sinks[1].messages) == before[1]
    session.close()


@pytest.mark.parametrize("mode", [ResetMode.BEAT, ResetMode.LOOP, ResetMode.TRANSPORT])
def test_automatic_resets_preserve_offset_and_mode(mode):
    session, _ = make_session((960, 960, 960, 960))
    session.set_phase_offset(0, 240)
    session.configure_recording_sync(reference_channel=0)
    if mode is ResetMode.BEAT:
        session.configure_reset(mode, interval_ticks=960)
    else:
        session.configure_reset(mode)
    session.toggle_transport()
    if mode is ResetMode.TRANSPORT:
        session.process_midi_message(mido.Message("start"), 960)
    else:
        session.advance(960)
    assert session.position_origin_tick == 960
    assert session.phase_offset_tick(0) == 240
    assert (960 - session.phase_origin_tick(0)) % 960 == 240
    assert session.reset_mode is mode
    session.close()


def test_stored_phase_does_not_change_loop_synchronized_boundaries():
    session, _ = make_session((960, 960, 960, 960))
    session.configure_recording_sync(reference_channel=0)
    session.configure_reset(ResetMode.LOOP)
    session.toggle_transport()
    session.advance(100)
    session.set_phase_offset(0, 800)
    session.advance(959)
    assert session.position_origin_tick == 0
    session.advance(960)
    assert session.position_origin_tick == 960
    assert session.phase_offset_tick(0) == 800
    session.advance(1119)
    assert session.position_origin_tick == 960
    session.advance(1120)
    assert session.position_origin_tick == 1120
    session.close()


def test_reset_resumes_deferred_copy_at_its_new_phase():
    session, sinks = make_session((960, 960, 960, 960))
    session.tape(0).insert(IntervalInsert(0, 480, 60, 90, 1))
    session.toggle_transport()
    session.advance(100)
    session.copy_loop(0, 1)
    session.set_phase_offset(1, 0)
    session.reset(200)
    assert session.schedulers[1].running
    assert _note_ons(sinks[1]) == [60]
    session.advance(960)
    session.close()


def test_automatic_reset_before_deferred_copy_resume():
    session, sinks = make_session((960, 960, 960, 960))
    session.tape(0).insert(IntervalInsert(0, 480, 60, 90, 1))
    session.toggle_transport()
    session.advance(100)
    session.copy_loop(0, 1)
    session.configure_reset(ResetMode.BEAT, interval_ticks=200)
    session.advance(960)
    assert session.schedulers[1].running
    assert _note_ons(sinks[1]) == [60] * 4
    session.close()


def test_recording_loop_start_uses_playhead_after_stored_phase_change():
    session, _ = make_session((960, 960, 960, 960))
    session.set_phase_offset(1, 300)
    session.toggle_transport()
    session.advance(100)
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_REFERENCE_LOOP_START,
        reference_channel=1,
    )
    session.set_recording_armed(True)
    session.advance(959)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(960)
    assert session.recording_state is RecordingState.RECORDING
    session.close()


def test_rephase_is_reversible_and_allowed_while_stopped_at_session_start():
    reference, reference_sinks = make_session((960, 960, 960, 960))
    reference.tape(0).insert(IntervalInsert(0, 240, 60, 90, 1))
    reference.toggle_transport()
    reference.advance(3000)

    session, sinks = make_session((960, 960, 960, 960))
    session.tape(0).insert(IntervalInsert(0, 240, 60, 90, 1))
    session.shift_phase(0, 300)
    session.shift_phase(0, -300)
    assert session.phase_origin_tick(0) == 0
    session.toggle_transport()
    session.advance(3000)

    assert _note_ons(sinks[0]) == _note_ons(reference_sinks[0])
    session.close()
    reference.close()


def test_negative_and_future_origins_play_at_wrapped_phase():
    session, sinks = make_session((960, 960, 960, 960))
    session.tape(0).insert(IntervalInsert(0, 240, 60, 90, 1))
    session.shift_phase(0, 240)
    assert session.phase_origin_tick(0) == -240
    session.toggle_transport()
    session.advance(719)
    assert _note_ons(sinks[0]) == []
    session.advance(720)
    assert _note_ons(sinks[0]) == [60]
    session.close()

    session, sinks = make_session((960, 960, 960, 960))
    session.tape(0).insert(IntervalInsert(0, 240, 60, 90, 1))
    session.shift_phase(0, -240)
    assert session.phase_origin_tick(0) == 240
    session.toggle_transport()
    session.advance(239)
    assert _note_ons(sinks[0]) == []
    session.advance(240)
    assert _note_ons(sinks[0]) == [60]
    session.close()


def _record_voice(session, pitch, gesture_id, start_tick, end_tick):
    session.advance(start_tick)
    session.coordinator.handle_voice_event(
        VoiceEvent(VoiceEventType.VOICE_START, gesture_id, None, pitch, 90),
        start_tick,
    )
    session.advance(end_tick)
    session.coordinator.handle_voice_event(
        VoiceEvent(VoiceEventType.VOICE_END, gesture_id, pitch, None, None),
        end_tick,
    )


def test_overdub_across_future_origin_stores_wrapped_start_and_crosses_boundary():
    session, _ = make_session((960, 960, 960, 960))
    session.shift_phase(0, -240)
    assert session.phase_origin_tick(0) == 240
    session.toggle_transport()
    session.set_recording_armed(True)
    _record_voice(session, 64, 1, 100, 300)
    session.set_recording_armed(False)
    session.advance(400)

    intervals = [
        (interval.start, interval.duration, interval.pitch)
        for interval in session.tape(0).snapshot().intervals
    ]
    assert intervals == [(820, 200, 64)]
    session.close()


def test_overwrite_across_rephased_boundary_erases_wrapped_region():
    session, _ = make_session((960, 960, 960, 960))
    session.tape(0).insert(IntervalInsert(900, 120, 60, 90, 1))
    session.shift_phase(0, -240)
    assert session.phase_origin_tick(0) == 240
    session.toggle_transport()
    session.advance(200)
    session.toggle_mode()
    session.set_recording_armed(True)
    session.advance(500)
    session.set_recording_armed(False)
    session.advance(600)

    remaining = [
        (interval.start, interval.duration) for interval in session.tape(0).snapshot().intervals
    ]
    assert remaining == [(900, 20)]
    session.close()


def test_reference_loop_trigger_uses_rephased_reference_origin():
    session, _ = make_session((0, 1200, 0, 0))
    session.shift_phase(1, 300)
    assert session.phase_origin_tick(1) == -300
    session.toggle_transport()
    session.advance(150)
    session.configure_recording_sync(
        start_mode=RecordingStartMode.NEXT_REFERENCE_LOOP_START,
        reference_channel=1,
    )
    session.set_recording_armed(True)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(899)
    assert session.recording_state is RecordingState.WAITING_START
    session.advance(900)
    assert session.recording_state is RecordingState.RECORDING
    session.set_recording_armed(False)
    session.close()
