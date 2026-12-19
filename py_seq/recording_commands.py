from __future__ import annotations

import re
import math
from dataclasses import dataclass
from typing import Literal, NamedTuple

from .four_channel_session import (
    CHANNEL_COUNT,
    MAX_BPM,
    TICKS_PER_BEAT,
    RecordingStartMode,
    RecordingStopMode,
    ResetMode,
)

_MUSICAL_LENGTH = re.compile(
    r"(?:(?P<beats>[0-9]+)[+-])?"
    r"(?P<numerator>[0-9]+)/(?P<denominator>[0-9]+)"
    r"|(?P<whole>[0-9]+)"
)
_MATERIAL_COUNT = re.compile(r"(?P<count>[0-9]+)(?P<unit>[ng])")
_PHASE_MATERIAL_COUNT = re.compile(r"(?P<count>[0-9]+)(?P<unit>[ngr])")
_NUMERIC_ARGUMENT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\Z")

MIDI_CONFIG_TARGETS = ("in", "out", "label")
MIDI_LABEL_CLEAR = "clear"
MIDI_OUTPUT_MODES = ("off", "on", "auto")
RESET_MODES = ("off", "beat", "loop", "transport")
RECORDING_START_MODES = ("immediate", "beat", "gesture", "loop", "transport")
RECORDING_STOP_MODES = ("immediate", "beat", "after", "gesture", "loop", "transport")
RECORDING_CYCLE_KEYWORDS = ("cycle",)
MUTE_TARGETS = ("all", "off")
COALESCE_TARGETS = ("off",)


def resolve_keyword(token: str, keywords: tuple[str, ...]) -> str:
    if token in keywords:
        return token
    if not token:
        raise ValueError(
            f"Unknown keyword ''; expected one of: {', '.join(keywords)}"
        )
    matches = tuple(keyword for keyword in keywords if keyword.startswith(token))
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise ValueError(
            f"Ambiguous keyword '{token}'; matches: {', '.join(matches)}"
        )
    raise ValueError(
        f"Unknown keyword '{token}'; expected one of: {', '.join(keywords)}"
    )


@dataclass(frozen=True)
class RecordingSyncCommand:
    start_mode: RecordingStartMode | None = None
    stop_mode: RecordingStopMode | None = None
    reference_channel: int | None = None
    start_beat_count: int | None = None
    start_gesture_count: int | None = None
    stop_gesture_count: int | None = None
    stop_gesture_cycle: bool | None = None
    stop_after_ticks: int | None = None


@dataclass(frozen=True)
class ResetCommand:
    mode: ResetMode
    interval_beats: float | None = None

    @property
    def interval_ticks(self) -> int | None:
        return (
            None
            if self.interval_beats is None
            else int(self.interval_beats * TICKS_PER_BEAT)
        )


class MidiConfigCommand(NamedTuple):
    target: str
    channel: int | None
    value: str


class MidiOutputCommand(NamedTuple):
    target: str
    mode: str


class SessionCommand(NamedTuple):
    operation: str
    name: str | None


@dataclass(frozen=True)
class BpmTransitionCommand:
    target: float
    seconds: float

    def __post_init__(self) -> None:
        if (
            isinstance(self.target, bool)
            or not isinstance(self.target, (int, float))
            or not math.isfinite(self.target)
            or not 1 <= self.target <= MAX_BPM
        ):
            raise ValueError(f"BPM must be between 1 and {MAX_BPM}")
        if (
            isinstance(self.seconds, bool)
            or not isinstance(self.seconds, (int, float))
            or not math.isfinite(self.seconds * 1_000_000_000)
            or self.seconds < 1e-9
        ):
            raise ValueError("transition seconds must be a positive finite number of at least 1 nanosecond")


