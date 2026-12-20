import mido
import pytest

from articulator import Articulator
from interval_resolver import IntervalResolver, RecordMode
from midi_output import CollectingMidiSink, MidiOutputAdapter
from playback_coordinator import PlaybackChannel, PlaybackCoordinator
from playback_scheduler import PlaybackScheduler
from pre_processor import (
    MidiVoicePreprocessor,
    VoiceEvent,
    VoiceEventType,
    adapt_mido_message,
)
from recorder import Recorder
from tape import IntervalInsert, Tape


def echo_host(coordinator):
    from plugins.entropy_echo import PLUGIN_DEFINITION
    from py_seq.plugin_api import PluginConfiguration, PluginHost, PluginRegistry

    registry = PluginRegistry()
    registry.register(PLUGIN_DEFINITION)
    host = PluginHost(registry, channel_count=lambda: len(coordinator.channels))
    host.configure((PluginConfiguration(
        "entropy_echo", True, {"source_channel": 1, "destination_channel": 0}
    ),))
    coordinator.set_plugin_callbacks(
        natural_onset_observer=lambda channel, event: host.observe_recurrence(
            channel, event.interval, event.tick
        ),
        articulation_transform=lambda channel, velocity, interval: host.transform_velocity(
            velocity, channel, interval
        ),
    )
    return host


def build_coordinator(
    *,
    lengths: tuple[int, int] = (100, 150),
    intervals: tuple[tuple[IntervalInsert, ...], tuple[IntervalInsert, ...]] = (
        (),
        (),
    ),
):
    channels = []
    sinks = []
    for index in range(2):
        tape = Tape(lengths[index])
        for interval in intervals[index]:
            tape.insert(interval)
        recorder = Recorder(
            tape,
            IntervalResolver(),
            fragment_threshold_ticks=0,
            mode=RecordMode.OVERDUB,
        )
        sink = CollectingMidiSink()
        sinks.append(sink)
        channels.append(
            PlaybackChannel(
                recorder,
                PlaybackScheduler(tape),
                Articulator(),
                MidiOutputAdapter(sink, index + 2),
            )
        )
    return PlaybackCoordinator(tuple(channels)), tuple(sinks)


def test_coordinator_accepts_one_channel():
    original, _ = build_coordinator()
    coordinator = PlaybackCoordinator((original.channels[0],))
    coordinator.start(0)
    coordinator.advance(10)
    assert coordinator.current_tick == 10


def test_coordinator_rejects_empty_channels():
    with pytest.raises(ValueError, match="non-empty tuple"):
        PlaybackCoordinator(())


@pytest.mark.parametrize("channel_count", [2, 3, 4])
def test_coordinator_rejects_mismatched_recorder_ticks_for_every_channel(channel_count):
    channels = [build_coordinator()[0].channels[0] for _ in range(channel_count)]
    channels[-1].recorder.advance(12)
    with pytest.raises(ValueError, match="recorders must start at the same tick"):
        PlaybackCoordinator(tuple(channels))


@pytest.mark.parametrize("channel_count", [1, 2, 3, 4])
def test_coordinator_accepts_aligned_nonzero_recorder_ticks(channel_count):
    channels = [build_coordinator()[0].channels[0] for _ in range(channel_count)]
    for channel in channels:
        channel.recorder.advance(12)
    coordinator = PlaybackCoordinator(tuple(channels))
    assert coordinator.current_tick == 12
    coordinator.start(12)
    coordinator.advance(13)
    assert coordinator.current_tick == 13


def test_two_tapes_with_different_lengths_remain_independently_phased():
    coordinator, sinks = build_coordinator(
        intervals=(
            (IntervalInsert(10, 10, 60, 90, 1),),
            (IntervalInsert(30, 10, 65, 80, 2),),
        )
    )
    coordinator.start(0)
    coordinator.advance(110)

    assert [
        (message.type, message.note, message.channel)
        for message in sinks[0].messages
    ] == [
        ("note_on", 60, 2),
        ("note_off", 60, 2),
        ("note_on", 60, 2),
    ]
    assert [
        (message.type, message.note, message.channel)
        for message in sinks[1].messages
    ] == [("note_on", 65, 3), ("note_off", 65, 3)]


