"""Multi-channel orchestration for recording, scheduling, and live input."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from collections.abc import Callable

from articulator import Articulator, LiveVoice, NoteAction, NoteActionKind
from interval_resolver import RecordMode
from midi_output import MidiOutputAdapter, MidiOutputError
from pre_processor import VoiceEvent, VoiceEventType
from playback_scheduler import PlaybackEvent, PlaybackEventKind, PlaybackScheduler
from recorder import Recorder
from tape import TapeSnapshot, VoiceInterval

logger = logging.getLogger(__name__)


def _tick(value: object, name: str = "tick") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if value < 0:
        raise ValueError(f"{name} must be nonnegative")
    return value


def _origin(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    return value


def _phase_preserving_origin(origin: int, length: int, tick: int) -> int:
    """Return an origin at ``tick`` with the same loop phase as ``origin``."""
    if length == 0:
        return origin
    return tick - (tick - origin) % length


@dataclass
class PlaybackChannel:
    recorder: Recorder
    scheduler: PlaybackScheduler
    articulator: Articulator
    output: MidiOutputAdapter

    def __post_init__(self) -> None:
        if not isinstance(self.recorder, Recorder):
            raise TypeError("recorder must be a Recorder")
        if not isinstance(self.scheduler, PlaybackScheduler):
            raise TypeError("scheduler must be a PlaybackScheduler")
        if self.scheduler.tape is not self.recorder.tape:
            raise ValueError("recorder and scheduler must share the same Tape")
        if not isinstance(self.articulator, Articulator):
            raise TypeError("articulator must be an Articulator")
        if not isinstance(self.output, MidiOutputAdapter):
            raise TypeError("output must be a MidiOutputAdapter")


class PlaybackCoordinator:
    """Coordinate independent tape voices at a shared tick."""

    def __init__(
        self,
        channels: tuple[PlaybackChannel, ...],
        *,
        focused_channel: int = 0,
    ) -> None:
        if not isinstance(channels, tuple) or not channels:
            raise ValueError("channels must be a non-empty tuple of PlaybackChannel values")
        if not all(isinstance(item, PlaybackChannel) for item in channels):
            raise TypeError("channels must contain PlaybackChannel values")
        self.channels = channels
        self._focused_channel = self._channel_index(focused_channel)
        self._current_tick = channels[0].recorder.current_tick
        self._has_started = False
        if any(
            channel.recorder.current_tick != self._current_tick for channel in channels
        ):
            raise ValueError("all recorders must start at the same tick")
        self._input_gesture_id: int | None = None
        self._suppressed_recording_gesture_id: int | None = None
        self._muted_channels: set[int] = set()
        self._output_suppressed_channels: set[int] = set()
        self._deferred_onset: tuple[PlaybackChannel, int] | None = None
        self._deferred_events: list[PlaybackEvent] = []
        self._natural_onset_observer: (
            Callable[[int, PlaybackEvent], None] | None
        ) = None
        self._articulation_transform: (
            Callable[[int, int, VoiceInterval | None], int] | None
        ) = None

    def set_plugin_callbacks(
        self,
        *,
        natural_onset_observer: Callable[[int, PlaybackEvent], None] | None = None,
        articulation_transform: (
            Callable[[int, int, VoiceInterval | None], int] | None
        ) = None,
    ) -> None:
        """Set optional host callbacks for natural onsets and effective velocity."""
        self._natural_onset_observer = natural_onset_observer
        self._articulation_transform = articulation_transform

    @property
    def current_tick(self) -> int:
        return self._current_tick

    @property
    def focused_channel(self) -> int:
        return self._focused_channel

    @property
    def muted_channels(self) -> frozenset[int]:
        return frozenset(self._muted_channels)

    def set_mute(self, channel: int, muted: bool) -> None:
        channel = self._channel_index(channel)
        if muted:
            if channel in self._muted_channels:
                return
            self._muted_channels.add(channel)
            playback_channel = self.channels[channel]
            self._emit(
                playback_channel, playback_channel.articulator.release_output()
            )
        else:
            self._muted_channels.discard(channel)

    def set_mute_all(self, muted: bool) -> None:
        if not muted:
            self._muted_channels.clear()
            return

        newly_muted = set(range(len(self.channels))) - self._muted_channels
        self._muted_channels.update(newly_muted)
        errors: list[MidiOutputError] = []
        for index in sorted(newly_muted):
            channel = self.channels[index]
            try:
                self._emit(channel, channel.articulator.release_output())
            except MidiOutputError as error:
                errors.append(error)
        if errors:
            raise ExceptionGroup("failed to mute all MIDI outputs", errors)

    def set_output_suppressed(self, channel: int, suppressed: bool) -> None:
        channel = self._channel_index(channel)
        playback_channel = self.channels[channel]
        if suppressed and channel not in self._output_suppressed_channels:
            self._emit_for_channel(
                playback_channel, playback_channel.articulator.release_output()
            )
            self._output_suppressed_channels.add(channel)
        elif not suppressed and channel in self._output_suppressed_channels:
            playback_channel.articulator.release_output()
            self._output_suppressed_channels.remove(channel)

    def start(self, tick: int) -> None:
        tick = _tick(tick)
        if any(channel.scheduler.running for channel in self.channels):
            raise RuntimeError("coordinator is already running")
        self._advance_to(tick)
        first_start = not self._has_started
        self._has_started = True
        for index, channel in enumerate(self.channels):
            channel.recorder.set_transport_running(True, tick)
            events = channel.scheduler.start(tick)
            self._apply_events(
                channel, events, natural_channel=index if first_start else None
            )
        self._current_tick = tick

    def advance(self, tick: int) -> None:
        self._advance_to(_tick(tick))

    def stop(self, tick: int) -> None:
        tick = _tick(tick)
        self._advance_to(tick)
        errors: list[MidiOutputError] = []
        for channel in self.channels:
            actions = list(
                self._actions_for_events(channel, channel.scheduler.stop(tick))
            )
            channel.recorder.set_transport_running(False, tick)
            actions.extend(self._reconcile_actions(channel, tick))
            actions.extend(channel.articulator.silence())
            try:
                self._emit_for_channel(channel, tuple(actions))
            except MidiOutputError as error:
                errors.append(error)
        self._current_tick = tick
        if errors:
            raise ExceptionGroup("failed to stop all MIDI outputs", errors)

    def seek(self, tick: int) -> None:
        tick = _tick(tick)
        old_tick = self._current_tick
        if tick == old_tick:
            return
        for channel in self.channels:
            channel.recorder.seek(tick, old_tick=old_tick)
            self._apply_events(channel, channel.scheduler.seek(tick))
        self._current_tick = tick

    def reset_phases(
        self,
        tick: int,
        *,
        disarm_channels: tuple[int, ...] = (),
        phase_locked_channels: frozenset[int] = frozenset(),
        phase_offsets: tuple[int, ...] | None = None,
        before_reset: Callable[[], None] | None = None,
    ) -> None:
        """Atomically rebase loop phases; locked channels keep their playhead."""
        tick = _tick(tick)
        if tick < self._current_tick:
            raise ValueError("tick must be nondecreasing")
        for index in disarm_channels:
            self._channel(index)
        for index in phase_locked_channels:
            self._channel(index)
        if phase_offsets is None:
            phase_offsets = (0,) * len(self.channels)
        if len(phase_offsets) != len(self.channels):
            raise ValueError("phase offsets must match the channel count")
        for offset in phase_offsets:
            _tick(offset, "phase offset")

        errors: list[MidiOutputError] = []
        punching = tuple(channel.recorder.punching for channel in self.channels)
        for channel in self.channels:
            channel.recorder.advance(tick)
        for index in disarm_channels:
            self.channels[index].recorder.set_record_armed(False, tick)

        for index, channel in enumerate(self.channels):
            if channel.scheduler.running:
                try:
                    events = channel.scheduler.advance_before(tick)
                    if not punching[index]:
                        self._apply_events(channel, events, natural_channel=index)
                    else:
                        self._observe_natural_onsets(index, events)
                except MidiOutputError as error:
                    errors.append(error)

        if before_reset is not None:
            before_reset()

        for index, channel in enumerate(self.channels):
            if index in phase_locked_channels and channel.scheduler.running:
                continue
            actions = channel.articulator.reset_playback()
            try:
                self._emit_for_channel(channel, actions)
            except MidiOutputError as error:
                errors.append(error)

        for index, channel in enumerate(self.channels):
            if index in phase_locked_channels:
                origin = _phase_preserving_origin(
                    channel.scheduler.phase_origin_tick,
                    channel.scheduler.tape.length_ticks,
                    tick,
                )
                channel.recorder.set_phase_origin_tick(origin)
                channel.scheduler.set_phase_origin_tick(origin)
            else:
                channel.recorder.set_phase_origin_tick(tick - phase_offsets[index])
                channel.scheduler.reset_phase(tick)
                channel.scheduler.set_phase_origin_tick(tick - phase_offsets[index])

        for index, channel in enumerate(self.channels):
            if channel.scheduler.running:
                try:
                    self._reconcile(channel, tick)
                    if punching[index] and index in phase_locked_channels:
                        self._resume_punched_note(channel, tick)
                except MidiOutputError as error:
                    errors.append(error)

        self._current_tick = tick
        if errors:
            raise ExceptionGroup("failed to reset all playback phases", errors)

    def set_record_armed(self, channel_index: int, armed: bool, tick: int) -> None:
        tick = _tick(tick)
        self._advance_to(tick)
        channel = self._channel(channel_index)
        was_punching = channel.recorder.punching
        channel.recorder.set_record_armed(armed, tick)
        self._reconcile(channel, tick)
        if was_punching and not channel.recorder.punching:
            self._resume_punched_note(channel, tick)

    def erase_at(self, channel_index: int, tick: int) -> None:
        self._advance_to(_tick(tick))
        channel = self._channel(channel_index)
        channel.recorder.erase_at(tick)
        self._reconcile(channel, tick)

    def defer_input_onsets(self, channel_index: int, tick: int) -> None:
        """Delay same-tick onsets until a subtractive control is resolved."""
        if self._deferred_onset is not None:
            raise RuntimeError("an input onset is already deferred")
        self._deferred_onset = (self._channel(channel_index), _tick(tick))
        self._deferred_events.clear()

    def finish_input_onsets(self, *, consumed: bool) -> None:
        """Restore an onset when the input did not trigger an active edit."""
        deferred = self._deferred_onset
        self._deferred_onset = None
        events = self._deferred_events
        self._deferred_events = []
        if deferred is None:
            raise RuntimeError("no input onset is deferred")
        channel, _ = deferred
        if not consumed and channel.scheduler.running:
            for event in reversed(events):
                if event.interval == channel.scheduler.active_interval:
                    self._apply_events(channel, (event,))
                    break

    def set_punch_gate(self, channel_index: int, active: bool, tick: int) -> None:
        self._advance_to(_tick(tick))
        channel = self._channel(channel_index)
        was_punching = channel.recorder.punching
        channel.recorder.set_punch_gate(active, tick)
        if not was_punching and channel.recorder.punching:
            self._emit_for_channel(channel, channel.articulator.reset_playback())
        elif was_punching and not channel.recorder.punching:
            self._resume_punched_note(channel, tick)

    def _resume_punched_note(self, channel: PlaybackChannel, tick: int) -> None:
        interval = channel.scheduler.active_interval
        if (
            channel.scheduler.running and interval is not None
            and channel.articulator.active_source != "playback"
        ):
            self._apply_events(
                channel, (PlaybackEvent(PlaybackEventKind.ONSET, tick, interval),)
            )

    def set_record_mode(
        self, channel_index: int, mode: RecordMode, tick: int
    ) -> None:
        tick = _tick(tick)
        self._advance_to(tick)
        channel = self._channel(channel_index)
        was_punching = channel.recorder.punching
        channel.recorder.set_mode(mode, tick)
        self._reconcile(channel, tick)
        if was_punching and not channel.recorder.punching:
            self._resume_punched_note(channel, tick)

    def set_record_coalesce(
        self, channel_index: int, coalesce: bool, tick: int
    ) -> None:
        tick = _tick(tick)
        self._advance_to(tick)
        channel = self._channel(channel_index)
        channel.recorder.set_coalesce(coalesce, tick)
        self._reconcile(channel, tick)

    def set_phase_origin(self, channel_index: int, tick: int, origin_tick: int) -> None:
        tick = _tick(tick)
        origin_tick = _origin(origin_tick, "phase origin tick")
        self._advance_to(tick)
        channel = self._channel(channel_index)
        channel.recorder.set_phase_origin_tick(origin_tick)
        channel.scheduler.set_phase_origin_tick(origin_tick)
        self._reconcile(channel, tick)

    def displace_phase(self, channel_index: int, tick: int, origin_tick: int) -> None:
        """Rebase one playhead, releasing playback before reconciliation."""
        tick = _tick(tick)
        origin_tick = _origin(origin_tick, "phase origin tick")
        self._advance_to(tick)
        channel = self._channel(channel_index)
        actions = channel.articulator.reset_playback()
        try:
            self._emit_for_channel(channel, actions)
        finally:
            channel.recorder.set_phase_origin_tick(origin_tick)
            channel.scheduler.reset_phase(tick)
            channel.scheduler.set_phase_origin_tick(origin_tick)
            self._reconcile(channel, tick)

    def suspend_playback(self, channel_index: int, tick: int) -> None:
        tick = _tick(tick)
        self._advance_to(tick)
        channel = self._channel(channel_index)
        if channel.scheduler.running:
            self._apply_events(channel, channel.scheduler.stop(tick))

    def resume_playback(
        self, channel_index: int, tick: int, *, force: bool = False
    ) -> None:
        tick = _tick(tick)
        if not isinstance(force, bool):
            raise TypeError("force must be a bool")
        self._advance_to(tick)
        channel = self._channel(channel_index)
        if (
            (force or any(item.scheduler.running for item in self.channels))
            and not channel.scheduler.running
        ):
            events = channel.scheduler.start(tick)
            self._apply_events(channel, events)

    def clear_tape(self, channel_index: int, tick: int) -> None:
        tick = _tick(tick)
        self._advance_to(tick)
        channel = self._channel(channel_index)
        channel.recorder.clear(tick)
        self._reconcile(channel, tick)

    def delete_interval(
        self, channel_index: int, tick: int, interval_id: int
    ) -> VoiceInterval:
        tick = _tick(tick)
        if isinstance(interval_id, bool) or not isinstance(interval_id, int):
            raise TypeError("interval_id must be an integer")
        self._advance_to(tick)
        channel = self._channel(channel_index)
        tape = channel.scheduler.tape
        previous = channel.scheduler.active_interval
        old_length = tape.length_ticks
        old_phase = (
            (tick - channel.scheduler.phase_origin_tick) % old_length
            if old_length
            else None
        )
        removed = tape.remove(interval_id)
        self._reconcile_tape_change(
            channel, tick, old_length, old_phase, previous, tape.length_ticks, 0
        )
        return removed

    def restore_tape(self, channel_index: int, tick: int, snapshot: TapeSnapshot) -> None:
        """Restore one tape and reconcile its current playback occupancy."""
        tick = _tick(tick)
        self._advance_to(tick)
        channel = self._channel(channel_index)
        tape = channel.scheduler.tape
        previous = channel.scheduler.active_interval
        old_length = tape.length_ticks
        old_phase = (
            (tick - channel.scheduler.phase_origin_tick) % old_length
            if old_length else None
        )
        tape.restore(snapshot)
        self._reconcile_tape_change(
            channel, tick, old_length, old_phase, previous, tape.length_ticks, 0
        )

    def trim_tape(
        self, channel_index: int, tick: int, trim_ticks: int, edge: str = "end"
    ) -> int:
        return self._modify_tape_extent(
            channel_index, tick, trim_ticks, edge, extending=False
        )

    def trim_tape_content(
        self, channel_index: int, tick: int, edge: str
    ) -> int:
        tick = _tick(tick)
        self._advance_to(tick)
        channel = self._channel(channel_index)
        tape = channel.scheduler.tape
        previous = channel.scheduler.active_interval
        old_length = tape.length_ticks
        old_phase = (
            (tick - channel.scheduler.phase_origin_tick) % old_length
            if old_length
            else None
        )
        length, start_trim = tape.trim_content(edge)
        self._reconcile_tape_change(
            channel,
            tick,
            old_length,
            old_phase,
            previous,
            length,
            -start_trim,
        )
        return length

    def extend_tape(
        self, channel_index: int, tick: int, extend_ticks: int, edge: str = "end"
    ) -> int:
        return self._modify_tape_extent(
            channel_index, tick, extend_ticks, edge, extending=True
        )

    def _modify_tape_extent(
        self,
        channel_index: int,
        tick: int,
        extent_ticks: int,
        edge: str,
        *,
        extending: bool,
    ) -> int:
        tick = _tick(tick)
        extent_ticks = _tick(extent_ticks, "extent_ticks")
        if edge not in ("start", "end"):
            raise ValueError("edge must be 'start' or 'end'")
        self._advance_to(tick)
        channel = self._channel(channel_index)
        tape = channel.scheduler.tape
        previous = channel.scheduler.active_interval
        old_length = tape.length_ticks
        old_phase = (
            (tick - channel.scheduler.phase_origin_tick) % old_length
            if old_length
            else None
        )
        if extending:
            length = tape.extend_extent(extent_ticks, edge)
        else:
            length = tape.trim_extent(extent_ticks, edge)
        phase_offset = 0
        if edge == "start":
            phase_offset = extent_ticks if extending else -extent_ticks
        self._reconcile_tape_change(
            channel,
            tick,
            old_length,
            old_phase,
            previous,
            length,
            phase_offset,
        )
        return length

    def _reconcile_tape_change(
        self,
        channel: PlaybackChannel,
        tick: int,
        old_length: int,
        old_phase: int | None,
        previous: VoiceInterval | None,
        length: int,
        phase_offset: int,
    ) -> None:
        if old_phase is not None and length > 0 and length != old_length:
            new_phase = (old_phase + phase_offset) % length
            new_origin = tick - new_phase
            channel.recorder.set_phase_origin_tick(new_origin)
            channel.scheduler.set_phase_origin_tick(new_origin)
        if previous is not None:
            current = channel.scheduler.tape.at(
                tick - channel.scheduler.phase_origin_tick
            )
            channel.articulator.retarget_playback_interval(previous, current)
        self._reconcile(channel, tick)

    def set_focus(self, channel_index: int, tick: int) -> None:
        tick = _tick(tick)
        self._advance_to(tick)
        target = self._channel_index(channel_index)
        if target == self._focused_channel:
            return

        old_channel = self.channels[self._focused_channel]
        old_channel.recorder.reset_input(tick)
        self._reconcile(old_channel, tick)
        self._emit_for_channel(old_channel, old_channel.articulator.set_live_voice(None))

        self._suppressed_recording_gesture_id = self._input_gesture_id
        self._focused_channel = target

    def handle_voice_event(self, event: VoiceEvent, tick: int) -> None:
        tick = _tick(tick)
        self._validate_voice_event(event)
        self._advance_to(tick)
        channel = self.channels[self._focused_channel]
        suppressed = event.gesture_id == self._suppressed_recording_gesture_id

        if event.kind is VoiceEventType.VOICE_START:
            channel.recorder.accept_voice(event, tick)
            self._input_gesture_id = event.gesture_id
            self._suppressed_recording_gesture_id = None
            self._reconcile(channel, tick)
            self._set_live(channel, self._live_voice_from_event(event))
            return

        if not suppressed:
            channel.recorder.accept_voice(event, tick)
            self._reconcile(channel, tick)

        if event.kind is VoiceEventType.VOICE_CHANGE:
            self._set_live(channel, self._live_voice_from_event(event))
        else:
            self._emit_for_channel(
                channel,
                channel.articulator.set_live_voice(
                    None,
                    continue_playback=(
                        not suppressed
                        and channel.recorder.record_armed
                        and channel.recorder.transport_running
                        and channel.recorder.mode is RecordMode.REPLACE_PITCH
                    ),
                ),
            )
            self._input_gesture_id = None
            self._suppressed_recording_gesture_id = None

    def disconnect_input(self, tick: int) -> None:
        tick = _tick(tick)
        self._advance_to(tick)
        errors: list[MidiOutputError] = []
        for channel in self.channels:
            channel.recorder.reset_input(tick)
            actions = list(self._reconcile_actions(channel, tick))
            actions.extend(channel.articulator.silence())
            try:
                self._emit_for_channel(channel, tuple(actions))
            except MidiOutputError as error:
                errors.append(error)
        self._input_gesture_id = None
        self._suppressed_recording_gesture_id = None
        if errors:
            raise ExceptionGroup("failed to silence all MIDI outputs", errors)

    def replace_input(self, tick: int) -> None:
        """End the old input gesture without stopping unrelated playback."""
        tick = _tick(tick)
        self._advance_to(tick)
        channel = self.channels[self._focused_channel]
        was_punching = channel.recorder.punching
        channel.recorder.reset_input(tick)
        self._reconcile(channel, tick)
        self._emit_for_channel(channel, channel.articulator.set_live_voice(None))
        if was_punching:
            self._resume_punched_note(channel, tick)
        self._input_gesture_id = None
        self._suppressed_recording_gesture_id = None

    def _advance_to(self, tick: int) -> None:
        if tick < self._current_tick:
            raise ValueError("tick must be nondecreasing; use seek() for discontinuities")
        if tick == self._current_tick:
            return

        for channel in self.channels:
            channel.recorder.advance(tick)
        overwriting_silence = tuple(
            channel.recorder.overwriting_silence for channel in self.channels
        )
        punching = tuple(channel.recorder.punching for channel in self.channels)
        for index, channel in enumerate(self.channels):
            if channel.scheduler.running:
                if punching[index]:
                    channel.scheduler.reconcile(self._current_tick)
                else:
                    self._reconcile(channel, self._current_tick)
        for index, channel in enumerate(self.channels):
            if channel.scheduler.running:
                events = channel.scheduler.advance(tick)
                if not overwriting_silence[index] and not punching[index]:
                    self._apply_events(channel, events, natural_channel=index)
                else:
                    self._observe_natural_onsets(index, events)
        for index, channel in enumerate(self.channels):
            if punching[index]:
                channel.scheduler.reconcile(tick)
            else:
                self._reconcile(channel, tick)
        self._current_tick = tick

    def _reconcile(self, channel: PlaybackChannel, tick: int) -> None:
        self._apply_events(channel, channel.scheduler.reconcile(tick))

    def _apply_events(
        self,
        channel: PlaybackChannel,
        events: tuple[PlaybackEvent, ...],
        *,
        natural_channel: int | None = None,
    ) -> None:
        actions: list[NoteAction] = []
        for event in events:
            if natural_channel is not None:
                self._observe_natural_onsets(natural_channel, (event,))
            if self._deferred_onset is not None:
                target, tick = self._deferred_onset
                if channel is target and event.tick == tick and event.kind is PlaybackEventKind.ONSET:
                    self._deferred_events.append(event)
                    continue
            event_actions = channel.articulator.handle(event)
            actions.extend(self._transform_actions(channel, event_actions))
        self._emit_for_channel(channel, tuple(actions), transform=False)

    @staticmethod
    def _actions_for_events(
        channel: PlaybackChannel, events: tuple[PlaybackEvent, ...]
    ) -> tuple[NoteAction, ...]:
        actions: list[NoteAction] = []
        for event in events:
            actions.extend(channel.articulator.handle(event))
        return tuple(actions)

    def _reconcile_actions(
        self, channel: PlaybackChannel, tick: int
    ) -> tuple[NoteAction, ...]:
        return self._actions_for_events(channel, channel.scheduler.reconcile(tick))

    def _set_live(self, channel: PlaybackChannel, voice: LiveVoice | None) -> None:
        self._emit_for_channel(channel, channel.articulator.set_live_voice(voice))

    def _transform_actions(
        self, channel: PlaybackChannel, actions: tuple[NoteAction, ...]
    ) -> tuple[NoteAction, ...]:
        if self._articulation_transform is None:
            return actions
        channel_index = next(
            (index for index, item in enumerate(self.channels) if item is channel), -1
        )
        interval = (
            channel.articulator.playback_interval
            if channel.articulator.active_source == "playback"
            else None
        )
        return tuple(
            NoteAction(
                action.kind, action.pitch,
                self._articulation_transform(channel_index, action.velocity, interval),
            )
            if action.kind is NoteActionKind.NOTE_ON else action
            for action in actions
        )

    def _emit_for_channel(
        self, channel: PlaybackChannel, actions: tuple[NoteAction, ...], *, transform: bool = True
    ) -> None:
        muted = False
        for index, ch in enumerate(self.channels):
            if ch is channel:
                muted = (
                    index in self._muted_channels
                    or index in self._output_suppressed_channels
                )
                break
        if transform:
            actions = self._transform_actions(channel, actions)
        self._emit(channel, actions, muted)

    def _observe_natural_onsets(
        self, channel_index: int, events: tuple[PlaybackEvent, ...]
    ) -> None:
        observer = self._natural_onset_observer
        if observer is None:
            return
        for event in events:
            if event.kind is PlaybackEventKind.ONSET:
                try:
                    observer(channel_index, event)
                except Exception:
                    logger.exception(
                        "natural onset observer failed for channel %s",
                        channel_index,
                    )

    @staticmethod
    def _emit(channel: PlaybackChannel, actions: tuple[NoteAction, ...], muted: bool = False) -> None:
        try:
            if not muted:
                channel.output.send_actions(actions)
        except MidiOutputError:
            channel.articulator.forget_output_state()
            raise

    def _channel(self, index: int) -> PlaybackChannel:
        return self.channels[self._channel_index(index)]

    def _channel_index(self, index: object) -> int:
        if isinstance(index, bool) or not isinstance(index, int):
            raise TypeError("channel index must be an integer")
        if not 0 <= index < len(self.channels):
            raise ValueError(
                f"channel index must be between 0 and {len(self.channels) - 1}"
            )
        return index

    @staticmethod
    def _validate_voice_event(event: VoiceEvent) -> None:
        if not isinstance(event, VoiceEvent):
            raise TypeError("event must be a VoiceEvent")
        if not isinstance(event.kind, VoiceEventType):
            raise TypeError("event.kind must be a VoiceEventType")
        if isinstance(event.gesture_id, bool) or not isinstance(event.gesture_id, int):
            raise TypeError("event.gesture_id must be an integer")
        if event.kind in (VoiceEventType.VOICE_START, VoiceEventType.VOICE_CHANGE):
            PlaybackCoordinator._live_voice_from_event(event)
            if event.kind is VoiceEventType.VOICE_START and event.previous_pitch is not None:
                raise ValueError("VOICE_START previous_pitch must be None")
            if event.kind is VoiceEventType.VOICE_CHANGE:
                previous_pitch = event.previous_pitch
                if previous_pitch is None:
                    raise ValueError("VOICE_CHANGE previous_pitch is required")
                _tick(previous_pitch, "previous_pitch")
                if previous_pitch > 127:
                    raise ValueError("previous_pitch must be between 0 and 127")
        else:
            previous_pitch = event.previous_pitch
            if previous_pitch is None:
                raise ValueError("VOICE_END previous_pitch is required")
            _tick(previous_pitch, "previous_pitch")
            if previous_pitch > 127:
                raise ValueError("previous_pitch must be between 0 and 127")
            if event.pitch is not None or event.velocity is not None:
                raise ValueError("VOICE_END pitch and velocity must be None")

    @staticmethod
    def _live_voice_from_event(event: VoiceEvent) -> LiveVoice:
        if event.pitch is None or event.velocity is None:
            raise ValueError(f"{event.kind.name} pitch and velocity are required")
        return LiveVoice(event.pitch, event.velocity)