@dataclass(frozen=True)
class TapeExtentCommand:
    operation: Literal["extend", "trim"]
    quantity: int
    absolute: bool
    edge: Literal["start", "end"]
    unit: Literal["duration", "note", "gesture"]
    rest_policy: Literal["retain", "discard"] = "retain"

    def __post_init__(self) -> None:
        if self.operation not in ("extend", "trim"):
            raise ValueError("operation must be 'extend' or 'trim'")
        if isinstance(self.quantity, bool) or not isinstance(self.quantity, int):
            raise TypeError("quantity must be an integer")
        if self.quantity <= 0:
            raise ValueError("quantity must be greater than zero")
        if not isinstance(self.absolute, bool):
            raise TypeError("absolute must be a bool")
        if self.edge not in ("start", "end"):
            raise ValueError("edge must be 'start' or 'end'")
        if self.unit not in ("duration", "note", "gesture"):
            raise ValueError("unit must be 'duration', 'note', or 'gesture'")
        if self.operation == "extend" and self.unit != "duration":
            raise ValueError("extend accepts durations only")
        if self.rest_policy not in ("retain", "discard"):
            raise ValueError("rest_policy must be 'retain' or 'discard'")
        if self.operation == "extend" and self.rest_policy != "retain":
            raise ValueError("extend does not accept a rest policy")


@dataclass(frozen=True)
class ContentTrimCommand:
    edge: Literal["start", "end", "both"]

    def __post_init__(self) -> None:
        if self.edge not in ("start", "end", "both"):
            raise ValueError("edge must be 'start', 'end', or 'both'")


@dataclass(frozen=True)
class PhaseNavigationCommand:
    operation: Literal["forward", "rewind", "position"]
    quantity: int
    unit: Literal["duration", "note", "gesture", "rest"]
    immediate: bool = False

    def __post_init__(self) -> None:
        if self.operation not in ("forward", "rewind", "position"):
            raise ValueError("invalid phase navigation operation")
        if isinstance(self.quantity, bool) or not isinstance(self.quantity, int):
            raise TypeError("phase navigation quantity must be an integer")
        if self.unit not in ("duration", "note", "gesture", "rest"):
            raise ValueError("invalid phase navigation unit")
        if not isinstance(self.immediate, bool):
            raise TypeError("immediate must be a bool")
        if self.quantity < 0 or (
            self.quantity == 0
            and (self.operation != "position" or self.unit != "duration")
        ):
            raise ValueError("phase navigation amount must be greater than zero")


def parse_midi_config_command(command: str) -> tuple[str, int | None, str]:
    parts = command.strip().split(maxsplit=2)
    if len(parts) < 3:
        raise ValueError("use 'midi in|out {channel} {device}' or 'midi label {text}'")
    resolve_keyword(parts[0].lower(), ("midi",))
    target = resolve_keyword(parts[1].lower(), MIDI_CONFIG_TARGETS)
    if target == "label":
        label = parts[2].strip()
        if label.lower() == MIDI_LABEL_CLEAR:
            label = ""
        if len(label) > 8:
            raise ValueError("MIDI label must be at most 8 characters")
        return target, None, label
    arguments = parts[2].split(maxsplit=1)
    if len(arguments) != 2 or not arguments[0].isascii() or not arguments[0].isdigit():
        raise ValueError("use 'midi in|out {channel} {device}'")
    channel = int(arguments[0])
    if not 1 <= channel <= 16:
        raise ValueError("MIDI channel must be between 1 and 16")
    return target, channel, arguments[1].strip()


def parse_musical_length(expression: str) -> int:
    """Parse beats, m/n, or beats followed by a fractional duration.

    Fractions are whole-note durations; a hyphen in a compound form is a
    delimiter and does not subtract the fraction.
    """
    if not isinstance(expression, str):
        raise TypeError("musical length must be a string")
    match = _MUSICAL_LENGTH.fullmatch(expression)
    if match is None:
        raise ValueError(
            "use beats, m/n, beats+m/n, or beats-m/n "
            "(e.g., '4', '1/8', '3+1/16', '2-1/8')"
        )
    if match.group("whole") is not None:
        return int(match.group("whole")) * TICKS_PER_BEAT

    beats = int(match.group("beats") or 0)
    if match.group("beats") is not None and beats == 0:
        raise ValueError("omit zero beats; use m/n for a fractional length")
    numerator = int(match.group("numerator"))
    denominator = int(match.group("denominator"))
    if numerator == 0:
        raise ValueError(
            "fraction numerator must be nonzero; omit the fraction for whole beats"
        )
    if denominator <= 0 or TICKS_PER_BEAT % denominator:
        raise ValueError("denominator must be a positive divisor of 960")
    if numerator >= denominator:
        raise ValueError("fraction numerator must be less than its denominator")

    fractional_ticks, remainder = divmod(numerator * 4 * TICKS_PER_BEAT, denominator)
    if remainder:
        raise ValueError("fractional beat is not exactly representable in ticks")
    return beats * TICKS_PER_BEAT + fractional_ticks