def test_natural_onset_observer_excludes_synthetic_occupancy_and_punch_resume():
    coordinator, sinks = build_coordinator(
        lengths=(100, 100),
        intervals=((IntervalInsert(0, 100, 60, 90, 1),), ()),
    )
    observed = []
    coordinator.set_plugin_callbacks(
        natural_onset_observer=lambda channel, event: observed.append(
            (channel, event.tick)
        )
    )
    coordinator.set_mute(0, True)
    coordinator.start(0)
    assert observed == [(0, 0)]
    assert sinks[0].messages == []

    coordinator.advance(100)
    assert observed == [(0, 0), (0, 100)]
    coordinator.seek(200)
    coordinator.set_punch_gate(0, True, 201)
    coordinator.set_punch_gate(0, False, 202)
    assert observed == [(0, 0), (0, 100)]
    assert sinks[0].messages == []


def test_reset_phase_observes_crossed_natural_onsets_but_not_synthetic_reset_articulation():
    coordinator, _ = build_coordinator(
        intervals=((IntervalInsert(20, 10, 60, 90, 1),), ()),
    )
    observed = []
    coordinator.set_plugin_callbacks(
        natural_onset_observer=lambda channel, event: observed.append(
            (channel, event.tick)
        )
    )
    coordinator.set_mute(0, True)
    coordinator.start(0)

    coordinator.reset_phases(25)

    assert observed == [(0, 20)]


