"""Optional Pygame front end for the looper host runtime."""

from __future__ import annotations

import argparse
import logging
import re
import shlex
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from fractions import Fraction
from math import ceil, floor, isfinite
from typing import Any, Literal, cast

import mido

from midi_output import CollectingMidiSink, MidoOutputPortSink

from .four_channel_session import (
    CHANNEL_COUNT,
    MAX_BPM,
    TICKS_PER_BEAT,
    FourChannelSession,
    MidiRoute,
)
from .recording_commands import (
    MIDI_CONFIG_TARGETS,
    MIDI_LABEL_CLEAR,
    MIDI_OUTPUT_MODES,
    MUTE_TARGETS,
    COALESCE_TARGETS,
    RECORDING_CYCLE_KEYWORDS,
    RECORDING_START_MODES,
    RECORDING_STOP_MODES,
    RESET_MODES,
    MidiConfigCommand,
    MidiOutputCommand,
    parse_bpm_command,
    parse_extend_command,
    parse_length_command,
    parse_trim_command,
    parse_phase_navigation_command,
    parse_copy_command,
    parse_session_command,
    parse_midi_output_command,
    parse_midi_config_command,
    parse_recording_sync_command,
    parse_reset_command,
    parse_mute_command,
    parse_coalesce_command,
    parse_transpose_command,
    resolve_keyword,
)
from .midi_config import MidiConfig, UnassignedMidiSink, config_path, load_config
from .plugin_profile import default_profile_path
from .gui_runtime import (
    FourChannelGuiRuntime,
    GuiChannelSnapshot,
    GuiCommandQueueFull,
    GuiHostUnavailable,
    GuiIntentKind,
    GuiIntentValue,
    GuiNotification,
    GuiSnapshot,
    occurrence_end_tick,
)
from .keyboard_composition import (
    CompositionFeedback,
    KeyboardCommand,
    KeyboardComposer,
    Keycap,
)

WINDOW_SIZE = (1024, 600)
VISIBLE_BEATS = 16.0
PLAYHEAD_POSITION = 0.35
FRAME_RATE = 15
BACKGROUND = (11, 15, 20)
PANEL = (18, 26, 33)
GRID = (32, 48, 60)
PRIMARY = (230, 238, 244)
SECONDARY = (140, 161, 178)
PLAY = (94, 201, 125)
PLAYHEAD = (246, 248, 250)
LOOP_BOUNDARY = (224, 108, 117)
PHASE_ORIGIN = (255, 196, 86)
PLUGIN_ACCENT = (163, 120, 196)
PLUGIN_AVAILABLE = (41, 32, 54)
PLUGIN_ACTIVE = (76, 43, 112)
PLUGIN_DISABLED = (36, 43, 52)
CHANNEL_COLORS = (
    (109, 182, 230),
    (212, 161, 94),
    (143, 193, 126),
    (183, 154, 227),
)
NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
_PROGRAM_COMMAND = re.compile(r"[pP](\d{3})(?::(\d{3}))?\Z")
_COMMAND_HISTORY_LIMIT = 50
_SKIP_KEYWORDS = ("none",)
_VERTICAL_SCALE_MODES = ("fixed", "auto")
VerticalScaleMode = Literal["fixed", "auto"]
_GUI_COMMAND_KEYWORDS = (
    "reset",
    "length",
    "trim",
    "extend",
    "forward",
    "rewind",
    "position",
    "record",
    "copy",
    "start",
    "stop",
    "reference",
    "transport",
    "clock",
    "bpm",
    "tempo",
    "midi",
    "mute",
    "display",
    "coalesce",
    "skip",
    "scale",
    "plugin",
    "tune",
    "undo",
    "session",
    "channels",
)
_RECORDING_MODE_LABELS = {
    "IMMEDIATE": "NOW",
    "NEXT_BEAT": "BEAT",
    "AFTER_DURATION": "AFTER",
    "NEXT_GESTURE": "GESTURE",
    "NEXT_REFERENCE_LOOP_START": "LOOP",
    "MIDI_TRANSPORT": "TRANSPORT",
}
logger = logging.getLogger(__name__)


class GuiCommandError(ValueError):
    """A local command failed syntax or range validation."""


@dataclass(frozen=True, slots=True)
class ParsedProgramCommand:
    bank_msb: int | None
    program: int


class LocalGuiIntentKind(Enum):
    VERTICAL_SCALE = auto()
    TIME_DISPLAY = auto()


@dataclass(frozen=True, slots=True)
class ParsedGuiCommand:
    kind: GuiIntentKind | LocalGuiIntentKind
    channel_id: str | None = None
    value: GuiIntentValue = None
    bank_msb: int | None = None


class CommandHistory:
    def __init__(self) -> None:
        self._commands: list[str] = []
        self._pending: dict[int, str] = {}
        self._position: int | None = None
        self._draft = ""

    @property
    def commands(self) -> tuple[str, ...]:
        return tuple(self._commands)

    def reset_navigation(self) -> None:
        self._position = None
        self._draft = ""

    def add(self, command: str) -> None:
        if not command.strip():
            return
        if self._commands and self._commands[-1] == command:
            return
        self._commands.append(command)
        if len(self._commands) > _COMMAND_HISTORY_LIMIT:
            del self._commands[0]

    def submitted(self, request_id: int, command: str) -> None:
        self._pending[request_id] = command

    def applied(self, request_id: int | None) -> None:
        if request_id is not None:
            command = self._pending.pop(request_id, None)
            if command is not None:
                self.add(command)

    def rejected(self, request_id: int | None) -> None:
        if request_id is not None:
            self._pending.pop(request_id, None)

    def previous(self, current_text: str) -> str:
        if not self._commands:
            return current_text
        if self._position is None:
            self._draft = current_text
            self._position = len(self._commands)
        self._position = max(0, self._position - 1)
        return self._commands[self._position]

    def next(self, current_text: str) -> str:
        if self._position is None:
            return current_text
        if self._position < len(self._commands) - 1:
            self._position += 1
            return self._commands[self._position]
        self._position = None
        return self._draft


class CommandCompletion:
    def __init__(self) -> None:
        self._base: str | None = None
        self._candidates: list[str] = []
        self._index = -1
        self.preview: str | None = None

    def cancel(self) -> None:
        self._base = None
        self._candidates = []
        self._index = -1
        self.preview = None

    def accept(self) -> str | None:
        preview = self.preview
        self.cancel()
        return preview

    def complete(self, text: str) -> tuple[str | None, str | None]:
        if self._base != text:
            self.cancel()
            self._base = text
            self._candidates, error = self._find_candidates(text)
            if error:
                self.cancel()
                return None, error
        if not self._candidates:
            return None, None
        self._index = (self._index + 1) % len(self._candidates)
        self.preview = self._candidates[self._index]
        return self.preview, None

    @staticmethod
    def _find_candidates(text: str) -> tuple[list[str], str | None]:
        if not text.strip():
            return [], None

        tuning = re.fullmatch(
            r"(\s*(?:tune|tun|tu))(?:\s+c[0-4]?)?\s*", text, re.IGNORECASE
        )
        if tuning:
            return [f"{tuning.group(1)} C{octave}" for octave in range(5)], None

        device = re.fullmatch(r"(\s*(\S+)\s+(\S+)\s+(\d+))(?:\s+.*)?", text)
        if device:
            channel = device.group(4).lstrip("0")
            try:
                command = resolve_keyword(device.group(2).lower(), _GUI_COMMAND_KEYWORDS)
                target = resolve_keyword(device.group(3).lower(), MIDI_CONFIG_TARGETS)
            except ValueError:
                command, target = "", ""
            if (
                command == "midi"
                and target in ("in", "out")
                and channel.isascii()
                and 0 < len(channel) <= 2
                and int(channel) <= 16
            ):
                try:
                    names = _get_port_names(
                        "get_input_names" if target == "in" else "get_output_names"
                    )
                except Exception as error:
                    return [], f"MIDI discovery failed: {error}"
                if not names:
                    return [], f"No MIDI {target} devices available"
                return [f"{device.group(1)} {name}" for name in names], None

        match = re.search(r"\S+$", text)
        prefix = text[:match.start()] if match else text
        token = match.group().lower() if match else ""
        context = prefix.split()
        if not context:
            keywords = (*_GUI_COMMAND_KEYWORDS, "quit")
        else:
            try:
                command = resolve_keyword(context[0].lower(), _GUI_COMMAND_KEYWORDS)
                if len(context) == 1:
                    keywords = {
                        "plugin": ("status", "profile"),
                        "midi": MIDI_CONFIG_TARGETS,
                        "reset": (*RESET_MODES, "hard"),
                        "start": RECORDING_START_MODES,
                        "stop": RECORDING_STOP_MODES,
                        "transport": MIDI_OUTPUT_MODES,
                        "clock": MIDI_OUTPUT_MODES,
                        "mute": MUTE_TARGETS,
                        "coalesce": COALESCE_TARGETS,
                        "skip": _SKIP_KEYWORDS,
                        "scale": ("vertical",),
                        "display": ("beats", "seconds"),
                        "record": ("erase", "punch", "overdub"),
                        "session": ("save", "load"),
                        "channels": ("2", "4"),
                    }.get(command, ())
                elif len(context) == 2 and command == "plugin":
                    subcommand = resolve_keyword(context[1].lower(), ("status", "profile"))
                    keywords = ("load", "save") if subcommand == "profile" else ()
                elif len(context) == 2 and command == "midi":
                    target = resolve_keyword(context[1].lower(), MIDI_CONFIG_TARGETS)
                    keywords = (MIDI_LABEL_CLEAR,) if target == "label" else ()
                elif len(context) == 2 and command == "scale":
                    resolve_keyword(context[1].lower(), ("vertical",))
                    keywords = _VERTICAL_SCALE_MODES
                elif len(context) == 2 and command == "record":
                    target = resolve_keyword(context[1].lower(), ("erase", "punch", "overdub"))
                    keywords = ("note", "gesture") if target == "erase" else ()
                elif len(context) == 2 and command in ("forward", "rewind", "position"):
                    keywords = ("immediate",)
                elif command == "stop" and len(context) in (2, 3):
                    mode = resolve_keyword(context[1].lower(), RECORDING_STOP_MODES)
                    count_valid = (
                        len(context) == 2
                        or (
                            context[2].isascii()
                            and context[2].isdigit()
                            and bool(context[2].lstrip("0"))
                        )
                    )
                    keywords = (
                        RECORDING_CYCLE_KEYWORDS if mode == "gesture" and count_valid else ()
                    )
                else:
                    keywords = ()
            except ValueError:
                keywords = ()
        return [
            f"{prefix}{keyword}" for keyword in keywords if keyword.startswith(token)
        ], None


