from __future__ import annotations

import math
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum, auto

import mido

from articulator import Articulator
from interval_resolver import IntervalResolver, RecordMode
from midi_output import MidiMessageSink, MidiOutputAdapter
from playback_coordinator import PlaybackChannel, PlaybackCoordinator
from playback_scheduler import PlaybackScheduler
from pre_processor import (
    MidiInputEvent, MidiInputEventType, MidiVoicePreprocessor, VoiceEventType,
    adapt_mido_message,
)
from recorder import Recorder
from recorder.subtractive import erase_region
from tape import IntervalInsert, IntervalNotFoundError, Tape, TapeSnapshot

TICKS_PER_BEAT = 960
CHANNEL_COUNT = 4
MAX_BPM = 300
_SUBTRACTIVE_MODES = frozenset(
    (RecordMode.ERASE_NOTE, RecordMode.ERASE_GESTURE, RecordMode.PUNCH)
)


class RecordingStartMode(Enum):
    IMMEDIATE = auto()
    NEXT_BEAT = auto()
    NEXT_GESTURE = auto()
    NEXT_REFERENCE_LOOP_START = auto()
    MIDI_TRANSPORT = auto()


class RecordingStopMode(Enum):
    IMMEDIATE = auto()
    NEXT_BEAT = auto()
    AFTER_DURATION = auto()
    NEXT_GESTURE = auto()
    NEXT_REFERENCE_LOOP_START = auto()
    MIDI_TRANSPORT = auto()


class RecordingState(Enum):
    IDLE = auto()
    WAITING_START = auto()
    RECORDING = auto()
    WAITING_STOP = auto()


class SessionOperationRejected(RuntimeError):
    """A valid session operation was rejected by current session state."""


class ResetMode(Enum):
    OFF = auto()
    BEAT = auto()
    LOOP = auto()
    TRANSPORT = auto()


def _validate_tick(tick: object) -> int:
    if isinstance(tick, bool) or not isinstance(tick, int):
        raise TypeError("tick must be an integer")
    if tick < 0:
        raise ValueError("tick must be nonnegative")
    return tick


def _validate_bpm(bpm: object) -> float:
    if isinstance(bpm, bool) or not isinstance(bpm, (int, float)):
        raise TypeError("bpm must be a number")
    if not math.isfinite(bpm) or bpm <= 0:
        raise ValueError("bpm must be a finite number greater than zero")
    if bpm > MAX_BPM:
        raise ValueError(f"bpm must not exceed {MAX_BPM}")
    return float(bpm)


@dataclass(frozen=True)
class MidiRoute:
    label: str
    midi_channel: int
    sink: MidiMessageSink
    port_index: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.label, str) or len(self.label) > 8:
            raise ValueError("route label must be at most 8 characters")
        if isinstance(self.midi_channel, bool) or not isinstance(
            self.midi_channel, int
        ):
            raise TypeError("midi_channel must be an integer")
        if not 0 <= self.midi_channel <= 15:
            raise ValueError("midi_channel must be between 0 and 15")
        if not callable(getattr(self.sink, "send", None)):
            raise TypeError("sink must provide send(message)")
        if self.port_index is not None and (
            isinstance(self.port_index, bool)
            or not isinstance(self.port_index, int)
            or self.port_index < 0
        ):
            raise ValueError("port_index must be a nonnegative integer or None")


@dataclass(frozen=True)
class _RecordingSyncConfig:
    start_mode: RecordingStartMode
    stop_mode: RecordingStopMode
    reference_channel: int | None
    start_beat_count: int | None
    start_gesture_count: int | None
    stop_gesture_count: int | None
    stop_gesture_cycle: bool
    stop_after_ticks: int | None