def test_natural_onset_observer_failure_does_not_interrupt_scheduler_batch(caplog):
    coordinator, sinks = build_coordinator(
        intervals=((IntervalInsert(0, 10, 60, 90, 1),), ()),
    )

    def fail_observer(_channel, _event):
        raise RuntimeError("observer failed")

    coordinator.set_plugin_callbacks(natural_onset_observer=fail_observer)

    coordinator.start(0)
    coordinator.advance(10)

    assert [
        message.type
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == ["note_on", "note_off"]
    assert "natural onset observer failed" in caplog.text


def test_articulation_velocity_override_does_not_change_stored_velocity_or_note_off():
    coordinator, sinks = build_coordinator(
        intervals=((IntervalInsert(0, 10, 60, 90, 1),), ()),
    )
    coordinator.set_plugin_callbacks(
        articulation_transform=lambda _channel, _velocity, _interval: 60
    )

    coordinator.start(0)
    coordinator.advance(10)

    assert sinks[0].messages[0].velocity == 60
    assert sinks[0].messages[1].type == "note_off"
    assert coordinator.channels[0].scheduler.tape.intervals()[0].velocity == 90


def test_echo_correlates_each_onset_in_a_multi_loop_scheduler_batch():
    coordinator, sinks = build_coordinator(
        lengths=(100, 100),
        intervals=((IntervalInsert(0, 10, 60, 100, 1),
                    IntervalInsert(40, 10, 62, 80, 2)), ()),
    )
    echo_host(coordinator)
    coordinator.start(0)
    coordinator.advance(250)
    assert [
        (message.note, message.velocity)
        for message in sinks[0].messages if message.type == "note_on"
    ] == [(60, 100), (62, 80), (60, 85), (62, 68), (60, 72), (62, 58)]
    assert [item.velocity for item in coordinator.channels[0].scheduler.tape.intervals()] == [100, 80]


def test_echo_mute_freeze_bypass_restore_and_synthetic_resume():
    coordinator, sinks = build_coordinator(
        lengths=(100, 100),
        intervals=((IntervalInsert(0, 10, 60, 100, 1),), ()),
    )
    host = echo_host(coordinator)
    coordinator.start(0)
    coordinator.set_mute(0, True)
    coordinator.advance(200)
    coordinator.set_mute(0, False)
    host.dispatch_action("entropy_echo", "toggle_freeze")
    coordinator.advance(300)
    host.dispatch_action("entropy_echo", "toggle_cv")
    coordinator.advance(400)
    host.dispatch_action("entropy_echo", "toggle_cv")
    coordinator.advance(500)
    host.dispatch_action("entropy_echo", "toggle_freeze")
    coordinator.advance(600)
    coordinator.stop(600)
    coordinator.start(600)
    host.dispatch_action("entropy_echo", "restore_dynamics")
    coordinator.advance(700)
    assert [
        message.velocity for message in sinks[0].messages if message.type == "note_on"
    ] == [100, 72, 100, 72, 61, 61, 100]


def test_echo_seek_at_onset_does_not_advance_counter():
    coordinator, sinks = build_coordinator(
        lengths=(100, 100),
        intervals=((IntervalInsert(0, 10, 60, 100, 1),), ()),
    )
    echo_host(coordinator)
    coordinator.start(0)
    coordinator.advance(100)
    coordinator.seek(200)
    coordinator.advance(300)
    assert [
        message.velocity for message in sinks[0].messages if message.type == "note_on"
    ] == [100, 85, 85, 72]


@pytest.mark.parametrize("mute_all", [False, True])
def test_muting_channel_releases_in_progress_note(mute_all):
    coordinator, sinks = build_coordinator(
        intervals=((IntervalInsert(10, 30, 60, 90, 1),), ())
    )
    coordinator.start(0)
    coordinator.advance(10)

    if mute_all:
        coordinator.set_mute_all(True)
    else:
        coordinator.set_mute(0, True)

    assert [
        (message.type, message.note)
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == [("note_on", 60), ("note_off", 60)]

    coordinator.advance(40)

    assert [
        (message.type, message.note)
        for message in sinks[0].messages
        if message.type in ("note_on", "note_off")
    ] == [("note_on", 60), ("note_off", 60)]


def test_live_input_wins_over_simultaneous_playback_onset_and_is_not_restored():
    coordinator, sinks = build_coordinator(
        intervals=((IntervalInsert(10, 30, 60, 90, 1),), ())
    )
    preprocessor = MidiVoicePreprocessor()
    coordinator.start(0)

    normalized = adapt_mido_message(
        mido.Message("note_on", note=64, velocity=100), timestamp_ns=1
    )
    voice = preprocessor.process(normalized)
    assert voice is not None
    coordinator.handle_voice_event(voice, 10)

    normalized_off = adapt_mido_message(
        mido.Message("note_off", note=64, velocity=0), timestamp_ns=2
    )
    end = preprocessor.process(normalized_off)
    assert end is not None
    coordinator.handle_voice_event(end, 20)
    coordinator.advance(40)

    assert [
        (message.type, message.note, message.velocity)
        for message in sinks[0].messages
    ] == [
        ("note_on", 60, 90),
        ("note_off", 60, 0),
        ("note_on", 64, 100),
        ("note_off", 64, 0),
    ]


def test_recorder_edits_tape_then_playback_reconciles_without_stale_note():
    coordinator, sinks = build_coordinator()
    coordinator.start(0)
    coordinator.set_record_armed(0, True, 5)

    start = VoiceEvent(VoiceEventType.VOICE_START, 10, None, 72, 100)
    end = VoiceEvent(VoiceEventType.VOICE_END, 10, 72, None, None)
    coordinator.handle_voice_event(start, 10)
    coordinator.handle_voice_event(end, 20)
    coordinator.seek(0)
    coordinator.advance(10)
    coordinator.advance(20)

    assert [
        (message.type, message.note)
        for message in sinks[0].messages
    ] == [
        ("note_on", 72),
        ("note_off", 72),
        ("note_on", 72),
        ("note_off", 72),
    ]
    assert [
        (interval.start, interval.duration, interval.pitch)
        for interval in coordinator.channels[0].recorder.tape.intervals()
    ] == [(10, 10, 72)]


def test_pitch_replace_continues_live_note_until_recorded_end():
    coordinator, sinks = build_coordinator(
        intervals=((IntervalInsert(10, 30, 60, 90, 1),), ())
    )
    coordinator.set_record_mode(0, RecordMode.REPLACE_PITCH, 0)
    coordinator.set_record_armed(0, True, 0)
    coordinator.start(0)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_START, 5, None, 64, 100), 15)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_END, 5, 64, None, None), 20)
    assert [(m.type, m.note) for m in sinks[0].messages][-1] == ("note_on", 64)
    coordinator.advance(40)
    assert [(m.type, m.note) for m in sinks[0].messages][-1] == ("note_off", 64)
    (note,) = coordinator.channels[0].recorder.tape.intervals()
    assert (note.id, note.start, note.duration, note.pitch, note.velocity, note.gesture_id) == (
        1, 10, 30, 64, 90, 1
    )