def parse_program_command(command: str) -> ParsedProgramCommand:
    match = _PROGRAM_COMMAND.fullmatch(command.strip())
    if match is None:
        raise GuiCommandError("Invalid command; use pNNN or pNNN:NNN")
    values = tuple(int(value) for value in match.groups() if value is not None)
    if any(value > 127 for value in values):
        raise GuiCommandError("Bank and program must be between 000 and 127")
    if len(values) == 1:
        return ParsedProgramCommand(None, values[0])
    return ParsedProgramCommand(values[0], values[1])


def _is_quit_command(command: str) -> bool:
    return command.strip().lower() in ("q", "quit")


def _tuning_pitch(command: str) -> int | None:
    match = re.fullmatch(r"\s*(?:tune|tun|tu)\s+c([0-4])\s*", command, re.IGNORECASE)
    return (int(match.group(1)) + 1) * 12 if match else None


def parse_gui_command(
    command: str,
    *,
    selected_channel_id: str,
) -> ParsedGuiCommand:
    command_stripped = command.strip()
    is_transpose_command = command_stripped and command_stripped[0] in "+-"

    command_parts = command_stripped.lower().split(maxsplit=1)
    command_word = command_parts[0] if command_parts else ""
    if command_word and not is_transpose_command:
        command_word = (
            "position"
            if command_word == "p"
            else resolve_keyword(command_word, _GUI_COMMAND_KEYWORDS)
        )

    if command_word == "plugin":
        try:
            parts = shlex.split(command_stripped)
        except ValueError as error:
            raise GuiCommandError(f"Invalid plugin command: {error}") from error
        try:
            subcommand = (
                resolve_keyword(parts[1].lower(), ("status", "profile"))
                if len(parts) >= 2
                else ""
            )
            if subcommand == "status" and len(parts) == 2:
                return ParsedGuiCommand(GuiIntentKind.PLUGIN_STATUS)
            if subcommand == "profile" and len(parts) == 4:
                operation = resolve_keyword(parts[2].lower(), ("load", "save"))
                kind = (
                    GuiIntentKind.PLUGIN_PROFILE_LOAD
                    if operation == "load"
                    else GuiIntentKind.PLUGIN_PROFILE_SAVE
                )
                return ParsedGuiCommand(kind, value=parts[3])
        except ValueError as error:
            raise GuiCommandError(f"Invalid plugin command: {error}") from error
        raise GuiCommandError(
            "use 'plugin status', 'plugin profile load PATH', "
            "or 'plugin profile save PATH'"
        )

    if command_word == "session":
        parsed = parse_session_command(command_stripped)
        kind = GuiIntentKind.SESSION_SAVE if parsed.operation == "save" else GuiIntentKind.SESSION_LOAD
        return ParsedGuiCommand(kind, value=parsed)
    if command_word == "channels":
        parts = command_stripped.lower().split()
        if len(parts) != 2 or parts[1] not in ("2", "4"):
            raise GuiCommandError("use 'channels 2' or 'channels 4'")
        return ParsedGuiCommand(GuiIntentKind.CHANNEL_MODE, value=int(parts[1]))

    if command_word == "reset":
        reset_parts = command_stripped.lower().split()
        if len(reset_parts) == 1:
            return ParsedGuiCommand(GuiIntentKind.RESET)
        if len(reset_parts) == 2 and resolve_keyword(
            reset_parts[1], (*RESET_MODES, "hard")
        ) == "hard":
            return ParsedGuiCommand(GuiIntentKind.RESET, value=True)
        return ParsedGuiCommand(
            GuiIntentKind.RESET_CONFIG,
            value=parse_reset_command(command),
        )
    if command_word == "length":
        return ParsedGuiCommand(
            GuiIntentKind.LOOP_LENGTH,
            selected_channel_id,
            parse_length_command(command),
        )
    if command_word == "undo":
        if len(command_parts) != 1:
            raise GuiCommandError("use 'undo' with no arguments")
        return ParsedGuiCommand(GuiIntentKind.UNDO, selected_channel_id)
    if command_word == "trim":
        return ParsedGuiCommand(
            GuiIntentKind.TRIM_TAPE,
            selected_channel_id,
            parse_trim_command(command),
        )
    if command_word == "extend":
        return ParsedGuiCommand(
            GuiIntentKind.EXTEND_TAPE,
            selected_channel_id,
            parse_extend_command(command),
        )
    if command_word in ("forward", "rewind", "position"):
        return ParsedGuiCommand(
            GuiIntentKind.PHASE_NAVIGATE,
            selected_channel_id,
            parse_phase_navigation_command(command),
        )
    if command_word == "copy":
        return ParsedGuiCommand(
            GuiIntentKind.COPY_LOOP,
            selected_channel_id,
            parse_copy_command(command),
        )
    if command_word == "record":
        parts = command_stripped.lower().split()
        if len(parts) == 2:
            target = resolve_keyword(parts[1], ("erase", "punch", "overdub"))
            if target in ("punch", "overdub"):
                return ParsedGuiCommand(
                    GuiIntentKind.RECORD_MODE, selected_channel_id, target
                )
        elif len(parts) == 3:
            resolve_keyword(parts[1], ("erase",))
            unit = resolve_keyword(parts[2], ("note", "gesture"))
            return ParsedGuiCommand(
                GuiIntentKind.RECORD_MODE, selected_channel_id, f"erase {unit}"
            )
        raise GuiCommandError("use 'record erase note', 'record erase gesture', 'record punch', or 'record overdub'")
    if command_word == "reference":
        if len(command_parts) != 1:
            raise GuiCommandError("use 'reference' with no arguments")
        return ParsedGuiCommand(
            GuiIntentKind.RECORDING_SYNC,
            selected_channel_id,
            "reference",
        )
    if command_word in ("start", "stop"):
        return ParsedGuiCommand(
            GuiIntentKind.RECORDING_SYNC,
            value=parse_recording_sync_command(command),
        )
    if command_word in ("transport", "clock"):
        target, mode = parse_midi_output_command(command)
        return ParsedGuiCommand(
            GuiIntentKind.MIDI_OUTPUT,
            value=MidiOutputCommand(target, mode),
        )
    if command_word in ("bpm", "tempo"):
        return ParsedGuiCommand(
            GuiIntentKind.BPM_CHANGE,
            value=parse_bpm_command(command),
        )
    if command_word == "midi":
        target, channel, value = parse_midi_config_command(command)
        return ParsedGuiCommand(
            GuiIntentKind.MIDI_CONFIG,
            selected_channel_id,
            MidiConfigCommand(target, channel, value),
        )
    if command_word == "mute":
        mute_cmd = parse_mute_command(command)
        return ParsedGuiCommand(
            GuiIntentKind.MUTE,
            value=mute_cmd.mute_all,
        )
    if command_word == "coalesce":
        return ParsedGuiCommand(
            GuiIntentKind.COALESCE,
            value=parse_coalesce_command(command),
        )
    if command_word == "skip":
        parts = command_stripped.lower().split()
        if len(parts) == 1:
            return ParsedGuiCommand(
                GuiIntentKind.SKIP_CHANNEL,
                selected_channel_id,
            )
        if len(parts) == 2:
            resolve_keyword(parts[1], _SKIP_KEYWORDS)
            return ParsedGuiCommand(GuiIntentKind.SKIP_CHANNEL)
        raise GuiCommandError("use 'skip' or 'skip none'")
    if command_word == "scale":
        parts = command_stripped.lower().split()
        if len(parts) != 3:
            raise GuiCommandError("use 'scale vertical fixed' or 'scale vertical auto'")
        resolve_keyword(parts[1], ("vertical",))
        return ParsedGuiCommand(
            LocalGuiIntentKind.VERTICAL_SCALE,
            value=resolve_keyword(parts[2], _VERTICAL_SCALE_MODES),
        )
    if command_word == "display":
        if len(command_parts) != 2:
            raise GuiCommandError("use 'display beats' or 'display seconds'")
        return ParsedGuiCommand(
            LocalGuiIntentKind.TIME_DISPLAY,
            value=resolve_keyword(command_parts[1].lower(), ("beats", "seconds")),
        )
    if command_word == "tune":
        raise GuiCommandError("use 'tune C0' through 'tune C4'")

    if is_transpose_command:
        transpose_cmd = parse_transpose_command(command_stripped)
        if transpose_cmd.direction is not None:
            raise GuiCommandError(
                "Press + or - to arm MIDI transposition, then play a note (Esc cancels)"
            )
        return ParsedGuiCommand(
            GuiIntentKind.TRANSPOSE,
            selected_channel_id,
            transpose_cmd,
        )

    raise GuiCommandError("Invalid command")


