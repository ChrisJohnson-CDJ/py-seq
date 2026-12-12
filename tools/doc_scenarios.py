"""Deterministic application scenarios shared by documentation and tests."""

from dataclasses import dataclass

import mido

from interval_resolver import RecordMode
from midi_output import CollectingMidiSink
from py_seq.four_channel_session import FourChannelSession, MidiRoute, TICKS_PER_BEAT
from py_seq.gui_runtime import FourChannelGuiRuntime, GuiSnapshot
from tape import IntervalInsert, TapeSnapshot


@dataclass(frozen=True)
class PunchScenario:
    before: TapeSnapshot
    after: TapeSnapshot
    punch_start: int
    punch_end: int
    output_messages: tuple[mido.Message, ...]


@dataclass(frozen=True)
class PhaseScenario:
    before: GuiSnapshot
    deferred: GuiSnapshot
    reset: GuiSnapshot


def _session(
    lengths: tuple[int, int, int, int],
) -> tuple[FourChannelSession, CollectingMidiSink]:
    sinks = tuple(CollectingMidiSink() for _ in range(4))
    routes = tuple(
        MidiRoute(name, index, sinks[index])
        for index, name in enumerate(("MOTIF", "ECHO", "PULSE", "BASS"))
    )
    return (
        FourChannelSession(lengths, 120, (routes[0], routes[1], routes[2], routes[3])),
        sinks[0],
    )


def punch_scenario() -> PunchScenario:
    beat = TICKS_PER_BEAT
    session, sink = _session((4 * beat, 4 * beat, 4 * beat, 4 * beat))
    try:
        tape = session.tape(0)
        for start, duration, pitch in (
            (0, 5 * beat // 4, 60),
            (5 * beat // 4, beat, 64),
            (9 * beat // 4, 5 * beat // 4, 67),
        ):
            tape.insert(IntervalInsert(start, duration, pitch, 90, 7))
        before = tape.snapshot()
        punch_start, punch_end = 3 * beat // 2, 5 * beat // 2
        session.toggle_transport()
        session.set_subtractive_mode(RecordMode.PUNCH)
        session.process_midi_message(
            mido.Message("note_on", note=99, velocity=80), punch_start
        )
        session.process_midi_message(mido.Message("note_off", note=99), punch_end)
        return PunchScenario(
            before, tape.snapshot(), punch_start, punch_end, tuple(sink.messages)
        )
    finally:
        session.close()


def phase_scenario() -> PhaseScenario:
    beat = TICKS_PER_BEAT
    session, _ = _session((4 * beat, 6 * beat, 5 * beat, 3 * beat))
    runtime = None
    try:
        notes = (
            ((0, 1, 60), (1, 1, 64), (2, 1, 67)),
            ((0, 2, 72), (3, 1, 69), (4, 1, 67)),
            ((0, 1, 48), (2, 1, 55), (4, 1, 53)),
            ((0, 1, 36), (1, 1, 43), (2, 1, 41)),
        )
        for channel, lane in enumerate(notes):
            for start, duration, pitch in lane:
                session.tape(channel).insert(
                    IntervalInsert(start * beat, duration * beat, pitch, 90, channel + 1)
                )
        session.toggle_transport()
        session.advance(3 * beat)
        runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
        before = runtime.get_snapshot()
        session.set_phase_offset(0, beat)
        deferred = runtime._make_snapshot(0)
        session.reset(session.current_tick)
        reset = runtime._make_snapshot(0)
        return PhaseScenario(before, deferred, reset)
    finally:
        if runtime is not None:
            runtime.close()
        else:
            session.close()
