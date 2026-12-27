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
from math import isfinite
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
    ProfileCommand,
    SessionCommand,
    parse_bpm_command,
    parse_extend_command,
    parse_length_command,
    parse_trim_command,
    parse_phase_navigation_command,
    parse_copy_command,
    parse_session_command,
    parse_profile_command,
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
from .session_persistence import (
    list_save_files,
    save_base_name,
    save_file_path,
    suggest_numbered_base,
)
from .gui_runtime import (
    FourChannelGuiRuntime,
    GuiCommandQueueFull,
    GuiHostUnavailable,
    GuiIntentKind,
    GuiIntentValue,
    GuiNotification,
    GuiSnapshot,
    SaveRequest,
    occurrence_end_tick,
)
from .keyboard_composition import (
    CompositionFeedback,
    KeyboardCommand,
    KeyboardComposer,
    Keycap,
)
from .ui.renderer import (
    PLAYHEAD_POSITION, VISIBLE_BEATS,
    _beat_to_x, _draw_composition_feedback, _draw_footer_configuration,
    _draw_note_lane, _draw_text, _draw_ui, _footer_lines, _format_beat_position,
    _format_phase_offset, _loop_label, _note_name, _pitch_to_y, _reset_mode_label,
    _truncate_text,
)
from .ui.theme import DEFAULT_THEME

WINDOW_SIZE = (1366, 768)
UI_REFERENCE_SIZE = (1024, 600)
FRAME_RATE = 15
BACKGROUND = DEFAULT_THEME.background
PANEL = DEFAULT_THEME.panel
GRID = DEFAULT_THEME.grid
PRIMARY = DEFAULT_THEME.primary
SECONDARY = DEFAULT_THEME.secondary
PLAY = DEFAULT_THEME.play
PLAYHEAD = DEFAULT_THEME.playhead
LOOP_BOUNDARY = DEFAULT_THEME.loop_boundary
PHASE_ORIGIN = DEFAULT_THEME.phase_origin
PLUGIN_ACCENT = DEFAULT_THEME.plugin_accent
PLUGIN_AVAILABLE = DEFAULT_THEME.plugin_available
PLUGIN_ACTIVE = DEFAULT_THEME.plugin_active
PLUGIN_DISABLED = DEFAULT_THEME.plugin_disabled
CHANNEL_COLORS = DEFAULT_THEME.channel_colors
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
    "profile",
    "channels",
)
logger = logging.getLogger(__name__)


def _ui_surface_size(window_size: tuple[int, int]) -> tuple[int, int]:
    width, height = window_size
    scale = max(
        1.0,
        min(width / UI_REFERENCE_SIZE[0], height / UI_REFERENCE_SIZE[1]),
    )
    return max(1, round(width / scale)), max(1, round(height / scale))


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