def parse_keyboard_command(
    command: str,
    *,
    selected_channel_id: str,
) -> KeyboardCommand:
    parsed = parse_gui_command(
        command,
        selected_channel_id=selected_channel_id,
    )
    if not isinstance(parsed.kind, GuiIntentKind):
        raise GuiCommandError("Command is not supported by the performance keyboard")
    return KeyboardCommand(
        parsed.kind,
        parsed.channel_id,
        parsed.value,
        parsed.bank_msb,
    )


def _is_complete_command(command: str, selected_channel_id: str) -> bool:
    if _is_quit_command(command):
        return True
    try:
        parse_gui_command(command, selected_channel_id=selected_channel_id)
    except (TypeError, ValueError):
        return False
    return True


def interpolated_position_beats(snapshot: GuiSnapshot, now_ns: int) -> float:
    transport = snapshot.transport
    position = transport.position_ticks / transport.ticks_per_beat
    if transport.playing:
        elapsed_ns = max(0, now_ns - transport.sampled_at_ns)
        position += elapsed_ns * transport.tempo_bpm / 60_000_000_000
    return position


def _note_name(pitch: int) -> str:
    return f"{NOTE_NAMES[pitch % 12]}{pitch // 12 - 1}"


def _format_beat_position(position_beats: float) -> str:
    subdivisions = floor(position_beats * 64 + 0.5)
    beats, fraction = divmod(subdivisions, 64)
    return f"{beats}:{fraction:02d}"


def _loop_label(position_beats: float, loop_beats: float) -> str:
    if loop_beats <= 0:
        return "--:-- ( --%)"
    phase = (position_beats % loop_beats) if loop_beats else 0.0
    percentage = min(99, max(0, int(phase / loop_beats * 100)))
    return f"{_format_beat_position(phase)} ({percentage:3d}%)"

def _format_phase_offset(ticks: int) -> str:
    beats, remainder = divmod(ticks, TICKS_PER_BEAT)
    if not remainder:
        return str(beats)
    fraction = Fraction(remainder, 4 * TICKS_PER_BEAT)
    return f"{beats}+{fraction}" if beats else str(fraction)


def _footer_lines(
    snapshot: GuiSnapshot,
    display_beats: float,
    command_mode: bool,
    command_text: str,
    status_text: str,
) -> tuple[str, str]:
    reference = snapshot.recording_reference_channel_id or "-"
    start_mode = _RECORDING_MODE_LABELS.get(
        snapshot.recording_start_mode, snapshot.recording_start_mode
    )
    stop_mode = _RECORDING_MODE_LABELS.get(
        snapshot.recording_stop_mode, snapshot.recording_stop_mode
    )
    if snapshot.recording_start_beat_count is not None:
        start_mode = f"{start_mode} {snapshot.recording_start_beat_count}"
    if snapshot.recording_stop_after_ticks is not None:
        stop_mode = (
            f"{stop_mode} "
            f"{snapshot.recording_stop_after_ticks / TICKS_PER_BEAT:g}"
        )
    if snapshot.recording_start_gesture_count is not None:
        start_mode = f"{start_mode} {snapshot.recording_start_gesture_count}"
    if snapshot.recording_stop_gesture_count is not None:
        stop_mode = f"{stop_mode} {snapshot.recording_stop_gesture_count}"
    if snapshot.recording_stop_gesture_cycle:
        stop_mode = f"{stop_mode} CYCLE"
    configuration = (
        f"BEAT {_format_beat_position(display_beats)} | REC {snapshot.recording_state} | "
        f"START {start_mode} | STOP {stop_mode} | REF {reference} | "
        f"RESET {_reset_mode_label(snapshot)} | "
        f"MIDI TRN {snapshot.midi_transport_mode}/"
        f"{'PENDING' if snapshot.midi_transport_start_pending else 'ON' if snapshot.midi_transport_active else 'OFF'} | "
        f"CLK {snapshot.midi_clock_mode}/"
        f"{'ON' if snapshot.midi_clock_active else 'OFF'}"
    )
    if command_mode:
        channel_number = next(
            index + 1
            for index, channel in enumerate(snapshot.channels)
            if channel.channel_id == snapshot.selected_channel_id
        )
        status = f"CHAN {channel_number}> {command_text}"
    else:
        status = status_text
    return configuration, status


def _reset_mode_label(snapshot: GuiSnapshot) -> str:
    if snapshot.reset_mode == "BEAT":
        if snapshot.reset_interval_beats is None:
            return "BEAT"
        return f"BEAT {snapshot.reset_interval_beats:g}"
    return snapshot.reset_mode


def _nonnegative_index(value: str) -> int:
    try:
        result = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a nonnegative integer") from error
    if result < 0:
        raise argparse.ArgumentTypeError("must be a nonnegative integer")
    return result


def _positive_bpm(value: str) -> float:
    try:
        result = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a number") from error
    if not isfinite(result) or result <= 0:
        raise argparse.ArgumentTypeError("must be a finite number greater than zero")
    if result > MAX_BPM:
        raise argparse.ArgumentTypeError(f"must not exceed {MAX_BPM} BPM")
    return result


def _midi_channel(value: str) -> int:
    try:
        result = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an integer from 0 to 15") from error
    if not 0 <= result <= 15:
        raise argparse.ArgumentTypeError("must be an integer from 0 to 15")
    return result


def _loop_length_ticks(value: str) -> int:
    try:
        beats = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "must be a positive whole number of beats"
        ) from error
    if beats <= 0:
        raise argparse.ArgumentTypeError("must be a positive whole number of beats")
    return beats * TICKS_PER_BEAT


def _route_spec(values: Sequence[str]) -> tuple[int, int, int, str]:
    channel_text, port_text, midi_channel_text, label = values
    try:
        channel = int(channel_text)
        port_index = int(port_text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "loop channel and output index must be integers"
        ) from error
    if not 1 <= channel <= CHANNEL_COUNT:
        raise argparse.ArgumentTypeError("loop channel must be between 1 and 4")
    if port_index < 0:
        raise argparse.ArgumentTypeError("output index must be nonnegative")
    midi_channel = _midi_channel(midi_channel_text)
    if not label or len(label) > 8:
        raise argparse.ArgumentTypeError("label must be between 1 and 8 characters")
    return channel, port_index, midi_channel, label


class _MidiOutAction(argparse.Action):
    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: str | Sequence[Any] | None,
        option_string: str | None = None,
    ) -> None:
        if values is None or isinstance(values, str):
            parser.error(f"{option_string}: expected four route values")
        try:
            route = _route_spec([str(value) for value in values])
        except argparse.ArgumentTypeError as error:
            parser.error(f"{option_string}: {error}")
        routes = getattr(namespace, self.dest, None)
        if routes is None:
            routes = []
        elif any(existing[0] == route[0] for existing in routes):
            parser.error("--midi-out may specify each loop channel only once")
        routes.append(route)
        setattr(namespace, self.dest, routes)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Two- or four-channel MIDI tape looper with a Pygame interface."
    )
    parser.add_argument("--channels", type=int, choices=(2, 4), help="session channel count")
    parser.add_argument("--list-midi", action="store_true", help="list indexed MIDO ports")
    parser.add_argument("--midi-in", type=_nonnegative_index, help="MIDI input port index")
    parser.add_argument(
        "--midi-out",
        nargs=4,
        action=_MidiOutAction,
        metavar=("CHANNEL", "INDEX", "MIDI_CHANNEL", "LABEL"),
        help="route loop channel 1-4 to an output index, MIDI channel 0-15, and label",
    )
    parser.add_argument(
        "--length",
        nargs="+",
        type=_loop_length_ticks,
        default=None,
        metavar="BEATS",
        help="initial loop lengths in beats (default: define while recording)",
    )
    parser.add_argument(
        "--bpm", type=_positive_bpm, default=10.0,
        help=f"tempo in BPM (greater than 0 and at most {MAX_BPM})",
    )
    parser.add_argument(
        "--fps",
        type=positive_int,
        default=FRAME_RATE,
        help="maximum render frame rate (default: 15)",
    )
    return parser


def _get_port_names(factory_name: str) -> list[str]:
    factory = getattr(mido, factory_name, None)
    if not callable(factory):
        raise RuntimeError(f"Mido does not provide {factory_name}")
    return cast(Callable[[], list[str]], factory)()


def list_midi_ports() -> bool:
    succeeded = True
    for label, factory_name in (
        ("MIDI input ports", "get_input_names"),
        ("MIDI output ports", "get_output_names"),
    ):
        print(f"{label}:")
        try:
            names = _get_port_names(factory_name)
        except Exception:
            logger.exception("could not enumerate %s", label.lower())
            succeeded = False
            continue
        if not names:
            print("  (none)")
        for index, name in enumerate(names):
            print(f"  {index}: {name}")
    return succeeded