def test_pitch_replace_empty_start_spans_notes_and_ignores_change_after_end():
    coordinator, _ = build_coordinator(
        intervals=((IntervalInsert(10, 10, 60, 90, 1), IntervalInsert(30, 10, 62, 80, 2)), ())
    )
    coordinator.set_record_mode(0, RecordMode.REPLACE_PITCH, 0)
    coordinator.set_record_armed(0, True, 0)
    coordinator.start(0)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_START, 5, None, 64, 100), 5)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_CHANGE, 5, 64, 65, 100), 15)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_CHANGE, 5, 65, 67, 100), 25)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_CHANGE, 5, 67, 69, 100), 40)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_END, 5, 69, None, None), 45)
    assert [(n.start, n.duration, n.pitch) for n in coordinator.channels[0].recorder.tape.intervals()] == [
        (10, 10, 65), (30, 10, 67)
    ]


def test_pitch_replace_live_start_in_gap_release_inside_note_and_last_change_wins():
    coordinator, sinks = build_coordinator(
        intervals=((IntervalInsert(10, 30, 60, 90, 1),), ())
    )
    coordinator.set_record_mode(0, RecordMode.REPLACE_PITCH, 0)
    coordinator.set_record_armed(0, True, 0)
    coordinator.start(0)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_START, 5, None, 64, 100), 5)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_CHANGE, 5, 64, 65, 100), 15)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_CHANGE, 5, 65, 67, 100), 20)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_END, 5, 67, None, None), 25)
    assert coordinator.channels[0].recorder.tape.intervals()[0].pitch == 67
    assert [(m.type, m.note) for m in sinks[0].messages][-1] == ("note_on", 67)
    coordinator.advance(40)
    assert [(m.type, m.note) for m in sinks[0].messages][-1] == ("note_off", 67)


def test_pitch_replace_handles_wrapped_notes_and_full_loop_advances():
    coordinator, _ = build_coordinator(
        intervals=((IntervalInsert(90, 20, 60, 90, 1), IntervalInsert(30, 10, 62, 80, 2)), ())
    )
    coordinator.set_record_mode(0, RecordMode.REPLACE_PITCH, 0)
    coordinator.set_record_armed(0, True, 0)
    coordinator.start(0)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_START, 5, None, 64, 100), 80)
    coordinator.advance(190)
    coordinator.handle_voice_event(VoiceEvent(VoiceEventType.VOICE_END, 5, 64, None, None), 190)
    assert [n.pitch for n in coordinator.channels[0].recorder.tape.intervals()] == [64, 64]


