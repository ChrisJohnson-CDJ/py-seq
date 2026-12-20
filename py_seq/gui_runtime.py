"""Host-owned runtime and immutable handoff for the Pygame front end."""

from __future__ import annotations

import logging
import queue
import threading
import time
from bisect import bisect_left, bisect_right
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path
from typing import Protocol, cast

import mido

from interval_resolver import RecordMode
from midi_output import MidiMessageSink, MidoOutputPortSink
from pre_processor import MidiInputEvent
from .midi_config import MidiConfig, UnassignedMidiSink, save_config
from .midi_realtime import MidiOutputMode, MidiRealtimeOutput
from .four_channel_session import (
    CHANNEL_COUNT,
    TICKS_PER_BEAT,
    FourChannelSession,
    MidiRoute,
    RecordingState,
    ResetMode,
    SessionOperationRejected,
)
from .recording_commands import (
    BpmTransitionCommand,
    ContentTrimCommand,
    MidiConfigCommand,
    MidiOutputCommand,
    RecordingSyncCommand,
    ResetCommand,
    SessionCommand,
    ProfileCommand,
    TapeExtentCommand,
    PhaseNavigationCommand,
    TransposeCommand,
    parse_bpm_command,
    parse_extend_command,
    parse_length_command,
    parse_trim_command,
    parse_phase_navigation_command,
    parse_copy_command,
    parse_midi_output_command,
    parse_midi_config_command,
    parse_recording_sync_command,
    parse_reset_command,
    parse_session_command,
    parse_profile_command,
    parse_transpose_command,
)
from .plugin_discovery import discover_plugins
from .plugin_api import (
    DeleteNoteOperation,
    ErodeGateOperation,
    PluginBinding,
    PluginConfiguration,
    PluginHost,
    PluginOperationRequest,
    PluginOperationResult,
    PluginOperationStatus,
    PluginRegistry,
    PluginTapeState,
    PluginUIState,
    TransferEchoOperation,
)
from .session_persistence import (
    load_profile,
    load_session_save,
    save_profile,
    save_session_save,
    saves_dir,
    save_file_path,
    save_base_name,
    read_save_snapshot,
    load_save_path,
    _stage_plugin_snapshot,
)
from tape import IntervalNotFoundError, VoiceInterval

logger = logging.getLogger(__name__)

_CHANNEL_IDS = tuple(f"channel-{index + 1}" for index in range(CHANNEL_COUNT))


@dataclass(frozen=True, slots=True)
class SaveRequest:
    name: str
    overwrite: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("save filename is required")
        if not isinstance(self.overwrite, bool):
            raise TypeError("overwrite must be a bool")


GuiIntentValue = (
    bool
    | int
    | float
    | str
    | MidiConfigCommand
    | MidiOutputCommand
    | RecordingSyncCommand
    | ResetCommand
    | SessionCommand
    | ProfileCommand
    | SaveRequest
    | TapeExtentCommand
    | ContentTrimCommand
    | PhaseNavigationCommand
    | TransposeCommand
    | BpmTransitionCommand
    | None
)
_MIDI_CLOCKS_PER_BEAT = 24
_MIDI_CLOCK_AVERAGING_BEATS = 4
_MIDI_CLOCK_WINDOW_SIZE = _MIDI_CLOCK_AVERAGING_BEATS * _MIDI_CLOCKS_PER_BEAT + 1
_MIDI_CLOCK_TIMEOUT_NS = 2_000_000_000
_MIDI_CLOCK_STABILITY_TOLERANCE_PERCENT = 5


@dataclass
class _TempoTransition:
    start_bpm: float
    target_bpm: float
    duration_ns: int
    elapsed_ns: int
    last_ns: int
    paused: bool = False


class _GuiLifecycle(Enum):
    READY = "ready"
    RUNNING = "running"
    SHUTTING_DOWN = "shutting_down"
    STOPPED = "stopped"
    FAILED = "failed"