def _open_outputs(
    args: argparse.Namespace,
    output_sinks: list[MidoOutputPortSink],
) -> tuple[MidiRoute, MidiRoute, MidiRoute, MidiRoute]:
    names = _get_port_names("get_output_names")
    sinks_by_index: dict[int, MidoOutputPortSink] = {}
    routes: list[MidiRoute] = [
        MidiRoute("NO OUT", 0, CollectingMidiSink()) for _ in range(CHANNEL_COUNT)
    ]
    for channel, index, midi_channel, label in args.midi_out or []:
        if index >= len(names):
            raise ValueError(
                f"MIDI output index {index} is unavailable; "
                f"current output count is {len(names)}"
            )
        sink = sinks_by_index.get(index)
        if sink is None:
            sink = MidoOutputPortSink(names[index])
            sinks_by_index[index] = sink
            output_sinks.append(sink)
        routes[channel - 1] = MidiRoute(label, midi_channel, sink, index)
    return routes[0], routes[1], routes[2], routes[3]


def _draw_text(surface, text, font, color, position) -> None:
    surface.blit(font.render(text, True, color), position)


def _pitch_to_y(
    pitch: int, timeline, pitch_range: tuple[int, int] = (6, 66), margin: int = 8
) -> int:
    low, high = pitch_range
    if high == low:
        pitch_fraction = 0.5 if pitch == low else float(pitch > high)
    else:
        pitch_fraction = min(1.0, max(0.0, (pitch - low) / (high - low)))
    return timeline.bottom - margin - round(
        pitch_fraction * (timeline.height - 2 * margin)
    )


def _beat_to_x(beat: float, view_start: float, timeline) -> int:
    pixels_per_beat = timeline.width / VISIBLE_BEATS
    return timeline.x + round((beat - view_start) * pixels_per_beat)


def _draw_note_lane(
    pygame,
    surface,
    channel: GuiChannelSnapshot,
    color: tuple[int, int, int],
    timeline,
    display_beats: float,
    recent_occurrences: set[tuple[str, int, int]],
    note_font,
    vertical_scale: VerticalScaleMode = "auto",
) -> None:
    loop_beats = channel.loop_length_ticks / TICKS_PER_BEAT
    phase_beats = channel.phase_origin_tick / TICKS_PER_BEAT
    view_start = display_beats - VISIBLE_BEATS * PLAYHEAD_POSITION
    pixels_per_beat = timeline.width / VISIBLE_BEATS
    pitch_range = (6, 66)
    margin = 8
    if vertical_scale == "auto" and channel.intervals:
        pitches = [interval.pitch for interval in channel.intervals]
        pitch_range = (min(pitches), max(pitches))
        margin = 10
    previous_clip = surface.get_clip()
    try:
        first_grid = floor(view_start)
        last_grid = ceil(view_start + VISIBLE_BEATS)
        for beat in range(first_grid, last_grid + 1):
            x = _beat_to_x(beat, view_start, timeline)
            if timeline.left <= x < timeline.right:
                pygame.draw.line(
                    surface, GRID, (x, timeline.y), (x, timeline.bottom)
                )

        surface.set_clip(timeline)
        if loop_beats > 0:
            for interval in channel.intervals:
                onset_in_loop = interval.start / TICKS_PER_BEAT
                duration = interval.duration / TICKS_PER_BEAT
                first_cycle = floor(
                    (view_start - phase_beats - onset_in_loop - duration)
                    / loop_beats
                )
                last_cycle = ceil(
                    (view_start + VISIBLE_BEATS - phase_beats - onset_in_loop)
                    / loop_beats
                )
                for cycle in range(first_cycle, last_cycle + 1):
                    onset = phase_beats + onset_in_loop + cycle * loop_beats
                    x = _beat_to_x(onset, view_start, timeline)
                    width = max(2, round(duration * pixels_per_beat))
                    center_y = _pitch_to_y(interval.pitch, timeline, pitch_range, margin)
                    note_rect = pygame.Rect(x, center_y - 9, width, 18)
                    pygame.draw.rect(surface, color, note_rect, border_radius=3)

                    occurrence_key = (channel.channel_id, interval.id, cycle)
                    is_recent = (
                        occurrence_key in recent_occurrences and onset < display_beats
                    )
                    if is_recent:
                        playhead_x = timeline.x + round(
                            timeline.width * PLAYHEAD_POSITION
                        )
                        surface.set_clip(
                            pygame.Rect(
                                timeline.left,
                                timeline.top,
                                max(0, playhead_x - timeline.left),
                                timeline.height,
                            )
                        )
                        dark = tuple(round(component * 0.55) for component in color)
                        pygame.draw.rect(surface, dark, note_rect, border_radius=3)
                        surface.set_clip(timeline)

                    label = _note_name(interval.pitch)
                    if width >= note_font.size(label)[0] + 8:
                        _draw_text(
                            surface,
                            label,
                            note_font,
                            PRIMARY if is_recent else BACKGROUND,
                            (x + 4, note_rect.y + 2),
                        )

        if channel.live_pitch is not None and channel.live_start_tick is not None:
            onset = channel.live_start_tick / TICKS_PER_BEAT
            duration = max(0.12, display_beats - onset)
            x = _beat_to_x(onset, view_start, timeline)
            width = max(3, round(duration * pixels_per_beat))
            center_y = _pitch_to_y(channel.live_pitch, timeline, pitch_range, margin)
            pygame.draw.rect(
                surface,
                PRIMARY,
                pygame.Rect(x, center_y - 10, width, 20),
                width=1,
            )

        if channel.loop_definition_active:
            x = _beat_to_x(phase_beats, view_start, timeline)
            if timeline.left <= x < timeline.right:
                pygame.draw.line(
                    surface,
                    LOOP_BOUNDARY,
                    (x, timeline.top),
                    (x, timeline.bottom),
                    1,
                )
        elif loop_beats > 0:
            first_boundary = ceil((view_start - phase_beats) / loop_beats)
            last_boundary = floor(
                (view_start + VISIBLE_BEATS - phase_beats) / loop_beats
            )
            for cycle in range(first_boundary, last_boundary + 1):
                boundary = phase_beats + cycle * loop_beats
                x = _beat_to_x(boundary, view_start, timeline)
                if timeline.left <= x < timeline.right:
                    pygame.draw.line(
                        surface,
                        LOOP_BOUNDARY,
                        (x, timeline.top),
                        (x, timeline.bottom),
                        1,
                    )

        playhead_x = timeline.x + round(timeline.width * PLAYHEAD_POSITION)
        pygame.draw.line(
            surface,
            PLAYHEAD,
            (playhead_x, timeline.top),
            (playhead_x, timeline.bottom),
            2,
        )
        if loop_beats > 0 and channel.phase_offset_ticks:
            offset_origin = phase_beats + channel.phase_offset_ticks / TICKS_PER_BEAT
            if channel.loop_definition_active:
                first_cycle = last_cycle = 0
            else:
                first_cycle = ceil((view_start - offset_origin) / loop_beats)
                last_cycle = floor(
                    (view_start + VISIBLE_BEATS - offset_origin) / loop_beats
                )
            for cycle in range(first_cycle, last_cycle + 1):
                x = _beat_to_x(offset_origin + cycle * loop_beats, view_start, timeline)
                if timeline.left <= x < timeline.right:
                    pygame.draw.line(
                        surface,
                        PHASE_ORIGIN,
                        (x, timeline.top),
                        (x, timeline.bottom),
                        1,
                    )
    finally:
        surface.set_clip(previous_clip)