@dataclass(frozen=True, slots=True)
class _PendingSave:
    kind: GuiIntentKind
    phase: Literal["name", "overwrite"]
    name: str | None = None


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
    def __init__(self, plugin_names: Callable[[], tuple[str, ...]] | None = None) -> None:
        self._base: str | None = None
        self._candidates: list[str] = []
        self._index = -1
        self.preview: str | None = None
        self._plugin_names = plugin_names or (lambda: ())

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

    def _find_candidates(self, text: str) -> tuple[list[str], str | None]:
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
        if len(context) == 2 and context[0].lower() == "plugin" and context[1].lower() == "add":
            return [
                f"{prefix}{name}" for name in self._plugin_names()
                if name.casefold().startswith(token)
            ], None
        if len(context) == 2 and context[0].lower() in ("session", "profile") and context[1].lower() == "load":
            names = list_save_files(token)
            return [f"{prefix}{name}" for name in names], None
        if not context:
            keywords = (*_GUI_COMMAND_KEYWORDS, "quit")
        else:
            try:
                command = resolve_keyword(context[0].lower(), _GUI_COMMAND_KEYWORDS)
                if len(context) == 1:
                    keywords = {
                        "plugin": ("add", "remove", "status"),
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
                        "profile": ("save", "load"),
                        "channels": ("2", "4"),
                    }.get(command, ())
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
            subcommand = resolve_keyword(parts[1].lower(), ("add", "remove", "status")) if len(parts) >= 2 else ""
            if subcommand == "status" and len(parts) == 2:
                return ParsedGuiCommand(GuiIntentKind.PLUGIN_STATUS)
            if subcommand == "remove" and len(parts) == 2:
                return ParsedGuiCommand(GuiIntentKind.PLUGIN_REMOVE)
            if subcommand == "add" and len(parts) == 3:
                return ParsedGuiCommand(GuiIntentKind.PLUGIN_ADD, value=parts[2])
        except ValueError as error:
            raise GuiCommandError(f"Invalid plugin command: {error}") from error
        raise GuiCommandError(
            "use 'plugin add NAME', 'plugin remove', or 'plugin status'"
        )

    if command_word == "session":
        parsed = parse_session_command(command_stripped)
        kind = GuiIntentKind.SESSION_SAVE if parsed.operation == "save" else GuiIntentKind.SESSION_LOAD
        return ParsedGuiCommand(kind, value=parsed)
    if command_word == "profile":
        parsed = parse_profile_command(command_stripped)
        kind = GuiIntentKind.PROFILE_SAVE if parsed.operation == "save" else GuiIntentKind.PROFILE_LOAD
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
        ui_surface = pygame.Surface(_ui_surface_size(screen.get_size()))
        pygame.display.set_caption("PY-SEQ")
        fonts = {
            "title": pygame.font.SysFont(DEFAULT_THEME.font_family, DEFAULT_THEME.title_font_size, bold=True),
            "small": pygame.font.SysFont(DEFAULT_THEME.font_family, DEFAULT_THEME.body_font_size),
            "small_bold": pygame.font.SysFont(DEFAULT_THEME.font_family, DEFAULT_THEME.body_font_size, bold=True),
            "note": pygame.font.SysFont(DEFAULT_THEME.font_family, DEFAULT_THEME.body_font_size, bold=True),
        }
        clock = pygame.time.Clock()
        command_mode = False
        command_text = ""
        command_history = CommandHistory()
        completion = CommandCompletion(lambda: runtime.available_plugin_filenames())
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
        pending_save: _PendingSave | None = None

        def begin_save(kind: GuiIntentKind, name: str | None, *, overwrite: bool = False) -> None:
            nonlocal pending_save, pending_save_request
            nonlocal status_text, status_until, status_severity
            save_type = "profile" if kind is GuiIntentKind.PROFILE_SAVE else "session"
            if not name:
                name = (
                    snapshot.profile_base_name
                    if kind is GuiIntentKind.PROFILE_SAVE
                    else snapshot.session_base_name
                )
            if not name:
                pending_save = _PendingSave(kind, "name")
                status_text, status_until, status_severity = "Ready", 0.0, "info"
                return
            path = save_file_path(name, save_type)
            if path.exists() and not overwrite:
                pending_save = _PendingSave(kind, "overwrite", name)
                status_text, status_until, status_severity = "Ready", 0.0, "info"
                return
            request_id = runtime.submit(kind, value=SaveRequest(name, overwrite))
            command_history.submitted(request_id, f"{save_type} save {name}")
            pending_save = None
            if pending_session_change is not None:
                pending_save_request = request_id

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
                    ui_surface = pygame.Surface(_ui_surface_size(screen.get_size()))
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
                            if pending_save is not None:
                                pending_save = None
                            elif pending_session_change is not None:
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
                            next_command_text = ""
                            if completion.preview is not None and (
                                _tuning_pitch(completion.preview) is not None
                                or _is_complete_command(
                                    completion.preview, snapshot.selected_channel_id
                                )
                            ):
                                command_text = completion.preview
                            completion.cancel()
                            if pending_save is not None:
                                try:
                                    pending = pending_save
                                    if pending.phase == "overwrite":
                                        choice = command_text.strip().lower()
                                        if choice in ("y", "yes"):
                                            begin_save(pending.kind, pending.name, overwrite=True)
                                        elif choice in ("n", "no"):
                                            assert pending.name is not None
                                            save_type = (
                                                "profile" if pending.kind is GuiIntentKind.PROFILE_SAVE
                                                else "session"
                                            )
                                            next_command_text = suggest_numbered_base(
                                                save_base_name(pending.name), save_type
                                            )
                                            pending_save = _PendingSave(pending.kind, "name")
                                        else:
                                            raise GuiCommandError("Enter Y or N, or Esc to cancel")
                                    else:
                                        name = command_text.strip()
                                        if not name:
                                            raise GuiCommandError("Enter a filename, or Esc to cancel")
                                        begin_save(pending.kind, name)
                                except (GuiCommandError, GuiCommandQueueFull, GuiHostUnavailable, ValueError, OSError) as error:
                                    status_text = str(error)
                                    status_until = time.monotonic() + 5
                                    status_severity = "error"
                            elif pending_session_change is not None:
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
                                        assert isinstance(save.value, SessionCommand)
                                        begin_save(save.kind, save.value.name)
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
                                    elif command.kind in (GuiIntentKind.PROFILE_SAVE, GuiIntentKind.SESSION_SAVE):
                                        assert isinstance(command.value, (ProfileCommand, SessionCommand))
                                        begin_save(command.kind, command.value.name)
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
                            command_text = next_command_text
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
                ui_surface,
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
                    else (
                        f"Overwrite {save_file_path(pending_save.name or '', 'profile' if pending_save.kind is GuiIntentKind.PROFILE_SAVE else 'session').name}? [Y/N]"
                        if pending_save.phase == "overwrite"
                        else "Save as:"
                    )
                    if pending_save is not None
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
            if ui_surface.get_size() == screen.get_size():
                screen.blit(ui_surface, (0, 0))
            else:
                pygame.transform.scale(ui_surface, screen.get_size(), screen)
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