class _MidiClockTempo:
    def __init__(self) -> None:
        self._timestamps: deque[int] = deque(maxlen=_MIDI_CLOCK_WINDOW_SIZE)
        self._last_clock_ns: int | None = None
        self.bpm: int | None = None

    def observe(self, timestamp_ns: int) -> None:
        if (
            self._last_clock_ns is not None
            and timestamp_ns - self._last_clock_ns >= _MIDI_CLOCK_TIMEOUT_NS
        ):
            self._timestamps.clear()
        self._last_clock_ns = timestamp_ns
        self._timestamps.append(timestamp_ns)
        if len(self._timestamps) < _MIDI_CLOCK_WINDOW_SIZE:
            return
        midpoint = _MIDI_CLOCK_AVERAGING_BEATS * _MIDI_CLOCKS_PER_BEAT // 2
        first_half = self._timestamps[midpoint] - self._timestamps[0]
        second_half = self._timestamps[-1] - self._timestamps[midpoint]
        if first_half <= 0 or second_half <= 0:
            return
        if (
            abs(first_half - second_half) * 100
            > max(first_half, second_half)
            * _MIDI_CLOCK_STABILITY_TOLERANCE_PERCENT
        ):
            return
        duration_ns = first_half + second_half
        numerator = _MIDI_CLOCK_AVERAGING_BEATS * 60_000_000_000
        self.bpm = (numerator + duration_ns // 2) // duration_ns

    def no_clock(self, now_ns: int) -> bool:
        return (
            self.bpm is not None
            and self._last_clock_ns is not None
            and now_ns - self._last_clock_ns >= _MIDI_CLOCK_TIMEOUT_NS
        )


class GuiIntentKind(Enum):
    TRANSPORT = auto()
    TRANSPORT_TOGGLE = auto()
    SELECT_CHANNEL = auto()
    SELECT_NEXT_CHANNEL = auto()
    SELECT_PREVIOUS_CHANNEL = auto()
    SKIP_CHANNEL = auto()
    OVERWRITE_TOGGLE = auto()
    PITCH_REPLACE_TOGGLE = auto()
    RECORD_MODE_CYCLE = auto()
    RECORD_MODE = auto()
    MUTE_TOGGLE = auto()
    PHASE_LOCK_TOGGLE = auto()
    RECORDING_ARM = auto()
    RECORDING_TOGGLE = auto()
    RECORDING_SYNC = auto()
    CLEAR_TRIGGERS = auto()
    RESET = auto()
    RESET_CONFIG = auto()
    LOOP_LENGTH = auto()
    TRIM_TAPE = auto()
    EXTEND_TAPE = auto()
    PHASE_SHIFT = auto()
    PHASE_NAVIGATE = auto()
    COPY_LOOP = auto()
    BPM_CHANGE = auto()
    OVERWRITE = auto()
    CLEAR_TAPE = auto()
    UNDO = auto()
    PROGRAM = auto()
    BANK_PROGRAM = auto()
    MIDI_OUTPUT = auto()
    MIDI_CONFIG = auto()
    SESSION_SAVE = auto()
    SESSION_LOAD = auto()
    PROFILE_SAVE = auto()
    PROFILE_LOAD = auto()
    CHANNEL_MODE = auto()
    PLUGIN_ACTION = auto()
    PLUGIN_ADD = auto()
    PLUGIN_REMOVE = auto()
    PLUGIN_PROFILE_LOAD = auto()
    PLUGIN_PROFILE_SAVE = auto()
    PLUGIN_STATUS = auto()
    MUTE = auto()
    COALESCE = auto()
    TRANSPOSE = auto()
    TRANSPOSE_CANCEL = auto()
    TUNE = auto()
    SHUTDOWN = auto()


def _parse_extent_intent(
    kind: GuiIntentKind, value: GuiIntentValue
) -> TapeExtentCommand | ContentTrimCommand:
    operation = "extend" if kind is GuiIntentKind.EXTEND_TAPE else "trim"
    if isinstance(value, str):
        command = (
            parse_extend_command(value)
            if operation == "extend"
            else parse_trim_command(value)
        )
    elif isinstance(value, ContentTrimCommand):
        command = value
    elif isinstance(value, TapeExtentCommand):
        command = value
    elif isinstance(value, int) and not isinstance(value, bool):
        command = TapeExtentCommand(operation, value, False, "end", "duration")
    else:
        raise TypeError("tape extent command must be text or a parsed command")
    if isinstance(command, ContentTrimCommand):
        if operation != "trim":
            raise ValueError("content-relative trim does not match its intent")
        return command
    if command.operation != operation:
        raise ValueError("tape extent command does not match its intent")
    return command


@dataclass(frozen=True, slots=True)
class GuiIntent:
    request_id: int
    submitted_at_ns: int
    kind: GuiIntentKind
    channel_id: str | None = None
    value: GuiIntentValue = None
    bank_msb: int | None = None


@dataclass(frozen=True, slots=True)
class GuiTransportSnapshot:
    position_ticks: int
    tempo_bpm: float
    playing: bool
    sampled_at_ns: int
    epoch: int
    ticks_per_beat: int = TICKS_PER_BEAT


@dataclass(frozen=True, slots=True)
class GuiChannelSnapshot:
    channel_id: str
    name: str
    midi_channel: int
    bank_msb: int
    program: int
    loop_length_ticks: int
    phase_origin_tick: int
    tape_revision: int
    intervals: tuple[VoiceInterval, ...]
    transpose_offset: int = 0
    live_pitch: int | None = None
    live_velocity: int | None = None
    live_start_tick: int | None = None
    output_connected: bool = False
    loop_definition_active: bool = False
    pending_transpose_direction: str | None = None
    phase_locked: bool = False
    phase_offset_ticks: int = 0
    can_undo: bool = False


def _resolve_phase_navigation(
    session: FourChannelSession, channel: int, command: PhaseNavigationCommand
) -> tuple[int, bool]:
    tape = session.tapes[channel]
    length = tape.length_ticks
    if not length:
        raise RuntimeError("cannot rephase a channel with an undefined loop length")
    current = session.phase_offset_tick(channel)
    if command.unit == "duration":
        if command.operation == "forward":
            target = current + command.quantity
        elif command.operation == "rewind":
            target = current - command.quantity
        else:
            target = command.quantity
        return target % length, target < 0 or target >= length

    onsets = tape.material_onsets(command.unit)
    if not onsets:
        raise ValueError(f"loop has no {command.unit} onsets")
    if command.operation == "position":
        cycles, index = divmod(command.quantity - 1, len(onsets))
        return onsets[index], cycles > 0
    if command.operation == "forward":
        index = bisect_right(onsets, current) + command.quantity - 1
    else:
        index = bisect_left(onsets, current) - command.quantity
    cycles, index = divmod(index, len(onsets))
    return onsets[index], cycles != 0


@dataclass(frozen=True, slots=True)
class GuiSnapshot:
    revision: int
    transport: GuiTransportSnapshot
    selected_channel_id: str
    recording_armed: bool
    recording_state: str
    recording_start_mode: str
    recording_stop_mode: str
    recording_reference_channel_id: str | None
    overwrite_channel_id: str | None
    channels: tuple[GuiChannelSnapshot, ...]
    input_connected: bool
    lifecycle: str
    notification_overflow_count: int
    midi_input_overflow_count: int
    terminal_message: str | None = None
    reset_mode: str = "OFF"
    reset_interval_beats: float | None = None
    recording_start_beat_count: int | None = None
    recording_start_gesture_count: int | None = None
    recording_stop_gesture_count: int | None = None
    recording_stop_gesture_cycle: bool = False
    recording_stop_after_ticks: int | None = None
    midi_in_bpm: int | None = None
    midi_in_no_clock: bool = False
    last_processed_request_id: int = 0
    midi_transport_mode: str = "OFF"
    midi_transport_active: bool = False
    midi_transport_start_pending: bool = False
    midi_clock_mode: str = "OFF"
    midi_clock_active: bool = False
    muted_channel_ids: tuple[str, ...] = ()
    mute_all: bool = False
    skipped_channel_ids: tuple[str, ...] = ()
    pitch_replace_channel_id: str | None = None
    record_mode: str = "OVERDUB"
    coalesce: bool = False
    plugin_status: tuple[tuple[str, str, str | None], ...] = ()
    plugin_ui: PluginUIState = PluginUIState()
    profile_base_name: str | None = None
    session_base_name: str | None = None


@dataclass(frozen=True, slots=True)
class GuiNotification:
    request_id: int | None
    kind: str
    message: str
    severity: str = "info"
    channel_id: str | None = None
    tick: int | None = None
    tape_revision: int | None = None
    changed_intervals: tuple[VoiceInterval, ...] = ()
    removed_interval_ids: tuple[int, ...] = ()
    changed_occurrences: tuple[tuple[int, int], ...] = ()


def occurrence_cycle(
    tick: int,
    phase_origin_tick: int,
    loop_length_ticks: int,
    interval: VoiceInterval,
) -> int:
    return (tick - phase_origin_tick - interval.start) // loop_length_ticks


def occurrence_end_tick(
    phase_origin_tick: int,
    loop_length_ticks: int,
    cycle: int,
    interval: VoiceInterval,
) -> int:
    return (
        phase_origin_tick
        + cycle * loop_length_ticks
        + interval.start
        + interval.duration
    )


class _InputPort(Protocol):
    def close(self) -> None: ...


class GuiCommandQueueFull(RuntimeError):
    """The host cannot accept another GUI command without losing it."""


class GuiHostUnavailable(RuntimeError):
    """The host worker is not running or is shutting down."""


class FourChannelGuiRuntime:
    """Serialize looper work away from front-end redraws."""

    def __init__(
        self,
        session: FourChannelSession,
        *,
        input_port: _InputPort | None = None,
        output_sinks: tuple[object, ...] = (),
        midi_config: MidiConfig | None = None,
        midi_config_path: Path | None = None,
        clock_ns=time.monotonic_ns,
        tick_interval: float = 0.002,
        snapshot_interval: float = 0.05,
        command_capacity: int = 128,
        notification_capacity: int = 256,
        input_capacity: int = 2048,
        shutdown_timeout: float = 2.0,
        plugin_registry: PluginRegistry | None = None,
        plugin_configurations: tuple[PluginConfiguration, ...] = (),
        performance_profile_path: Path | None = None,
    ) -> None:
        if tick_interval <= 0 or snapshot_interval <= 0:
            raise ValueError("runtime intervals must be positive")
        if min(command_capacity, notification_capacity, input_capacity) <= 0:
            raise ValueError("queue capacities must be positive")
        if shutdown_timeout <= 0:
            raise ValueError("shutdown_timeout must be positive")

        self.session = session
        if plugin_registry is None:
            plugin_registry, self._plugin_filenames = discover_plugins()
        else:
            self._plugin_filenames = {
                definition.descriptor.plugin_id: definition.descriptor.plugin_id
                for definition in plugin_registry.definitions()
            }
        self.plugin_host = PluginHost(
            plugin_registry, channel_count=lambda: self.session.channel_count,
            tape_state=self._plugin_tape_state,
        )
        self.plugin_host.set_error_handler(self._on_plugin_fault)
        if not isinstance(plugin_configurations, tuple) or not all(
            isinstance(item, PluginConfiguration)
            for item in plugin_configurations
        ):
            raise TypeError("plugin_configurations must be a tuple of PluginConfiguration")
        self._plugin_configurations = plugin_configurations
        if len(plugin_configurations) > 1:
            raise ValueError("only one plugin may be loaded")
        if performance_profile_path is not None and not isinstance(
            performance_profile_path, Path
        ):
            raise TypeError("performance_profile_path must be a Path or None")
        self._performance_profile_path = performance_profile_path
        self._profile_name: str | None = None
        self._profile_base_name: str | None = None
        self._session_base_name: str | None = None
        self.session.coordinator.set_plugin_callbacks(
            natural_onset_observer=self._observe_plugin_onset,
            articulation_transform=self._transform_plugin_velocity,
        )
        self.input_port = input_port
        self.output_sinks = output_sinks
        self.midi_config = midi_config
        self.midi_config_path = midi_config_path
        self._config_writer = (
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="py-seq-midi-config")
            if midi_config_path is not None
            else None
        )
        self._managed_outputs: dict[str, MidoOutputPortSink] = {}
        self._tuning_notes: list[tuple[MidiRoute, int]] = []
        self._tuning_channels: list[int] = []
        self._input_generation = 0
        self.clock_ns = clock_ns
        self.tick_interval = tick_interval
        self.snapshot_interval = snapshot_interval
        self.shutdown_timeout = shutdown_timeout
        self._commands: queue.Queue[GuiIntent] = queue.Queue(command_capacity)
        self._notifications: queue.Queue[GuiNotification] = queue.Queue(
            notification_capacity
        )
        self._midi_events: queue.Queue[
            tuple[mido.Message, int, int | None]
        ] = queue.Queue(input_capacity)
        self._event_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop_requested = threading.Event()
        self._input_overflow_lock = threading.Lock()
        self._midi_input_overflow_count = 0
        self._notification_overflow_count = 0
        self._phase_wrap_request_id: int | None = None
        self._request_id = 0
        self._last_processed_request_id = 0
        self._skipped_channels: set[int] = set()
        self._revision = 0
        self._tape_revisions = [tape.revision for tape in session.tapes]
        self._intervals = tuple(tape.intervals() for tape in session.tapes)
        self._live_voices = tuple(
            channel.articulator.live_voice
            for channel in session.coordinator.channels
        )
        self._live_start_ticks: list[int | None] = [
            None if voice is None else session.current_tick
            for voice in self._live_voices
        ]
        self._clock_origin_ns = clock_ns()
        self._midi_clock_tempo = _MidiClockTempo()
        self._tick_origin = float(session.current_tick)
        self._tempo_bpm = session.bpm
        self._tempo_transition: _TempoTransition | None = None
        output_routes: list[MidiMessageSink] = []
        seen_sinks: set[int] = set()
        for route in session.routes:
            if route.port_index is not None and id(route.sink) not in seen_sinks:
                seen_sinks.add(id(route.sink))
                output_routes.append(route.sink)
        self._midi_realtime = MidiRealtimeOutput(
            tuple(output_routes),
            now_ns=self._clock_origin_ns,
            bpm=session.bpm,
            current_tick=session.current_tick,
        )
        self._transport_epoch = 0
        self._last_snapshot_ns = 0
        self._lifecycle = _GuiLifecycle.READY
        self._terminal_message: str | None = None
        self._thread: threading.Thread | None = None
        self._pending_transpose_direction: str | None = None
        self._pending_transpose_channel: int | None = None
        self._pending_transpose_note_on_pitch: int | None = None
        self._snapshot = self._make_snapshot(self._clock_origin_ns)

    @property
    def lifecycle(self) -> str:
        return self._snapshot.lifecycle

    @property
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self._thread is not None:
            if self._thread.is_alive():
                return
            raise GuiHostUnavailable("host runtime cannot be restarted")
        self._lifecycle = _GuiLifecycle.RUNNING
        now_ns = self.clock_ns()
        self._snapshot = self._make_snapshot(now_ns)
        self._thread = threading.Thread(
            target=self._run,
            name="py-seq-host",
            daemon=True,
        )
        self._thread.start()

    def attach_input_port(self, input_port: _InputPort) -> None:
        if self._thread is not None or self._lifecycle is not _GuiLifecycle.READY:
            raise RuntimeError("input port must be attached before runtime start")
        if not callable(getattr(input_port, "close", None)):
            raise TypeError("input_port must provide close()")
        self.input_port = input_port
        self._snapshot = self._make_snapshot(self.clock_ns())

    def connect_configured_midi(self) -> None:
        if self._lifecycle is not _GuiLifecycle.READY or self.midi_config is None:
            raise RuntimeError("MIDI configuration must be connected before startup")
        for index in range(self.session.channel_count):
            self._replace_output(index)
        self._replace_input()
        self._snapshot = self._make_snapshot(self.clock_ns())

    def _report_midi_problem(self, message: str) -> None:
        logger.warning("%s", message)
        self._notify(GuiNotification(None, "midi_config_error", message, "warning"))

    def _restore_midi_output_modes(self, midi: dict[str, str], now_ns: int) -> None:
        self._midi_realtime.set_clock_mode(
            MidiOutputMode(midi["clock"].lower()),
            now_ns=now_ns,
            transport_running=False,
            current_tick=self.session.current_tick,
        )
        try:
            self._midi_realtime.set_transport_mode(
                MidiOutputMode(midi["transport"].lower()),
                now_ns=now_ns,
                transport_running=False,
            )
        except RuntimeError as error:
            self._report_midi_problem(f"Loaded MIDI output modes, but {error}")

    def save_midi_config(self) -> None:
        if (
            self._config_writer is None
            or self.midi_config_path is None
            or self.midi_config is None
        ):
            return
        config = deepcopy(self.midi_config)
        path = self.midi_config_path

        def write() -> None:
            if not save_config(path, config):
                self._report_midi_problem(f"Could not save MIDI configuration: {path}")

        self._config_writer.submit(write)

    def _replace_output(self, index: int) -> None:
        assert self.midi_config is not None
        if any(
            route.sink is self.session.routes[index].sink
            and route.midi_channel == self.session.routes[index].midi_channel
            for route, _ in self._tuning_notes
        ):
            self._stop_tuning()
        setting = self.midi_config.outputs[index]
        channel = self.session.coordinator.channels[index]
        try:
            channel.output.send_actions(channel.articulator.release_output())
        except Exception as error:
            self._report_midi_problem(f"Could not release MIDI output: {error}")
        self.session.replace_output_route(
            index,
            MidiRoute(setting.label, setting.channel - 1, UnassignedMidiSink()),
        )

        for name, sink in tuple(self._managed_outputs.items()):
            if name != setting.device and not any(
                route.sink is sink for route in self.session.routes
            ):
                del self._managed_outputs[name]
                try:
                    sink.close()
                except Exception as error:
                    self._report_midi_problem(
                        f"Could not close MIDI output {name}: {error}"
                    )

        sink = self._managed_outputs.get(setting.device or "")
        if setting.device and sink is None:
            try:
                if setting.device not in getattr(mido, "get_output_names")():
                    raise ValueError("device not found")
                sink = MidoOutputPortSink(setting.device)
                self._managed_outputs[setting.device] = sink
            except Exception as error:
                self._report_midi_problem(
                    f"MIDI output {setting.device} unavailable: {error}"
                )
        if sink is not None:
            self.session.replace_output_route(
                index,
                MidiRoute(setting.label, setting.channel - 1, sink, 0),
            )
        unique: dict[int, MidiMessageSink] = {}
        for route in self.session.routes:
            if route.port_index is not None:
                unique[id(route.sink)] = route.sink
        self._midi_realtime.set_sinks(tuple(unique.values()))

    def _replace_input(self) -> None:
        assert self.midi_config is not None
        setting = self.midi_config.input
        with self._event_lock:
            self._input_generation += 1
            generation = self._input_generation
        old_port = self.input_port
        self.input_port = None
        if old_port is not None:
            try:
                old_port.close()
            except Exception as error:
                self._report_midi_problem(f"Could not close MIDI input: {error}")
            try:
                self.session.replace_input()
            except Exception as error:
                self._report_midi_problem(
                    f"Could not release MIDI input notes: {error}"
                )
            finally:
                self._sync_live_voices(self.session.current_tick)
        if setting.device is not None:
            try:
                if setting.device not in getattr(mido, "get_input_names")():
                    raise ValueError("device not found")

                def callback(message: mido.Message) -> None:
                    self._enqueue_midi_message(message, generation)

                self.input_port = getattr(mido, "open_input")(
                    setting.device, callback=callback
                )
            except Exception as error:
                self._report_midi_problem(
                    f"MIDI input {setting.device} unavailable: {error}"
                )

    def submit(
        self,
        kind: GuiIntentKind,
        *,
        channel_id: str | None = None,
        value: GuiIntentValue = None,
        bank_msb: int | None = None,
    ) -> int:
        if (
            not self.is_alive
            or self._lifecycle is not _GuiLifecycle.RUNNING
            or self._stop_requested.is_set()
        ):
            raise GuiHostUnavailable("host runtime is not accepting commands")
        with self._event_lock:
            self._request_id += 1
            intent = GuiIntent(
                self._request_id,
                self.clock_ns(),
                kind,
                channel_id,
                value,
                bank_msb,
            )
            self._validate_intent(intent)
            try:
                self._commands.put_nowait(intent)
            except queue.Full as error:
                raise GuiCommandQueueFull(
                    "host command queue is full; command was not accepted"
                ) from error
        self._wake.set()
        return intent.request_id

    def get_snapshot(self) -> GuiSnapshot:
        return self._snapshot

    def available_plugin_filenames(self) -> tuple[str, ...]:
        return tuple(sorted(self._plugin_filenames.values(), key=str.casefold))

    def drain_notifications(self, limit: int = 64) -> tuple[GuiNotification, ...]:
        if limit <= 0:
            raise ValueError("limit must be positive")
        notifications: list[GuiNotification] = []
        for _ in range(limit):
            try:
                notifications.append(self._notifications.get_nowait())
            except queue.Empty:
                break
        return tuple(notifications)

    def enqueue_midi_message(self, message: mido.Message) -> None:
        self._enqueue_midi_message(message, None)

    def _enqueue_midi_message(
        self, message: mido.Message, generation: int | None
    ) -> None:
        if not isinstance(message, mido.Message):
            raise TypeError("message must be a mido.Message")
        with self._event_lock:
            if generation is not None and generation != self._input_generation:
                return
            try:
                self._midi_events.put_nowait(
                    (message.copy(), self.clock_ns(), generation)
                )
            except queue.Full:
                with self._input_overflow_lock:
                    self._midi_input_overflow_count += 1
        self._wake.set()

    def close(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is None:
            if self._lifecycle is _GuiLifecycle.READY:
                self._lifecycle = _GuiLifecycle.SHUTTING_DOWN
                self._cleanup()
                self._lifecycle = (
                    _GuiLifecycle.FAILED
                    if self._terminal_message
                    else _GuiLifecycle.STOPPED
                )
                self._publish_snapshot(self.clock_ns())
            return
        if thread.is_alive():
            self._stop_requested.set()
            self._wake.set()
            thread.join(self.shutdown_timeout if timeout is None else timeout)
        if thread.is_alive():
            raise TimeoutError("host runtime did not shut down before timeout")

    def _run(self) -> None:
        failure: str | None = None
        try:
            self._initialize_plugins()
            self._publish_snapshot(self.clock_ns())
            while not self._stop_requested.is_set():
                now_ns = self._process_pending()
                if self._stop_requested.is_set():
                    break
                if self._midi_input_has_overflowed():
                    raise RuntimeError(
                        "MIDI input queue overflow; stopping to avoid stuck notes"
                    )
                if now_ns - self._last_snapshot_ns >= int(
                    self.snapshot_interval * 1_000_000_000
                ):
                    self._publish_snapshot(now_ns)
                self._wake.wait(self.tick_interval)
                self._wake.clear()
        except Exception as error:
            failure = f"host worker failed: {error}"
            logger.exception("GUI host worker failed")
        finally:
            if failure is None:
                self._lifecycle = _GuiLifecycle.SHUTTING_DOWN
            self._terminal_message = failure
            self._cleanup()
            self._lifecycle = (
                _GuiLifecycle.FAILED
                if self._terminal_message
                else _GuiLifecycle.STOPPED
            )
            self._publish_snapshot(self.clock_ns())
            self._notify(
                GuiNotification(
                    request_id=None,
                    kind="host_terminated",
                    message=failure or "Looper stopped",
                    severity="error" if failure else "info",
                )
            )
            self._publish_snapshot(self.clock_ns())

    def _process_pending(self) -> int:
        pending: list[tuple[int, int, object]] = []
        # Timestamping, enqueueing, and the batch watermark share this lock.
        with self._event_lock:
            while True:
                try:
                    message, timestamp_ns, generation = self._midi_events.get_nowait()
                except queue.Empty:
                    break
                pending.append((timestamp_ns, 0, (message, generation)))
            while True:
                try:
                    intent = self._commands.get_nowait()
                except queue.Empty:
                    break
                pending.append((intent.submitted_at_ns, 1, intent))
            cutoff_ns = self.clock_ns()

        pending.sort(key=lambda item: (item[0], item[1]))
        self._update_tempo(cutoff_ns)
        processed = False
        clock_sent = False
        for timestamp_ns, _, item in pending:
            if self._stop_requested.is_set():
                break
            clock_sent = (
                self._midi_realtime.process_due(
                    now_ns=cutoff_ns,
                    through_ns=timestamp_ns,
                    allow_clock=not clock_sent,
                    advance_before=self._advance_before_realtime,
                )
                or clock_sent
            )
            tick = self._tick_at(timestamp_ns)
            if isinstance(item, tuple):
                message, generation = item
                assert isinstance(message, mido.Message)
                if generation is not None and generation != self._input_generation:
                    continue
                processed = True
                if (
                    self.midi_config is not None
                    and getattr(message, "type", None) in ("note_on", "note_off")
                    and getattr(message, "channel", None)
                    != self.midi_config.input.channel - 1
                ):
                    continue

                # Handle MIDI-assisted transposition
                if (
                    self._pending_transpose_direction is not None
                    and self._pending_transpose_channel is not None
                    and getattr(message, "type", None) == "note_on"
                    and getattr(message, "velocity", 0) > 0
                ):
                    pitch = getattr(message, "note", 0)
                    note_class = pitch % 12
                    if note_class == 0:
                        offset = 0
                    elif self._pending_transpose_direction == "+":
                        offset = note_class
                    else:
                        offset = -note_class
                    self.session.set_transpose_offset(
                        self._pending_transpose_channel, offset
                    )
                    self._pending_transpose_note_on_pitch = pitch
                    self._pending_transpose_direction = None
                    self._pending_transpose_channel = None
                    continue
                # Consume the NoteOff closing the selection note. This runs
                # outside the pending state because selection has already ended.
                if self._pending_transpose_note_on_pitch is not None:
                    message_type = getattr(message, "type", None)
                    message_pitch = getattr(message, "note", None)
                    if (
                        message_type == "note_off"
                        and message_pitch == self._pending_transpose_note_on_pitch
                    ):
                        self._pending_transpose_note_on_pitch = None
                        continue
                    if (
                        message_type == "note_on"
                        and getattr(message, "velocity", 0) > 0
                        and message_pitch == self._pending_transpose_note_on_pitch
                    ):
                        # A new strike of the same pitch means the selection
                        # NoteOff is no longer pending, so later NoteOffs pass through.
                        self._pending_transpose_note_on_pitch = None

                if getattr(message, "type", None) == "clock":
                    self._midi_clock_tempo.observe(timestamp_ns)
                reset_at_event = False

                def on_event_reset(reset_tick: int) -> None:
                    nonlocal reset_at_event
                    self._on_session_reset(reset_tick)
                    reset_at_event = reset_at_event or reset_tick == tick

                try:
                    boundaries = self._prepare_event_traversals(tick)
                    self.session.process_midi_message(
                        message, tick, on_reset=on_event_reset,
                        on_recording_change=self._on_recording_boundary,
                        input_transform=self._transform_plugin_input,
                    )
                    self._record_tape_changes(tick, None)
                    self._finish_event_traversals(
                        tick, boundaries,
                        reset_at_end=reset_at_event,
                    )
                except Exception as error:
                    self._record_tape_changes(tick, None)
                    self._drain_plugin_operations(tick)
                    self._notify(
                        GuiNotification(
                            request_id=None,
                            kind="midi_input_error",
                            message=f"MIDI input processing failed: {error}",
                            severity="error",
                        )
                    )
                    continue
                self._sync_live_voices(tick)
                self._record_tape_changes(tick, None)
                self._drain_plugin_operations(tick)
            else:
                intent = item
                assert isinstance(intent, GuiIntent)
                processed = True
                previous_recording_state = self.session.recording_state.name
                try:
                    self._apply_intent(intent, tick)
                    self._drain_plugin_operations(tick)
                    self._record_tape_changes(tick, intent.request_id)
                except Exception as error:
                    self._drain_plugin_operations(tick)
                    self._record_tape_changes(tick, intent.request_id)
                    self._notify(
                        GuiNotification(
                            request_id=intent.request_id,
                            kind="command_rejected",
                            message=str(error),
                            severity="error",
                            channel_id=intent.channel_id,
                            tick=tick,
                        )
                    )
                else:
                    if intent.kind not in (GuiIntentKind.SHUTDOWN, GuiIntentKind.TUNE):
                        self._notify(
                            GuiNotification(
                                request_id=intent.request_id,
                                kind="command_applied",
                                message=self._success_message(
                                    intent,
                                    previous_recording_state,
                                ),
                                severity=(
                                    "warning"
                                    if intent.request_id == self._phase_wrap_request_id
                                    else "info"
                                ),
                                channel_id=intent.channel_id,
                                tick=tick,
                            )
                        )
                self._last_processed_request_id = intent.request_id
            self._step_tempo_transition(timestamp_ns)
        clock_sent = (
            self._midi_realtime.process_due(
                now_ns=cutoff_ns,
                through_ns=cutoff_ns,
                allow_clock=not clock_sent,
                advance_before=self._advance_before_realtime,
            )
            or clock_sent
        )
        if not self._stop_requested.is_set():
            self._advance_to(self._tick_at(cutoff_ns))
            self._step_tempo_transition(cutoff_ns)
            if processed:
                self._publish_snapshot(cutoff_ns)
        return cutoff_ns

    def _set_transport(self, desired: bool, submitted_at_ns: int) -> None:
        if desired == self.session.transport_running:
            return
        self._midi_realtime.application_transport_changed(
            desired,
            now_ns=submitted_at_ns,
            current_tick=self.session.current_tick,
        )
        self.session.toggle_transport()
        self._clock_origin_ns = submitted_at_ns
        self._tick_origin = float(self.session.current_tick)
        self._transport_epoch += 1

    def _select_channel(self, index: int, tick: int) -> None:
        self.session.select_channel(index)
        self._pending_transpose_direction = None
        self._pending_transpose_channel = None
        self._pending_transpose_note_on_pitch = None
        self._sync_live_voices(tick)

    def _is_overwrite_armed(self) -> bool:
        return self.session.mode is RecordMode.OVERWRITE and self.session.record_armed

    def _set_overwrite(self, should_overwrite: bool) -> None:
        is_overwrite_armed = self._is_overwrite_armed()
        if should_overwrite and not is_overwrite_armed:
            if self.session.mode is RecordMode.OVERWRITE:
                self.session.set_recording_armed(True)
            else:
                self.session.toggle_mode()
        elif not should_overwrite and self.session.mode is RecordMode.OVERWRITE:
            self.session.toggle_mode()

    def _toggle_selected_mute(self) -> None:
        index = self.session.active_channel
        self.session.set_mute(index, not self.session.is_muted(index))

    def _change_session(
        self,
        count: int,
        now_ns: int,
        path: Path | None = None,
        *,
        profile_load: bool = False,
    ) -> None:
        if count not in (2, 4):
            raise ValueError("channel count must be 2 or 4")
        if self.session.transport_running or self.session.recording_state is not RecordingState.IDLE:
            raise ValueError("stop transport and recording before changing sessions")
        routes = list(self.session.routes[:count])
        while len(routes) < count:
            index = len(routes)
            if self.midi_config is None:
                routes.append(MidiRoute("NO OUT", 0, UnassignedMidiSink()))
            else:
                setting = self.midi_config.outputs[index]
                routes.append(MidiRoute(setting.label, setting.channel - 1, UnassignedMidiSink()))
        candidate = FourChannelSession((0,) * count, self.session.bpm, tuple(routes))
        staged_plugins = None
        try:
            if profile_load:
                candidate.advance(self.session.current_tick)
                for index in range(min(count, self.session.channel_count)):
                    candidate.tape(index).restore(self.session.tape(index).snapshot())
                    candidate.restore_phase_offset(index, self.session.phase_offset_tick(index))
                    candidate.set_transpose_offset(index, self.session.transpose_offset(index))
                    candidate.set_mute(index, self.session.is_muted(index))
            if path is not None:
                snapshot = read_save_snapshot(path)
                if profile_load:
                    load_profile(candidate, path)
                else:
                    load_session_save(candidate, path)
                staged_plugins = _stage_plugin_snapshot(
                    snapshot, self.plugin_host, channel_count=count
                )
            else:
                self.plugin_host.validate_channel_count(count)
            candidate.coordinator.set_plugin_callbacks(
                natural_onset_observer=self._observe_plugin_onset,
                articulation_transform=self._transform_plugin_velocity,
            )
        except Exception:
            if staged_plugins is not None:
                self.plugin_host._discard_configuration(staged_plugins)
            candidate.close()
            raise
        try:
            self._stop_tuning()
        except Exception as error:
            if path is None:
                candidate.close()
                raise
            self._report_midi_problem(f"Could not stop tuning notes: {error}")
            self._tuning_channels.clear()
        try:
            self.session.close()
        except Exception as error:
            if path is None:
                candidate.close()
                raise
            self._report_midi_problem(f"Could not release previous session: {error}")
        previous_intervals = self._intervals
        self.session = candidate
        if staged_plugins is not None:
            self.plugin_host._commit_configuration(staged_plugins)
        self._skipped_channels.clear()
        self._tape_revisions = [tape.revision for tape in candidate.tapes]
        self._intervals = tuple(tape.intervals() for tape in candidate.tapes)
        for index in range(max(len(previous_intervals), len(self._intervals))):
            removed = previous_intervals[index] if index < len(previous_intervals) else ()
            created = self._intervals[index] if index < len(self._intervals) else ()
            if removed or created:
                self.plugin_host.notify_change(
                    index, created, (), tuple(interval.id for interval in removed)
                )
        self._live_voices = tuple(None for _ in candidate.tapes)
        self._live_start_ticks = [None for _ in candidate.tapes]
        self._pending_transpose_direction = None
        self._pending_transpose_channel = None
        self._pending_transpose_note_on_pitch = None
        self._tempo_transition = None
        self._clock_origin_ns = now_ns
        self._tick_origin = float(candidate.current_tick)
        self._tempo_bpm = candidate.bpm
        self._midi_realtime.set_tempo(now_ns, candidate.bpm)
        self._midi_realtime.reset(transport_running=False)
        self._transport_epoch += 1
        if self.midi_config is not None:
            for index in range(count):
                try:
                    self._replace_output(index)
                except Exception as error:
                    if path is None:
                        raise
                    self._report_midi_problem(f"Could not configure MIDI output: {error}")
            self.midi_config.last_channel_count = count
            try:
                self.save_midi_config()
            except Exception as error:
                if path is None:
                    raise
                self._report_midi_problem(f"Could not save MIDI configuration: {error}")
        else:
            sinks = {id(route.sink): route.sink for route in candidate.routes if route.port_index is not None}
            self._midi_realtime.set_sinks(tuple(sinks.values()))
        self._notify(GuiNotification(None, "session_changed", f"{count}-channel session"))

    def _stop_tuning(self) -> None:
        errors: list[Exception] = []
        for route, pitch in tuple(self._tuning_notes):
            try:
                route.sink.send(
                    mido.Message(
                        "note_off", channel=route.midi_channel, note=pitch, velocity=0
                    )
                )
            except Exception as error:
                errors.append(error)
            else:
                self._tuning_notes.remove((route, pitch))
        if errors:
            raise ExceptionGroup("failed to stop tuning notes", errors)
        for index in self._tuning_channels:
            self.session.coordinator.set_output_suppressed(index, False)
        self._tuning_channels.clear()

    def _apply_intent(self, intent: GuiIntent, tick: int) -> None:
        if intent.kind is GuiIntentKind.RESET:
            boundaries = self._prepare_event_traversals(tick)
            previous_reset_mode = self.session.reset_mode
            self.session.reset(
                tick, hard=intent.value is True, on_reset=self._on_session_reset,
                on_recording_change=self._on_recording_boundary,
            )
            self._record_tape_changes(tick, None)
            self._finish_event_traversals(tick, boundaries, reset_at_end=True)
            self._report_invalidated_loop_reset(previous_reset_mode)
            return
        self._advance_to(tick)
        if intent.kind is GuiIntentKind.TUNE:
            self._stop_tuning()
            if intent.value is not None:
                pitch = cast(int, intent.value)
                routes: dict[tuple[int, int], MidiRoute] = {}
                for route in self.session.routes:
                    if route.port_index is not None:
                        routes[(id(route.sink), route.midi_channel)] = route
                try:
                    for channel_index, channel in enumerate(
                        self.session.coordinator.channels
                    ):
                        if (id(channel.output.sink), channel.output.channel) in routes:
                            self.session.coordinator.set_output_suppressed(channel_index, True)
                            self._tuning_channels.append(channel_index)
                    for route in routes.values():
                        self._tuning_notes.append((route, pitch))
                        route.sink.send(
                            mido.Message(
                                "note_on", channel=route.midi_channel, note=pitch, velocity=100
                            )
                        )
                except Exception:
                    self._stop_tuning()
                    raise
            return
        if intent.kind is GuiIntentKind.PLUGIN_ACTION:
            if intent.channel_id is None or not isinstance(intent.value, str):
                raise TypeError("PLUGIN_ACTION requires a plugin ID and action ID")
            self.plugin_host.dispatch_action(intent.channel_id, intent.value)
            return
        if intent.kind is GuiIntentKind.PLUGIN_ADD:
            if not isinstance(intent.value, str) or not intent.value.strip():
                raise ValueError("plugin add requires a name")
            name = intent.value.strip().casefold()
            matches = [
                definition
                for definition in self.plugin_host.registry.definitions()
                if name in (
                    definition.descriptor.plugin_id.casefold(),
                    definition.descriptor.name.casefold(),
                    self._plugin_filenames[definition.descriptor.plugin_id].casefold(),
                )
            ]
            if not matches:
                matches = [
                    definition
                    for definition in self.plugin_host.registry.definitions()
                    if any(
                        candidate.casefold().startswith(name)
                        for candidate in (
                            definition.descriptor.plugin_id,
                            definition.descriptor.name,
                            self._plugin_filenames[definition.descriptor.plugin_id],
                        )
                    )
                ]
            if len(matches) != 1:
                raise ValueError(f"unknown or ambiguous plugin: {intent.value}")
            definition = matches[0]
            self.plugin_host.apply_configuration((
                PluginConfiguration(
                    definition.descriptor.plugin_id,
                    True,
                    definition.descriptor.default_config,
                ),
            ), tuple(
                PluginBinding(key, definition.descriptor.plugin_id, action_id)
                for key, action_id in definition.descriptor.default_bindings.items()
            ))
            return
        if intent.kind is GuiIntentKind.PLUGIN_REMOVE:
            if not self.plugin_host.order:
                raise ValueError("no plugin loaded")
            self.plugin_host.configure(())
            return
        if intent.kind is GuiIntentKind.SHUTDOWN:
            self._stop_requested.set()
            return
        if intent.kind is GuiIntentKind.PLUGIN_STATUS:
            return
        if intent.kind is GuiIntentKind.TRANSPORT:
            self._set_transport(bool(intent.value), intent.submitted_at_ns)
            return
        if intent.kind is GuiIntentKind.TRANSPORT_TOGGLE:
            self._set_transport(not self.session.transport_running, intent.submitted_at_ns)
            return
        if intent.kind is GuiIntentKind.MIDI_OUTPUT:
            if isinstance(intent.value, str):
                command = parse_midi_output_command(intent.value)
            elif isinstance(intent.value, MidiOutputCommand):
                command = intent.value
            else:
                raise TypeError("MIDI output command must be text or parsed values")
            target, mode_name = command
            mode = MidiOutputMode(mode_name)
            if target == "transport":
                self._midi_realtime.set_transport_mode(
                    mode,
                    now_ns=intent.submitted_at_ns,
                    transport_running=self.session.transport_running,
                )
            else:
                self._midi_realtime.set_clock_mode(
                    mode,
                    now_ns=intent.submitted_at_ns,
                    transport_running=self.session.transport_running,
                    current_tick=self.session.current_tick,
                )
            return
        if intent.kind is GuiIntentKind.MIDI_CONFIG:
            if self.midi_config is None or not isinstance(
                intent.value, (str, MidiConfigCommand)
            ):
                raise ValueError("MIDI configuration is unavailable")
            command = (
                parse_midi_config_command(intent.value)
                if isinstance(intent.value, str)
                else intent.value
            )
            target, channel, value = command
            if target == "in":
                assert channel is not None
                self.midi_config.input.device = value
                self.midi_config.input.channel = channel
                self._replace_input()
            else:
                index = self._channel_index(intent.channel_id)
                if index != self.session.active_channel:
                    raise ValueError("selected channel changed before command was applied")
                setting = self.midi_config.outputs[index]
                if target == "label":
                    setting.label = value
                    self.session.set_output_label(index, value)
                else:
                    assert channel is not None
                    setting.device = value
                    setting.channel = channel
                    self._replace_output(index)
            self.save_midi_config()
            return
        if intent.kind is GuiIntentKind.BPM_CHANGE:
            if isinstance(intent.value, str):
                command = parse_bpm_command(intent.value)
            elif isinstance(intent.value, (float, BpmTransitionCommand)):
                command = intent.value
            else:
                raise TypeError("BPM command must be text or a parsed value")
            self._step_tempo_transition(intent.submitted_at_ns)
            if isinstance(command, BpmTransitionCommand):
                self.session.set_bpm(self.session.bpm)
                self._tempo_transition = _TempoTransition(
                    self.session.bpm, command.target,
                    round(command.seconds * 1_000_000_000), 0,
                    intent.submitted_at_ns,
                )
            else:
                self.session.set_bpm(command)
                self._tempo_transition = None
                self._update_tempo(intent.submitted_at_ns)
            return
        if intent.kind is GuiIntentKind.RECORDING_ARM:
            self.session.set_recording_armed(bool(intent.value))
            return
        if intent.kind is GuiIntentKind.RECORDING_TOGGLE:
            self.session.toggle_recording()
            return
        if intent.kind is GuiIntentKind.CLEAR_TRIGGERS:
            self.session.clear_triggers()
            return
        if intent.kind is GuiIntentKind.RECORDING_SYNC:
            if intent.value == "reference" and intent.channel_id is not None:
                reference_channel = self._channel_index(intent.channel_id)
                if reference_channel != self.session.active_channel:
                    raise ValueError(
                        "selected channel changed before command was applied"
                    )
                self.session.configure_recording_sync(reference_channel=reference_channel)
                return
            if isinstance(intent.value, str):
                command = parse_recording_sync_command(intent.value)
            elif isinstance(intent.value, RecordingSyncCommand):
                command = intent.value
            else:
                raise TypeError(
                    "recording sync command must be text or a parsed command"
                )
            self.session.configure_recording_sync(
                start_mode=command.start_mode,
                stop_mode=command.stop_mode,
                reference_channel=command.reference_channel,
                start_beat_count=command.start_beat_count,
                start_gesture_count=command.start_gesture_count,
                stop_gesture_count=command.stop_gesture_count,
                stop_gesture_cycle=command.stop_gesture_cycle,
                stop_after_ticks=command.stop_after_ticks,
            )
            return
        if intent.kind is GuiIntentKind.RESET_CONFIG:
            if isinstance(intent.value, str):
                command = parse_reset_command(intent.value)
            elif isinstance(intent.value, ResetCommand):
                command = intent.value
            else:
                raise TypeError("reset configuration must be text or a parsed command")
            self.session.configure_reset(
                command.mode,
                interval_ticks=command.interval_ticks,
            )
            return
        if intent.kind is GuiIntentKind.LOOP_LENGTH:
            if isinstance(intent.value, str):
                length_ticks = parse_length_command(intent.value)
            elif isinstance(intent.value, int) and not isinstance(
                intent.value, bool
            ):
                length_ticks = intent.value
            else:
                raise TypeError("loop length command must be text or a parsed value")
            self.session.set_loop_length(
                self._channel_index(intent.channel_id),
                length_ticks,
            )
            return
        if intent.kind in (GuiIntentKind.TRIM_TAPE, GuiIntentKind.EXTEND_TAPE):
            command = _parse_extent_intent(intent.kind, intent.value)

            channel = self._channel_index(intent.channel_id)
            tape = self.session.tapes[channel]
            if isinstance(command, ContentTrimCommand):
                self.session.trim_loop_content(channel, command.edge)
                return
            extent_ticks = command.quantity
            if command.operation == "extend":
                if command.absolute:
                    if command.quantity < tape.length_ticks:
                        raise ValueError(
                            "extend target is shorter than the current loop; "
                            "use trim instead"
                        )
                    extent_ticks = command.quantity - tape.length_ticks
                if extent_ticks:
                    self.session.extend_loop(
                        channel,
                        extent_ticks,
                        command.edge,
                    )
            elif command.unit == "duration":
                if command.absolute:
                    if command.quantity > tape.length_ticks:
                        raise ValueError(
                            "trim target is longer than the current loop; "
                            "use extend instead"
                        )
                    extent_ticks = tape.length_ticks - command.quantity
                if extent_ticks:
                    self.session.trim_loop(channel, extent_ticks, command.edge)
            else:
                extent_ticks = tape.trim_count(
                    command.quantity,
                    command.unit,
                    command.edge,
                    absolute=command.absolute,
                    rest_policy=command.rest_policy,
                )
                if extent_ticks:
                    self.session.trim_loop(channel, extent_ticks, command.edge)
            return
        if intent.kind is GuiIntentKind.PHASE_SHIFT:
            displacement_ticks = intent.value
            if not isinstance(displacement_ticks, int) or isinstance(
                displacement_ticks, bool
            ):
                raise TypeError("phase shift must be an integer")
            self.session.shift_phase(
                self._channel_index(intent.channel_id),
                displacement_ticks,
            )
            return
        if intent.kind is GuiIntentKind.PHASE_NAVIGATE:
            command = (
                parse_phase_navigation_command(intent.value)
                if isinstance(intent.value, str)
                else intent.value
            )
            if not isinstance(command, PhaseNavigationCommand):
                raise TypeError("phase navigation requires text or a parsed command")
            channel = self._channel_index(intent.channel_id)
            offset, wrapped = _resolve_phase_navigation(self.session, channel, command)
            self.session.set_phase_offset(channel, offset, immediate=command.immediate)
            self._phase_wrap_request_id = intent.request_id if wrapped else None
            return
        if intent.kind is GuiIntentKind.COPY_LOOP:
            source_channel = intent.value
            if not isinstance(source_channel, int) or isinstance(source_channel, bool):
                raise TypeError("copy source channel must be an integer")
            self.session.copy_loop(
                source_channel,
                self._channel_index(intent.channel_id),
            )
            return
        if intent.kind is GuiIntentKind.PROFILE_SAVE:
            overwrite = False
            if isinstance(intent.value, SaveRequest):
                command = ProfileCommand("save", intent.value.name)
                overwrite = intent.value.overwrite
            elif isinstance(intent.value, str):
                command = parse_profile_command(f"profile save {intent.value}")
            elif isinstance(intent.value, ProfileCommand):
                command = intent.value
            else:
                raise TypeError("profile save command must be text or a parsed command")
            if command.operation != "save":
                raise ValueError("PROFILE_SAVE intent must specify save operation")
            name = command.name or self._profile_base_name
            if not name:
                raise ValueError("profile save requires a filename")
            file_path = save_file_path(name, "profile")
            if file_path.exists() and not overwrite:
                raise FileExistsError(f"{file_path.name} exists; overwrite confirmation required")
            save_profile(
                self.session,
                file_path,
                plugin_host=self.plugin_host,
                midi_clock_mode=self._midi_realtime.clock_mode.name,
                midi_transport_mode=self._midi_realtime.transport_mode.name,
                skipped_channels=frozenset(self._skipped_channels),
                overwrite=overwrite,
            )
            self._profile_base_name = save_base_name(file_path.name)
            self._notify(GuiNotification(
                request_id=intent.request_id,
                kind="profile_saved",
                message=f"Profile '{command.name}' saved successfully",
            ))
            return
        if intent.kind is GuiIntentKind.PROFILE_LOAD:
            if isinstance(intent.value, str):
                command = parse_profile_command(f"profile load {intent.value}")
            elif isinstance(intent.value, ProfileCommand):
                command = intent.value
            else:
                raise TypeError("profile load command must be text or a parsed command")
            if command.operation != "load":
                raise ValueError("PROFILE_LOAD intent must specify load operation")
            file_path = load_save_path(command.name or "")
            snapshot = read_save_snapshot(file_path)
            assert snapshot.configuration is not None
            assert snapshot.midi is not None
            if snapshot.channel_count != self.session.channel_count:
                self._change_session(
                    snapshot.channel_count,
                    intent.submitted_at_ns,
                    file_path,
                    profile_load=True,
                )
            else:
                load_profile(self.session, file_path, self.plugin_host)
            self._skipped_channels = set(snapshot.configuration["skip"])
            self._tempo_transition = None
            self._clock_origin_ns = intent.submitted_at_ns
            self._tick_origin = float(self.session.current_tick)
            self._tempo_bpm = self.session.bpm
            self._midi_realtime.set_tempo(intent.submitted_at_ns, self.session.bpm)
            sinks = {id(route.sink): route.sink for route in self.session.routes if route.port_index is not None}
            self._midi_realtime.set_sinks(tuple(sinks.values()))
            self._restore_midi_output_modes(snapshot.midi, intent.submitted_at_ns)
            self._profile_base_name = save_base_name(file_path.name)
            self._notify(GuiNotification(
                request_id=intent.request_id,
                kind="profile_loaded",
                message=f"Profile '{command.name}' loaded successfully",
            ))
            return
        if intent.kind is GuiIntentKind.SESSION_SAVE:
            overwrite = False
            if isinstance(intent.value, SaveRequest):
                command = SessionCommand("save", intent.value.name)
                overwrite = intent.value.overwrite
            elif isinstance(intent.value, str):
                command = parse_session_command(f"session save {intent.value}")
            elif isinstance(intent.value, SessionCommand):
                command = intent.value
            else:
                raise TypeError("session save command must be text or a parsed command")
            if command.operation != "save":
                raise ValueError("SESSION_SAVE intent must specify save operation")
            try:
                name = command.name or self._session_base_name
                if not name:
                    raise ValueError("session save requires a filename")
                file_path = save_file_path(name, "session")
                if file_path.exists() and not overwrite:
                    raise FileExistsError(f"{file_path.name} exists; overwrite confirmation required")
                saves_dir().mkdir(parents=True, exist_ok=True)
                save_session_save(
                    self.session,
                    file_path,
                    plugin_host=self.plugin_host,
                    midi_clock_mode=self._midi_realtime.clock_mode.name,
                    midi_transport_mode=self._midi_realtime.transport_mode.name,
                    skipped_channels=frozenset(self._skipped_channels),
                    overwrite=overwrite,
                )
                self._session_base_name = save_base_name(file_path.name)
                self._notify(GuiNotification(
                    request_id=intent.request_id,
                    kind="session_saved",
                    message=f"Session '{command.name}' saved successfully",
                ))
            except (ValueError, OSError) as e:
                self._notify(GuiNotification(
                    request_id=intent.request_id,
                    kind="session_save_failed",
                    message=f"Session save failed: {e}",
                    severity="error",
                ))
                raise
            return
        if intent.kind is GuiIntentKind.SESSION_LOAD:
            if isinstance(intent.value, str):
                command = parse_session_command(f"session load {intent.value}")
            elif isinstance(intent.value, SessionCommand):
                command = intent.value
            else:
                raise TypeError("session load command must be text or a parsed command")
            if command.operation != "load":
                raise ValueError("SESSION_LOAD intent must specify load operation")
            try:
                file_path = load_save_path(command.name or "")
                snapshot = read_save_snapshot(file_path)
                assert snapshot.configuration is not None
                assert snapshot.midi is not None
                count = snapshot.channel_count
                self._change_session(count, intent.submitted_at_ns, file_path)
                self._skipped_channels = set(snapshot.configuration["skip"])
                self._session_base_name = save_base_name(file_path.name)
                self._tempo_transition = None
                self._update_tempo(intent.submitted_at_ns)
                self._restore_midi_output_modes(snapshot.midi, intent.submitted_at_ns)
                self._notify(GuiNotification(
                    request_id=intent.request_id,
                    kind="session_loaded",
                    message=f"Session '{command.name}' loaded successfully",
                ))
            except (ValueError, FileNotFoundError, OSError) as e:
                self._notify(GuiNotification(
                    request_id=intent.request_id,
                    kind="session_load_failed",
                    message=f"Session load failed: {e}",
                    severity="error",
                ))
                raise
            return
        if intent.kind is GuiIntentKind.CHANNEL_MODE:
            if type(intent.value) is not int:
                raise TypeError("channel mode must be an integer")
            self._change_session(intent.value, intent.submitted_at_ns)
            return

        if intent.kind is GuiIntentKind.SELECT_NEXT_CHANNEL:
            for offset in range(1, self.session.channel_count + 1):
                index = (self.session.active_channel + offset) % self.session.channel_count
                if index not in self._skipped_channels:
                    if index != self.session.active_channel:
                        self._select_channel(index, tick)
                    break
            return
        if intent.kind is GuiIntentKind.SELECT_PREVIOUS_CHANNEL:
            for offset in range(1, self.session.channel_count + 1):
                index = (self.session.active_channel - offset) % self.session.channel_count
                if index not in self._skipped_channels:
                    if index != self.session.active_channel:
                        self._select_channel(index, tick)
                    break
            return
        if intent.kind is GuiIntentKind.SKIP_CHANNEL:
            value = intent.value
            if value is not None:
                raise TypeError("skip command does not accept a channel number")
            if intent.channel_id is None:
                self._skipped_channels.clear()
            else:
                channel_index = self._channel_index(intent.channel_id)
                if channel_index != self.session.active_channel:
                    raise ValueError(
                        "selected channel changed before command was applied"
                    )
                self._skipped_channels.add(channel_index)
            return
        if intent.kind is GuiIntentKind.OVERWRITE_TOGGLE:
            self._set_overwrite(not self._is_overwrite_armed())
            self._sync_live_voices(tick)
            return
        if intent.kind is GuiIntentKind.PITCH_REPLACE_TOGGLE:
            if (
                intent.channel_id is not None
                and self._channel_index(intent.channel_id) != self.session.active_channel
            ):
                raise ValueError("selected channel changed before command was applied")
            if self.session.mode is RecordMode.REPLACE_PITCH and not self.session.record_armed:
                self.session.set_recording_armed(True)
            else:
                self.session.toggle_pitch_replace()
            self._sync_live_voices(tick)
            return
        if intent.kind is GuiIntentKind.RECORD_MODE_CYCLE:
            next_mode = {
                RecordMode.OVERDUB: RecordMode.REPLACE_PITCH,
                RecordMode.REPLACE_PITCH: RecordMode.PUNCH,
                RecordMode.PUNCH: RecordMode.ERASE_NOTE,
                RecordMode.ERASE_NOTE: RecordMode.ERASE_GESTURE,
                RecordMode.ERASE_GESTURE: RecordMode.OVERDUB,
                RecordMode.OVERWRITE: RecordMode.REPLACE_PITCH,
            }[self.session.mode]
            if next_mode is RecordMode.REPLACE_PITCH:
                self.session.toggle_pitch_replace()
            elif next_mode in (
                RecordMode.PUNCH,
                RecordMode.ERASE_NOTE,
                RecordMode.ERASE_GESTURE,
            ):
                self.session.set_subtractive_mode(next_mode)
            else:
                self.session.set_overdub_mode()
            self._sync_live_voices(tick)
            return
        if intent.kind is GuiIntentKind.RECORD_MODE:
            if self._channel_index(intent.channel_id) != self.session.active_channel:
                raise ValueError("selected channel changed before command was applied")
            modes = {
                "erase note": RecordMode.ERASE_NOTE,
                "erase gesture": RecordMode.ERASE_GESTURE,
                "punch": RecordMode.PUNCH,
            }
            if intent.value == "overdub":
                self.session.set_overdub_mode()
            elif isinstance(intent.value, str) and intent.value in modes:
                self.session.set_subtractive_mode(modes[intent.value])
            else:
                raise ValueError("invalid recording mode")
            self._sync_live_voices(tick)
            return
        if intent.kind is GuiIntentKind.MUTE_TOGGLE:
            index = (
                self.session.active_channel
                if intent.channel_id is None
                else self._channel_index(intent.channel_id)
            )
            if index != self.session.active_channel:
                raise ValueError("selected channel changed before command was applied")
            self.session.set_mute(index, not self.session.is_muted(index))
            return
        if intent.kind is GuiIntentKind.PHASE_LOCK_TOGGLE:
            active = (
                self.session.active_channel
                if intent.channel_id is None
                else self._channel_index(intent.channel_id)
            )
            if active != self.session.active_channel:
                raise ValueError("selected channel changed before command was applied")
            self.session.set_phase_locked(active, not self.session.phase_locked(active))
            return
        if intent.kind is GuiIntentKind.MUTE:
            value = intent.value
            assert isinstance(value, bool)
            self.session.set_mute_all(value)
            return
        if intent.kind is GuiIntentKind.COALESCE:
            value = intent.value
            assert isinstance(value, bool)
            self.session.set_coalesce(value)
            return

        channel_index = self._channel_index(intent.channel_id)
        if intent.kind is GuiIntentKind.SELECT_CHANNEL:
            self._select_channel(channel_index, tick)
        elif channel_index != self.session.active_channel:
            raise ValueError("selected channel changed before command was applied")
        elif intent.kind is GuiIntentKind.OVERWRITE:
            self._set_overwrite(bool(intent.value))
            self._sync_live_voices(tick)
        elif intent.kind is GuiIntentKind.CLEAR_TAPE:
            previous_reset_mode = self.session.reset_mode
            self.session.clear_tape(channel_index)
            self._report_invalidated_loop_reset(previous_reset_mode)
        elif intent.kind is GuiIntentKind.UNDO:
            self.session.undo(channel_index)
        elif intent.kind is GuiIntentKind.TRANSPOSE:
            if isinstance(intent.value, str):
                command = parse_transpose_command(intent.value)
            elif isinstance(intent.value, TransposeCommand):
                command = intent.value
            else:
                raise TypeError("transpose command must be text or a parsed command")
            if command.offset == 0:
                self.session.set_transpose_offset(channel_index, 0)
            elif command.offset is not None:
                self.session.adjust_transpose_offset(channel_index, command.offset)
            elif command.direction is not None:
                self._pending_transpose_direction = command.direction
                self._pending_transpose_channel = channel_index
                self._pending_transpose_note_on_pitch = None
        elif intent.kind is GuiIntentKind.TRANSPOSE_CANCEL:
            self._pending_transpose_direction = None
            self._pending_transpose_channel = None
            self._pending_transpose_note_on_pitch = None
        elif intent.kind is GuiIntentKind.PROGRAM:
            if self.session.routes[channel_index].port_index is None:
                raise ValueError("selected channel has no MIDI output route")
            value = intent.value
            assert isinstance(value, int)
            self.session.change_program(value)
        elif intent.kind is GuiIntentKind.BANK_PROGRAM:
            if self.session.routes[channel_index].port_index is None:
                raise ValueError("selected channel has no MIDI output route")
            value = intent.value
            assert isinstance(value, int) and intent.bank_msb is not None
            self.session.change_bank_program(intent.bank_msb, value)
        else:
            raise ValueError(f"unsupported intent: {intent.kind}")

    def _tick_at(self, timestamp_ns: int) -> int:
        if not self.session.transport_running:
            return self.session.current_tick
        tick = int(self._tick_position_at(timestamp_ns))
        if self._timestamp_at_tick(tick + 1) <= timestamp_ns:
            tick += 1
        return max(self.session.current_tick, tick)

    def _tick_position_at(self, timestamp_ns: int) -> float:
        if not self.session.transport_running:
            return float(self.session.current_tick)
        elapsed_ns = max(0, timestamp_ns - self._clock_origin_ns)
        ticks = elapsed_ns * self._tempo_bpm * TICKS_PER_BEAT / 60_000_000_000
        return self._tick_origin + ticks

    def _advance_to(self, tick: int) -> None:
        steps = 0
        while tick > self.session.current_tick:
            channels = self.plugin_host.traversal_channels()
            boundaries: dict[int, tuple[int, int, int]] = {}
            for channel in channels:
                scheduler = self.session.schedulers[channel]
                length = self.session.tape(channel).length_ticks
                if scheduler.running and length:
                    origin = scheduler.phase_origin_tick
                    next_tick = origin + (
                        (self.session.current_tick - origin) // length + 1
                    ) * length
                    boundaries[channel] = (next_tick, origin, length)
            end = tick
            if channels:
                internal = self.session.next_scheduling_tick()
                if internal is not None:
                    end = min(end, internal)
                if boundaries:
                    end = min(end, *(item[0] for item in boundaries.values()))
            if steps >= 1024:
                self._recover_plugin_operation_failure()
                raise RuntimeError("plugin traversal catch-up exceeded 1024 sub-batches")
            reset_at_end = False

            def on_reset(reset_tick: int) -> None:
                nonlocal reset_at_end
                self._on_session_reset(reset_tick)
                reset_at_end = reset_at_end or reset_tick == end

            previous_reset_mode = self.session.reset_mode
            self.session.advance(
                end, on_reset=on_reset,
                on_recording_change=self._on_recording_boundary,
            )
            self._report_invalidated_loop_reset(previous_reset_mode)
            self._record_tape_changes(end, None)
            for channel, (boundary, origin, length) in boundaries.items():
                scheduler = self.session.schedulers[channel]
                if (
                    boundary == end and scheduler.running
                    and (scheduler.phase_origin_tick == origin or reset_at_end)
                    and self.session.tape(channel).length_ticks == length
                ):
                    self.plugin_host.observe_traversal(channel, end)
            self._drain_plugin_operations(end)
            steps += 1

    def _prepare_event_traversals(self, tick: int) -> dict[int, tuple[int, int]]:
        if tick <= self.session.current_tick or not self.plugin_host.traversal_channels():
            return {}
        self._advance_to(tick - 1)
        boundaries = {}
        for channel in self.plugin_host.traversal_channels():
            scheduler = self.session.schedulers[channel]
            length = self.session.tape(channel).length_ticks
            origin = scheduler.phase_origin_tick
            if scheduler.running and length and (tick - origin) % length == 0:
                boundaries[channel] = (origin, length)
        return boundaries

    def _finish_event_traversals(
        self, tick: int, boundaries: dict[int, tuple[int, int]], *, reset_at_end: bool
    ) -> None:
        for channel, (origin, length) in boundaries.items():
            scheduler = self.session.schedulers[channel]
            if (
                self.session.current_tick == tick and scheduler.running
                and (scheduler.phase_origin_tick == origin or reset_at_end)
                and self.session.tape(channel).length_ticks == length
            ):
                self.plugin_host.observe_traversal(channel, tick)

    def _initialize_plugins(self) -> None:
        try:
            self.plugin_host.configure(self._plugin_configurations)
        except Exception as error:
            logger.exception("plugin startup configuration failed")
            self.plugin_host.configure(())
            self._profile_name = None
            self._notify(
                GuiNotification(
                    request_id=None,
                    kind="plugin_profile_rejected",
                    message=f"Plugin-free startup: {error}",
                    severity="warning",
                )
            )

    def _on_plugin_fault(self, plugin_id: str, message: str) -> None:
        self._notify(
            GuiNotification(
                request_id=None,
                kind="plugin_fault",
                message=f"Plugin {plugin_id} faulted: {message}",
                severity="error",
            )
        )

    def _transform_plugin_input(
        self, event: MidiInputEvent, recording_channel: int
    ) -> MidiInputEvent:
        return self.plugin_host.transform_input(event, recording_channel)

    def _observe_plugin_onset(self, channel: int, event) -> None:
        self.plugin_host.observe_recurrence(channel, event.interval, event.tick)

    def _transform_plugin_velocity(
        self, channel: int, velocity: int, interval: VoiceInterval | None
    ) -> int:
        return self.plugin_host.transform_velocity(velocity, channel, interval)

    def _plugin_tape_state(self, channel: int) -> PluginTapeState:
        tape = self.session.tape(channel)
        return PluginTapeState(
            channel, tape.revision, tape.snapshot(), self.session.plugin_tape_editable(channel)
        )

    def _drain_plugin_operations(self, tick: int) -> None:
        transfer_requests: set[int] = set()
        erosion_requests: set[int] = set()

        def execute(request: PluginOperationRequest) -> PluginOperationResult:
            operation = request.operation
            if not isinstance(operation, (DeleteNoteOperation, TransferEchoOperation, ErodeGateOperation)):
                raise RuntimeError("unsupported plugin operation reached executor")
            if isinstance(operation, TransferEchoOperation):
                transfer_requests.add(request.request_id)
            elif isinstance(operation, ErodeGateOperation):
                erosion_requests.add(request.request_id)
            if isinstance(operation, TransferEchoOperation) and request.invocation_kind != "action":
                return PluginOperationResult(
                    request.request_id, request.plugin_id, PluginOperationStatus.REJECTED,
                    "echo transfer requires a performer action",
                )
            if isinstance(operation, ErodeGateOperation) and request.invocation_kind != "traversal":
                return PluginOperationResult(
                    request.request_id, request.plugin_id, PluginOperationStatus.REJECTED,
                    "erosion requires a traversal callback",
                )
            channel = (
                operation.channel if isinstance(operation, (DeleteNoteOperation, ErodeGateOperation))
                else operation.destination_channel
            )
            description = (
                "note deletion" if isinstance(operation, DeleteNoteOperation)
                else "echo transfer" if isinstance(operation, TransferEchoOperation)
                else "gate erosion"
            )
            try:
                if isinstance(operation, TransferEchoOperation):
                    self.session.tape(operation.source_channel)
                if isinstance(operation, ErodeGateOperation):
                    ErodeGateOperation(
                        operation.channel, operation.revision,
                        operation.ranges, operation.budget_ticks,
                    )
                tape = self.session.tape(channel)
                before = tape.snapshot()
            except (TypeError, ValueError, IndexError) as error:
                return PluginOperationResult(
                    request.request_id,
                    request.plugin_id,
                    PluginOperationStatus.REJECTED,
                    str(error),
                )
            try:
                removed_ticks = None
                if isinstance(operation, DeleteNoteOperation):
                    self.session.delete_interval(
                        operation.channel,
                        operation.interval_id,
                        performer_initiated=request.invocation_kind == "action",
                    )
                elif isinstance(operation, TransferEchoOperation):
                    self.session.transfer_echo(
                        operation.source_channel, operation.destination_channel,
                        operation.delay_ticks,
                    )
                else:
                    removed_ticks = self.session.erode_gate(
                        operation.channel, operation.revision, operation.ranges
                    )
                self._sync_live_voices(tick)
                self._record_tape_changes(tick, None, plugin_request_id=request.request_id)
            except (IntervalNotFoundError, SessionOperationRejected) as error:
                return PluginOperationResult(
                    request.request_id,
                    request.plugin_id,
                    PluginOperationStatus.REJECTED,
                    str(error),
                )
            except Exception as error:
                try:
                    changed = tape.snapshot() != before
                except Exception:
                    changed = True
                if changed:
                    logger.exception(
                        "plugin operation failed after changing channel %s",
                        channel,
                    )
                    self._recover_plugin_operation_failure()
                    return PluginOperationResult(
                        request.request_id,
                        request.plugin_id,
                        PluginOperationStatus.FAILED,
                        f"{description} failed after changing musical state: {error}",
                    )
                logger.exception("plugin operation failed")
                self._recover_plugin_operation_failure()
                return PluginOperationResult(
                    request.request_id,
                    request.plugin_id,
                    PluginOperationStatus.FAILED,
                    f"{description} failed: {error}",
                )
            return PluginOperationResult(
                request.request_id,
                request.plugin_id,
                PluginOperationStatus.COMMITTED,
                "note deleted" if isinstance(operation, DeleteNoteOperation)
                else "echo replaced" if isinstance(operation, TransferEchoOperation)
                else f"removed {removed_ticks} gate ticks",
                removed_ticks,
            )

        for result in self.plugin_host.drain_operations(execute):
            if result.request_id in transfer_requests:
                self._notify(GuiNotification(
                    request_id=None,
                    kind="plugin_operation_result",
                    message=result.message,
                    severity="info" if result.status is PluginOperationStatus.COMMITTED else "error",
                ))
            elif result.request_id in erosion_requests and result.status is not PluginOperationStatus.COMMITTED:
                self._notify(GuiNotification(
                    request_id=None, kind="plugin_operation_result",
                    message=result.message, severity="error",
                ))

    def _recover_plugin_operation_failure(self) -> None:
        try:
            if self.session.transport_running:
                self._set_transport(False, self.clock_ns())
            else:
                self.session.panic()
        except Exception:
            logger.exception(
                "could not safely stop transport or reconcile MIDI after "
                "a plugin operation failure"
            )
            self._stop_requested.set()

    def _update_tempo(self, now_ns: int) -> None:
        bpm = self.session.bpm
        if bpm == self._tempo_bpm:
            return
        current_tick = self._tick_position_at(now_ns)
        if self.session.transport_running:
            self._clock_origin_ns = now_ns
            self._tick_origin = max(
                float(self.session.current_tick), current_tick
            )
        self._tempo_bpm = bpm
        self._midi_realtime.set_tempo(now_ns, bpm)

    def _sync_tempo_transition(self, now_ns: int, state: RecordingState) -> None:
        transition = self._tempo_transition
        if transition is None:
            return
        now_ns = max(now_ns, transition.last_ns)
        if not transition.paused:
            transition.elapsed_ns = min(
                transition.duration_ns,
                transition.elapsed_ns + now_ns - transition.last_ns,
            )
        transition.last_ns = now_ns
        if state in (RecordingState.RECORDING, RecordingState.WAITING_STOP):
            transition.paused = True
        elif state is RecordingState.IDLE:
            transition.paused = False

    def _on_recording_boundary(self, tick: int, state: RecordingState) -> None:
        self._sync_tempo_transition(self._timestamp_at_tick(tick), state)

    def _step_tempo_transition(self, now_ns: int) -> None:
        self._sync_tempo_transition(now_ns, self.session.recording_state)
        transition = self._tempo_transition
        if transition is None or transition.paused:
            return
        fraction = transition.elapsed_ns / transition.duration_ns
        bpm = transition.start_bpm + (transition.target_bpm - transition.start_bpm) * fraction
        self.session.set_bpm(bpm)
        self._update_tempo(now_ns)
        if transition.elapsed_ns >= transition.duration_ns:
            self._tempo_transition = None

    def _advance_before_realtime(self, deadline_ns: int) -> None:
        if not self.session.transport_running:
            return
        tick = self._tick_at(deadline_ns)
        if self._timestamp_at_tick(tick) == deadline_ns:
            tick = max(self.session.current_tick, tick - 1)
        self._advance_to(tick)

    def _timestamp_at_tick(self, tick: int) -> int:
        tick_delta = tick - self._tick_origin
        return self._clock_origin_ns + round(
            tick_delta * 60_000_000_000
            / (self._tempo_bpm * TICKS_PER_BEAT)
        )

    def _on_session_reset(self, _tick: int) -> None:
        self._midi_realtime.reset(
            transport_running=self.session.transport_running
        )

    def _report_invalidated_loop_reset(self, previous_mode: ResetMode) -> None:
        if (
            previous_mode is ResetMode.LOOP
            and self.session.reset_mode is ResetMode.OFF
        ):
            self._notify(
                GuiNotification(
                    request_id=None,
                    kind="reset_disabled",
                    message=(
                        "Loop reset disabled: reference channel has no defined loop"
                    ),
                    severity="error",
                )
            )

    def _record_tape_changes(
        self,
        tick: int,
        request_id: int | None,
        *,
        plugin_request_id: int | None = None,
    ) -> None:
        for index, tape in enumerate(self.session.tapes):
            if tape.revision == self._tape_revisions[index]:
                continue
            old_intervals = self._intervals[index]
            new_intervals = tape.intervals()
            old_by_id = {interval.id: interval for interval in old_intervals}
            new_by_id = {interval.id: interval for interval in new_intervals}
            changed = tuple(
                interval
                for interval in new_intervals
                if old_by_id.get(interval.id) is not interval
            )
            created = tuple(
                new_by_id[interval_id]
                for interval_id in sorted(new_by_id.keys() - old_by_id.keys())
            )
            removed = tuple(sorted(old_by_id.keys() - new_by_id.keys()))
            relative_tick = tick - self.session.position_origin_tick
            loop_length = tape.length_ticks
            phase_origin = (
                self.session.phase_origin_tick(index)
                - self.session.position_origin_tick
            )
            changed_occurrences = (
                tuple(
                    (
                        interval.id,
                        occurrence_cycle(
                            relative_tick, phase_origin, loop_length, interval
                        ),
                    )
                    for interval in changed
                )
                if loop_length > 0
                else ()
            )
            self._intervals = tuple(
                new_intervals if channel == index else self._intervals[channel]
                for channel in range(self.session.channel_count)
            )
            self._tape_revisions[index] = tape.revision
            self.plugin_host.notify_change(
                index, created, changed, removed, request_id=plugin_request_id
            )
            self._notify(
                GuiNotification(
                    request_id=request_id,
                    kind="tape_changed",
                    message=f"Channel {index + 1} tape changed",
                    channel_id=_CHANNEL_IDS[index],
                    tick=relative_tick,
                    tape_revision=self._tape_revisions[index],
                    changed_intervals=changed,
                    removed_interval_ids=removed,
                    changed_occurrences=changed_occurrences,
                )
            )

    def _sync_live_voices(self, tick: int) -> None:
        for index, channel in enumerate(self.session.coordinator.channels):
            live_voice = channel.articulator.live_voice
            if live_voice != self._live_voices[index]:
                self._live_voices = tuple(
                    live_voice if position == index else previous
                    for position, previous in enumerate(self._live_voices)
                )
                self._live_start_ticks[index] = (
                    tick if live_voice is not None else None
                )

    def _make_snapshot(self, now_ns: int) -> GuiSnapshot:
        channels = tuple(self._channel_snapshot(index) for index in range(self.session.channel_count))
        selected = self.session.active_channel
        overwrite = (
            _CHANNEL_IDS[selected]
            if self.session.mode is RecordMode.OVERWRITE
            and self.session.record_armed
            else None
        )
        transport = GuiTransportSnapshot(
            position_ticks=self.session.musical_tick,
            tempo_bpm=self.session.bpm,
            playing=self.session.transport_running,
            sampled_at_ns=now_ns,
            epoch=self._transport_epoch,
        )
        with self._input_overflow_lock:
            input_overflow_count = self._midi_input_overflow_count
        plugin_ui = self.plugin_host.ui_state(self._profile_name)
        return GuiSnapshot(
            revision=self._revision,
            transport=transport,
            selected_channel_id=_CHANNEL_IDS[selected],
            recording_armed=self.session.record_armed,
            recording_state=self.session.recording_state.name,
            recording_start_mode=self.session.start_mode.name,
            recording_stop_mode=self.session.stop_mode.name,
            recording_reference_channel_id=(
                None
                if self.session.reference_channel is None
                else _CHANNEL_IDS[self.session.reference_channel]
            ),
            overwrite_channel_id=overwrite,
            pitch_replace_channel_id=(
                _CHANNEL_IDS[selected]
                if self.session.mode is RecordMode.REPLACE_PITCH
                and self.session.record_armed
                else None
            ),
            record_mode=self.session.mode.name,
            coalesce=self.session.coalesce,
            channels=channels,
            input_connected=self.input_port is not None,
            lifecycle=self._lifecycle.value,
            notification_overflow_count=self._notification_overflow_count,
            midi_input_overflow_count=input_overflow_count,
            terminal_message=self._terminal_message,
            reset_mode=self.session.reset_mode.name,
            reset_interval_beats=self.session.reset_interval_beats,
            recording_start_beat_count=self.session.start_beat_count,
            recording_start_gesture_count=self.session.start_gesture_count,
            recording_stop_gesture_count=self.session.stop_gesture_count,
            recording_stop_gesture_cycle=self.session.stop_gesture_cycle,
            recording_stop_after_ticks=self.session.stop_after_ticks,
            midi_in_bpm=self._midi_clock_tempo.bpm,
            midi_in_no_clock=self._midi_clock_tempo.no_clock(now_ns),
            last_processed_request_id=self._last_processed_request_id,
            midi_transport_mode=self._midi_realtime.transport_mode.name,
            midi_transport_active=self._midi_realtime.transport_active,
            midi_transport_start_pending=(
                self._midi_realtime.transport_start_pending
            ),
            midi_clock_mode=self._midi_realtime.clock_mode.name,
            midi_clock_active=self._midi_realtime.clock_active,
            muted_channel_ids=tuple(
                _CHANNEL_IDS[index] for index in sorted(self.session.muted_channels)
            ),
            mute_all=self.session.mute_all,
            skipped_channel_ids=tuple(
                _CHANNEL_IDS[index] for index in sorted(self._skipped_channels)
            ),
            plugin_status=tuple(
                (
                    descriptor.plugin_id,
                    state.value,
                    fault,
                )
                for descriptor, state, fault in self.plugin_host.statuses()
            ),
            plugin_ui=plugin_ui,
            profile_base_name=self._profile_base_name,
            session_base_name=self._session_base_name,
        )

    def _channel_snapshot(self, index: int) -> GuiChannelSnapshot:
        route = self.session.routes[index]
        live_voice = self.session.coordinator.channels[index].articulator.live_voice
        live_start_tick = self._live_start_ticks[index]
        pending_direction = (
            self._pending_transpose_direction
            if self._pending_transpose_channel == index
            else None
        )
        return GuiChannelSnapshot(
            channel_id=_CHANNEL_IDS[index],
            name=route.label,
            midi_channel=route.midi_channel,
            bank_msb=self.session.bank_msbs[index],
            program=self.session.programs[index],
            loop_length_ticks=self.session.tapes[index].length_ticks,
            phase_origin_tick=(
                self.session.phase_origin_tick(index)
                - self.session.position_origin_tick
            ),
            tape_revision=self._tape_revisions[index],
            intervals=self._intervals[index],
            transpose_offset=self.session.transpose_offset(index),
            live_pitch=None if live_voice is None else live_voice.pitch,
            live_velocity=None if live_voice is None else live_voice.velocity,
            live_start_tick=(
                None
                if live_start_tick is None
                else live_start_tick - self.session.position_origin_tick
            ),
            output_connected=route.port_index is not None,
            loop_definition_active=self.session.loop_definition_channel == index,
            pending_transpose_direction=pending_direction,
            phase_locked=self.session.phase_locked(index),
            phase_offset_ticks=self.session.phase_offset_tick(index),
            can_undo=self.session.can_undo(index),
        )

    def _publish_snapshot(self, now_ns: int) -> None:
        self._revision += 1
        self._snapshot = self._make_snapshot(now_ns)
        self._last_snapshot_ns = now_ns

    def _notify(self, notification: GuiNotification) -> None:
        try:
            self._notifications.put_nowait(notification)
        except queue.Full:
            self._notification_overflow_count += 1

    def _midi_input_has_overflowed(self) -> bool:
        with self._input_overflow_lock:
            return self._midi_input_overflow_count > 0

    def _cleanup(self) -> None:
        cleanup_errors: list[str] = []
        for description, operation in (
            ("plugin shutdown", self.plugin_host.shutdown),
            ("tuning stop", self._stop_tuning),
            ("session close", self.session.close),
            ("MIDI panic", self.session.panic),
        ):
            try:
                operation()
            except Exception as error:
                cleanup_errors.append(f"{description}: {error}")
                logger.exception("host cleanup failed during %s", description)

        if self.input_port is not None:
            try:
                self.input_port.close()
            except Exception as error:
                cleanup_errors.append(f"MIDI input close: {error}")
                logger.exception("failed to close MIDI input")
        closed: set[int] = set()
        for sink in (*self.output_sinks, *self._managed_outputs.values()):
            if id(sink) in closed:
                continue
            closed.add(id(sink))
            close = getattr(sink, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as error:
                    cleanup_errors.append(f"MIDI output close: {error}")
                    logger.exception("failed to close MIDI output")
        if self._config_writer is not None:
            self._config_writer.shutdown(wait=True)
        if cleanup_errors:
            detail = "; ".join(cleanup_errors)
            self._terminal_message = (
                f"{self._terminal_message}; " if self._terminal_message else ""
            ) + f"cleanup errors: {detail}"
            if self._lifecycle is not _GuiLifecycle.FAILED:
                self._lifecycle = _GuiLifecycle.FAILED

    def _success_message(
        self,
        intent: GuiIntent,
        previous_recording_state: str | None = None,
    ) -> str:
        if intent.kind is GuiIntentKind.CHANNEL_MODE:
            return f"New {self.session.channel_count}-channel session"
        if intent.kind is GuiIntentKind.SESSION_SAVE:
            return "Session saved"
        if intent.kind is GuiIntentKind.PROFILE_SAVE:
            return "Profile saved"
        if intent.kind is GuiIntentKind.PROFILE_LOAD:
            return "Profile loaded"
        if intent.kind is GuiIntentKind.SESSION_LOAD:
            return f"Loaded {self.session.channel_count}-channel session"
        if intent.kind in (GuiIntentKind.TRANSPORT, GuiIntentKind.TRANSPORT_TOGGLE):
            return (
                "Transport playing"
                if self.session.transport_running
                else "Transport stopped"
            )
        if intent.kind in (
            GuiIntentKind.SELECT_CHANNEL,
            GuiIntentKind.SELECT_NEXT_CHANNEL,
            GuiIntentKind.SELECT_PREVIOUS_CHANNEL,
        ):
            return f"Selected channel {_CHANNEL_IDS[self.session.active_channel]}"
        if intent.kind is GuiIntentKind.SKIP_CHANNEL:
            if intent.channel_id is None:
                return "Channel skips cleared"
            return f"Skipping channel {self._channel_index(intent.channel_id) + 1}"
        if intent.kind is GuiIntentKind.OVERWRITE_TOGGLE:
            return "Overwrite enabled" if self._is_overwrite_armed() else "Overwrite disabled"
        if intent.kind is GuiIntentKind.PITCH_REPLACE_TOGGLE:
            return (
                "Pitch replace enabled"
                if self.session.mode is RecordMode.REPLACE_PITCH
                else "Pitch replace disabled"
            )
        if intent.kind is GuiIntentKind.RECORD_MODE:
            return f"Recording mode {self.session.mode.name.replace('_', ' ').lower()}"
        if intent.kind is GuiIntentKind.PHASE_LOCK_TOGGLE:
            active = (
                self.session.active_channel
                if intent.channel_id is None
                else self._channel_index(intent.channel_id)
            )
            state = "Locked" if self.session.phase_locked(active) else "Unlocked"
            return f"{state} phase CH {active + 1}"
        if intent.kind is GuiIntentKind.MUTE_TOGGLE:
            active = (
                self.session.active_channel
                if intent.channel_id is None
                else self._channel_index(intent.channel_id)
            )
            state = "muted" if self.session.is_muted(active) else "unmuted"
            return f"CH {active + 1} {state}"
        if intent.kind is GuiIntentKind.RECORDING_ARM:
            return "Recording armed" if intent.value else "Recording stopped"
        if intent.kind is GuiIntentKind.RECORDING_TOGGLE:
            state = self.session.recording_state.name
            if previous_recording_state == "IDLE":
                return (
                    "Recording armed"
                    if state == "WAITING_START"
                    else "Recording started"
                )
            if previous_recording_state == "WAITING_START":
                return "Arming cancelled"
            if previous_recording_state == "RECORDING":
                return (
                    "Recording stop pending"
                    if state == "WAITING_STOP"
                    else "Recording stopped"
                )
            if previous_recording_state == "WAITING_STOP":
                return (
                    "Recording stopped"
                    if state == "IDLE"
                    else "Recording stop cancelled"
                )
            return state.replace("_", " ").title()
        if intent.kind is GuiIntentKind.CLEAR_TRIGGERS:
            return "Start immediate; stop immediate; reset off"
        if intent.kind is GuiIntentKind.RECORDING_SYNC:
            start_mode = self.session.start_mode.name
            stop_mode = self.session.stop_mode.name
            if self.session.start_beat_count is not None:
                start_mode += f" {self.session.start_beat_count}"
            if self.session.stop_after_ticks is not None:
                stop_mode += (
                    f" {self.session.stop_after_ticks / TICKS_PER_BEAT:g}"
                )
            if self.session.start_gesture_count is not None:
                start_mode += f" {self.session.start_gesture_count}"
            if self.session.stop_gesture_count is not None:
                stop_mode += f" {self.session.stop_gesture_count}"
            if self.session.stop_gesture_cycle:
                stop_mode += " CYCLE"
            return (
                f"Start {start_mode}; stop {stop_mode}"
            )
        if intent.kind is GuiIntentKind.MIDI_OUTPUT:
            if isinstance(intent.value, str):
                target, mode = parse_midi_output_command(intent.value)
            elif isinstance(intent.value, MidiOutputCommand):
                target, mode = intent.value
            else:
                raise RuntimeError("validated MIDI output intent has no command")
            return f"MIDI {target} {mode}"
        if intent.kind is GuiIntentKind.MIDI_CONFIG:
            return "MIDI configuration updated"
        if intent.kind is GuiIntentKind.BPM_CHANGE:
            if self._tempo_transition is not None:
                return (
                    f"Tempo transitioning to {self._tempo_transition.target_bpm:g} BPM"
                )
            return f"Tempo set to {self.session.bpm:g} BPM"
        if intent.kind is GuiIntentKind.RESET:
            return "Musical position hard reset" if intent.value is True else "Musical position reset"
        if intent.kind is GuiIntentKind.RESET_CONFIG:
            if self.session.reset_mode is ResetMode.BEAT:
                return (
                    "Automatic reset every "
                    f"{self.session.reset_interval_beats:g} beats"
                )
            if self.session.reset_mode is ResetMode.LOOP:
                return "Automatic reset at reference loop wraps"
            return "Automatic reset off"
        if intent.kind is GuiIntentKind.LOOP_LENGTH:
            length = self.session.tapes[
                self._channel_index(intent.channel_id)
            ].length_ticks
            return f"Loop length set to {length} ticks"
        if intent.kind in (GuiIntentKind.TRIM_TAPE, GuiIntentKind.EXTEND_TAPE):
            channel = self._channel_index(intent.channel_id)
            tape = self.session.tapes[channel]
            command = _parse_extent_intent(intent.kind, intent.value)
            if isinstance(command, ContentTrimCommand):
                return f"Loop trimmed to {tape.length_ticks} ticks"
            if command.operation == "extend":
                if command.absolute:
                    return f"Loop length set to {tape.length_ticks} ticks"
                return f"Loop extended to {tape.length_ticks} ticks"
            if command.absolute and command.unit != "duration":
                unit = "note" if command.unit == "note" else "gesture"
                if command.quantity != 1:
                    unit += "s"
                return (
                    f"Loop retains up to {command.quantity} {unit}; "
                    f"length is {tape.length_ticks} ticks"
                )
            if command.absolute:
                return f"Loop length set to {tape.length_ticks} ticks"
            return f"Loop trimmed to {tape.length_ticks} ticks"
        if intent.kind is GuiIntentKind.COPY_LOOP:
            source_channel = intent.value
            if not isinstance(source_channel, int) or isinstance(source_channel, bool):
                raise RuntimeError("validated copy intent has no source channel")
            source = source_channel + 1
            return f"Copied loop {source} to {intent.channel_id}"
        if intent.kind is GuiIntentKind.PHASE_SHIFT:
            displacement_ticks = intent.value
            if not isinstance(displacement_ticks, int) or isinstance(
                displacement_ticks, bool
            ):
                raise RuntimeError("validated phase intent has no displacement")
            direction = "advanced" if displacement_ticks > 0 else "retarded"
            return f"Phase {direction} by {abs(displacement_ticks)} ticks"
        if intent.kind is GuiIntentKind.PHASE_NAVIGATE:
            channel = self._channel_index(intent.channel_id)
            suffix = " (wrapped)" if self._phase_wrap_request_id == intent.request_id else ""
            return f"Phase set to {self.session.phase_offset_tick(channel)} ticks{suffix}"
        if intent.kind is GuiIntentKind.OVERWRITE:
            return "Overwrite enabled" if intent.value else "Overwrite disabled"
        if intent.kind is GuiIntentKind.CLEAR_TAPE:
            return f"Cleared {intent.channel_id}"
        if intent.kind is GuiIntentKind.UNDO:
            return f"Undo requested for {intent.channel_id}"
        if intent.kind is GuiIntentKind.PLUGIN_ACTION:
            return "Plugin action applied"
        if intent.kind is GuiIntentKind.PLUGIN_ADD:
            return f"Plugin {self.plugin_host.order[0]} loaded"
        if intent.kind is GuiIntentKind.PLUGIN_REMOVE:
            return "Plugin removed"
        if intent.kind is GuiIntentKind.PLUGIN_PROFILE_LOAD:
            return f"Loaded performance profile {intent.value}"
        if intent.kind is GuiIntentKind.PLUGIN_PROFILE_SAVE:
            return f"Saved performance profile {intent.value}"
        if intent.kind is GuiIntentKind.PLUGIN_STATUS:
            return " | ".join(
                f"{descriptor.plugin_id}: {state.value}"
                + (f" ({fault})" if fault else "")
                for descriptor, state, fault in self.plugin_host.statuses()
            ) or "No plugins loaded"
        if intent.kind is GuiIntentKind.PROGRAM:
            value = intent.value
            if not isinstance(value, int) or isinstance(value, bool):
                raise RuntimeError("validated program intent has no program value")
            return f"Program {value:03d} sent"
        if intent.kind is GuiIntentKind.BANK_PROGRAM:
            value = intent.value
            if (
                not isinstance(value, int)
                or isinstance(value, bool)
                or intent.bank_msb is None
            ):
                raise RuntimeError("validated bank/program intent has incomplete values")
            return f"Bank {intent.bank_msb:03d}, program {value:03d} sent"
        if intent.kind is GuiIntentKind.MUTE:
            return "All channels muted" if intent.value else "All channels unmuted"
        if intent.kind is GuiIntentKind.COALESCE:
            return "Coalesce on" if intent.value else "Coalesce off"
        if intent.kind is GuiIntentKind.TRANSPOSE_CANCEL:
            return "Transpose selection cancelled"
        if intent.kind is GuiIntentKind.TRANSPOSE:
            command = (
                intent.value
                if isinstance(intent.value, TransposeCommand)
                else parse_transpose_command(str(intent.value))
            )
            if command.offset is None:
                return (
                    f"Transpose {command.direction}: play a note (Esc cancels)"
                )
            offset = self.session.transpose_offset(
                self._channel_index(intent.channel_id)
            )
            return f"{intent.channel_id} transpose {offset:+d}"
        return "Host shutdown requested"

    def _channel_index(self, channel_id: str | None) -> int:
        if channel_id not in _CHANNEL_IDS[:self.session.channel_count]:
            raise ValueError(f"unknown channel ID: {channel_id!r}")
        return _CHANNEL_IDS.index(channel_id)

    @staticmethod
    def _validate_intent(intent: GuiIntent) -> None:
        if not isinstance(intent.kind, GuiIntentKind):
            raise TypeError("kind must be a GuiIntentKind")
        if intent.kind is GuiIntentKind.SKIP_CHANNEL and intent.value is not None:
            raise TypeError("SKIP_CHANNEL does not accept a channel number")
        if intent.kind is GuiIntentKind.PLUGIN_ACTION and (
            not intent.channel_id or not isinstance(intent.value, str)
        ):
            raise TypeError("PLUGIN_ACTION requires a plugin ID and action ID")
        if intent.kind is GuiIntentKind.TUNE and intent.value is not None:
            if (
                isinstance(intent.value, bool)
                or not isinstance(intent.value, int)
                or intent.value not in (12, 24, 36, 48, 60)
            ):
                raise ValueError("TUNE requires a pitch from C0 through C4")
        if intent.kind in (
            GuiIntentKind.SELECT_CHANNEL,
            GuiIntentKind.OVERWRITE,
            GuiIntentKind.CLEAR_TAPE,
            GuiIntentKind.UNDO,
            GuiIntentKind.PROGRAM,
            GuiIntentKind.BANK_PROGRAM,
            GuiIntentKind.LOOP_LENGTH,
            GuiIntentKind.TRIM_TAPE,
            GuiIntentKind.EXTEND_TAPE,
            GuiIntentKind.PHASE_SHIFT,
            GuiIntentKind.PHASE_NAVIGATE,
            GuiIntentKind.COPY_LOOP,
        ) and intent.channel_id is None:
            raise ValueError(f"{intent.kind.name} requires a channel ID")
        if intent.kind in (
            GuiIntentKind.TRANSPORT,
            GuiIntentKind.RECORDING_ARM,
            GuiIntentKind.OVERWRITE,
        ) and not isinstance(intent.value, bool):
            raise TypeError(f"{intent.kind.name} requires a bool value")
        if intent.kind is GuiIntentKind.RESET and intent.value is not None and not isinstance(intent.value, bool):
            raise TypeError("RESET requires a bool or no value")
        if intent.kind is GuiIntentKind.RECORDING_SYNC and not isinstance(
            intent.value, (str, RecordingSyncCommand)
        ):
            raise TypeError("RECORDING_SYNC requires text or a parsed command")
        if intent.kind is GuiIntentKind.RESET_CONFIG and not isinstance(
            intent.value, (str, ResetCommand)
        ):
            raise TypeError("RESET_CONFIG requires text or a parsed command")
        if intent.kind is GuiIntentKind.MIDI_OUTPUT and not isinstance(
            intent.value, (str, MidiOutputCommand)
        ):
            raise TypeError("MIDI_OUTPUT requires text or parsed values")
        if intent.kind is GuiIntentKind.MIDI_OUTPUT and isinstance(
            intent.value, MidiOutputCommand
        ):
            target, mode = intent.value
            if target not in ("transport", "clock"):
                raise ValueError("MIDI_OUTPUT target must be transport or clock")
            if mode not in ("off", "on", "auto"):
                raise ValueError("MIDI_OUTPUT mode must be off, on, or auto")
        if intent.kind is GuiIntentKind.MIDI_CONFIG and not isinstance(
            intent.value, (str, MidiConfigCommand)
        ):
            raise TypeError("MIDI_CONFIG requires text or a parsed command")
        if intent.kind is GuiIntentKind.MIDI_CONFIG and isinstance(
            intent.value, MidiConfigCommand
        ):
            target, channel, value = intent.value
            if not isinstance(value, str):
                raise TypeError("MIDI_CONFIG value must be text")
            if target == "label":
                if channel is not None:
                    raise ValueError("MIDI label does not accept a channel")
                if len(value) > 8:
                    raise ValueError("MIDI label must be at most 8 characters")
            elif target in ("in", "out"):
                if (
                    isinstance(channel, bool)
                    or not isinstance(channel, int)
                    or not 1 <= channel <= 16
                ):
                    raise ValueError("MIDI channel must be between 1 and 16")
                if not value.strip():
                    raise ValueError("MIDI device name must not be empty")
            else:
                raise ValueError("MIDI_CONFIG target must be in, out, or label")
        if intent.kind is GuiIntentKind.BPM_CHANGE and not isinstance(
            intent.value, (str, float, BpmTransitionCommand)
        ):
            raise TypeError("BPM_CHANGE requires text or a parsed value")
        if intent.kind is GuiIntentKind.LOOP_LENGTH and not (
            isinstance(intent.value, str)
            or (
                isinstance(intent.value, int)
                and not isinstance(intent.value, bool)
            )
        ):
            raise TypeError("LOOP_LENGTH requires text or a parsed value")
        if intent.kind in (
            GuiIntentKind.TRIM_TAPE,
            GuiIntentKind.EXTEND_TAPE,
        ) and not (
            isinstance(intent.value, str)
            or isinstance(intent.value, TapeExtentCommand)
            or isinstance(intent.value, ContentTrimCommand)
            or (
                isinstance(intent.value, int)
                and not isinstance(intent.value, bool)
            )
        ):
            raise TypeError(f"{intent.kind.name} requires text or a parsed command")
        if intent.kind is GuiIntentKind.PHASE_SHIFT and (
            isinstance(intent.value, bool) or not isinstance(intent.value, int)
        ):
            raise TypeError("PHASE_SHIFT requires a signed tick count")
        if intent.kind is GuiIntentKind.PHASE_NAVIGATE and not isinstance(
            intent.value, (str, PhaseNavigationCommand)
        ):
            raise TypeError("PHASE_NAVIGATE requires text or a parsed command")
        if intent.kind is GuiIntentKind.COPY_LOOP and (
            isinstance(intent.value, bool)
            or not isinstance(intent.value, int)
            or not 0 <= intent.value < len(_CHANNEL_IDS)
        ):
            raise ValueError("COPY_LOOP requires a source channel index")
        if intent.kind in (GuiIntentKind.PROGRAM, GuiIntentKind.BANK_PROGRAM):
            if isinstance(intent.value, bool) or not isinstance(intent.value, int):
                raise TypeError(f"{intent.kind.name} requires an integer value")
            if not 0 <= intent.value <= 127:
                raise ValueError(f"{intent.kind.name} value must be between 0 and 127")
        if intent.kind is GuiIntentKind.BANK_PROGRAM:
            if isinstance(intent.bank_msb, bool) or not isinstance(
                intent.bank_msb, int
            ):
                raise TypeError("BANK_PROGRAM requires an integer bank_msb")
            if not 0 <= intent.bank_msb <= 127:
                raise ValueError("bank_msb must be between 0 and 127")


__all__ = [
    "FourChannelGuiRuntime",
    "GuiChannelSnapshot",
    "GuiCommandQueueFull",
    "GuiHostUnavailable",
    "GuiIntent",
    "GuiIntentKind",
    "GuiNotification",
    "GuiSnapshot",
    "GuiTransportSnapshot",
]