def _draw_ui(
    pygame,
    screen,
    fonts,
    snapshot: GuiSnapshot,
    display_beats: float,
    show_seconds: bool,
    command_mode: bool,
    command_text: str,
    status_text: str,
    recent_occurrences: set[tuple[str, int, int]],
    completion_preview: str | None = None,
    vertical_scale: VerticalScaleMode = "auto",
    composition_feedback: CompositionFeedback | None = None,
    confirmation_prompt: str | None = None,
) -> None:
    width, height = screen.get_size()
    screen.fill(BACKGROUND)
    _draw_text(screen, "PY-SEQ", fonts["title"], PRIMARY, (20, 12))
    connected_outputs = sum(channel.output_connected for channel in snapshot.channels)
    input_state = "IN OK" if snapshot.input_connected else "IN --"
    output_state = f"OUT {connected_outputs}/{len(snapshot.channels)}"
    if snapshot.lifecycle == "failed":
        midi_status = "HOST ERROR"
        status_color = LOOP_BOUNDARY
    else:
        midi_status = f"MIDI {input_state}  {output_state}"
        status_color = PLAY
    status_x = max(20, width - fonts["small"].size(midi_status)[0] - 25)
    mute_indicator = " [MUTE ALL]" if snapshot.mute_all else ""
    state_text = ("PLAYING" if snapshot.transport.playing else "PAUSED") + mute_indicator
    state_text = _truncate_text(state_text, fonts["small_bold"], max(0, status_x - 162))
    _draw_text(
        screen,
        state_text,
        fonts["small_bold"],
        LOOP_BOUNDARY if snapshot.mute_all else (PLAY if snapshot.transport.playing else SECONDARY),
        (150, 21),
    )
    tempo_text = f"{snapshot.transport.tempo_bpm:g} BPM"
    tempo_x = max(245, 150 + fonts["small_bold"].size(state_text)[0] + 12)
    tempo_text = _truncate_text(tempo_text, fonts["small"], max(0, status_x - tempo_x - 12))
    _draw_text(
        screen,
        tempo_text,
        fonts["small"],
        PRIMARY,
        (tempo_x, 21),
    )
    midi_in_bpm = (
        "---" if snapshot.midi_in_bpm is None else str(snapshot.midi_in_bpm)
    )
    midi_in_text = f"MIDI IN BPM {midi_in_bpm}"
    if snapshot.midi_in_no_clock:
        midi_in_text += " (no clock)"
    midi_in_x = max(340, tempo_x + fonts["small"].size(tempo_text)[0] + 20)
    midi_in_text = _truncate_text(
        midi_in_text, fonts["small"], max(0, status_x - midi_in_x - 12)
    )
    _draw_text(screen, midi_in_text, fonts["small"], PRIMARY, (midi_in_x, 21))
    next_x = midi_in_x + fonts["small"].size(midi_in_text)[0] + 20
    mode_text = {
        "OVERWRITE": "OVERWRITE",
        "REPLACE_PITCH": "REPLACE",
        "ERASE_NOTE": "ERASE NOTE",
        "ERASE_GESTURE": "ERASE GESTURE",
        "PUNCH": "PUNCH",
    }.get(snapshot.record_mode)
    if mode_text is not None:
        mode_text = _truncate_text(mode_text, fonts["small_bold"], max(0, status_x - next_x - 12))
        _draw_text(screen, mode_text, fonts["small_bold"], LOOP_BOUNDARY, (next_x, 21))
        next_x += fonts["small_bold"].size(mode_text)[0] + 20
    if snapshot.coalesce:
        coalesce_text = _truncate_text(
            "COALESCE", fonts["small_bold"], max(0, status_x - next_x - 12)
        )
        _draw_text(screen, coalesce_text, fonts["small_bold"], LOOP_BOUNDARY, (next_x, 21))
        next_x += fonts["small_bold"].size(coalesce_text)[0] + 20
    plugin_ui = snapshot.plugin_ui
    plugin_label = plugin_ui.label
    if plugin_ui.status:
        plugin_label = f"{plugin_label} · {plugin_ui.status}".strip(" ·")
    plugin_label = _truncate_text(
        plugin_label, fonts["small_bold"], max(0, status_x - next_x - 12)
    )
    if plugin_label:
        _draw_text(screen, plugin_label, fonts["small_bold"], PLUGIN_ACCENT, (next_x, 21))
    midi_status = _truncate_text(midi_status, fonts["small"], width - status_x - 20)
    _draw_text(screen, midi_status, fonts["small"], status_color, (status_x, 21))
    top = 50
    pygame.draw.line(
        screen,
        GRID,
        (10, top - 5),
        (width - 10, top - 5),
    )

    footer_y = height - 51
    controls_y = footer_y - 27
    content_bottom = (controls_y if plugin_ui.controls else footer_y) - 5
    lane_bottom = content_bottom
    lane_gap = 5
    lane_count = len(snapshot.channels)
    if lane_count == 2:
        lane_bottom = top + (lane_bottom - top) // 2
    lane_height = (lane_bottom - top - lane_gap * (lane_count - 1)) // lane_count
    for index, channel in enumerate(snapshot.channels):
        y = top + index * (lane_height + lane_gap)
        rect = pygame.Rect(10, y, width - 20, lane_height)
        color = CHANNEL_COLORS[index % len(CHANNEL_COLORS)]
        selected = channel.channel_id == snapshot.selected_channel_id
        pygame.draw.rect(screen, PANEL, rect, border_radius=5)
        pygame.draw.rect(screen, color if selected else GRID, rect, 2 if selected else 1, 5)

        loop_beats = channel.loop_length_ticks / TICKS_PER_BEAT
        relative_position = display_beats - channel.phase_origin_tick / TICKS_PER_BEAT
        phase = (
            (relative_position % loop_beats) / loop_beats
            if loop_beats and not channel.loop_definition_active
            else 0.0
        )
        if not loop_beats:
            length_label = "UNSET"
        elif (
            show_seconds
            and snapshot.transport.tempo_bpm > 0
            and isfinite(snapshot.transport.tempo_bpm)
        ):
            loop_length = loop_beats * 60 / snapshot.transport.tempo_bpm
            length_label = f"{loop_length:.1f} SEC"
        else:
            length_label = f"{loop_beats:g} BEATS"
        loop_label = (
            "--:-- ( --%)"
            if channel.loop_definition_active
            else _loop_label(relative_position, loop_beats)
        )
        if channel.pending_transpose_direction is not None:
            offset_display = f"TRANSPOSE {channel.pending_transpose_direction}?"
        else:
            offset_display = f"{channel.transpose_offset:+d}" if channel.transpose_offset != 0 else "+0"
        metadata = (
            f"{chr(ord('A') + index)} {channel.name}   {offset_display}   "
            f"MIDI CH {channel.midi_channel + 1:02d}   "
            f"BANK {channel.bank_msb:03d}  PRG {channel.program:03d}   "
            f"LOOP {length_label}   PHASE {_format_phase_offset(channel.phase_offset_ticks)}   {loop_label}"
        )
        state_label = ""
        if selected and snapshot.recording_state == "WAITING_START":
            state_label = (
                "ARMED / OVR"
                if channel.channel_id == snapshot.overwrite_channel_id
                else "ARMED / PITCH"
                if channel.channel_id == snapshot.pitch_replace_channel_id
                else "ARMED"
            )
        elif selected and snapshot.recording_state == "WAITING_STOP":
            state_label = (
                "STOP PENDING / OVR"
                if channel.channel_id == snapshot.overwrite_channel_id
                else "STOP PENDING / PITCH"
                if channel.channel_id == snapshot.pitch_replace_channel_id
                else "STOP PENDING"
            )
        elif channel.channel_id == snapshot.overwrite_channel_id:
            state_label = "OVERWRITE"
        elif channel.channel_id == snapshot.pitch_replace_channel_id:
            state_label = "PITCH REPLACE"
        elif selected and snapshot.recording_state == "RECORDING":
            state_label = {
                "ERASE_NOTE": "ERASE NOTE",
                "ERASE_GESTURE": "ERASE GESTURE",
                "PUNCH": "PUNCH",
            }.get(snapshot.record_mode, "RECORDING")
        if channel.phase_locked:
            state_label = "LOCKED / " + state_label if state_label else "LOCKED"
        if channel.channel_id in snapshot.muted_channel_ids:
            state_label = (
                "MUTED / " + state_label if state_label else "MUTED"
            )
        if channel.channel_id in snapshot.skipped_channel_ids:
            state_label = (
                "SKIPPED / " + state_label if state_label else "SKIPPED"
            )
        indicator_x = rect.x + 12
        metadata_x = indicator_x + fonts["small_bold"].size("UNDO")[0] + 8
        label_x = rect.right - 12
        if state_label:
            state_label = _truncate_text(state_label, fonts["small_bold"], rect.width - 24)
            label_x -= fonts["small_bold"].size(state_label)[0]
        metadata_font = fonts["small_bold"] if selected else fonts["small"]
        metadata = _truncate_text(
            metadata, metadata_font, max(0, label_x - metadata_x - 8)
        )
        _draw_text(
            screen,
            metadata,
            metadata_font,
            color if selected else SECONDARY,
            (metadata_x, rect.y + 7),
        )
        if state_label:
            _draw_text(
                screen,
                state_label,
                fonts["small_bold"],
                LOOP_BOUNDARY,
                (label_x, rect.y + 7),
            )
        if channel.can_undo:
            _draw_text(
                screen, "UNDO", fonts["small_bold"], LOOP_BOUNDARY,
                (indicator_x, rect.y + 7),
            )

        gauge = pygame.Rect(rect.x + 12, rect.y + 28, rect.width - 24, 3)
        pygame.draw.rect(screen, GRID, gauge)
        pygame.draw.rect(
            screen,
            color,
            pygame.Rect(gauge.x, gauge.y, round(gauge.width * phase), gauge.height),
        )
        timeline = pygame.Rect(
            rect.x + 12,
            rect.y + 38,
            rect.width - 24,
            max(24, rect.height - 45),
        )
        pygame.draw.rect(screen, BACKGROUND, timeline)
        _draw_note_lane(
            pygame,
            screen,
            channel,
            color,
            timeline,
            display_beats,
            recent_occurrences,
            fonts["note"],
            vertical_scale,
        )

    if lane_count == 2:
        panel = pygame.Rect(10, lane_bottom + 5, width - 20, content_bottom - lane_bottom - 5)
        pygame.draw.rect(screen, PANEL, panel, border_radius=5)
        pygame.draw.rect(screen, GRID, panel, 1, 5)
        _draw_text(screen, "PLUGIN FEEDBACK", fonts["small_bold"], SECONDARY, (panel.x + 12, panel.y + 8))

    if plugin_ui.controls:
        control_x = 10
        font = fonts["small_bold"]
        for index, control in enumerate(plugin_ui.controls):
            remaining = len(plugin_ui.controls) - index
            available = width - 10 - control_x - 5 * (remaining - 1)
            value = f" {control.value}" if control.value else ""
            label = f"{control.key} {control.label}{value}"
            box_width = min(font.size(label)[0] + 12, available // remaining)
            text = _truncate_text(label, font, box_width - 12)
            if control.faulted:
                fill, border, text_color = PLUGIN_DISABLED, LOOP_BOUNDARY, LOOP_BOUNDARY
            elif not control.enabled or command_mode:
                fill, border, text_color = PLUGIN_DISABLED, SECONDARY, SECONDARY
            elif control.active:
                fill, border, text_color = PLUGIN_ACTIVE, PLUGIN_ACCENT, PRIMARY
            else:
                fill, border, text_color = PLUGIN_AVAILABLE, PLUGIN_ACCENT, PRIMARY
            rect = pygame.Rect(control_x, controls_y, box_width, 22)
            pygame.draw.rect(screen, fill, rect, border_radius=4)
            pygame.draw.rect(screen, border, rect, 1, 4)
            _draw_text(screen, text, font, text_color, (control_x + 6, controls_y + 4))
            control_x += box_width + 5

    configuration, status = _footer_lines(
        snapshot, display_beats, command_mode, command_text, status_text
    )
    if confirmation_prompt is not None:
        configuration = confirmation_prompt
    _draw_footer_configuration(screen, configuration, fonts["small"], width - 40, footer_y)
    font = fonts["small_bold"]
    available_width = width - 40
    if command_mode and completion_preview is not None:
        typed = _truncate_text(status, font, max(0, available_width // 2))
        preview = _truncate_text(
            f"  [Tab: {completion_preview}]", font, available_width - font.size(typed)[0]
        )
        _draw_text(screen, typed, font, PRIMARY, (20, footer_y + 17))
        _draw_text(
            screen, preview, font, SECONDARY, (20 + font.size(typed)[0], footer_y + 17)
        )
    elif composition_feedback is not None and not command_mode:
        status = _truncate_text(status, font, available_width // 3)
        status_x = width - 20 - font.size(status)[0]
        _draw_composition_feedback(
            pygame, screen, font, composition_feedback, footer_y + 19, status_x - 8
        )
        _draw_text(screen, status, font, SECONDARY, (status_x, footer_y + 25))
    else:
        _draw_text(
            screen,
            _truncate_text(status, font, available_width),
            font,
            PRIMARY,
            (20, footer_y + 17),
        )


def _draw_footer_configuration(screen, configuration, font, available_width: int, y: int) -> None:
    parts = configuration.split(" | ")
    separator = " | "
    gaps = len(parts) - 1
    widths = [font.size(part)[0] for part in parts]
    separator_width = font.size(separator)[0]
    extra = available_width - sum(widths) - gaps * separator_width
    if extra < 0 or not gaps:
        _draw_text(
            screen, _truncate_text(configuration, font, available_width),
            font, SECONDARY, (20, y),
        )
        return

    spacing, remainder = divmod(extra, gaps)
    x = 20
    for index, (part, part_width) in enumerate(zip(parts, widths)):
        _draw_text(screen, part, font, SECONDARY, (x, y))
        x += part_width
        if index < gaps:
            gap = spacing + (index < remainder)
            _draw_text(screen, separator, font, SECONDARY, (x + gap // 2, y))
            x += separator_width + gap


def _truncate_text(text, font, available_width: int) -> str:
    if available_width <= 0 or font.size(text)[0] <= available_width:
        return text if available_width > 0 else ""
    ellipsis = "..."
    ellipsis_width = font.size(ellipsis)[0]
    if ellipsis_width > available_width:
        return ""
    prefix = text
    while prefix and font.size(prefix)[0] + ellipsis_width > available_width:
        prefix = prefix[:-1]
    return f"{prefix}{ellipsis}"


def _draw_composition_feedback(pygame, screen, font, feedback, y: int, right: int) -> None:
    if feedback is None:
        return
    x = 20
    scope_color = (216, 181, 75) if feedback.scope == "GLOBAL" else SECONDARY
    scope = _truncate_text(feedback.scope, font, min(70, max(0, right - x)))
    _draw_text(screen, scope, font, scope_color, (x, y + 6))
    x += font.size(scope)[0] + 10
    for keycap in feedback.keycaps:
        cap_width = max(32, font.size(keycap.physical)[0] + 10, font.size(keycap.concept)[0] + 10)
        if x + cap_width > right:
            break
        cap = pygame.Rect(x, y, cap_width, 29)
        pygame.draw.rect(screen, keycap.color, cap, border_radius=4)
        border = LOOP_BOUNDARY if feedback.state == "invalid" else keycap.color
        pygame.draw.rect(screen, border, cap, 1, border_radius=4)
        text_color = PRIMARY if keycap.color == (82, 90, 102) else BACKGROUND
        _draw_text(
            screen,
            keycap.physical,
            font,
            text_color,
            (x + (cap_width - font.size(keycap.physical)[0]) // 2, y + 1),
        )
        if keycap.concept:
            _draw_text(
                screen,
                keycap.concept,
                font,
                text_color,
                (x + (cap_width - font.size(keycap.concept)[0]) // 2, y + 14),
            )
        x += cap_width + 3
    available = max(0, right - 5 - x)
    if available:
        color = LOOP_BOUNDARY if feedback.state == "invalid" else PRIMARY
        message = _truncate_text(feedback.message, font, available)
        _draw_text(screen, message, font, color, (x + 5, y + 6))


def _handle_notification(
    notification: GuiNotification,
    recent_occurrences: set[tuple[str, int, int]],
) -> tuple[str, float, str]:
    channel_id = notification.channel_id
    if notification.kind == "tape_changed" and channel_id is not None:
        for interval_id, cycle in notification.changed_occurrences:
            recent_occurrences.add((channel_id, interval_id, cycle))
        removed_interval_ids = frozenset(notification.removed_interval_ids)
        recent_occurrences.difference_update(
            {
                key
                for key in recent_occurrences
                if key[0] == channel_id and key[1] in removed_interval_ids
            }
        )
        return "Tape updated", time.monotonic() + 2, "info"
    return (
        notification.message,
        time.monotonic() + (5 if notification.severity == "error" else 2),
        notification.severity,
    )


def run_gui(runtime: FourChannelGuiRuntime, *, fps: int = FRAME_RATE) -> None:
    try:
        import pygame
    except ImportError as error:
        runtime.close()
        raise RuntimeError(
            "Pygame is not installed; install py-seq[gui] to run the GUI"
        ) from error

    try:
        runtime.start()
        pygame.init()
        screen = pygame.display.set_mode(WINDOW_SIZE, pygame.RESIZABLE)
        pygame.display.set_caption("PY-SEQ")
        fonts = {
            "title": pygame.font.SysFont("dejavusansmono", 22, bold=True),
            "small": pygame.font.SysFont("dejavusansmono", 12),
            "small_bold": pygame.font.SysFont("dejavusansmono", 12, bold=True),
            "note": pygame.font.SysFont("dejavusansmono", 12, bold=True),
        }
        clock = pygame.time.Clock()
        command_mode = False
        command_text = ""
        command_history = CommandHistory()
        completion = CommandCompletion()
        tuning_pitch: int | None = None
        show_seconds = False
        vertical_scale: VerticalScaleMode = "auto"
        closing = False
        status_text = "Ready"
        status_until = 0.0
        status_severity = "info"
        recent_occurrences: set[tuple[str, int, int]] = set()
        shutdown_sent = False
        composer = KeyboardComposer(parse_keyboard_command)
        keyboard_feedback_by_request: dict[int, CompositionFeedback] = {}
        keyboard_feedback_until = 0.0
        pending_session_change: ParsedGuiCommand | None = None
        pending_save_request: int | None = None

        def dispatch_composition(result) -> None:
            nonlocal status_text, status_until, status_severity, closing
            nonlocal keyboard_feedback_until
            if result.pending:
                keyboard_feedback_until = 0.0
            elif result.feedback is not None:
                keyboard_feedback_until = time.monotonic() + 5
            if result.error:
                status_text = result.error
                status_until = time.monotonic() + 5
                status_severity = "error"
                return
            command = result.command
            if command is None:
                return
            try:
                kwargs = {}
                if command.channel_id is not None:
                    kwargs["channel_id"] = command.channel_id
                if command.value is not None:
                    kwargs["value"] = command.value
                if command.bank_msb is not None:
                    kwargs["bank_msb"] = command.bank_msb
                request_id = runtime.submit(
                    command.kind,
                    **kwargs,
                )
                if composer.feedback is not None:
                    keyboard_feedback_by_request[request_id] = composer.feedback
            except GuiCommandQueueFull as error:
                status_text = str(error)
                status_until = time.monotonic() + 5
                status_severity = "error"
                if composer.feedback is not None:
                    composer.feedback = CompositionFeedback(
                        composer.feedback.scope,
                        composer.feedback.keycaps,
                        str(error),
                        "invalid",
                    )
                    keyboard_feedback_until = time.monotonic() + 5
            except GuiHostUnavailable:
                closing = True

        running = True
        while running:
            now_ns = time.monotonic_ns()
            snapshot = runtime.get_snapshot()
            for notification in runtime.drain_notifications():
                if notification.kind == "session_changed":
                    recent_occurrences.clear()
                    composer.cancel()
                if notification.request_id == pending_save_request and pending_save_request is not None:
                    if notification.kind == "session_saved":
                        assert pending_session_change is not None
                        assert isinstance(pending_session_change.kind, GuiIntentKind)
                        try:
                            runtime.submit(
                                pending_session_change.kind,
                                channel_id=pending_session_change.channel_id,
                                value=pending_session_change.value,
                                bank_msb=pending_session_change.bank_msb,
                            )
                            pending_session_change = None
                        except (GuiCommandQueueFull, GuiHostUnavailable) as error:
                            status_text = str(error)
                            status_until = time.monotonic() + 5
                            status_severity = "error"
                        pending_save_request = None
                    elif notification.kind in ("session_save_failed", "command_rejected"):
                        pending_save_request = None
                if notification.kind == "command_applied":
                    command_history.applied(notification.request_id)
                    feedback = (
                        keyboard_feedback_by_request.pop(
                            notification.request_id, None
                        )
                        if notification.request_id is not None
                        else None
                    )
                    if feedback is not None and composer.feedback == feedback:
                        composer.feedback = CompositionFeedback(
                            feedback.scope,
                            feedback.keycaps,
                            notification.message,
                            "applied",
                        )
                elif notification.kind == "command_rejected":
                    command_history.rejected(notification.request_id)
                    feedback = (
                        keyboard_feedback_by_request.pop(
                            notification.request_id, None
                        )
                        if notification.request_id is not None
                        else None
                    )
                    if feedback is not None and composer.feedback == feedback:
                        composer.feedback = CompositionFeedback(
                            feedback.scope,
                            feedback.keycaps,
                            notification.message,
                            "invalid",
                        )
                        keyboard_feedback_until = time.monotonic() + 5
                candidate_text, candidate_until, candidate_severity = _handle_notification(
                    notification,
                    recent_occurrences,
                )
                severity_order = {"info": 0, "warning": 1, "error": 2}
                if (
                    time.monotonic() >= status_until
                    or severity_order[candidate_severity]
                    >= severity_order[status_severity]
                ):
                    status_text = candidate_text
                    status_until = candidate_until
                    status_severity = candidate_severity
            display_beats = interpolated_position_beats(snapshot, now_ns)
            view_start = display_beats - VISIBLE_BEATS * PLAYHEAD_POSITION
            intervals_by_id = {
                (channel.channel_id, interval.id): interval
                for channel in snapshot.channels
                for interval in channel.intervals
            }
            channels_by_id = {channel.channel_id: channel for channel in snapshot.channels}
            visible_occurrences: set[tuple[str, int, int]] = set()
            for key in recent_occurrences:
                interval = intervals_by_id.get(key[:2])
                channel = channels_by_id.get(key[0])
                if interval is None or channel is None or channel.loop_length_ticks <= 0:
                    continue
                end_tick = occurrence_end_tick(
                    channel.phase_origin_tick,
                    channel.loop_length_ticks,
                    key[2],
                    interval,
                )
                if end_tick / TICKS_PER_BEAT >= view_start:
                    visible_occurrences.add(key)
            recent_occurrences.intersection_update(visible_occurrences)

            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    closing = True
                elif event.type == pygame.VIDEORESIZE:
                    screen = pygame.display.set_mode(event.size, pygame.RESIZABLE)
                elif event.type == pygame.KEYDOWN:
                    if command_mode:
                        if completion.preview is not None and event.key not in (
                            pygame.K_ESCAPE,
                            pygame.K_TAB,
                            pygame.K_LEFT,
                            pygame.K_RIGHT,
                            pygame.K_PAGEUP,
                            pygame.K_PAGEDOWN,
                            pygame.K_RETURN,
                            pygame.K_KP_ENTER,
                        ):
                            preview = completion.accept()
                            if preview is not None:
                                command_text = preview + " "
                        if event.key == pygame.K_ESCAPE:
                            completion.cancel()
                            if pending_session_change is not None:
                                if pending_save_request is None:
                                    pending_session_change = None
                            elif not command_text.strip():
                                command_mode = False
                            command_text = ""
                            command_history.reset_navigation()
                            status_text = "Ready"
                            status_until = 0.0
                            status_severity = "info"
                        elif event.key in (pygame.K_PAGEUP, pygame.K_PAGEDOWN):
                            completion.cancel()
                            navigation = (
                                GuiIntentKind.SELECT_PREVIOUS_CHANNEL
                                if event.key == pygame.K_PAGEUP
                                else GuiIntentKind.SELECT_NEXT_CHANNEL
                            )
                            try:
                                runtime.submit(navigation)
                            except GuiCommandQueueFull as error:
                                status_text = str(error)
                                status_until = time.monotonic() + 5
                                status_severity = "error"
                            except GuiHostUnavailable:
                                closing = True
                        elif event.key == pygame.K_UP:
                            completion.cancel()
                            command_text = command_history.previous(command_text)
                        elif event.key == pygame.K_DOWN:
                            completion.cancel()
                            command_text = command_history.next(command_text)
                        elif event.key == pygame.K_BACKSPACE:
                            completion.cancel()
                            if getattr(event, "mod", 0) & pygame.KMOD_SHIFT:
                                command_text = re.sub(r"\S+\s*$|\s+$", "", command_text)
                            else:
                                command_text = command_text[:-1]
                        elif event.key == pygame.K_TAB:
                            _, completion_error = completion.complete(command_text)
                            if completion_error:
                                status_text = completion_error
                                status_until = time.monotonic() + 5
                                status_severity = "error"
                        elif event.key == pygame.K_LEFT:
                            completion.cancel()
                        elif event.key == pygame.K_RIGHT:
                            preview = completion.accept()
                            if preview is not None:
                                command_text = preview + " "
                        elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                            if completion.preview is not None and (
                                _tuning_pitch(completion.preview) is not None
                                or _is_complete_command(
                                    completion.preview, snapshot.selected_channel_id
                                )
                            ):
                                command_text = completion.preview
                            completion.cancel()
                            if pending_session_change is not None:
                                try:
                                    if pending_save_request is not None:
                                        raise GuiCommandError("Waiting for session save")
                                    choice = command_text.strip().lower()
                                    if choice == "cancel":
                                        pending_session_change = None
                                    elif choice == "no":
                                        assert isinstance(pending_session_change.kind, GuiIntentKind)
                                        runtime.submit(
                                            pending_session_change.kind,
                                            channel_id=pending_session_change.channel_id,
                                            value=pending_session_change.value,
                                            bank_msb=pending_session_change.bank_msb,
                                        )
                                        pending_session_change = None
                                    else:
                                        save = parse_gui_command(
                                            command_text, selected_channel_id=snapshot.selected_channel_id
                                        )
                                        if save.kind is not GuiIntentKind.SESSION_SAVE:
                                            raise GuiCommandError("Use 'session save NAME', 'no', or 'cancel'")
                                        pending_save_request = runtime.submit(save.kind, value=save.value)
                                except (GuiCommandError, GuiCommandQueueFull, GuiHostUnavailable, TypeError, ValueError) as error:
                                    status_text = str(error)
                                    status_until = time.monotonic() + 5
                                    status_severity = "error"
                            elif _is_quit_command(command_text):
                                closing = True
                                command_mode = False
                            elif (
                                not command_text.strip()
                                or _tuning_pitch(command_text) is not None
                            ):
                                pass
                            else:
                                try:
                                    command = parse_gui_command(
                                        command_text,
                                        selected_channel_id=snapshot.selected_channel_id,
                                    )
                                    if command.kind in (GuiIntentKind.CHANNEL_MODE, GuiIntentKind.SESSION_LOAD):
                                        pending_session_change = command
                                    elif command.kind is LocalGuiIntentKind.VERTICAL_SCALE:
                                        if command.value == "fixed":
                                            vertical_scale = "fixed"
                                        elif command.value == "auto":
                                            vertical_scale = "auto"
                                        else:
                                            raise GuiCommandError("Invalid vertical scale")
                                        command_history.add(command_text)
                                        status_text = f"Vertical scale: {vertical_scale}"
                                        status_until = time.monotonic() + 2
                                        status_severity = "info"
                                    elif command.kind is LocalGuiIntentKind.TIME_DISPLAY:
                                        show_seconds = command.value == "seconds"
                                        command_history.add(command_text)
                                        status_text = f"Time display: {command.value}"
                                        status_until = time.monotonic() + 2
                                        status_severity = "info"
                                    else:
                                        request_id = runtime.submit(
                                            command.kind,
                                            channel_id=command.channel_id,
                                            value=command.value,
                                            bank_msb=command.bank_msb,
                                        )
                                        command_history.submitted(
                                            request_id, command_text
                                        )
                                except (
                                    GuiCommandError,
                                    GuiCommandQueueFull,
                                    TypeError,
                                    ValueError,
                                ) as error:
                                    status_text = str(error)
                                    status_until = time.monotonic() + 5
                                    status_severity = "error"
                                except GuiHostUnavailable as error:
                                    status_text = str(error)
                                    closing = True
                            command_text = ""
                            command_history.reset_navigation()
                        else:
                            character = getattr(event, "unicode", "")
                            if character.isascii() and character.isprintable():
                                completion.cancel()
                                command_text += character
                        effective_text = completion.preview or command_text
                        next_pitch = (
                            _tuning_pitch(effective_text) if command_mode else None
                        )
                        if next_pitch != tuning_pitch:
                            try:
                                runtime.submit(
                                    GuiIntentKind.TUNE,
                                    value=next_pitch,
                                )
                                tuning_pitch = next_pitch
                            except (GuiCommandQueueFull, GuiHostUnavailable) as error:
                                status_text = str(error)
                                status_severity = "error"
                                closing = True
                        continue

                    if getattr(event, "repeat", False) and event.key not in (
                        pygame.K_BACKSPACE,
                        pygame.K_TAB,
                        pygame.K_PAGEUP,
                        pygame.K_PAGEDOWN,
                    ):
                        continue
                    plugin_key = next(
                        (
                            f"F{index}"
                            for index in range(1, 9)
                            if event.key == getattr(pygame, f"K_F{index}", None)
                        ),
                        None,
                    )
                    if plugin_key is not None:
                        binding = next(
                            (
                                control
                                for control in snapshot.plugin_ui.controls
                                if control.key == plugin_key
                            ),
                            None,
                        )
                        if binding is not None and binding.enabled:
                            composer.cancel()
                            try:
                                runtime.submit(
                                    GuiIntentKind.PLUGIN_ACTION,
                                    channel_id=binding.plugin_id,
                                    value=binding.action_id,
                                )
                                status_text = f"{plugin_key} {binding.label}"
                                status_until = time.monotonic() + 2
                                status_severity = "info"
                            except (GuiCommandQueueFull, GuiHostUnavailable) as error:
                                status_text = str(error)
                                status_until = time.monotonic() + 5
                                status_severity = "error"
                        continue
                    try:
                        if event.key == pygame.K_ESCAPE:
                            if composer.pending:
                                composer.cancel()
                                keyboard_feedback_until = time.monotonic() + 5
                            else:
                                selected = next(
                                    channel
                                    for channel in snapshot.channels
                                    if channel.channel_id == snapshot.selected_channel_id
                                )
                                if selected.pending_transpose_direction is not None:
                                    runtime.submit(GuiIntentKind.TRANSPOSE_CANCEL)
                                else:
                                    command_mode = True
                                    command_text = ""
                                    command_history.reset_navigation()
                                    completion.cancel()
                        elif event.key in (pygame.K_TAB, pygame.K_PAGEDOWN, pygame.K_PAGEUP):
                            composer.cancel()
                            keyboard_feedback_until = time.monotonic() + 5
                            navigation = (
                                GuiIntentKind.SELECT_PREVIOUS_CHANNEL
                                if event.key == pygame.K_PAGEUP
                                else GuiIntentKind.SELECT_NEXT_CHANNEL
                            )
                            runtime.submit(navigation)
                        elif event.key == pygame.K_SPACE:
                            composer.cancel()
                            keyboard_feedback_until = time.monotonic() + 5
                            runtime.submit(GuiIntentKind.TRANSPORT_TOGGLE)
                        elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                            if composer.pending:
                                dispatch_composition(composer.commit())
                            else:
                                if snapshot.recording_state == "IDLE":
                                    message = (
                                        "Recording started"
                                        if snapshot.recording_start_mode == "IMMEDIATE"
                                        else "Recording armed"
                                    )
                                elif snapshot.recording_state == "WAITING_START":
                                    message = "Arming cancelled"
                                elif snapshot.recording_state == "WAITING_STOP":
                                    message = (
                                        "Recording stopped"
                                        if snapshot.recording_stop_gesture_cycle
                                        else "Recording stop cancelled"
                                    )
                                elif snapshot.recording_stop_mode in (
                                    "NEXT_BEAT",
                                    "NEXT_REFERENCE_LOOP_START",
                                ):
                                    message = "Recording stop pending"
                                else:
                                    message = "Recording stopped"
                                feedback = CompositionFeedback(
                                    f"CH {int(snapshot.selected_channel_id.split('-')[-1])}",
                                    (Keycap("ENTER", "ENT", (82, 90, 102)),),
                                    message,
                                    "applied",
                                )
                                request_id = runtime.submit(
                                    GuiIntentKind.RECORDING_TOGGLE,
                                )
                                keyboard_feedback_by_request[request_id] = feedback
                                composer.feedback = feedback
                                keyboard_feedback_until = time.monotonic() + 5
                        elif event.key == pygame.K_BACKSPACE:
                            if composer.pending:
                                composer.backspace()
                            else:
                                runtime.submit(GuiIntentKind.OVERWRITE_TOGGLE)
                        elif event.key == pygame.K_DELETE:
                            composer.cancel()
                            keyboard_feedback_until = time.monotonic() + 5
                            runtime.submit(
                                GuiIntentKind.CLEAR_TAPE,
                                channel_id=snapshot.selected_channel_id,
                            )
                        else:
                            key = (
                                chr(event.key)
                                if ord("a") <= event.key <= ord("z")
                                or ord("0") <= event.key <= ord("9")
                                else "-"
                                if event.key == getattr(pygame, "K_MINUS", -1)
                                else None
                            )
                            if key is not None:
                                shifted = bool(
                                    getattr(event, "mod", 0)
                                    & getattr(pygame, "KMOD_SHIFT", 3)
                                )
                                if event.key == pygame.K_r and composer.pending:
                                    composer.cancel()
                                    keyboard_feedback_until = time.monotonic() + 5
                                elif composer.should_interrupt(key, shifted=shifted):
                                    composer.cancel()
                                    keyboard_feedback_until = time.monotonic() + 5
                                dispatch_composition(
                                    composer.press(
                                        key,
                                        shifted=shifted,
                                        selected_channel_id=snapshot.selected_channel_id,
                                    )
                                )
                    except GuiCommandQueueFull as error:
                        status_text = str(error)
                        status_until = time.monotonic() + 5
                        status_severity = "error"
                    except GuiHostUnavailable:
                        closing = True

            if closing and runtime.lifecycle == "running" and not shutdown_sent:
                try:
                    runtime.submit(GuiIntentKind.SHUTDOWN)
                    shutdown_sent = True
                except GuiCommandQueueFull:
                    runtime.close(timeout=runtime.shutdown_timeout)
                except GuiHostUnavailable:
                    shutdown_sent = True
            if runtime.lifecycle in ("stopped", "failed"):
                if snapshot.terminal_message:
                    status_text = snapshot.terminal_message
                    status_severity = "error"
                running = False

            if time.monotonic() > status_until and not command_mode:
                status_text = "Ready"
                status_severity = "info"
            if (
                composer.feedback is not None
                and not composer.pending
                and keyboard_feedback_until
                and time.monotonic() > keyboard_feedback_until
            ):
                composer.feedback = None
            if snapshot.notification_overflow_count:
                status_text = (
                    f"{snapshot.notification_overflow_count} host notifications lost"
                )
                status_severity = "error"
            _draw_ui(
                pygame,
                screen,
                fonts,
                snapshot,
                display_beats,
                show_seconds,
                command_mode,
                command_text,
                status_text,
                recent_occurrences,
                completion.preview,
                vertical_scale,
                composer.feedback if not command_mode else None,
                (
                    status_text
                    if status_severity == "error"
                    else "Saving session..."
                    if pending_save_request is not None
                    else "Save current session: 'session save NAME', 'no' to discard, or 'cancel'"
                    if pending_session_change is not None
                    else None
                ),
            )
            if status_severity == "error":
                pygame.display.set_caption(f"PY-SEQ - {status_text[:80]}")
            else:
                pygame.display.set_caption("PY-SEQ")
            pygame.display.flip()
            clock.tick(fps)
    finally:
        runtime.close(timeout=runtime.shutdown_timeout)
        pygame.quit()


def positive_int(value: str) -> int:
    try:
        result = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("FPS must be a positive integer") from error
    if result <= 0:
        raise argparse.ArgumentTypeError("FPS must be a positive integer")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.list_midi:
        return 0 if list_midi_ports() else 1

    session: FourChannelSession | None = None
    runtime: FourChannelGuiRuntime | None = None
    try:
        path = config_path()
        config = load_config(path)
        channel_count = args.channels or config.last_channel_count
        if args.length is None:
            args.length = [0] * channel_count
        elif len(args.length) != channel_count:
            parser.error(f"--length requires {channel_count} values in {channel_count}-channel mode")
        if any(route[0] > channel_count for route in args.midi_out or ()):
            parser.error(f"--midi-out channel must be between 1 and {channel_count}")
        if args.midi_in is not None:
            try:
                names = _get_port_names("get_input_names")
                if args.midi_in >= len(names):
                    raise ValueError(f"input index {args.midi_in} is unavailable")
                config.input.device = names[args.midi_in]
            except Exception as error:
                logger.warning("Cannot resolve MIDI input override: %s", error)
        if args.midi_out:
            try:
                names = _get_port_names("get_output_names")
            except Exception as error:
                logger.warning("Cannot enumerate MIDI output overrides: %s", error)
                names = []
            for channel, index, midi_channel, label in args.midi_out:
                if index >= len(names):
                    logger.warning("MIDI output index %s is unavailable", index)
                    continue
                setting = config.outputs[channel - 1]
                setting.device = names[index]
                setting.channel = midi_channel + 1
                setting.label = label
        routes = tuple(
            MidiRoute(item.label, item.channel - 1, UnassignedMidiSink())
            for item in config.outputs[:channel_count]
        )
        session = FourChannelSession(
            tuple(args.length), args.bpm, routes
        )
        runtime = FourChannelGuiRuntime(
            session,
            midi_config=config,
            midi_config_path=path,
            performance_profile_path=default_profile_path(),
        )
        runtime.connect_configured_midi()
        if args.midi_in is not None or args.midi_out or config.last_channel_count != channel_count:
            config.last_channel_count = channel_count
            runtime.save_midi_config()
        session = None
        run_gui(runtime, fps=args.fps)
        runtime = None
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        parser.exit(1, f"py-seq-gui: {error}\n")
    finally:
        if runtime is not None:
            runtime.close(timeout=runtime.shutdown_timeout)
        else:
            if session is not None:
                session.close()
    return 0


__all__ = [
    "GuiCommandError",
    "ParsedGuiCommand",
    "ParsedProgramCommand",
    "interpolated_position_beats",
    "main",
    "parse_gui_command",
    "parse_program_command",
    "run_gui",
]


if __name__ == "__main__":
    raise SystemExit(main())