def test_overwrite_silence_does_not_play_erased_note_boundaries():
    coordinator, sinks = build_coordinator(
        intervals=((IntervalInsert(40, 20, 67, 90, 1),), ())
    )
    coordinator.set_record_armed(0, True, 0)
    coordinator.start(0)
    coordinator.set_record_mode(0, RecordMode.OVERWRITE, 0)
    coordinator.advance(40)
    coordinator.advance(50)
    coordinator.advance(60)

    assert sinks[0].messages == []


def test_focus_handoff_releases_old_output_and_routes_next_change_to_new_focus():
    coordinator, sinks = build_coordinator()
    preprocessor = MidiVoicePreprocessor()

    start = preprocessor.process(
        adapt_mido_message(mido.Message("note_on", note=60, velocity=90))
    )
    assert start is not None
    coordinator.handle_voice_event(start, 0)
    coordinator.set_focus(1, 5)

    change = preprocessor.process(
        adapt_mido_message(mido.Message("note_on", note=64, velocity=100))
    )
    assert change is not None
    coordinator.handle_voice_event(change, 10)

    release_new = preprocessor.process(
        adapt_mido_message(mido.Message("note_off", note=64, velocity=0))
    )
    assert release_new is not None
    coordinator.handle_voice_event(release_new, 15)
    release_old = preprocessor.process(
        adapt_mido_message(mido.Message("note_off", note=60, velocity=0))
    )
    assert release_old is not None
    coordinator.handle_voice_event(release_old, 20)

    assert [(msg.type, msg.note) for msg in sinks[0].messages] == [
        ("note_on", 60),
        ("note_off", 60),
    ]
    assert [(msg.type, msg.note) for msg in sinks[1].messages] == [
        ("note_on", 64),
        ("note_off", 64),
        ("note_on", 60),
        ("note_off", 60),
    ]
    assert coordinator.channels[1].recorder.tape.intervals() == ()


def test_transport_stop_releases_sounding_note_and_closes_recording():
    coordinator, sinks = build_coordinator(
        intervals=((IntervalInsert(0, 50, 60, 90, 1),), ())
    )
    coordinator.start(0)
    coordinator.stop(10)

    assert [(msg.type, msg.note) for msg in sinks[0].messages] == [
        ("note_on", 60),
        ("note_off", 60),
    ]
    assert not coordinator.channels[0].scheduler.running


def test_input_disconnect_attempts_to_silence_both_outputs_after_one_fails():
    class FailOnNoteOff:
        def __init__(self):
            self.messages = []

        def send(self, message):
            self.messages.append(message)
            if message.type == "note_off":
                raise OSError("device disconnected")

    tapes = (
        Tape(100),
        Tape(150),
    )
    tapes[0].insert(IntervalInsert(0, 40, 60, 90, 1))
    tapes[1].insert(IntervalInsert(0, 40, 65, 80, 2))
    bad_sink = FailOnNoteOff()
    good_sink = CollectingMidiSink()
    channel0 = PlaybackChannel(
        Recorder(tapes[0], IntervalResolver(), fragment_threshold_ticks=0),
        PlaybackScheduler(tapes[0]),
        Articulator(),
        MidiOutputAdapter(bad_sink, 0),
    )
    channel1 = PlaybackChannel(
        Recorder(tapes[1], IntervalResolver(), fragment_threshold_ticks=0),
        PlaybackScheduler(tapes[1]),
        Articulator(),
        MidiOutputAdapter(good_sink, 1),
    )
    channels = (channel0, channel1)
    coordinator = PlaybackCoordinator(channels)
    coordinator.start(0)

    try:
        coordinator.disconnect_input(1)
    except ExceptionGroup as error:
        assert len(error.exceptions) == 1
    else:
        raise AssertionError("disconnect must report the failed MIDI send")

    assert [getattr(message, "type") for message in good_sink.messages] == [
        "note_on",
        "note_off",
    ]
    assert coordinator.channels[0].articulator.active_pitch is None
    assert coordinator.channels[1].articulator.active_pitch is None
    assert coordinator.channels[0].output.desynchronized
    assert coordinator.current_tick == 1