def parse_length_command(command: str) -> int:
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split()
    if parts:
        parts[0] = resolve_keyword(parts[0], ("length",))
    if len(parts) != 2:
        raise ValueError("use 'length {beats|m/n|beats+m/n|beats-m/n}'")
    length_ticks = parse_musical_length(parts[1])
    if length_ticks <= 0:
        raise ValueError("loop length must be greater than zero")
    return length_ticks


def _parse_tape_extent_command(
    command: str, operation: Literal["extend", "trim"]
) -> TapeExtentCommand:
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split()
    if parts:
        parts[0] = resolve_keyword(parts[0], (operation,))
    if len(parts) < 2:
        raise ValueError(
            f"use '{operation} [=]duration"
            + ("|[=]Nn|[=]Ng" if operation == "trim" else "")
            + " [start|end]'"
        )

    argument = parts[1]
    absolute = argument.startswith("=")
    if absolute:
        argument = argument[1:]
    if not argument:
        raise ValueError("extent amount must not be empty")

    unit: Literal["duration", "note", "gesture"] = "duration"
    count_match = _MATERIAL_COUNT.fullmatch(argument)
    if count_match is not None:
        if operation != "trim":
            raise ValueError("extend accepts durations only")
        quantity = int(count_match.group("count"))
        if quantity <= 0:
            raise ValueError("material count must be greater than zero")
        unit = "note" if count_match.group("unit") == "n" else "gesture"
    else:
        quantity = parse_musical_length(argument)
        if quantity <= 0:
            raise ValueError(f"{operation} amount must be greater than zero")

    edge: Literal["start", "end"] = "end"
    rest_policy: Literal["retain", "discard"] = "retain"
    remaining = parts[2:]
    if remaining and remaining[0] in ("start", "end"):
        edge_token = remaining.pop(0)
        edge = "start" if edge_token == "start" else "end"
    if remaining and operation == "trim" and remaining[0] in ("retain", "discard"):
        rest_token = remaining.pop(0)
        rest_policy = "retain" if rest_token == "retain" else "discard"
    if remaining:
        raise ValueError(
            f"use '{operation} [=]duration"
            + ("|[=]Nn|[=]Ng" if operation == "trim" else "")
            + " [start|end] [retain|discard]'"
        )

    return TapeExtentCommand(
        operation,
        quantity,
        absolute,
        edge,
        unit,
        rest_policy,
    )


def parse_trim_command(
    command: str,
) -> TapeExtentCommand | ContentTrimCommand:
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split()
    if (
        len(parts) == 2
        and parts[1] in ("start", "end", "both")
        and resolve_keyword(parts[0], ("trim",)) == "trim"
    ):
        return ContentTrimCommand(parts[1])
    return _parse_tape_extent_command(command, "trim")


def parse_extend_command(command: str) -> TapeExtentCommand:
    return _parse_tape_extent_command(command, "extend")


def parse_phase_navigation_command(command: str) -> PhaseNavigationCommand:
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split()
    if len(parts) not in (2, 3):
        raise ValueError("use 'forward|rewind|position duration|Nn|Ng|Nr [immediate]'")
    immediate = len(parts) == 3
    if immediate:
        resolve_keyword(parts[2], ("immediate",))
    operation = resolve_keyword(parts[0], ("forward", "rewind", "position"))
    if operation not in ("forward", "rewind", "position"):
        raise ValueError("invalid phase navigation operation")
    match = _PHASE_MATERIAL_COUNT.fullmatch(parts[1])
    if match:
        units: dict[str, Literal["note", "gesture", "rest"]] = {
            "n": "note", "g": "gesture", "r": "rest"
        }
        return PhaseNavigationCommand(operation, int(match.group("count")), units[match.group("unit")], immediate)
    return PhaseNavigationCommand(operation, parse_musical_length(parts[1]), "duration", immediate)


