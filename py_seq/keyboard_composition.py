"""Contextual physical-key command composition for the Pygame interface."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .gui_runtime import GuiIntentKind, GuiIntentValue
from .recording_commands import parse_musical_length, parse_transpose_command


_DENOMINATORS = {
    "1": 12,
    "2": 2,
    "3": 3,
    "4": 4,
    "5": 5,
    "6": 6,
    "7": 24,
    "8": 8,
    "9": 16,
    "0": 32,
}

_COLORS = {
    "gold": (216, 181, 75),
    "blue": (114, 182, 219),
    "green": (120, 185, 154),
    "orange": (231, 164, 92),
    "teal": (76, 166, 160),
    "violet": (180, 154, 217),
    "rose": (217, 133, 145),
    "gray": (144, 149, 157),
    "charcoal": (82, 90, 102),
}

_KEYCAPS = {
    "Q": ("GLB", "gold"),
    "W": ("STA", "blue"),
    "E": ("STP", "blue"),
    "A": ("IMM", "blue"),
    "S": ("BT", "blue"),
    "D": ("GST", "blue"),
    "Z": ("NT", "blue"),
    "X": ("TRN", "blue"),
    "R": ("RST", "green"),
    "F": ("CYC", "green"),
    "C": ("CLR", "green"),
    "T": ("TRM", "orange"),
    "V": ("EXT", "orange"),
    "Y": ("FWD", "teal"),
    "G": ("ABS", "teal"),
    "B": ("BWD", "teal"),
    "U": ("OVD", "violet"),
    "I": ("OVR", "violet"),
    "H": ("PRT", "violet"),
    "J": ("ERS", "violet"),
    "K": ("UND", "violet"),
    "N": ("TPS", "violet"),
    "M": ("MUT", "violet"),
    "O": ("RSP", "rose"),
    "L": ("REF", "rose"),
    "P": ("LCK", "rose"),
    "ENTER": ("ENT", "charcoal"),
}


@dataclass(frozen=True, slots=True)
class Keycap:
    physical: str
    concept: str
    color: tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class CompositionFeedback:
    scope: str
    keycaps: tuple[Keycap, ...]
    message: str
    state: str


@dataclass(frozen=True, slots=True)
class KeyboardCommand:
    kind: GuiIntentKind
    channel_id: str | None = None
    value: GuiIntentValue = None
    bank_msb: int | None = None


@dataclass(frozen=True, slots=True)
class CompositionResult:
    command: KeyboardCommand | None
    pending: bool
    error: str | None
    feedback: CompositionFeedback | None


class KeyboardComposer:
    """Parse physical key sequences without executing partial compositions."""

    def __init__(
        self,
        parse_command: Callable[..., KeyboardCommand],
    ) -> None:
        self._parse_command = parse_command
        self._tokens: list[str] = []
        self._keycaps: list[Keycap] = []
        self._target_channel_id: str | None = None
        self._invalid_error: str | None = None
        self.feedback: CompositionFeedback | None = None

    @property
    def pending(self) -> bool:
        return bool(self._tokens)

    def cancel(self) -> CompositionFeedback | None:
        feedback = None
        if self._tokens:
            feedback = self._make_feedback("Cancelled", "cancelled")
        self._clear_pending()
        if feedback is not None:
            self.feedback = feedback
        return feedback

    def backspace(self) -> CompositionResult:
        if self._tokens:
            self._tokens.pop()
            self._keycaps.pop()
            self._invalid_error = None
            if self._tokens:
                self.feedback = self._make_feedback(
                    self._pending_message(), "pending"
                )
                return CompositionResult(None, True, None, self.feedback)
            self._target_channel_id = None
            self.feedback = None
        return CompositionResult(None, False, None, self.feedback)

    def should_interrupt(self, key: str, *, shifted: bool) -> bool:
        if not self._tokens:
            return False
        token, _ = self._normalize(key, shifted)
        if self._tokens == ["Q"] and token == "M":
            return False
        if token in {
            "M",
            "SHIFT+M",
            "U",
            "SHIFT+U",
            "I",
            "H",
            "K",
            "N",
            "P",
            "C",
            "L",
        }:
            preserves_trigger_context = self._tokens in (
                ["W"],
                ["E"],
                ["F"],
            ) and token in {"C", "L"}
            return not preserves_trigger_context
        return False

    def press(
        self,
        key: str,
        *,
        shifted: bool,
        selected_channel_id: str,
    ) -> CompositionResult:
        if self._invalid_error is not None:
            self._clear_pending()
        token, keycaps = self._normalize(key, shifted)
        if not self._tokens:
            self.feedback = None
            self._target_channel_id = (
                None if token == "SHIFT+M" else selected_channel_id
            )
        self._tokens.append(token)
        self._keycaps.extend(keycaps)
        try:
            outcome = self._interpret(tuple(self._tokens))
        except (TypeError, ValueError) as error:
            self._invalid_error = str(error)
            feedback = self._make_feedback(self._invalid_error, "invalid")
            self.feedback = feedback
            return CompositionResult(None, True, str(error), self.feedback)
        if outcome is None:
            self.feedback = self._make_feedback(
                self._pending_message(), "pending"
            )
            return CompositionResult(None, True, None, self.feedback)
        if outcome == "enter":
            self.feedback = self._make_feedback(
                "Awaiting Enter", "pending"
            )
            return CompositionResult(None, True, None, self.feedback)
        if not isinstance(outcome, tuple):
            raise RuntimeError("keyboard parser returned an unsupported state")

        try:
            command = self._to_command(outcome)
        except (TypeError, ValueError) as error:
            self._invalid_error = str(error)
            feedback = self._make_feedback(self._invalid_error, "invalid")
            self.feedback = feedback
            return CompositionResult(None, True, str(error), self.feedback)
        self.feedback = self._make_feedback("Command applied", "applied")
        self._clear_pending()
        return CompositionResult(command, False, None, self.feedback)

    def commit(self) -> CompositionResult:
        if not self._tokens:
            return CompositionResult(None, False, None, self.feedback)
        if self._invalid_error is not None:
            error = self._invalid_error
            feedback = self._make_feedback(error, "invalid")
            self._clear_pending()
            self.feedback = feedback
            return CompositionResult(None, False, error, self.feedback)
        try:
            outcome = self._interpret(tuple(self._tokens), commit=True)
            if outcome is None or outcome == "enter":
                message = (
                    "Missing musical unit"
                    if self._tokens[0] in {"T", "V", "E", "W", "F"}
                    and any(token.isdigit() or token.startswith("FRACTION:") for token in self._tokens)
                    else "Incomplete command"
                )
                raise ValueError(message)
            if not isinstance(outcome, tuple):
                raise RuntimeError("keyboard parser returned an unsupported state")
            command = self._to_command(outcome)
        except (TypeError, ValueError) as error:
            feedback = self._make_feedback(str(error), "invalid")
            self._clear_pending()
            self.feedback = feedback
            return CompositionResult(None, False, str(error), self.feedback)
        self.feedback = self._make_feedback("Command applied", "applied")
        self._clear_pending()
        return CompositionResult(command, False, None, self.feedback)

    def set_applied_message(self, message: str) -> None:
        if self.feedback is not None:
            self.feedback = CompositionFeedback(
                self.feedback.scope,
                self.feedback.keycaps,
                message,
                "applied",
            )

    def _normalize(self, key: str, shifted: bool) -> tuple[str, tuple[Keycap, ...]]:
        if key.isdigit():
            if shifted:
                denominator = _DENOMINATORS[key]
                cap = Keycap(
                    f"SHIFT+{key}",
                    f"/{denominator}",
                    _COLORS["gray"],
                )
                return f"FRACTION:{denominator}", (cap,)
            return key, (Keycap(key, "", _COLORS["gray"]),)
        if key == "-":
            return key, (Keycap("-", "", _COLORS["gray"]),)
        letter = key.upper()
        if shifted and letter in {"M", "R", "U", "Y", "B", "G"}:
            concept, color = _KEYCAPS[letter]
            if letter in {"M", "U"}:
                modifier = Keycap("SHIFT", "SHF", _COLORS["charcoal"])
                return f"SHIFT+{letter}", (
                    modifier,
                    Keycap(letter, concept, _COLORS[color]),
                )
            return f"SHIFT+{letter}", (
                Keycap(f"SHIFT+{letter}", concept, _COLORS[color]),
            )
        if letter not in _KEYCAPS:
            raise ValueError(f"Unsupported key {key!r}")
        concept, color = _KEYCAPS[letter]
        return letter, (Keycap(letter, concept, _COLORS[color]),)

    def _make_feedback(self, message: str, state: str) -> CompositionFeedback:
        global_scope = bool(self._tokens and self._tokens[0] == "Q")
        scope = "GLOBAL" if global_scope else (
            f"CH {int(self._target_channel_id.split('-')[-1])}"
            if self._target_channel_id
            else ""
        )
        return CompositionFeedback(scope, tuple(self._keycaps), message, state)

    def _pending_message(self) -> str:
        first = self._tokens[0]
        if first in {"T", "V", "E", "W"} and any(
            token.isdigit() or token.startswith("FRACTION:")
            for token in self._tokens
        ):
            return "Awaiting musical unit"
        if first == "Q":
            return "Global tempo command pending"
        if first == "J":
            return "Awaiting erase mode"
        if first in {"F", "Y", "B", "G"}:
            return "Awaiting quantity or unit"
        if first in {"W", "E"}:
            return "Awaiting trigger condition"
        return "Command pending"

    def _clear_pending(self) -> None:
        self._tokens.clear()
        self._keycaps.clear()
        self._target_channel_id = None
        self._invalid_error = None

    def _to_command(
        self, command: tuple[str, str | None, str]
    ) -> KeyboardCommand:
        text, channel_id, _message = command
        direct: dict[str, tuple[GuiIntentKind, GuiIntentValue]] = {
            "clear-triggers": (GuiIntentKind.CLEAR_TRIGGERS, None),
            "overwrite-on": (GuiIntentKind.OVERWRITE, True),
            "pitch-replace": (GuiIntentKind.PITCH_REPLACE_TOGGLE, None),
            "phase-lock": (GuiIntentKind.PHASE_LOCK_TOGGLE, None),
            "mute-selected": (GuiIntentKind.MUTE_TOGGLE, None),
        }
        if text in direct:
            kind, value = direct[text]
            target = None if text == "clear-triggers" else channel_id
            return KeyboardCommand(kind, target, value)
        if text == "transpose-arm":
            return KeyboardCommand(
                GuiIntentKind.TRANSPOSE,
                channel_id,
                parse_transpose_command("+"),
            )
        return self._parse_command(
            text,
            selected_channel_id=channel_id or "channel-1",
        )

    def _interpret(
        self,
        tokens: tuple[str, ...],
        *,
        commit: bool = False,
    ) -> tuple[str, str | None, str] | str | None:
        first = tokens[0]
        rest = tokens[1:]
        channel = self._target_channel_id

        if first == "Q":
            if not rest:
                return None
            if rest == ("M",):
                return ("mute all", None, "All channels muted")
            if rest[0].isdigit():
                return self._tempo(rest, commit)
            raise ValueError("Q expects M or a tempo value")

        direct = {
            "R": ("reset", channel, "Reset"),
            "SHIFT+R": ("reset hard", channel, "Hard reset"),
            "C": ("clear-triggers", channel, "Clear triggers"),
            "U": ("record overdub", channel, "Overdub"),
            "SHIFT+U": ("coalesce", channel, "Coalescing overdub"),
            "I": ("overwrite-on", channel, "Overwrite"),
            "H": ("pitch-replace", channel, "Pitch replace"),
            "K": ("undo", channel, "Undo"),
            "N": ("transpose-arm", channel, "Transpose"),
            "M": ("mute-selected", channel, "Channel mute"),
            "SHIFT+M": ("mute off", None, "All channels unmuted"),
            "P": ("phase-lock", channel, "Phase lock"),
            "L": ("reference", channel, "Reference loop"),
        }
        if not rest and first in direct:
            return direct[first]
        if first in direct and rest:
            raise ValueError(f"{first} does not accept additional keys")

        if first == "F":
            return self._reset_configuration(rest)
        if first in ("W", "E"):
            return self._trigger(first, rest)
        if first in ("T", "V"):
            return self._extent(first, rest)
        if first in ("Y", "B", "G", "SHIFT+Y", "SHIFT+B", "SHIFT+G"):
            return self._phase(first, rest)
        if first == "J":
            if not rest:
                return None
            if rest == ("Z",):
                return ("record erase note", channel, "Erase note mode")
            if rest == ("D",):
                return ("record erase gesture", channel, "Erase gesture mode")
            if rest == ("J",):
                return ("record punch", channel, "Punch mode")
            raise ValueError("J accepts Z, D, or J")
        if first == "SHIFT+M":
            return ("mute off", None, "All channels unmuted")
        if first.isdigit() or first.startswith("FRACTION:") or first == "-":
            raise ValueError("A command must begin with an operation key")
        raise ValueError(f"Unsupported command beginning with {first}")

    def _tempo(
        self,
        tokens: tuple[str, ...],
        commit: bool,
    ) -> tuple[str, str | None, str] | str | None:
        separator = next((i for i, token in enumerate(tokens) if token == "Y"), None)
        if separator is None and all(token.isdigit() for token in tokens):
            return "enter" if not commit else (
                f"bpm {''.join(tokens)}",
                None,
                "Tempo",
            )
        if separator is not None:
            if separator == 0 or separator == len(tokens) - 1:
                return None
            target, duration = tokens[:separator], tokens[separator + 1 :]
            if not all(token.isdigit() for token in (*target, *duration)):
                raise ValueError("Tempo and transition duration must be numeric")
            if not commit:
                return "enter"
            return (
                f"bpm {''.join(target)} {''.join(duration)}",
                None,
                "Tempo transition",
            )
        raise ValueError("Q expects M or a tempo value")

    def _trigger(
        self, operation: str, rest: tuple[str, ...]
    ) -> tuple[str, str | None, str] | None:
        prefix = "start" if operation == "W" else "stop"
        channel = self._target_channel_id
        if not rest:
            return None
        if rest == ("C",):
            return ("clear-triggers", channel, "Clear triggers")
        if rest == ("A",):
            return (f"{prefix} immediate", channel, f"{prefix.title()} immediate")
        if rest == ("L",):
            return (f"{prefix} loop", channel, f"{prefix.title()} at reference loop")
        if rest == ("X",):
            return (
                f"{prefix} transport",
                channel,
                f"{prefix.title()} at MIDI transport",
            )
        if rest == ("S",):
            return (f"{prefix} beat", channel, f"{prefix.title()} at beat")
        if rest == ("D",):
            return (f"{prefix} gesture", channel, f"{prefix.title()} at gesture")
        if rest == ("Z",):
            raise ValueError("Note-based recording triggers are not supported")
        if rest[0] == "F":
            if operation != "E":
                raise ValueError("Cyclic modifier is only supported for stop")
            if len(rest) == 1:
                return None
            if self._is_incomplete_quantity(rest[1:]):
                return None
            if rest[-1] != "D":
                raise ValueError("Cyclic stop requires a gesture unit")
            count = self._number(rest[1:-1], default=1)
            return (f"stop gesture {count} cycle", channel, "Cyclic gesture stop")

        tokens = rest
        duration = self._duration(tokens)
        if duration is not None:
            if operation == "W":
                raise ValueError("Start triggers do not accept duration values")
            return (f"stop after {duration}", channel, "Stop after duration")
        if tokens[-1] in ("S", "D"):
            count = self._number(tokens[:-1], default=1)
            if tokens[-1] == "S":
                if operation == "W":
                    return (f"start beat {count}", channel, "Start after beats")
                if count == 1:
                    return ("stop beat", channel, "Stop at next beat")
                return (f"stop after {count}", channel, "Stop after beats")
            return (
                f"{prefix} gesture {count}",
                channel,
                f"{prefix.title()} after gestures",
            )
        if self._is_incomplete_quantity(tokens):
            return None
        raise ValueError(f"Invalid {prefix} trigger")

    def _reset_configuration(
        self, rest: tuple[str, ...]
    ) -> tuple[str, str | None, str] | None:
        if not rest:
            return None
        if rest == ("C",):
            return ("reset off", None, "Automatic reset off")
        if rest == ("L",):
            return ("reset loop", None, "Reset at reference loop")
        if rest == ("X",):
            return ("reset transport", None, "Reset at MIDI transport")
        duration = self._duration(rest)
        if duration is not None:
            return (f"reset beat {duration}", None, "Automatic beat reset")
        if rest[-1] == "S":
            count = self._number(rest[:-1], default=1)
            return (f"reset beat {count}", None, "Automatic beat reset")
        if self._is_incomplete_quantity(rest):
            return None
        raise ValueError("F expects a beat, duration, L, X, or C")

    def _extent(
        self, operation: str, rest: tuple[str, ...]
    ) -> tuple[str, str | None, str] | None:
        name = "trim" if operation == "T" else "extend"
        channel = self._target_channel_id
        if operation == "T":
            if rest == ("O",):
                return ("trim both", channel, "Trim rest space")
            if rest in (("B", "O"), ("Y", "O")):
                edge = "start" if rest[0] == "B" else "end"
                return (f"trim {edge}", channel, f"Trim {edge} rest space")
        absolute = bool(rest and rest[0] == "G")
        tokens = rest[1:] if absolute else rest
        if not tokens:
            return None
        duration = self._duration(tokens)
        if duration is not None:
            amount = f"={duration}" if absolute else duration
            return (f"{name} {amount}", channel, f"{name.title()} duration")
        unit = tokens[-1] if tokens else ""
        if unit in ("Z", "D") and operation == "T":
            count = self._number(tokens[:-1], default=1)
            suffix = "n" if unit == "Z" else "g"
            amount = f"={count}{suffix}" if absolute else f"{count}{suffix}"
            return (f"trim {amount}", channel, "Trim notes" if unit == "Z" else "Trim gestures")
        if unit == "S":
            count = self._number(tokens[:-1], default=1)
            amount = f"={count}" if absolute else str(count)
            return (f"{name} {amount}", channel, f"{name.title()} beats")
        if unit in ("Z", "D") and operation == "V":
            raise ValueError("Extend accepts durations only")
        if self._is_incomplete_quantity(tokens):
            return None
        if operation == "T" and tokens == ("B",):
            return None
        if operation == "T" and tokens == ("Y",):
            return None
        raise ValueError(f"Invalid {name} command")

    def _phase(
        self, operation: str, rest: tuple[str, ...]
    ) -> tuple[str, str | None, str] | None:
        channel = self._target_channel_id
        immediate = operation.startswith("SHIFT+")
        base = operation[-1] if immediate else operation
        direction = {"Y": "forward", "B": "rewind", "G": "position"}[base]
        tokens = rest
        if tokens and tokens[0] == "A":
            immediate = True
            tokens = tokens[1:]
        if not tokens:
            return None
        if tokens[-1] in ("S", "D", "Z", "O"):
            unit_key = tokens[-1]
            unit = {"S": "duration", "D": "gesture", "Z": "note", "O": "rest"}[
                unit_key
            ]
            quantity_tokens = tokens[:-1]
            allow_zero = direction == "position" and unit == "duration"
            quantity = self._number(
                quantity_tokens,
                default=1,
                allow_zero=allow_zero,
            )
            return (
                f"{direction} {quantity}{'n' if unit == 'note' else 'g' if unit == 'gesture' else 'r' if unit == 'rest' else ''}"
                + (" immediate" if immediate else ""),
                channel,
                f"{'Immediate ' if immediate else ''}{direction.title()} {quantity} {unit}",
            )
        duration = self._duration(tokens)
        if duration is not None:
            return (
                f"{direction} {duration}" + (" immediate" if immediate else ""),
                channel,
                f"{'Immediate ' if immediate else ''}{direction.title()} {duration}",
            )
        if self._is_incomplete_quantity(tokens):
            return None
        raise ValueError("Phase commands require a quantity and musical unit")

    def _duration(self, tokens: tuple[str, ...]) -> str | None:
        if not tokens:
            return None
        fractions = [i for i, token in enumerate(tokens) if token.startswith("FRACTION:")]
        if fractions:
            index = fractions[0]
            if index != len(tokens) - 1 or len(fractions) != 1:
                raise ValueError("Fraction denominator must terminate the duration")
            denominator = tokens[index].split(":", 1)[1]
            numerator_tokens = tokens[:index]
            whole = ""
            if "-" in numerator_tokens:
                separator = numerator_tokens.index("-")
                whole_tokens = numerator_tokens[:separator]
                numerator_tokens = numerator_tokens[separator + 1 :]
                whole = "".join(whole_tokens) + "-"
                if not whole_tokens:
                    raise ValueError("Mixed duration requires whole beats before '-'")
            if any(not token.isdigit() for token in numerator_tokens):
                raise ValueError("Invalid fraction numerator")
            numerator = "".join(numerator_tokens) or "1"
            parse_musical_length(f"{whole}{numerator}/{denominator}")
            return f"{whole}{numerator}/{denominator}"
        if "-" in tokens:
            if tokens.count("-") != 1 or tokens[-1] == "-":
                return None
            separator = tokens.index("-")
            if not all(token.isdigit() for token in tokens[:separator] + tokens[separator + 1 :]):
                raise ValueError("Invalid mixed duration")
            return None
        return None

    @staticmethod
    def _number(
        tokens: tuple[str, ...], *, default: int, allow_zero: bool = False
    ) -> int:
        if not tokens:
            return default
        if not all(token.isdigit() for token in tokens):
            raise ValueError("Quantity must be a whole number")
        value = int("".join(tokens))
        if value < 0 or (value == 0 and not allow_zero):
            raise ValueError("Quantity must be greater than zero")
        return value

    @staticmethod
    def _is_incomplete_quantity(tokens: tuple[str, ...]) -> bool:
        return all(token.isdigit() or token == "-" for token in tokens)