class FourChannelSession:
    """Two or four tape loops with one focused input, transport, and record mode."""

    def __init__(
        self,
        lengths_ticks: tuple[int, ...],
        bpm: float,
        routes: tuple[MidiRoute, ...],
    ) -> None:
        if len(lengths_ticks) not in (2, CHANNEL_COUNT):
            raise ValueError("lengths_ticks must contain two or four loop lengths")
        if any(
            isinstance(length, bool) or not isinstance(length, int) or length < 0
            for length in lengths_ticks
        ):
            raise ValueError("loop lengths must be nonnegative integers")
        bpm = _validate_bpm(bpm)
        if len(routes) != len(lengths_ticks) or not all(
            isinstance(route, MidiRoute) for route in routes
        ):
            raise ValueError("routes must contain one MidiRoute per loop")

        self.channel_count = len(lengths_ticks)
        self.bpm = bpm
        self.routes = routes
        self.programs = [0] * self.channel_count
        self.bank_msbs = [0] * self.channel_count
        self.tapes = tuple(Tape(length) for length in lengths_ticks)
        self.preprocessor = MidiVoicePreprocessor()
        self.recorders = tuple(
            Recorder(
                tape,
                IntervalResolver(),
                fragment_threshold_ticks=0,
                allocate_gesture=self._allocate_gesture_id,
            )
            for tape in self.tapes
        )
        self.schedulers = tuple(PlaybackScheduler(tape) for tape in self.tapes)
        self.articulators = tuple(Articulator() for _ in range(self.channel_count))
        channels = tuple(
            PlaybackChannel(
                self.recorders[index],
                self.schedulers[index],
                self.articulators[index],
                MidiOutputAdapter(route.sink, route.midi_channel),
            )
            for index, route in enumerate(routes)
        )
        self.coordinator = PlaybackCoordinator(channels)
        self._punch_notes: dict[int, int] = {}
        self._control_notes: dict[int, int] = {}
        self._passthrough_subtractive_gesture = False
        self._subtractive_control_gesture = False
        self._record_armed = False
        self._mode = RecordMode.OVERDUB
        self._coalesce = False
        self._definition_channel: int | None = None
        self._definition_start_tick: int | None = None
        self._recording_state = RecordingState.IDLE
        self._recording_channel: int | None = None
        self._recording_start_tick: int | None = None
        self._start_mode = RecordingStartMode.IMMEDIATE
        self._stop_mode = RecordingStopMode.IMMEDIATE
        self._start_beat_count: int | None = None
        self._stop_after_ticks: int | None = None
        self._start_gesture_count: int | None = None
        self._stop_gesture_count: int | None = None
        self._stop_gesture_cycle = False
        self._start_gestures_remaining: int | None = None
        self._stop_gestures_remaining: int | None = None
        self._cycle_waiting_for_start = False
        self._reference_channel: int | None = None
        self._pending_boundary_tick: int | None = None
        self._pending_reference_signature: tuple[int, int] | None = None
        self._position_origin_tick = 0
        self._deferred_resumes: dict[int, int] = {}
        self._reset_mode = ResetMode.OFF
        self._reset_interval_ticks: int | None = None
        self._next_reset_tick: int | None = None
        self._reset_reference_signature: tuple[int, int, int] | None = None
        self._last_automatic_reset_tick: int | None = None
        self._last_processed_beat_boundary_tick: int | None = None
        self._muted_channels: set[int] = set()
        self._phase_locked = [False] * self.channel_count
        self._phase_offsets = [0] * self.channel_count
        self._transpose_offsets = [0] * self.channel_count
        self._undo_checkpoints: list[TapeSnapshot | None] = [None] * self.channel_count
        self._recording_checkpoint: TapeSnapshot | None = None

    @property
    def current_tick(self) -> int:
        return self.coordinator.current_tick

    @property
    def musical_tick(self) -> int:
        return self.current_tick - self._position_origin_tick

    @property
    def position_origin_tick(self) -> int:
        return self._position_origin_tick

    @property
    def transport_running(self) -> bool:
        return any(scheduler.running for scheduler in self.schedulers)

    @property
    def active_channel(self) -> int:
        return self.coordinator.focused_channel

    @property
    def record_armed(self) -> bool:
        return self._record_armed

    @property
    def mode(self) -> RecordMode:
        return self._mode

    @property
    def coalesce(self) -> bool:
        return self._coalesce

    @property
    def recording_state(self) -> RecordingState:
        return self._recording_state

    def set_bpm(self, bpm: float) -> None:
        bpm = _validate_bpm(bpm)
        if self.recording_state in (RecordingState.RECORDING, RecordingState.WAITING_STOP):
            raise RuntimeError("Cannot change BPM while recording is active")
        self.bpm = bpm

    @property
    def loop_definition_channel(self) -> int | None:
        return self._definition_channel

    @property
    def start_mode(self) -> RecordingStartMode:
        return self._start_mode

    @property
    def start_beat_count(self) -> int | None:
        return self._start_beat_count

    @property
    def start_gesture_count(self) -> int | None:
        return self._start_gesture_count

    @property
    def stop_mode(self) -> RecordingStopMode:
        return self._stop_mode

    @property
    def stop_after_ticks(self) -> int | None:
        return self._stop_after_ticks

    @property
    def stop_gesture_count(self) -> int | None:
        return self._stop_gesture_count

    @property
    def stop_gesture_cycle(self) -> bool:
        return self._stop_gesture_cycle

    @property
    def reference_channel(self) -> int | None:
        return self._reference_channel

    @property
    def reset_mode(self) -> ResetMode:
        return self._reset_mode

    @property
    def reset_interval_beats(self) -> float | None:
        return (
            None
            if self._reset_interval_ticks is None
            else self._reset_interval_ticks / TICKS_PER_BEAT
        )

    @property
    def muted_channels(self) -> frozenset[int]:
        return frozenset(self._muted_channels)

    @property
    def mute_all(self) -> bool:
        return len(self._muted_channels) == self.channel_count

    def is_muted(self, channel: int) -> bool:
        return self._channel_index(channel) in self._muted_channels

    def set_mute(self, channel: int, muted: bool) -> None:
        channel = self._channel_index(channel)
        self.coordinator.set_mute(channel, muted)
        if muted:
            self._muted_channels.add(channel)
        else:
            self._muted_channels.discard(channel)

    def set_mute_all(self, muted: bool) -> None:
        self.coordinator.set_mute_all(muted)
        self._muted_channels = set(range(self.channel_count)) if muted else set()

    def transpose_offset(self, channel: int) -> int:
        """Get the transposition offset for a channel in semitones."""
        channel = self._channel_index(channel)
        return self._transpose_offsets[channel]

    def set_transpose_offset(self, channel: int, offset: int) -> None:
        """Set the transposition offset for a channel in semitones."""
        channel = self._channel_index(channel)
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise TypeError("transpose offset must be an integer")
        self._transpose_offsets[channel] = offset
        self.articulators[channel].set_transpose_offset(offset)

    def adjust_transpose_offset(self, channel: int, delta: int) -> int:
        """Adjust the transposition offset by a delta. Returns the new offset."""
        channel = self._channel_index(channel)
        if isinstance(delta, bool) or not isinstance(delta, int):
            raise TypeError("transpose delta must be an integer")
        new_offset = self._transpose_offsets[channel] + delta
        self.set_transpose_offset(channel, new_offset)
        return new_offset

    def tape(self, channel: int) -> Tape:
        return self.tapes[self._channel_index(channel)]

    def recorder(self, channel: int) -> Recorder:
        return self.recorders[self._channel_index(channel)]

    def can_undo(self, channel: int) -> bool:
        return self._undo_checkpoints[self._channel_index(channel)] is not None

    def invalidate_undo(self) -> None:
        self._undo_checkpoints = [None] * self.channel_count

    def _commit_undo(self, channel: int, before: TapeSnapshot) -> None:
        if self._recording_checkpoint is not None and channel == self._recording_channel:
            return
        after = self.tapes[channel].snapshot()

        def musical_content(
            snapshot: TapeSnapshot,
        ) -> tuple[int, tuple[tuple[int, int, int, int, int], ...]]:
            return (
                snapshot.length_ticks,
                tuple(
                    (n.start, n.duration, n.pitch, n.velocity, n.gesture_id)
                    for n in snapshot.intervals
                ),
            )
        if musical_content(before) != musical_content(after):
            self._undo_checkpoints[channel] = before

    def undo(self, channel: int) -> None:
        channel = self._channel_index(channel)
        if self._recording_checkpoint is not None and self._recording_channel == channel:
            raise RuntimeError("cannot undo during an active recording")
        checkpoint = self._undo_checkpoints[channel]
        if checkpoint is None:
            return
        self.coordinator.restore_tape(channel, self.current_tick, checkpoint)
        length = self.tapes[channel].length_ticks
        self._phase_offsets[channel] = self._phase_offsets[channel] % length if length else 0
        self._deferred_resumes.pop(channel, None)
        if self.transport_running and not self.schedulers[channel].running:
            self.coordinator.resume_playback(channel, self.current_tick)
        if self._reset_mode is ResetMode.LOOP:
            self._validate_reset_reference()
        self._undo_checkpoints[channel] = None

    def phase_origin_tick(self, channel: int) -> int:
        return self.schedulers[self._channel_index(channel)].phase_origin_tick

    def phase_offset_tick(self, channel: int) -> int:
        channel = self._channel_index(channel)
        length = self.tapes[channel].length_ticks
        return self._phase_offsets[channel] % length if length else 0

    def phase_locked(self, channel: int) -> bool:
        return self._phase_locked[self._channel_index(channel)]

    def set_phase_locked(self, channel: int, locked: bool) -> None:
        """Exclude a channel from manual and triggered resets; no phase change."""
        if not isinstance(locked, bool):
            raise TypeError("locked must be a bool")
        self._phase_locked[self._channel_index(channel)] = locked

    def replace_output_route(self, channel: int, route: MidiRoute) -> None:
        channel = self._channel_index(channel)
        if not isinstance(route, MidiRoute):
            raise TypeError("route must be a MidiRoute")

        output = MidiOutputAdapter(route.sink, route.midi_channel)
        routes = list(self.routes)
        routes[channel] = route
        self.routes = tuple(routes)
        self.coordinator.channels[channel].output = output

    def set_output_label(self, channel: int, label: str) -> None:
        channel = self._channel_index(channel)
        route = self.routes[channel]
        updated_route = MidiRoute(
            label, route.midi_channel, route.sink, route.port_index
        )
        routes = list(self.routes)
        routes[channel] = updated_route
        self.routes = tuple(routes)

    def advance(
        self,
        tick: int,
        *,
        on_reset: Callable[[int], None] | None = None,
        on_recording_change: Callable[[int, RecordingState], None] | None = None,
    ) -> None:
        tick = _validate_tick(tick)
        if tick < self.current_tick:
            raise ValueError("tick must be nondecreasing")
        while self._deferred_resumes:
            channel, resume_tick = min(
                self._deferred_resumes.items(), key=lambda item: item[1]
            )
            if resume_tick > tick:
                break
            self._advance_playback_to(resume_tick, on_reset=on_reset, on_recording_change=on_recording_change)
            if self._deferred_resumes.get(channel) == resume_tick:
                del self._deferred_resumes[channel]
                self.coordinator.resume_playback(channel, resume_tick)
        self._advance_playback_to(tick, on_reset=on_reset, on_recording_change=on_recording_change)

    def _advance_playback_to(
        self,
        tick: int,
        *,
        on_reset: Callable[[int], None] | None,
        on_recording_change: Callable[[int, RecordingState], None] | None,
    ) -> None:
        self._process_boundaries(
            tick, inclusive=True, on_reset=on_reset, on_recording_change=on_recording_change
        )
        self._advance_transport_to(tick)
        if self.transport_running:
            self._mark_beat_boundaries_processed(tick)

    def reset(
        self,
        tick: int,
        *,
        hard: bool = False,
        on_reset: Callable[[int], None] | None = None,
        on_recording_change: Callable[[int, RecordingState], None] | None = None,
    ) -> None:
        """Reset unlocked playheads to their stored origins, or to source zero."""
        tick = _validate_tick(tick)
        if not isinstance(hard, bool):
            raise TypeError("hard must be a bool")
        if tick < self.current_tick:
            raise ValueError("tick must be nondecreasing")
        self._process_boundaries(
            tick, inclusive=False, on_reset=on_reset, on_recording_change=on_recording_change
        )
        if self._last_automatic_reset_tick == tick and not hard:
            return
        coincides_with_reset = self._next_reset_tick == tick
        self._execute_reset(tick, hard=hard, on_reset=on_reset)
        if coincides_with_reset:
            self._last_automatic_reset_tick = tick
            self._schedule_next_reset(tick)

    def configure_reset(
        self,
        mode: ResetMode,
        *,
        interval_beats: int | None = None,
        interval_ticks: int | None = None,
    ) -> None:
        if not isinstance(mode, ResetMode):
            raise TypeError("mode must be a ResetMode")
        if mode is ResetMode.BEAT:
            if interval_beats is not None and interval_ticks is not None:
                raise ValueError("specify interval_beats or interval_ticks, not both")
            if interval_ticks is None:
                if (
                    isinstance(interval_beats, bool)
                    or not isinstance(interval_beats, int)
                    or interval_beats < 1
                ):
                    raise ValueError("beat reset interval must be positive")
                interval_ticks = interval_beats * TICKS_PER_BEAT
            else:
                interval_ticks = _validate_tick(interval_ticks)
                if interval_ticks == 0:
                    raise ValueError("beat reset interval must be positive")
        elif interval_beats is not None or interval_ticks is not None:
            raise ValueError("only beat reset mode accepts an interval")
        if mode is ResetMode.LOOP:
            self._require_defined_reference()

        self._reset_mode = mode
        self._reset_interval_ticks = interval_ticks if mode is ResetMode.BEAT else None
        self._schedule_next_reset(self.current_tick)

    def _process_boundaries(
        self,
        tick: int,
        *,
        inclusive: bool,
        on_reset: Callable[[int], None] | None = None,
        on_recording_change: Callable[[int, RecordingState], None] | None = None,
    ) -> None:
        limit = tick if inclusive else tick - 1
        while limit >= self.current_tick:
            self._validate_pending_reference()
            self._validate_reset_reference()
            recording_tick = (
                self._pending_boundary_tick if self.transport_running else None
            )
            if recording_tick is not None and recording_tick > limit:
                recording_tick = None
            reset_tick = (
                self._next_reset_tick
                if self.transport_running
                and self._next_reset_tick is not None
                and self._next_reset_tick <= limit
                else None
            )
            if recording_tick is None and reset_tick is None:
                break
            if reset_tick is not None and (
                recording_tick is None or reset_tick <= recording_tick
            ):
                previous_state = self._recording_state
                self._execute_reset(
                    reset_tick, automatic=True, on_reset=on_reset
                )
                if on_recording_change is not None and self._recording_state is not previous_state:
                    on_recording_change(reset_tick, self._recording_state)
                continue

            assert recording_tick is not None
            self._advance_transport_to(recording_tick)
            self._validate_pending_reference()
            if self._pending_boundary_tick != recording_tick:
                continue
            previous_state = self._recording_state
            if self._recording_state is RecordingState.WAITING_START:
                self._begin_recording_window(recording_tick)
            elif self._recording_state is RecordingState.WAITING_STOP:
                self._finish_recording_window(recording_tick)
            elif (
                self._recording_state is RecordingState.RECORDING
                and self._stop_mode is RecordingStopMode.AFTER_DURATION
            ):
                self._finish_recording_window(recording_tick)
            else:
                raise RuntimeError("recording boundary has no pending transition")
            if on_recording_change is not None and self._recording_state is not previous_state:
                on_recording_change(recording_tick, self._recording_state)

    def _execute_reset(
        self,
        tick: int,
        *,
        automatic: bool = False,
        hard: bool = False,
        preserve_transport_start: bool = False,
        on_reset: Callable[[int], None] | None = None,
    ) -> None:
        disarm_channels: tuple[int, ...] = ()
        if self._recording_state in (
            RecordingState.RECORDING,
            RecordingState.WAITING_STOP,
        ):
            channel = self._require_recording_channel()
            disarm_channels = (channel,)
            if self._definition_channel == channel:
                start_tick = self._definition_start_tick
                assert start_tick is not None
                self.tapes[channel].extend_length_ticks(tick - start_tick)
                self._finalize_loop_definition(resume_playback=False)

        recording_checkpoint = self._recording_checkpoint
        recording_channel = self._recording_channel
        self._recording_checkpoint = None
        self._position_origin_tick = tick
        if not (
            preserve_transport_start
            and self._recording_state is RecordingState.WAITING_START
            and self._start_mode is RecordingStartMode.MIDI_TRANSPORT
        ):
            self._clear_recording_request()
        if automatic:
            self._last_automatic_reset_tick = tick
        before_reset = None
        if on_reset is not None:
            before_reset = lambda: on_reset(tick)
        if hard:
            for index, locked in enumerate(self._phase_locked):
                if not locked:
                    self._phase_offsets[index] = 0
        try:
            self.coordinator.reset_phases(
                tick,
                disarm_channels=disarm_channels,
                phase_locked_channels=frozenset(
                    index for index, locked in enumerate(self._phase_locked) if locked
                ),
                phase_offsets=tuple(
                    self.phase_offset_tick(index) for index in range(self.channel_count)
                ),
                before_reset=before_reset,
            )
        finally:
            if recording_checkpoint is not None and recording_channel is not None:
                self._commit_undo(recording_channel, recording_checkpoint)
            self._schedule_next_reset(tick)
        for channel in tuple(self._deferred_resumes):
            if not self._phase_locked[channel]:
                del self._deferred_resumes[channel]
                self.coordinator.resume_playback(channel, tick)
        if self.transport_running:
            self._mark_beat_boundaries_processed(tick)

    def _schedule_next_reset(self, tick: int) -> None:
        self._next_reset_tick = None
        self._reset_reference_signature = None
        if self._reset_mode is ResetMode.BEAT:
            assert self._reset_interval_ticks is not None
            elapsed = tick - self._position_origin_tick
            self._next_reset_tick = self._position_origin_tick + (
                elapsed // self._reset_interval_ticks + 1
            ) * self._reset_interval_ticks
        elif self._reset_mode is ResetMode.LOOP:
            channel, tape = self._require_defined_reference()
            origin = self.phase_origin_tick(channel)
            length = tape.length_ticks
            self._next_reset_tick = origin + ((tick - origin) // length + 1) * length
            self._reset_reference_signature = (channel, length, origin)

    def _validate_reset_reference(self) -> None:
        if self._reset_mode is not ResetMode.LOOP:
            return
        try:
            channel, tape = self._require_defined_reference()
        except ValueError:
            self._disable_loop_reset()
            return

        signature = (channel, tape.length_ticks, self.phase_origin_tick(channel))
        if signature != self._reset_reference_signature:
            self._schedule_next_reset(self.current_tick)

    def _disable_loop_reset(self) -> None:
        self._reset_mode = ResetMode.OFF
        self._reset_interval_ticks = None
        self._next_reset_tick = None
        self._reset_reference_signature = None

    def toggle_transport(self) -> None:
        if self.transport_running:
            self.advance(self.current_tick)
            self._punch_notes.clear()
            self._deferred_resumes.clear()
            try:
                self.coordinator.stop(self.current_tick)
            finally:
                if self._recording_state is not RecordingState.WAITING_STOP:
                    self._finalize_loop_definition(resume_playback=False)
        else:
            if (
                self._record_armed
                and self._recording_state is RecordingState.RECORDING
            ):
                self._prepare_loop_definition(
                    self._require_recording_channel(), self.current_tick
                )
            self.coordinator.start(self.current_tick)
            if (
                self._definition_channel is not None
                and self._recording_state is RecordingState.RECORDING
            ):
                self.coordinator.suspend_playback(
                    self._definition_channel,
                    self.current_tick,
                )
            if (
                self._record_armed
                and self._recording_state is RecordingState.WAITING_START
            ):
                if self._start_mode is RecordingStartMode.IMMEDIATE:
                    self._begin_recording_window(self.current_tick)
                elif (
                    self._pending_boundary_tick is None
                    and self._start_mode is not RecordingStartMode.NEXT_GESTURE
                ):
                    self._schedule_start_boundary(self.current_tick)
            elif (
                self._record_armed
                and self._recording_state is RecordingState.IDLE
            ):
                self._begin_recording_request(self.current_tick)
            self._process_boundaries(self.current_tick, inclusive=True)
            self._mark_beat_boundaries_processed(self.current_tick)

    def toggle_recording(self) -> None:
        if self._recording_state is RecordingState.IDLE:
            self.set_recording_armed(True)
        elif self._recording_state is RecordingState.WAITING_START:
            self.set_recording_armed(False)
        elif self._recording_state is RecordingState.RECORDING:
            self.request_recording_stop()
        else:
            if self._cycle_waiting_for_start:
                self.set_recording_armed(False)
            else:
                self.cancel_pending_stop()

    def set_recording_armed(self, armed: bool) -> None:
        if not isinstance(armed, bool):
            raise TypeError("armed must be a bool")
        if armed:
            if self._record_armed:
                return
            self._validate_recording_reference(
                self.active_channel,
                self._start_mode,
                self._stop_mode,
                self._reference_channel,
            )
            self._set_recording_target(self.active_channel)
            try:
                if self.transport_running:
                    self._begin_recording_request(self.current_tick)
                elif self._start_mode is RecordingStartMode.IMMEDIATE:
                    self._begin_recording_window(self.current_tick)
                else:
                    if (
                        self._start_mode
                        is RecordingStartMode.NEXT_REFERENCE_LOOP_START
                    ):
                        self._require_defined_reference()
                    self._wait_for_recording_start(
                        self.current_tick,
                        schedule_boundary=False,
                    )
            except Exception:
                self._clear_recording_request()
                raise
            return
        if not self._record_armed:
            return
        if self._recording_state in (
            RecordingState.RECORDING,
            RecordingState.WAITING_STOP,
        ):
            channel = self._require_recording_channel()
            self.coordinator.set_record_armed(channel, False, self.current_tick)
            if self._definition_channel == channel:
                self._finalize_loop_definition(resume_playback=True)
        self._clear_recording_request()

    def configure_recording_sync(
        self,
        *,
        start_mode: RecordingStartMode | None = None,
        stop_mode: RecordingStopMode | None = None,
        reference_channel: int | None = None,
        start_beat_count: int | None = None,
        start_gesture_count: int | None = None,
        stop_gesture_count: int | None = None,
        stop_gesture_cycle: bool | None = None,
        stop_after_ticks: int | None = None,
    ) -> None:
        config = self._derive_recording_sync_config(
            start_mode=start_mode,
            stop_mode=stop_mode,
            reference_channel=reference_channel,
            start_beat_count=start_beat_count,
            start_gesture_count=start_gesture_count,
            stop_gesture_count=stop_gesture_count,
            stop_gesture_cycle=stop_gesture_cycle,
            stop_after_ticks=stop_after_ticks,
        )
        self._apply_recording_sync_config(
            config,
            restart_stop_gesture_count=(
                stop_mode is not None or stop_gesture_count is not None
            ),
        )

    def clear_triggers(self) -> None:
        """Restore immediate recording boundaries and disable automatic resets."""
        self.configure_reset(ResetMode.OFF)
        if self._recording_state is RecordingState.WAITING_START:
            self._begin_recording_window(self.current_tick)
        elif self._recording_state is RecordingState.WAITING_STOP:
            self.cancel_pending_stop()
        self.configure_recording_sync(
            start_mode=RecordingStartMode.IMMEDIATE,
            stop_mode=RecordingStopMode.IMMEDIATE,
        )

    def _derive_recording_sync_config(
        self,
        *,
        start_mode: RecordingStartMode | None,
        stop_mode: RecordingStopMode | None,
        reference_channel: int | None,
        start_beat_count: int | None,
        start_gesture_count: int | None,
        stop_gesture_count: int | None,
        stop_gesture_cycle: bool | None,
        stop_after_ticks: int | None,
    ) -> _RecordingSyncConfig:
        if start_mode is not None and not isinstance(start_mode, RecordingStartMode):
            raise TypeError("start_mode must be a RecordingStartMode")
        if stop_mode is not None and not isinstance(stop_mode, RecordingStopMode):
            raise TypeError("stop_mode must be a RecordingStopMode")
        if reference_channel is not None:
            reference_channel = self._channel_index(reference_channel)
        self._validate_sync_count(start_beat_count, "start_beat_count")
        self._validate_sync_count(start_gesture_count, "start_gesture_count")
        self._validate_sync_count(stop_gesture_count, "stop_gesture_count")
        if stop_gesture_cycle is not None and not isinstance(
            stop_gesture_cycle, bool
        ):
            raise TypeError("stop_gesture_cycle must be a bool")
        self._validate_stop_duration(stop_after_ticks)
        if self._recording_state in (
            RecordingState.WAITING_START,
            RecordingState.WAITING_STOP,
        ):
            raise RuntimeError("cancel the pending recording boundary before reconfiguring")
        next_start_mode = self._start_mode if start_mode is None else start_mode
        next_stop_mode = self._stop_mode if stop_mode is None else stop_mode
        if stop_gesture_cycle and next_stop_mode is not RecordingStopMode.NEXT_GESTURE:
            raise ValueError(
                "cycle stop synchronization requires gesture synchronization"
            )
        next_stop_gesture_cycle = (
            (
                bool(stop_gesture_cycle)
                if stop_gesture_cycle is not None
                else False
            )
            if stop_mode is not None
            else (
                self._stop_gesture_cycle
                if stop_gesture_cycle is None
                else stop_gesture_cycle
            )
        )
        next_reference_channel = (
            self._reference_channel
            if reference_channel is None
            else reference_channel
        )
        next_start_beat_count = self._next_beat_count(
            self._start_mode,
            self._start_beat_count,
            start_mode,
            start_beat_count,
            next_start_mode,
        )
        next_stop_after_ticks = self._next_stop_duration(
            self._stop_mode,
            self._stop_after_ticks,
            stop_mode,
            stop_after_ticks,
            next_stop_mode,
        )
        next_start_gesture_count = self._next_gesture_count(
            self._start_mode,
            self._start_gesture_count,
            start_mode,
            start_gesture_count,
            next_start_mode,
        )
        next_stop_gesture_count = self._next_gesture_count(
            self._stop_mode,
            self._stop_gesture_count,
            stop_mode,
            stop_gesture_count,
            next_stop_mode,
        )
        if (
            next_start_mode is RecordingStartMode.NEXT_REFERENCE_LOOP_START
            or next_stop_mode is RecordingStopMode.NEXT_REFERENCE_LOOP_START
        ) and next_reference_channel is None:
            raise ValueError("reference-loop sync requires a selected reference channel")
        if self._reset_mode is ResetMode.LOOP:
            if next_reference_channel is None or (
                self.tapes[next_reference_channel].length_ticks <= 0
            ):
                raise ValueError(
                    "loop reset requires a reference channel with a defined loop"
                )
        if self._record_armed:
            recording_channel = (
                self.active_channel
                if self._recording_channel is None
                else self._recording_channel
            )
            self._validate_recording_reference(
                recording_channel,
                next_start_mode,
                next_stop_mode,
                next_reference_channel,
            )
        return _RecordingSyncConfig(
            start_mode=next_start_mode,
            stop_mode=next_stop_mode,
            reference_channel=next_reference_channel,
            start_beat_count=next_start_beat_count,
            start_gesture_count=next_start_gesture_count,
            stop_gesture_count=next_stop_gesture_count,
            stop_gesture_cycle=next_stop_gesture_cycle,
            stop_after_ticks=next_stop_after_ticks,
        )

    def _apply_recording_sync_config(
        self,
        config: _RecordingSyncConfig,
        *,
        restart_stop_gesture_count: bool,
    ) -> None:
        self._start_mode = config.start_mode
        self._stop_mode = config.stop_mode
        self._start_beat_count = config.start_beat_count
        self._stop_after_ticks = config.stop_after_ticks
        self._start_gesture_count = config.start_gesture_count
        self._stop_gesture_count = config.stop_gesture_count
        self._stop_gesture_cycle = config.stop_gesture_cycle
        self._reference_channel = config.reference_channel
        if self._recording_state is RecordingState.RECORDING:
            if self._stop_mode is not RecordingStopMode.NEXT_GESTURE:
                self._stop_gestures_remaining = None
            elif restart_stop_gesture_count:
                self._stop_gestures_remaining = self._stop_gesture_count
            if self._stop_mode is RecordingStopMode.AFTER_DURATION:
                if self._recording_start_tick is None:
                    raise RuntimeError("active recording has no start tick")
                if self._stop_after_ticks is None:
                    raise RuntimeError("duration-synchronized stop has no duration")
                stop_tick = self._recording_start_tick + self._stop_after_ticks
                if stop_tick <= self.current_tick:
                    self._finish_recording_window(self.current_tick)
                else:
                    self._set_pending_recording_boundary(stop_tick)
            else:
                self._clear_pending_recording_boundary()
        if self._reset_mode is ResetMode.LOOP:
            self._schedule_next_reset(self.current_tick)

    def request_recording_stop(self) -> None:
        if self._recording_state is RecordingState.WAITING_START:
            self.set_recording_armed(False)
            return
        if self._recording_state is not RecordingState.RECORDING:
            raise RuntimeError("recording is not active")
        if self._stop_mode in (
            RecordingStopMode.IMMEDIATE,
            RecordingStopMode.AFTER_DURATION,
            RecordingStopMode.NEXT_GESTURE,
            RecordingStopMode.MIDI_TRANSPORT,
        ):
            self._finish_recording_window(self.current_tick)
            return
        self._wait_for_recording_stop(self.current_tick)

    def cancel_pending_stop(self) -> None:
        if self._recording_state is not RecordingState.WAITING_STOP:
            raise RuntimeError("there is no pending recording stop")
        self._resume_recording_after_pending_stop(reset_gesture_count=True)

    def select_channel(self, channel: int) -> None:
        channel = self._channel_index(channel)
        previous = self.active_channel
        if channel == previous:
            return

        was_armed = self._record_armed
        if was_armed:
            self._validate_recording_reference(
                channel,
                self._start_mode,
                self._stop_mode,
                self._reference_channel,
            )
        old_recording_channel = self._recording_channel
        if was_armed and old_recording_channel == previous:
            if self.recorders[previous].record_armed:
                self.coordinator.set_record_armed(previous, False, self.current_tick)
            if self._definition_channel == previous:
                self._finalize_loop_definition(resume_playback=True)
            self._clear_recording_request()
        if self._mode is RecordMode.OVERWRITE:
            self._set_mode(RecordMode.OVERDUB)
        self.coordinator.set_focus(channel, self.current_tick)
        if was_armed:
            self._set_recording_target(channel)
            if self.transport_running:
                self._begin_recording_request(self.current_tick)
            elif self._start_mode is RecordingStartMode.IMMEDIATE:
                self._begin_recording_window(self.current_tick)
            else:
                self._wait_for_recording_start(
                    self.current_tick,
                    schedule_boundary=False,
                )

    @staticmethod
    def _validate_recording_reference(
        channel: int,
        start_mode: RecordingStartMode,
        stop_mode: RecordingStopMode,
        reference_channel: int | None,
    ) -> None:
        uses_reference_boundary = (
            start_mode is RecordingStartMode.NEXT_REFERENCE_LOOP_START
            or stop_mode is RecordingStopMode.NEXT_REFERENCE_LOOP_START
        )
        if uses_reference_boundary and reference_channel == channel:
            raise ValueError(
                "recording channel cannot use itself as the reference channel"
            )

    def toggle_mode(self) -> None:
        if self._mode is RecordMode.OVERWRITE:
            self._set_mode(RecordMode.OVERDUB)
            return
        if not self._record_armed:
            self.set_recording_armed(True)
        self._set_mode(RecordMode.OVERWRITE)

    def toggle_pitch_replace(self) -> None:
        if self._mode is RecordMode.REPLACE_PITCH:
            self._set_mode(RecordMode.OVERDUB)
            return
        if not self._record_armed:
            self._validate_recording_reference(
                self.active_channel, self._start_mode, self._stop_mode,
                self._reference_channel,
            )
        self._set_mode(RecordMode.REPLACE_PITCH)
        if not self._record_armed:
            self.set_recording_armed(True)

    def set_subtractive_mode(self, mode: RecordMode) -> None:
        if mode not in _SUBTRACTIVE_MODES:
            raise ValueError("mode must be a subtractive recording mode")
        if not self._record_armed:
            self._validate_recording_reference(
                self.active_channel, self._start_mode, self._stop_mode,
                self._reference_channel,
            )
        self._set_mode(mode)
        if not self._record_armed:
            self.set_recording_armed(True)

    def set_overdub_mode(self) -> None:
        self._set_mode(RecordMode.OVERDUB)

    def _allocate_gesture_id(self) -> int:
        highest = max(
            (item.gesture_id for tape in self.tapes for item in tape.intervals()),
            default=0,
        )
        self.preprocessor.reserve_gesture_ids_through(highest)
        return self.preprocessor.allocate_gesture_id()

    def set_coalesce(self, coalesce: bool) -> None:
        if not isinstance(coalesce, bool):
            raise TypeError("coalesce must be a bool")
        if coalesce == self._coalesce:
            return
        for channel in range(self.channel_count):
            self.coordinator.set_record_coalesce(channel, coalesce, self.current_tick)
        self._coalesce = coalesce

    def clear_active_tape(self) -> None:
        self.clear_tape(self.active_channel)

    def clear_tape(self, channel: int) -> None:
        channel = self._channel_index(channel)
        before = self.tapes[channel].snapshot()
        self._cancel_pending_recording_for_cleared_reference(channel)
        tape = self.tapes[channel]
        had_intervals = bool(tape.intervals())
        was_defining = self._definition_channel == channel
        was_armed = channel == self.active_channel and self._record_armed
        was_transport_running = self.transport_running
        if was_defining:
            self._clear_loop_definition()
        self.coordinator.clear_tape(channel, self.current_tick)
        if was_defining and had_intervals:
            tape.finalize_length()
        reset_length = not had_intervals and tape.length_ticks > 0
        if reset_length:
            self._truncate_cleared_empty_tape(channel)
        elif was_defining and had_intervals and was_transport_running:
            self.coordinator.resume_playback(channel, self.current_tick)
        if was_armed and was_transport_running and tape.length_ticks == 0:
            self._prepare_loop_definition(channel, self.current_tick)
            self.coordinator.suspend_playback(channel, self.current_tick)
        elif reset_length and was_transport_running:
            self.coordinator.resume_playback(channel, self.current_tick)
        if (
            self._reset_mode is ResetMode.LOOP
            and self._reference_channel == channel
            and tape.length_ticks <= 0
        ):
            self._disable_loop_reset()
        self._commit_undo(channel, before)

    def delete_interval(
        self,
        channel: int,
        interval_id: int,
        *,
        performer_initiated: bool = True,
    ) -> None:
        channel = self._channel_index(channel)
        if isinstance(interval_id, bool) or not isinstance(interval_id, int):
            raise TypeError("interval_id must be an integer")
        if not isinstance(performer_initiated, bool):
            raise TypeError("performer_initiated must be a bool")
        if (
            self._recording_state is not RecordingState.IDLE
            and self._recording_channel == channel
        ):
            raise SessionOperationRejected(
                "cannot delete a note during recording on its channel"
            )

        if not any(
            interval.id == interval_id for interval in self.tapes[channel].intervals()
        ):
            raise IntervalNotFoundError(
                f"interval ID {interval_id} does not exist"
            )
        before = self.tapes[channel].snapshot()
        self.coordinator.delete_interval(channel, self.current_tick, interval_id)
        if performer_initiated:
            self._commit_undo(channel, before)
        else:
            self._undo_checkpoints[channel] = None

    def _validate_loop_extent_change(self, channel: int, operation: str) -> None:
        recorder = self.recorders[channel]
        if self._recording_state is not RecordingState.IDLE and (
            self._recording_channel == channel
            or self._reference_channel == channel
        ):
            raise RuntimeError(
                f"cannot {operation} a loop during a pending or active recording"
            )
        if (
            recorder.record_armed
            or recorder.pending_segment is not None
            or self._definition_channel == channel
        ):
            raise RuntimeError(
                f"cannot {operation} a loop while its channel is armed or recording"
            )

    def trim_loop(self, channel: int, trim_ticks: int, edge: str = "end") -> int:
        channel = self._channel_index(channel)
        trim_ticks = _validate_tick(trim_ticks)
        if trim_ticks == 0:
            raise ValueError("trim amount must be greater than zero")

        self._validate_loop_extent_change(channel, "trim")

        before = self.tapes[channel].snapshot()
        length = self.coordinator.trim_tape(
            channel, self.current_tick, trim_ticks, edge
        )
        self._phase_offsets[channel] = self.phase_offset_tick(channel)
        if (
            self._reset_mode is ResetMode.LOOP
            and self._reference_channel == channel
            and length == 0
        ):
            self._disable_loop_reset()
        self._commit_undo(channel, before)
        return length

    def trim_loop_content(self, channel: int, edge: str) -> int:
        channel = self._channel_index(channel)
        self._validate_loop_extent_change(channel, "trim")
        before = self.tapes[channel].snapshot()
        length = self.coordinator.trim_tape_content(
            channel, self.current_tick, edge
        )
        self._phase_offsets[channel] = self.phase_offset_tick(channel)
        if (
            self._reset_mode is ResetMode.LOOP
            and self._reference_channel == channel
            and length == 0
        ):
            self._disable_loop_reset()
        self._commit_undo(channel, before)
        return length

    def extend_loop(self, channel: int, extend_ticks: int, edge: str = "end") -> int:
        channel = self._channel_index(channel)
        extend_ticks = _validate_tick(extend_ticks)
        self._validate_loop_extent_change(channel, "extend")
        before = self.tapes[channel].snapshot()
        length = self.coordinator.extend_tape(
            channel, self.current_tick, extend_ticks, edge
        )
        self._phase_offsets[channel] = self._phase_offsets[channel] % length if length else 0
        self._commit_undo(channel, before)
        return length

    def _cancel_pending_recording_for_cleared_reference(
        self, channel: int
    ) -> None:
        waiting_start = (
            self._recording_state is RecordingState.WAITING_START
            and self._start_mode is not RecordingStartMode.MIDI_TRANSPORT
        )
        waiting_stop = (
            self._recording_state is RecordingState.WAITING_STOP
            and not self._cycle_waiting_for_start
        )
        if self._reference_channel == channel and (waiting_start or waiting_stop):
            self._cancel_due_to_reference_change()

    def _truncate_cleared_empty_tape(self, channel: int) -> None:
        if self.schedulers[channel].running:
            self.coordinator.suspend_playback(channel, self.current_tick)
        tape = self.tapes[channel]
        tape.truncate()
        self._phase_offsets[channel] = 0
        self.coordinator.set_phase_origin(
            channel, self.current_tick, self.current_tick
        )

    def shift_phase(self, channel: int, displacement_ticks: int) -> None:
        """Move a channel's playback phase without modifying its tape.

        Positive displacements advance the playhead, so notes occur earlier.
        Negative displacements retard it. The origin may be any integer; phase
        is read modulo the loop length.
        """
        channel = self._channel_index(channel)
        if isinstance(displacement_ticks, bool) or not isinstance(
            displacement_ticks, int
        ):
            raise TypeError("phase displacement must be an integer tick count")
        if self.tapes[channel].length_ticks == 0:
            raise RuntimeError("cannot rephase a channel with an undefined loop length")
        self._require_rephase_idle(channel)

        tick = self.current_tick
        origin = self.phase_origin_tick(channel) - displacement_ticks
        self.coordinator.set_phase_origin(channel, tick, origin)
        self._phase_offsets[channel] = (
            self._phase_offsets[channel] + displacement_ticks
        ) % self.tapes[channel].length_ticks

    def set_phase_offset(
        self, channel: int, offset: int, *, immediate: bool = False
    ) -> None:
        """Set the stored source-relative offset, optionally moving playback."""
        channel = self._channel_index(channel)
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise TypeError("phase offset must be an integer")
        if not isinstance(immediate, bool):
            raise TypeError("immediate must be a bool")
        length = self.tapes[channel].length_ticks
        if not length:
            raise RuntimeError("cannot rephase a channel with an undefined loop length")
        self._require_rephase_idle(channel)
        offset %= length
        old_offset = self.phase_offset_tick(channel)
        origin = self.phase_origin_tick(channel)
        self._phase_offsets[channel] = offset
        if immediate:
            origin += old_offset - offset
            self.coordinator.displace_phase(channel, self.current_tick, origin)
        if immediate and channel in self._deferred_resumes:
            delay = self._ticks_until_note_start(channel, self.current_tick - origin)
            if delay:
                self._deferred_resumes[channel] = self.current_tick + delay
            else:
                del self._deferred_resumes[channel]
                self.coordinator.resume_playback(channel, self.current_tick)

    def restore_phase_offset(self, channel: int, offset: int) -> None:
        """Restore an offset with the current tick as the new source origin."""
        channel = self._channel_index(channel)
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise TypeError("phase offset must be an integer")
        length = self.tapes[channel].length_ticks
        if offset < 0 or (offset >= length if length else offset != 0):
            raise ValueError("phase offset must be normalized to the loop length")
        self._require_rephase_idle(channel)
        self.coordinator.set_phase_origin(
            channel, self.current_tick, self.current_tick - offset
        )
        self._phase_offsets[channel] = offset

    def _require_rephase_idle(self, channel: int) -> None:
        if not self.plugin_tape_editable(channel):
            raise RuntimeError(
                "cannot rephase a channel during an active or pending recording"
            )

    def plugin_tape_editable(self, channel: int) -> bool:
        channel = self._channel_index(channel)
        recorder = self.recorders[channel]
        return not ((
            self._recording_state is not RecordingState.IDLE
            and channel in (self._recording_channel, self._reference_channel)
        ) or (
            recorder.record_armed
            or recorder.pending_segment is not None
            or self._definition_channel == channel
        ))

    def copy_loop(
        self, source_channel: int, destination_channel: int | None = None
    ) -> None:
        """Replace a channel's loop with a copy of another channel's loop.

        The destination adopts the source's length, phase origin, and transpose
        offset. If transport is running and the copied timeline is mid-note, the
        destination stays silent until the next note start.
        """
        source = self._channel_index(source_channel)
        if destination_channel is None:
            destination_channel = self.active_channel
        destination = self._channel_index(destination_channel)
        if source == destination:
            raise ValueError("source and destination channels must differ")
        self._require_copy_idle(source, destination)

        before = self.tapes[destination].snapshot()
        tick = self.current_tick
        origin = self.phase_origin_tick(source)
        snapshot = self.tapes[source].snapshot()
        gesture_base = max(
            (interval.gesture_id for tape in self.tapes for interval in tape.intervals()),
            default=0,
        )
        if self.schedulers[destination].running:
            self.coordinator.suspend_playback(destination, tick)
        self._deferred_resumes.pop(destination, None)

        destination_tape = self.tapes[destination]
        destination_tape.clear()
        destination_tape.set_empty_length_ticks(snapshot.length_ticks)
        gesture_ids: dict[int, int] = {}
        for interval in snapshot.intervals:
            if interval.gesture_id not in gesture_ids:
                gesture_ids[interval.gesture_id] = gesture_base + len(gesture_ids) + 1
            destination_tape.insert(
                IntervalInsert(
                    interval.start,
                    interval.duration,
                    interval.pitch,
                    interval.velocity,
                    gesture_ids[interval.gesture_id],
                )
            )
        self.coordinator.set_phase_origin(destination, tick, origin)
        self._phase_offsets[destination] = self.phase_offset_tick(source)
        self.set_transpose_offset(destination, self.transpose_offset(source))

        if self._reset_mode is ResetMode.LOOP:
            self._validate_reset_reference()
        if self.transport_running:
            delay = self._ticks_until_note_start(destination, tick - origin)
            if delay == 0:
                self.coordinator.resume_playback(destination, tick)
            else:
                self._deferred_resumes[destination] = tick + delay
        self._commit_undo(destination, before)

    def _require_copy_idle(self, source: int, destination: int) -> None:
        pair = (source, destination)
        if self._recording_state is not RecordingState.IDLE and (
            self._recording_channel in pair or self._reference_channel in pair
        ):
            raise RuntimeError("cannot copy a loop during a pending or active recording")
        for channel in pair:
            recorder = self.recorders[channel]
            if (
                self._definition_channel == channel
                or recorder.record_armed
                or recorder.pending_segment is not None
            ):
                raise RuntimeError(
                    "cannot copy a loop while its channel is armed or recording"
                )

    def transfer_echo(
        self, source_channel: int, destination_channel: int, delay_ticks: int
    ) -> None:
        """Replace a destination with one delayed source snapshot."""
        source = self._channel_index(source_channel)
        destination = self._channel_index(destination_channel)
        if source == destination:
            raise SessionOperationRejected("source and destination channels must differ")
        if type(delay_ticks) is not int or delay_ticks < 1:
            raise SessionOperationRejected("delay must be a positive tick count")
        try:
            self._require_rephase_idle(destination)
        except RuntimeError as error:
            raise SessionOperationRejected(str(error)) from error

        snapshot = self.tapes[source].snapshot()
        if snapshot.length_ticks == 0 or not snapshot.intervals:
            raise SessionOperationRejected("source tape is empty")
        before = self.tapes[destination].snapshot()
        tick = self.current_tick
        origin = self.phase_origin_tick(source)
        source_offset = self.phase_offset_tick(source)
        gesture_ids: dict[int, int] = {}
        copied: list[IntervalInsert] = []
        for interval in snapshot.intervals:
            if interval.gesture_id not in gesture_ids:
                gesture_ids[interval.gesture_id] = self._allocate_gesture_id()
            copied.append(IntervalInsert(
                (interval.start + delay_ticks) % snapshot.length_ticks,
                interval.duration,
                interval.pitch,
                interval.velocity,
                gesture_ids[interval.gesture_id],
            ))

        was_running = self.transport_running
        if self.schedulers[destination].running:
            self.coordinator.suspend_playback(destination, tick)
        self._deferred_resumes.pop(destination, None)
        self.tapes[destination].replace_contents(snapshot.length_ticks, tuple(copied))
        self.coordinator.set_phase_origin(destination, tick, origin)
        self._phase_offsets[destination] = source_offset
        if self._reset_mode is ResetMode.LOOP:
            self._validate_reset_reference()
        if was_running:
            self.coordinator.resume_playback(destination, tick, force=True)
        self._commit_undo(destination, before)

    def erode_gate(
        self, channel: int, revision: int, ranges: tuple[tuple[int, int], ...]
    ) -> int:
        """Apply one revision-checked batch of autonomous gate cuts."""
        channel = self._channel_index(channel)
        tape = self.tapes[channel]
        if not self.plugin_tape_editable(channel):
            raise SessionOperationRejected("cannot erode a channel during recording")
        if tape.revision != revision:
            raise SessionOperationRejected("erosion plan is stale")
        if not tape.length_ticks or len(tape.intervals()) > 4096:
            raise SessionOperationRejected("erosion tape is empty or exceeds the work limit")
        if any(start + duration > tape.length_ticks for start, duration in ranges):
            raise SessionOperationRejected("erosion range exceeds the loop")
        candidate = deepcopy(tape)
        resolver = IntervalResolver()
        before_ticks = sum(interval.duration for interval in tape.intervals())
        for start, duration in ranges:
            erase_region(candidate, resolver, start, duration, self._allocate_gesture_id)
        removed = before_ticks - sum(interval.duration for interval in candidate.intervals())
        if removed != sum(duration for _, duration in ranges):
            raise SessionOperationRejected("erosion plan no longer matches occupied gate")
        try:
            self.coordinator.restore_tape(channel, self.current_tick, candidate.snapshot())
        finally:
            if tape.revision != revision:
                self._undo_checkpoints[channel] = None
        return removed

    def next_scheduling_tick(self) -> int | None:
        """Return the next internal reset, recording, or deferred-resume boundary."""
        if not self.transport_running:
            return None
        candidates = [
            tick for tick in (
                self._next_reset_tick, self._pending_boundary_tick,
                *self._deferred_resumes.values(),
            )
            if tick is not None and tick > self.current_tick
        ]
        return min(candidates, default=None)

    def _ticks_until_note_start(self, channel: int, position: int) -> int:
        """Return 0 if a note can start at ``position``, else ticks until the next start."""
        tape = self.tapes[channel]
        length = tape.length_ticks
        if length == 0:
            return 0
        position %= length
        active = tape.at(position)
        if active is None or (position - active.start) % length == 0:
            return 0
        return min(
            (interval.start - position) % length
            for interval in tape.intervals()
            if (interval.start - position) % length
        )

    def set_loop_length(self, channel: int, length_ticks: int) -> None:
        channel = self._channel_index(channel)
        length_ticks = _validate_tick(length_ticks)
        if length_ticks == 0:
            raise ValueError("loop length must be greater than zero")
        if self.transport_running:
            raise RuntimeError(
                "loop length can only be changed while transport is stopped"
            )

        tape = self.tapes[channel]
        if tape.intervals():
            raise ValueError("loop length can only be changed on an empty channel")
        recorder = self.recorders[channel]
        if (
            self._recording_state is not RecordingState.IDLE
            and self._recording_channel == channel
        ) or (
            recorder.record_armed
            or recorder.pending_segment is not None
            or self._definition_channel == channel
        ):
            raise RuntimeError(
                "loop length cannot be changed during an active or pending recording"
            )

        phase_origin = self.phase_origin_tick(channel)
        phase_offset = self.phase_offset_tick(channel)
        before = tape.snapshot()
        tape.set_empty_length_ticks(length_ticks)
        self._phase_offsets[channel] = phase_offset % length_ticks
        self.coordinator.set_phase_origin(channel, self.current_tick, phase_origin)
        self._commit_undo(channel, before)

    def change_program(self, program: int) -> None:
        if isinstance(program, bool) or not isinstance(program, int):
            raise TypeError("program must be an integer")
        if not 0 <= program <= 127:
            raise ValueError("program must be between 0 and 127")
        route = self.routes[self.active_channel]
        route.sink.send(
            mido.Message(
                "program_change",
                channel=route.midi_channel,
                program=program,
            )
        )
        self.programs[self.active_channel] = program

    def change_bank_program(self, bank_msb: int, program: int) -> None:
        for value, name in ((bank_msb, "bank_msb"), (program, "program")):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer")
            if not 0 <= value <= 127:
                raise ValueError(f"{name} must be between 0 and 127")
        route = self.routes[self.active_channel]
        route.sink.send(
            mido.Message(
                "control_change",
                channel=route.midi_channel,
                control=0,
                value=bank_msb,
            )
        )
        route.sink.send(
            mido.Message(
                "program_change",
                channel=route.midi_channel,
                program=program,
            )
        )
        self.bank_msbs[self.active_channel] = bank_msb
        self.programs[self.active_channel] = program

    def process_midi_message(
        self,
        message: mido.Message,
        tick: int,
        *,
        on_reset: Callable[[int], None] | None = None,
        on_recording_change: Callable[[int, RecordingState], None] | None = None,
        input_transform: Callable[[MidiInputEvent, int], MidiInputEvent] | None = None,
    ) -> None:
        midi_event = adapt_mido_message(message, timestamp_ns=0)
        defer = (
            self._mode in _SUBTRACTIVE_MODES
            and midi_event.kind is MidiInputEventType.NOTE_ON
        )
        if defer:
            self.coordinator.defer_input_onsets(self.active_channel, tick)
        consumed = False
        try:
            consumed = self._process_midi_message(
                message, tick, on_reset=on_reset,
                on_recording_change=on_recording_change,
                input_transform=input_transform,
            )
        finally:
            if defer:
                self.coordinator.finish_input_onsets(consumed=consumed)

    def _process_midi_message(
        self,
        message: mido.Message,
        tick: int,
        *,
        on_reset: Callable[[int], None] | None = None,
        on_recording_change: Callable[[int, RecordingState], None] | None = None,
        input_transform: Callable[[MidiInputEvent, int], MidiInputEvent] | None = None,
    ) -> bool:
        message_type = getattr(message, "type", None)
        if message_type == "start" and self._reset_mode is ResetMode.TRANSPORT:
            tick = _validate_tick(tick)
            if tick < self.current_tick:
                raise ValueError("tick must be nondecreasing")
            self._process_boundaries(tick, inclusive=False, on_reset=on_reset, on_recording_change=on_recording_change)
            self._execute_reset(
                tick, preserve_transport_start=True, on_reset=on_reset
            )
        else:
            self.advance(tick, on_reset=on_reset, on_recording_change=on_recording_change)
        if (
            message_type == "start"
            and self._recording_state is RecordingState.WAITING_START
            and self._start_mode is RecordingStartMode.MIDI_TRANSPORT
        ):
            self._begin_recording_window(tick)
        elif (
            message_type == "stop"
            and self._recording_state is RecordingState.RECORDING
            and self._stop_mode is RecordingStopMode.MIDI_TRANSPORT
        ):
            self._finish_recording_window(tick)
        active = (
            self.transport_running
            and self._recording_state in (
                RecordingState.RECORDING, RecordingState.WAITING_STOP
            )
            and self.recorders[self.active_channel].record_armed
        )
        intercept_subtractive_input = (
            active
            and self._mode in _SUBTRACTIVE_MODES
            and not self._passthrough_subtractive_gesture
        )
        control_input = (
            self._mode in _SUBTRACTIVE_MODES
            and not self._passthrough_subtractive_gesture
            and (active or self._subtractive_control_gesture)
        )
        normalized_message = (
            message.copy(channel=0)
            if message_type in ("note_on", "note_off")
            else message
        )
        midi_event = adapt_mido_message(normalized_message, timestamp_ns=0)
        if input_transform is not None:
            midi_event = input_transform(midi_event, self.active_channel)
            if not isinstance(midi_event, MidiInputEvent):
                raise TypeError("input_transform must return a MidiInputEvent")
        process_voice = True
        consumed = False
        if control_input and message_type in ("note_on", "note_off"):
            note = midi_event.pitch
            if note is None:
                raise RuntimeError("normalized note event has no pitch")
            note_on = midi_event.kind is MidiInputEventType.NOTE_ON
            held = self._control_notes.get(note, 0)
            if note_on:
                self._control_notes[note] = held + 1
                process_voice = held == 0
            elif held > 1:
                self._control_notes[note] = held - 1
                process_voice = False
            elif held:
                del self._control_notes[note]
        voice_event = (
            self.preprocessor.process(midi_event)
            if process_voice else None
        )
        if voice_event is not None:
            if (
                voice_event.kind is VoiceEventType.VOICE_START
                and self._cycle_waiting_for_start
            ):
                self._finish_recording_window(tick)
            if (
                voice_event.kind is VoiceEventType.VOICE_START
                and self.transport_running
                and self._recording_state is RecordingState.WAITING_START
                and self._start_mode is RecordingStartMode.NEXT_GESTURE
            ):
                self._count_start_gesture(tick)
            if (
                voice_event.kind is VoiceEventType.VOICE_START
                and self._mode in _SUBTRACTIVE_MODES
                and not intercept_subtractive_input
            ):
                self._passthrough_subtractive_gesture = True
            elif (
                voice_event.kind is VoiceEventType.VOICE_START
                and intercept_subtractive_input
            ):
                self._subtractive_control_gesture = True
            if (
                self._mode not in _SUBTRACTIVE_MODES
                or self._passthrough_subtractive_gesture
            ):
                self.coordinator.handle_voice_event(voice_event, tick)

        if intercept_subtractive_input and message_type in ("note_on", "note_off"):
            note = midi_event.pitch
            if note is None:
                raise RuntimeError("normalized note event has no pitch")
            note_on = midi_event.kind is MidiInputEventType.NOTE_ON
            if self._mode in (RecordMode.ERASE_NOTE, RecordMode.ERASE_GESTURE):
                if note_on:
                    self.coordinator.erase_at(self.active_channel, tick)
                    consumed = True
            elif self._mode is RecordMode.PUNCH:
                if note_on:
                    self._punch_notes[note] = self._punch_notes.get(note, 0) + 1
                    consumed = True
                elif note in self._punch_notes:
                    count = self._punch_notes[note] - 1
                    if count:
                        self._punch_notes[note] = count
                    else:
                        del self._punch_notes[note]
                self.coordinator.set_punch_gate(
                    self.active_channel, bool(self._punch_notes), tick
                )

        if voice_event is not None:
            if voice_event.kind is VoiceEventType.VOICE_END:
                self._passthrough_subtractive_gesture = False
                self._subtractive_control_gesture = False
                self._complete_gesture(tick)
        return consumed

    def close(self) -> None:
        errors: list[Exception] = []
        self._deferred_resumes.clear()
        if self.transport_running:
            try:
                self.coordinator.stop(self.current_tick)
            except Exception as error:
                errors.append(error)
            finally:
                self._finalize_loop_definition(resume_playback=False)
        try:
            self.coordinator.disconnect_input(self.current_tick)
        except Exception as error:
            errors.append(error)
        self.preprocessor.reset()
        self._passthrough_subtractive_gesture = False
        self._subtractive_control_gesture = False
        if errors:
            raise ExceptionGroup("failed to close session", errors)

    def replace_input(self) -> None:
        try:
            self.coordinator.replace_input(self.current_tick)
        finally:
            self.preprocessor.reset()
            self._punch_notes.clear()
            self._control_notes.clear()
            self._passthrough_subtractive_gesture = False
            self._subtractive_control_gesture = False

    def panic(self) -> None:
        errors: list[Exception] = []
        for channel in self.coordinator.channels:
            try:
                channel.output.panic()
                channel.articulator.forget_output_state()
            except Exception as error:
                errors.append(error)
        if errors:
            raise ExceptionGroup("failed to panic all MIDI outputs", errors)

    def _set_mode(self, mode: RecordMode) -> None:
        if mode is self._mode:
            return
        if (mode in _SUBTRACTIVE_MODES) != (self._mode in _SUBTRACTIVE_MODES):
            self.coordinator.replace_input(self.current_tick)
            self.preprocessor.reset()
            self._punch_notes.clear()
            self._control_notes.clear()
            self._passthrough_subtractive_gesture = False
            self._subtractive_control_gesture = False
        if mode in _SUBTRACTIVE_MODES:
            self._punch_notes.clear()
        if mode in _SUBTRACTIVE_MODES or mode is RecordMode.REPLACE_PITCH:
            if self._definition_channel is not None:
                self._finalize_loop_definition(resume_playback=True)
        for channel in range(self.channel_count):
            self.coordinator.set_record_mode(channel, mode, self.current_tick)
        self._mode = mode
        if (
            mode is not RecordMode.REPLACE_PITCH and mode not in _SUBTRACTIVE_MODES
            and self.transport_running
            and self._recording_state in (RecordingState.RECORDING, RecordingState.WAITING_STOP)
        ):
            self._prepare_loop_definition(self._require_recording_channel(), self.current_tick)

    def _prepare_loop_definition(self, channel: int, tick: int) -> None:
        if (
            self._definition_channel is not None
            or self.tapes[channel].length_ticks != 0
            or self._mode is RecordMode.REPLACE_PITCH
            or self._mode in _SUBTRACTIVE_MODES
        ):
            return
        if self.schedulers[channel].running:
            self.coordinator.suspend_playback(channel, tick)
        self.coordinator.set_phase_origin(channel, tick, tick)
        self._phase_offsets[channel] = 0
        self._definition_channel = channel
        self._definition_start_tick = tick

    def _begin_recording_request(self, tick: int) -> None:
        if self._start_mode is RecordingStartMode.IMMEDIATE:
            self._begin_recording_window(tick)
            return
        self._wait_for_recording_start(tick)

    def _set_recording_target(self, channel: int) -> None:
        self._record_armed = True
        self._recording_channel = channel

    def _wait_for_recording_start(
        self,
        tick: int,
        *,
        schedule_boundary: bool = True,
    ) -> None:
        self._recording_state = RecordingState.WAITING_START
        self._initialize_start_gesture_count()
        if (
            schedule_boundary
            and self._start_mode is not RecordingStartMode.NEXT_GESTURE
        ):
            self._schedule_start_boundary(tick)

    def _wait_for_recording_stop(self, tick: int) -> None:
        self._recording_state = RecordingState.WAITING_STOP
        try:
            if self._stop_mode is RecordingStopMode.NEXT_REFERENCE_LOOP_START:
                self._schedule_stop_boundary(tick)
            else:
                self._set_pending_recording_boundary(
                    self._next_global_boundary(
                        tick,
                        self._stop_mode,
                        None,
                    )
                )
        except Exception:
            self._resume_recording_after_pending_stop(reset_gesture_count=True)
            raise

    def _wait_for_cycle_gesture_start(self) -> None:
        self._recording_state = RecordingState.WAITING_STOP
        self._cycle_waiting_for_start = True

    def _resume_recording_after_pending_stop(
        self, *, reset_gesture_count: bool
    ) -> None:
        self._recording_state = RecordingState.RECORDING
        self._cycle_waiting_for_start = False
        self._clear_pending_recording_boundary()
        if reset_gesture_count:
            self._stop_gestures_remaining = None

    def _set_pending_recording_boundary(
        self,
        tick: int,
        *,
        reference_signature: tuple[int, int] | None = None,
    ) -> None:
        self._pending_boundary_tick = tick
        self._pending_reference_signature = reference_signature

    def _clear_pending_recording_boundary(self) -> None:
        self._pending_boundary_tick = None
        self._pending_reference_signature = None

    def _begin_recording_window(self, tick: int) -> None:
        channel = self._require_recording_channel()
        self._recording_checkpoint = self.tapes[channel].snapshot()
        self._recording_start_tick = tick
        self._clear_pending_recording_boundary()
        self._start_gestures_remaining = None
        self._cycle_waiting_for_start = False
        if self._stop_mode is RecordingStopMode.NEXT_GESTURE:
            self._stop_gestures_remaining = self._stop_gesture_count or 1
        else:
            self._stop_gestures_remaining = None
        if self._stop_mode is RecordingStopMode.AFTER_DURATION:
            if self._stop_after_ticks is None:
                raise RuntimeError("duration-synchronized stop has no duration")
            self._set_pending_recording_boundary(
                tick + self._stop_after_ticks
            )
        if self.transport_running:
            self._prepare_loop_definition(channel, tick)
            self.coordinator.set_record_armed(channel, True, tick)
            if self._definition_channel == channel:
                self.coordinator.suspend_playback(channel, tick)
        else:
            self.coordinator.set_record_armed(channel, True, tick)
        self._recording_state = RecordingState.RECORDING

    def _finish_recording_window(self, tick: int) -> None:
        channel = self._require_recording_channel()
        if self.recorders[channel].record_armed:
            self.coordinator.set_record_armed(channel, False, tick)
        if self._definition_channel == channel:
            self._finalize_loop_definition(resume_playback=True)
        self._clear_recording_request()

    def _clear_recording_request(self) -> None:
        if self._recording_checkpoint is not None and self._recording_channel is not None:
            channel = self._recording_channel
            before = self._recording_checkpoint
            self._recording_checkpoint = None
            self._commit_undo(channel, before)
        self._punch_notes.clear()
        self._record_armed = False
        self._recording_state = RecordingState.IDLE
        self._recording_channel = None
        self._recording_start_tick = None
        self._clear_pending_recording_boundary()
        self._start_gestures_remaining = None
        self._stop_gestures_remaining = None
        self._cycle_waiting_for_start = False

    def _require_recording_channel(self) -> int:
        if self._recording_channel is None:
            raise RuntimeError("recording request has no target channel")
        return self._recording_channel

    def _advance_transport_to(self, tick: int) -> None:
        if self._definition_channel is not None:
            start_tick = self._definition_start_tick
            assert start_tick is not None
            elapsed = tick - start_tick
            if elapsed < 0:
                raise ValueError("tick must be nondecreasing")
            self.tapes[self._definition_channel].extend_length_ticks(elapsed)
        self.coordinator.advance(tick)

    def _schedule_start_boundary(self, tick: int) -> None:
        if self._start_mode is RecordingStartMode.NEXT_REFERENCE_LOOP_START:
            self._schedule_reference_boundary(tick)
        elif self._start_mode is RecordingStartMode.NEXT_BEAT:
            self._set_pending_recording_boundary(
                self._next_global_boundary(
                    tick,
                    self._start_mode,
                    self._start_beat_count,
                )
            )
        elif self._start_mode not in (
            RecordingStartMode.NEXT_GESTURE,
            RecordingStartMode.MIDI_TRANSPORT,
        ):
            raise ValueError("start mode does not use a scheduled boundary")

    def _schedule_stop_boundary(self, tick: int) -> None:
        self._schedule_reference_boundary(tick)

    def _schedule_reference_boundary(self, tick: int) -> None:
        channel = self._reference_channel
        channel, tape = self._require_defined_reference()
        if (
            self.transport_running
            and channel != self.active_channel
            and not self.schedulers[channel].running
        ):
            raise ValueError(f"reference channel {channel + 1} is not running")
        origin = self.phase_origin_tick(channel)
        length = tape.length_ticks
        self._set_pending_recording_boundary(
            origin + ((tick - origin) // length + 1) * length,
            reference_signature=(length, origin),
        )

    def _require_defined_reference(self) -> tuple[int, Tape]:
        channel = self._reference_channel
        if channel is None:
            raise ValueError("reference-loop sync requires a selected reference channel")
        tape = self.tapes[channel]
        if tape.length_ticks <= 0:
            raise ValueError(f"reference channel {channel + 1} has no defined loop")
        return channel, tape

    def _next_global_boundary(
        self,
        tick: int,
        mode: RecordingStartMode | RecordingStopMode,
        beat_count: int | None,
    ) -> int:
        if mode is RecordingStartMode.NEXT_BEAT or mode is RecordingStopMode.NEXT_BEAT:
            width = TICKS_PER_BEAT
        else:
            raise ValueError("mode does not use a global transport boundary")
        elapsed = tick - self._position_origin_tick
        remainder = elapsed % width
        boundary = (
            tick
            if remainder == 0
            and self._last_processed_beat_boundary_tick != tick
            else self._position_origin_tick + (elapsed // width + 1) * width
        )
        return boundary + (beat_count or 0) * width

    def _initialize_start_gesture_count(self) -> None:
        self._start_gestures_remaining = (
            (self._start_gesture_count or 1)
            if self._start_mode is RecordingStartMode.NEXT_GESTURE
            else None
        )

    def _count_start_gesture(self, tick: int) -> None:
        if self._start_gestures_remaining is None:
            raise RuntimeError("gesture-synchronized start has no remaining count")
        self._start_gestures_remaining -= 1
        if self._start_gestures_remaining == 0:
            self._begin_recording_window(tick)

    def _complete_gesture(self, tick: int) -> None:
        if self._recording_state is not RecordingState.RECORDING:
            return
        if self._stop_mode is not RecordingStopMode.NEXT_GESTURE:
            return
        if self._stop_gestures_remaining is None:
            raise RuntimeError("gesture-synchronized stop has no remaining count")
        self._stop_gestures_remaining -= 1
        if self._stop_gestures_remaining == 0:
            if self._stop_gesture_cycle:
                self._wait_for_cycle_gesture_start()
            else:
                self._finish_recording_window(tick)

    @staticmethod
    def _validate_sync_count(count: int | None, name: str) -> None:
        if count is not None and (
            isinstance(count, bool) or not isinstance(count, int) or count < 1
        ):
            raise ValueError(f"{name} must be a positive integer")

    @staticmethod
    def _validate_stop_duration(duration_ticks: int | None) -> None:
        if duration_ticks is not None and (
            isinstance(duration_ticks, bool)
            or not isinstance(duration_ticks, int)
            or duration_ticks < 1
        ):
            raise ValueError("stop_after_ticks must be a positive integer")

    @staticmethod
    def _next_beat_count(
        current_mode: RecordingStartMode | RecordingStopMode,
        current_count: int | None,
        requested_mode: RecordingStartMode | RecordingStopMode | None,
        requested_count: int | None,
        next_mode: RecordingStartMode | RecordingStopMode,
    ) -> int | None:
        if next_mode not in (
            RecordingStartMode.NEXT_BEAT,
            RecordingStopMode.NEXT_BEAT,
        ):
            if requested_count is not None:
                raise ValueError("beat count requires beat synchronization")
            return None
        if requested_mode is not None:
            return requested_count
        if requested_count is not None:
            if current_mode is not next_mode:
                raise ValueError("beat count requires beat synchronization")
            return requested_count
        return current_count

    @staticmethod
    def _next_stop_duration(
        current_mode: RecordingStopMode,
        current_duration: int | None,
        requested_mode: RecordingStopMode | None,
        requested_duration: int | None,
        next_mode: RecordingStopMode,
    ) -> int | None:
        if next_mode is not RecordingStopMode.AFTER_DURATION:
            if requested_duration is not None:
                raise ValueError("stop duration requires duration synchronization")
            return None
        if requested_mode is not None:
            duration = requested_duration
        elif requested_duration is not None:
            if current_mode is not RecordingStopMode.AFTER_DURATION:
                raise ValueError("stop duration requires duration synchronization")
            duration = requested_duration
        else:
            duration = current_duration
        if duration is None:
            raise ValueError("duration-synchronized stop requires a duration")
        return duration

    @staticmethod
    def _next_gesture_count(
        current_mode: RecordingStartMode | RecordingStopMode,
        current_count: int | None,
        requested_mode: RecordingStartMode | RecordingStopMode | None,
        requested_count: int | None,
        next_mode: RecordingStartMode | RecordingStopMode,
    ) -> int | None:
        uses_gestures = next_mode in (
            RecordingStartMode.NEXT_GESTURE,
            RecordingStopMode.NEXT_GESTURE,
        )
        if not uses_gestures:
            if requested_count is not None:
                raise ValueError("gesture count requires gesture synchronization")
            return None
        if requested_mode is not None:
            return 1 if requested_count is None else requested_count
        if requested_count is not None:
            if current_mode is not next_mode:
                raise ValueError("gesture count requires gesture synchronization")
            return requested_count
        return 1 if current_count is None else current_count

    def _mark_beat_boundaries_processed(self, tick: int) -> None:
        elapsed = tick - self._position_origin_tick
        boundary = (
            self._position_origin_tick
            + elapsed // TICKS_PER_BEAT * TICKS_PER_BEAT
        )
        if (
            self._last_processed_beat_boundary_tick is None
            or boundary > self._last_processed_beat_boundary_tick
        ):
            self._last_processed_beat_boundary_tick = boundary

    def _validate_pending_reference(self) -> None:
        if self._pending_reference_signature is None:
            return
        channel = self._reference_channel
        if channel is None:
            self._cancel_due_to_reference_change()
            return
        tape = self.tapes[channel]
        current_signature = (tape.length_ticks, self.phase_origin_tick(channel))
        channel_stopped = (
            self.transport_running
            and channel != self.active_channel
            and not self.schedulers[channel].running
        )
        if current_signature != self._pending_reference_signature or channel_stopped:
            self._cancel_due_to_reference_change()

    def _cancel_due_to_reference_change(self) -> None:
        if self._recording_state is RecordingState.WAITING_START:
            self._clear_recording_request()
        elif self._recording_state is RecordingState.WAITING_STOP:
            self._resume_recording_after_pending_stop(reset_gesture_count=False)

    def _finalize_loop_definition(self, *, resume_playback: bool) -> None:
        channel = self._definition_channel
        if channel is None:
            return
        self.tapes[channel].finalize_length()
        self._clear_loop_definition()
        if resume_playback and self.transport_running:
            self.coordinator.resume_playback(channel, self.current_tick)

    def _clear_loop_definition(self) -> None:
        self._definition_channel = None
        self._definition_start_tick = None

    def _channel_index(self, channel: int) -> int:
        if isinstance(channel, bool) or not isinstance(channel, int):
            raise TypeError("channel must be an integer")
        if not 0 <= channel < self.channel_count:
            raise ValueError(f"channel must be between 0 and {self.channel_count - 1}")
        return channel


__all__ = [
    "CHANNEL_COUNT",
    "FourChannelSession",
    "MidiRoute",
    "RecordingStartMode",
    "RecordingState",
    "RecordingStopMode",
    "ResetMode",
    "TICKS_PER_BEAT",
]