def parse_copy_command(command: str) -> int:
    """Parse ``copy {1-4}`` and return the zero-based source channel."""
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split()
    if parts:
        parts[0] = resolve_keyword(parts[0], ("copy",))
    if len(parts) != 2:
        raise ValueError("use 'copy {1-4}' to copy that channel's loop to the focused channel")
    if not parts[1].isdigit() or not 1 <= int(parts[1]) <= CHANNEL_COUNT:
        raise ValueError("copy source must be a channel from 1 to 4")
    return int(parts[1]) - 1


def parse_bpm_command(command: str) -> float | BpmTransitionCommand:
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split()
    if len(parts) not in (2, 3):
        raise ValueError("use 'bpm {value} [seconds]' or 'tempo {value} [seconds]'")
    resolve_keyword(parts[0], ("bpm", "tempo"))
    if not _NUMERIC_ARGUMENT.fullmatch(parts[1]):
        raise ValueError(f"BPM must be a number between 1 and {MAX_BPM}")
    bpm = float(parts[1])
    if not 1 <= bpm <= MAX_BPM:
        raise ValueError(f"BPM must be between 1 and {MAX_BPM}")
    if len(parts) == 3:
        if not _NUMERIC_ARGUMENT.fullmatch(parts[2]):
            raise ValueError("transition seconds must be a positive finite number")
        seconds = float(parts[2])
        return BpmTransitionCommand(bpm, seconds)
    return bpm


def parse_midi_output_command(command: str) -> tuple[str, str]:
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split()
    if len(parts) != 2:
        raise ValueError(
            "use 'transport off|on|auto' or 'clock off|on|auto'"
        )
    target = resolve_keyword(parts[0], ("transport", "clock"))
    mode = resolve_keyword(parts[1], MIDI_OUTPUT_MODES)
    return target, mode


def parse_reset_command(command: str) -> ResetCommand:
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split()
    if parts:
        parts[0] = resolve_keyword(parts[0], ("reset",))
    if len(parts) > 1:
        parts[1] = resolve_keyword(parts[1], RESET_MODES)
    if parts == ["reset", "off"]:
        return ResetCommand(ResetMode.OFF)
    if parts == ["reset", "loop"]:
        return ResetCommand(ResetMode.LOOP)
    if parts == ["reset", "transport"]:
        return ResetCommand(ResetMode.TRANSPORT)
    if parts[:2] == ["reset", "beat"] and len(parts) in (2, 3):
        interval = (
            TICKS_PER_BEAT
            if len(parts) == 2
            else parse_musical_length(parts[2])
        )
        if interval <= 0:
            raise ValueError("reset beat interval must be greater than zero")
        return ResetCommand(ResetMode.BEAT, interval / TICKS_PER_BEAT)
    raise ValueError(
        "use 'reset off', 'reset beat [length]', 'reset loop', or 'reset transport'"
    )


def parse_recording_sync_command(command: str) -> RecordingSyncCommand:
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split()
    if parts:
        parts[0] = resolve_keyword(parts[0], ("start", "stop", "reference"))
    if len(parts) > 1 and parts[0] in ("start", "stop"):
        modes = (
            RECORDING_START_MODES
            if parts[0] == "start"
            else RECORDING_STOP_MODES
        )
        parts[1] = resolve_keyword(parts[1], modes)
    if len(parts) == 2 and parts[0] == "reference":
        try:
            channel = int(parts[1])
        except ValueError as error:
            raise ValueError(
                f"use 'reference 1' through 'reference {CHANNEL_COUNT}'"
            ) from error
        if not 1 <= channel <= CHANNEL_COUNT:
            raise ValueError(
                f"reference channel must be between 1 and {CHANNEL_COUNT}"
            )
        return RecordingSyncCommand(reference_channel=channel - 1)

    if parts[:2] == ["stop", "after"] and len(parts) == 3:
        duration_ticks = parse_musical_length(parts[2])
        if duration_ticks <= 0:
            raise ValueError("stop duration must be greater than zero")
        return RecordingSyncCommand(
            stop_mode=RecordingStopMode.AFTER_DURATION,
            stop_after_ticks=duration_ticks,
        )

    if parts[0:2] == ["stop", "beat"] and len(parts) == 3:
        raise ValueError(
            "use 'stop beat' or 'stop after {beats|m/n|beats+m/n|beats-m/n}'"
        )

    if parts[:2] == ["stop", "gesture"]:
        suffix = parts[2:]
        if suffix and _NUMERIC_ARGUMENT.fullmatch(suffix[-1]) is None:
            suffix[-1] = (
                "cycle"
                if suffix[-1] == "cyc"
                else resolve_keyword(suffix[-1], RECORDING_CYCLE_KEYWORDS)
            )
        cycle = bool(suffix and suffix[-1] == "cycle")
        count_parts = suffix[:-1] if cycle else suffix
        if len(count_parts) > 1:
            raise ValueError("use 'stop gesture [N] [cycle|cyc]'")
        count = 1
        if count_parts:
            if re.fullmatch(r"[0-9]+", count_parts[0]) is None or int(
                count_parts[0]
            ) < 1:
                raise ValueError(
                    "synchronization count must be a positive whole number"
                )
            count = int(count_parts[0])
        return RecordingSyncCommand(
            stop_mode=RecordingStopMode.NEXT_GESTURE,
            stop_gesture_count=count,
            stop_gesture_cycle=cycle,
        )

    if (
        len(parts) not in (2, 3)
        or parts[0] not in ("start", "stop")
        or (len(parts) == 3 and parts[1] not in ("beat", "gesture"))
    ):
        raise ValueError(
            "use 'start immediate|beat [N]|gesture [N]|loop|transport', "
            "'stop immediate|beat|after {beats|m/n|beats+m/n|beats-m/n}|gesture [N]|loop|transport', "
            "or 'reference 1-4'"
        )

    start_modes = {
        "immediate": RecordingStartMode.IMMEDIATE,
        "beat": RecordingStartMode.NEXT_BEAT,
        "gesture": RecordingStartMode.NEXT_GESTURE,
        "loop": RecordingStartMode.NEXT_REFERENCE_LOOP_START,
        "transport": RecordingStartMode.MIDI_TRANSPORT,
    }
    stop_modes = {
        "immediate": RecordingStopMode.IMMEDIATE,
        "beat": RecordingStopMode.NEXT_BEAT,
        "gesture": RecordingStopMode.NEXT_GESTURE,
        "loop": RecordingStopMode.NEXT_REFERENCE_LOOP_START,
        "transport": RecordingStopMode.MIDI_TRANSPORT,
    }
    beat_count = None
    gesture_count = 1 if parts[1] == "gesture" else None
    if len(parts) == 3:
        if re.fullmatch(r"[0-9]+", parts[2]) is None or int(parts[2]) < 1:
            raise ValueError("synchronization count must be a positive whole number")
        count = int(parts[2])
        if parts[1] == "beat":
            beat_count = count
        else:
            gesture_count = count
    if parts[0] == "start" and parts[1] in start_modes:
        return RecordingSyncCommand(
            start_mode=start_modes[parts[1]],
            start_beat_count=beat_count,
            start_gesture_count=gesture_count,
        )
    if parts[0] == "stop" and parts[1] in stop_modes:
        return RecordingSyncCommand(
            stop_mode=stop_modes[parts[1]],
            stop_gesture_count=gesture_count,
        )
    choices = (
        "immediate|beat [N]|gesture [N]|loop|transport"
        if parts[0] == "start"
        else "immediate|beat|after {beats|m/n|beats+m/n|beats-m/n}|gesture [N]|loop|transport"
    )
    raise ValueError(f"invalid {parts[0]} mode; choose {choices}")


def parse_session_command(command: str) -> SessionCommand:
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split(maxsplit=2)
    if len(parts) < 2:
        raise ValueError("use 'session save [name]' or 'session load [name]'")
    resolve_keyword(parts[0], ("session",))
    operation = resolve_keyword(parts[1], ("save", "load"))
    if len(parts) == 2:
        if operation == "load":
            raise ValueError("session load requires a filename")
        return SessionCommand(operation, None)
    name = command.strip().split(maxsplit=2)[2].strip()
    if not name:
        raise ValueError("session name cannot be empty")
    if len(name) > 255:
        raise ValueError("session name must be at most 255 characters")
    return SessionCommand(operation, name)


class ProfileCommand(NamedTuple):
    operation: str
    name: str | None


def parse_profile_command(command: str) -> ProfileCommand:
    """Parse profile save/load commands, allowing save without a filename."""
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split(maxsplit=2)
    if len(parts) < 2:
        raise ValueError("use 'profile save [name]' or 'profile load [name]'")
    resolve_keyword(parts[0], ("profile",))
    operation = resolve_keyword(parts[1], ("save", "load"))
    if len(parts) == 2:
        if operation == "load":
            raise ValueError("profile load requires a filename")
        return ProfileCommand(operation, None)
    name = command.strip().split(maxsplit=2)[2].strip()
    if not name:
        raise ValueError("profile name cannot be empty")
    if len(name) > 255:
        raise ValueError("profile name must be at most 255 characters")
    return ProfileCommand(operation, name)


@dataclass(frozen=True)
class MuteCommand:
    mute_all: bool


@dataclass(frozen=True)
class TransposeCommand:
    offset: int | None = None
    direction: str | None = None


def parse_mute_command(command: str) -> MuteCommand:
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split()
    if not parts:
        raise ValueError("mute command cannot be empty")
    resolve_keyword(parts[0], ("mute",))
    if len(parts) == 1:
        raise ValueError("use 'mute all' or 'mute off'")
    mute_target = resolve_keyword(parts[1], MUTE_TARGETS)
    if len(parts) > 2:
        raise ValueError("unexpected arguments after mute command")
    return MuteCommand(mute_all=(mute_target == "all"))


def parse_coalesce_command(command: str) -> bool:
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    parts = command.strip().lower().split()
    if not parts:
        raise ValueError("coalesce command cannot be empty")
    resolve_keyword(parts[0], ("coalesce",))
    if len(parts) == 1:
        return True
    resolve_keyword(parts[1], COALESCE_TARGETS)
    if len(parts) > 2:
        raise ValueError("unexpected arguments after coalesce command")
    return False


def parse_transpose_command(command: str) -> TransposeCommand:
    """Parse transposition commands: +N, -N, +, or -.

    Numerical commands (+N, -N) set an absolute offset.
    Direction-only commands (+, -) arm MIDI-assisted selection.
    """
    if not isinstance(command, str):
        raise TypeError("command must be a string")
    command = command.strip()
    if not command:
        raise ValueError("transpose command cannot be empty")

    if command == "+":
        return TransposeCommand(direction="+")
    if command == "-":
        return TransposeCommand(direction="-")

    if command[0] in "+-":
        try:
            return TransposeCommand(offset=int(command))
        except ValueError:
            raise ValueError(
                "transpose command must be +, -, +N, or -N (where N is an integer)"
            )

    raise ValueError(
        "transpose command must be +, -, +N, or -N (where N is an integer)"
    )


__all__ = [
    "BpmTransitionCommand",
    "ContentTrimCommand",
    "parse_bpm_command",
    "parse_length_command",
    "parse_trim_command",
    "parse_extend_command",
    "parse_phase_navigation_command",
    "parse_copy_command",
    "parse_midi_output_command",
    "parse_musical_length",
    "TapeExtentCommand",
    "RecordingSyncCommand",
    "ResetCommand",
    "MidiConfigCommand",
    "MidiOutputCommand",
    "SessionCommand",
    "ProfileCommand",
    "MuteCommand",
    "TransposeCommand",
    "parse_recording_sync_command",
    "parse_reset_command",
    "parse_session_command",
    "parse_profile_command",
    "parse_mute_command",
    "parse_coalesce_command",
    "parse_transpose_command",
    "resolve_keyword",
]
