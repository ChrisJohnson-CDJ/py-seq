"""Session serialization and deserialization for MIDI loop persistence."""

from __future__ import annotations

import json
import os
import tempfile
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
import re

from interval_resolver import RecordMode
from .four_channel_session import (
    CHANNEL_COUNT,
    TICKS_PER_BEAT,
    FourChannelSession,
    MidiRoute,
    RecordingState,
    RecordingStartMode,
    RecordingStopMode,
    ResetMode,
)
from .plugin_api import PluginBinding, PluginConfiguration, PluginError
from .midi_config import UnassignedMidiSink
from tape import IntervalInsert


_SESSION_FORMAT_VERSION = 3
_TWO_CHANNEL_FORMAT_VERSION = 4
SAVE_FORMAT_VERSION = 1
PROFILE_SUFFIX = ".profile.json"
SESSION_SUFFIX = ".session.json"


def sessions_dir() -> Path:
    """Return the common profile/session saves directory."""
    return saves_dir()


def session_file_path(name: str) -> Path:
    """Return the full path for a session file given its name."""
    if not isinstance(name, str):
        raise TypeError("session name must be a string")
    if not name or not name.strip():
        raise ValueError("session name cannot be empty")
    if "/" in name or "\\" in name or name.startswith("."):
        raise ValueError("session name contains invalid characters")
    base = name
    for suffix in (PROFILE_SUFFIX, SESSION_SUFFIX):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    return sessions_dir() / f"{base}{SESSION_SUFFIX}"


@dataclass(frozen=True)
class SessionSnapshot:
    """Immutable representation of a saved session."""

    version: int
    bpm: float
    ticks_per_beat: int
    channels: tuple[ChannelSnapshot, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.version, int) or self.version < 1:
            raise ValueError("version must be a positive integer")
        if isinstance(self.bpm, bool) or not isinstance(self.bpm, (int, float)):
            raise ValueError("bpm must be a number")
        if not 0 < self.bpm <= 300:
            raise ValueError("bpm must be between 0 and 300")
        if not isinstance(self.ticks_per_beat, int) or self.ticks_per_beat <= 0:
            raise ValueError("ticks_per_beat must be a positive integer")
        if len(self.channels) != (2 if self.version == _TWO_CHANNEL_FORMAT_VERSION else CHANNEL_COUNT):
            raise ValueError("channels do not match the session format")
        if not all(isinstance(ch, ChannelSnapshot) for ch in self.channels):
            raise ValueError("all channels must be ChannelSnapshot objects")


@dataclass(frozen=True)
class ChannelSnapshot:
    """Immutable representation of a channel's loop content."""

    length_ticks: int
    notes: tuple[NoteSnapshot, ...]
    phase_offset_ticks: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.length_ticks, int) or self.length_ticks < 0:
            raise ValueError("length_ticks must be a nonnegative integer")
        if not isinstance(self.notes, tuple):
            raise ValueError("notes must be a tuple")
        if not all(isinstance(note, NoteSnapshot) for note in self.notes):
            raise ValueError("all notes must be NoteSnapshot objects")
        if self.length_ticks == 0 and self.notes:
            raise ValueError("a zero-length loop cannot contain notes")
        if (
            isinstance(self.phase_offset_ticks, bool)
            or not isinstance(self.phase_offset_ticks, int)
            or self.phase_offset_ticks < 0
            or (
                self.phase_offset_ticks >= self.length_ticks
                if self.length_ticks
                else self.phase_offset_ticks != 0
            )
        ):
            raise ValueError("phase_offset_ticks must be normalized to the loop length")


@dataclass(frozen=True)
class NoteSnapshot:
    """Immutable representation of a note in a saved session."""

    start: int
    duration: int
    pitch: int
    velocity: int
    gesture_id: int

    def __post_init__(self) -> None:
        if not isinstance(self.start, int) or self.start < 0:
            raise ValueError("start must be a nonnegative integer")
        if not isinstance(self.duration, int) or self.duration <= 0:
            raise ValueError("duration must be a positive integer")
        if not isinstance(self.pitch, int) or not 0 <= self.pitch <= 127:
            raise ValueError("pitch must be an integer between 0 and 127")
        if not isinstance(self.velocity, int) or not 1 <= self.velocity <= 127:
            raise ValueError("velocity must be an integer between 1 and 127")
        if isinstance(self.gesture_id, bool) or not isinstance(self.gesture_id, int):
            raise TypeError("gesture_id must be an integer")


def snapshot_session(session: FourChannelSession) -> SessionSnapshot:
    """Create an immutable snapshot of the current session state.

    Args:
        session: The FourChannelSession to snapshot.

    Returns:
        A SessionSnapshot containing loop content and global tempo.

    Raises:
        ValueError: If the session is in an invalid state.
    """
    if not isinstance(session, FourChannelSession):
        raise TypeError("session must be a FourChannelSession")

    channel_snapshots = []
    for channel_index in range(session.channel_count):
        tape = session.tapes[channel_index]
        snapshot = tape.snapshot()

        notes = []
        for interval in snapshot.intervals:
            note = NoteSnapshot(
                start=interval.start,
                duration=interval.duration,
                pitch=interval.pitch,
                velocity=interval.velocity,
                gesture_id=interval.gesture_id,
            )
            notes.append(note)

        channel_snapshots.append(
            ChannelSnapshot(
                length_ticks=snapshot.length_ticks,
                notes=tuple(notes),
                phase_offset_ticks=session.phase_offset_tick(channel_index),
            )
        )

    return SessionSnapshot(
        version=_TWO_CHANNEL_FORMAT_VERSION if session.channel_count == 2 else _SESSION_FORMAT_VERSION,
        bpm=session.bpm,
        ticks_per_beat=TICKS_PER_BEAT,
        channels=tuple(channel_snapshots),
    )


def save_session(session: FourChannelSession, file_path: Path) -> None:
    """Save the current session to a JSON file.

    Saves atomically by writing to a temporary file and then renaming.
    Does not modify the session state.

    Args:
        session: The FourChannelSession to save.
        file_path: Path where the session should be saved.

    Raises:
        ValueError: If the session is in an invalid state.
        IOError: If the file cannot be written.
    """
    if not isinstance(file_path, Path):
        raise TypeError("file_path must be a Path")

    snapshot = snapshot_session(session)
    data = _serialize_snapshot(snapshot)

    if file_path.exists():
        existing = read_session_snapshot(file_path)
        if len(existing.channels) != session.channel_count:
            raise ValueError("cannot overwrite a session with a different channel count")

    file_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.NamedTemporaryFile(
        mode="w",
        dir=file_path.parent,
        suffix=".tmp",
        delete=False,
    ) as tmp_file:
        tmp_path = Path(tmp_file.name)
        try:
            json.dump(data, tmp_file, indent=2)
            tmp_file.flush()
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    try:
        tmp_path.replace(file_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def load_session(session: FourChannelSession, file_path: Path) -> None:
    """Load a saved session into the given FourChannelSession.

    Does not modify the session if the load fails. The session must have
    transport stopped and recording inactive.

    Args:
        session: The FourChannelSession to load into.
        file_path: Path to the saved session file.

    Raises:
        ValueError: If the session is not in a valid state for loading,
                   or if the file is invalid or incompatible.
        FileNotFoundError: If the file does not exist.
        IOError: If the file cannot be read.
    """
    if not isinstance(session, FourChannelSession):
        raise TypeError("session must be a FourChannelSession")
    if not isinstance(file_path, Path):
        raise TypeError("file_path must be a Path")

    if session.transport_running:
        raise ValueError("cannot load session while transport is running")
    if not session.recording_state.name == "IDLE":
        raise ValueError("cannot load session while recording is active")

    snapshot = read_session_snapshot(file_path)
    if len(snapshot.channels) != session.channel_count:
        raise ValueError("session channel count does not match the current session")
    _apply_snapshot_to_session(session, snapshot)
    session.invalidate_undo()


def read_session_snapshot(file_path: Path) -> SessionSnapshot:
    """Read and validate a session without changing a running session."""
    if not isinstance(file_path, Path):
        raise TypeError("file_path must be a Path")
    if not file_path.exists():
        raise FileNotFoundError(f"session file not found: {file_path}")

    try:
        with open(file_path, "r") as f:
            data = json.load(f)
    except (json.JSONDecodeError, ValueError) as e:
        raise ValueError(f"invalid session file format: {e}") from e

    try:
        snapshot = _deserialize_snapshot(data)
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError(f"invalid session snapshot: {e}") from e

    _validate_snapshot_compatibility(snapshot)

    return snapshot


def _serialize_snapshot(snapshot: SessionSnapshot) -> dict[str, Any]:
    """Convert a SessionSnapshot to a JSON-serializable dictionary."""
    return {
        "version": snapshot.version,
        "bpm": snapshot.bpm,
        "ticks_per_beat": snapshot.ticks_per_beat,
        "channels": [
            {
                "length_ticks": channel.length_ticks,
                "phase_offset_ticks": channel.phase_offset_ticks,
                "notes": [
                    {
                        "start": note.start,
                        "duration": note.duration,
                        "pitch": note.pitch,
                        "velocity": note.velocity,
                        "gesture_id": note.gesture_id,
                    }
                    for note in channel.notes
                ],
            }
            for channel in snapshot.channels
        ],
    }


def _deserialize_snapshot(data: dict[str, Any]) -> SessionSnapshot:
    """Convert a JSON dictionary to a SessionSnapshot.

    Raises:
        ValueError: If the data is invalid or incompatible.
    """
    if not isinstance(data, dict):
        raise ValueError("session data must be a dictionary")

    version = data.get("version")
    if not isinstance(version, int) or version not in (2, _SESSION_FORMAT_VERSION, _TWO_CHANNEL_FORMAT_VERSION):
        raise ValueError(f"unsupported session format version: {version}")

    bpm = data.get("bpm")
    if not isinstance(bpm, (int, float)):
        raise ValueError("bpm must be a number")

    ticks_per_beat = data.get("ticks_per_beat")
    if not isinstance(ticks_per_beat, int):
        raise ValueError("ticks_per_beat must be an integer")

    channels_data = data.get("channels")
    expected_count = 2 if version == _TWO_CHANNEL_FORMAT_VERSION else CHANNEL_COUNT
    if not isinstance(channels_data, list) or len(channels_data) != expected_count:
        raise ValueError(f"channels must be a list of exactly {expected_count} items")

    channels = []
    for channel_data in channels_data:
        if not isinstance(channel_data, dict):
            raise ValueError("each channel must be a dictionary")

        length_ticks = channel_data.get("length_ticks")
        if not isinstance(length_ticks, int):
            raise ValueError("channel length_ticks must be an integer")

        notes_data = channel_data.get("notes")
        if not isinstance(notes_data, list):
            raise ValueError("channel notes must be a list")
        phase_offset = 0 if version == 2 else channel_data.get("phase_offset_ticks")
        if isinstance(phase_offset, bool) or not isinstance(phase_offset, int):
            raise ValueError("channel phase_offset_ticks must be an integer")

        notes = []
        for note_data in notes_data:
            if not isinstance(note_data, dict):
                raise ValueError("each note must be a dictionary")

            note = NoteSnapshot(
                start=cast(int, note_data.get("start")),
                duration=cast(int, note_data.get("duration")),
                pitch=cast(int, note_data.get("pitch")),
                velocity=cast(int, note_data.get("velocity")),
                gesture_id=cast(int, note_data.get("gesture_id")),
            )
            notes.append(note)

        channels.append(
            ChannelSnapshot(
                length_ticks=length_ticks,
                notes=tuple(notes),
                phase_offset_ticks=phase_offset,
            )
        )

    return SessionSnapshot(
        version=version,
        bpm=bpm,
        ticks_per_beat=ticks_per_beat,
        channels=tuple(channels),
    )


def _validate_snapshot_compatibility(snapshot: SessionSnapshot) -> None:
    """Validate that a snapshot can be loaded into the current session."""
    if snapshot.ticks_per_beat != TICKS_PER_BEAT:
        raise ValueError(
            f"session uses ticks_per_beat={snapshot.ticks_per_beat}, "
            f"but current session uses {TICKS_PER_BEAT}"
        )


def _apply_snapshot_to_session(
    session: FourChannelSession, snapshot: SessionSnapshot
) -> None:
    """Apply a snapshot to a FourChannelSession, replacing its content.

    The transport remains stopped; saved phase offsets are restored at this tick.
    """
    session.set_bpm(snapshot.bpm)

    for channel_index in range(session.channel_count):
        tape = session.tapes[channel_index]
        channel_snapshot = snapshot.channels[channel_index]

        tape.clear()
        tape.set_empty_length_ticks(channel_snapshot.length_ticks)

        if channel_snapshot.length_ticks > 0:
            for note in channel_snapshot.notes:
                tape.insert(
                    IntervalInsert(
                        start=note.start,
                        duration=note.duration,
                        pitch=note.pitch,
                        velocity=note.velocity,
                        gesture_id=note.gesture_id,
                    )
                )

    saved_gesture_ids = (
        note.gesture_id
        for channel in snapshot.channels
        for note in channel.notes
    )
    max_gesture_id = max(saved_gesture_ids, default=None)
    if max_gesture_id is not None:
        session.preprocessor.reserve_gesture_ids_through(max_gesture_id)

    for channel_index, channel in enumerate(snapshot.channels):
        session.restore_phase_offset(channel_index, channel.phase_offset_ticks)


def saves_dir() -> Path:
    """Return the common profile/session save directory."""
    return Path("./saves")


def save_file_path(name: str, save_type: str) -> Path:
    """Resolve a profile or session base name to its destination path."""
    if not isinstance(name, str):
        raise TypeError("save name must be a string")
    if not name or not name.strip():
        raise ValueError("save name cannot be empty")
    if "/" in name or "\\" in name:
        raise ValueError("save name contains invalid characters")
    save_type = save_type.lower()
    if save_type not in ("profile", "session"):
        raise ValueError("save type must be 'profile' or 'session'")
    suffix = PROFILE_SUFFIX if save_type == "profile" else SESSION_SUFFIX
    base = name.strip()
    for supported in (PROFILE_SUFFIX, SESSION_SUFFIX):
        if base.endswith(supported):
            supplied_type = "profile" if supported == PROFILE_SUFFIX else "session"
            if supplied_type != save_type:
                raise ValueError(
                    f"cannot save {save_type} using a {supplied_type} suffix"
                )
            base = base[: -len(supported)]
    if not base:
        raise ValueError("save name cannot be empty")
    return saves_dir() / f"{base}{suffix}"


def load_save_path(name: str) -> Path:
    """Resolve an explicitly suffixed load name, or try both suffixes."""
    if not isinstance(name, str):
        raise TypeError("load name must be a string")
    name = name.strip()
    if not name:
        raise ValueError("load name cannot be empty")
    if "/" in name or "\\" in name:
        raise ValueError("load name contains invalid characters")
    if name.endswith(PROFILE_SUFFIX) or name.endswith(SESSION_SUFFIX):
        return saves_dir() / name
    profile = saves_dir() / f"{name}{PROFILE_SUFFIX}"
    session = saves_dir() / f"{name}{SESSION_SUFFIX}"
    if profile.exists():
        return profile
    return session


def list_save_files(prefix: str = "") -> tuple[str, ...]:
    """List profile/session filenames, sorted deterministically."""
    directory = saves_dir()
    if not directory.exists():
        return ()
    prefix = prefix.strip()
    names = sorted(
        (
            path.name
            for path in directory.iterdir()
            if path.is_file()
            and (path.name.endswith(PROFILE_SUFFIX) or path.name.endswith(SESSION_SUFFIX))
            and path.name.startswith(prefix)
        ),
        key=lambda name: name.casefold(),
    )
    return tuple(names)


def save_base_name(filename: str) -> str:
    """Remove a supported save suffix and return a base name."""
    if not isinstance(filename, str):
        raise TypeError("filename must be a string")
    name = Path(filename).name
    for suffix in (PROFILE_SUFFIX, SESSION_SUFFIX):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    return name


def profile_file_path(name: str) -> Path:
    """Resolve a profile name to a .profile.json path."""
    return save_file_path(name, "profile")


def suggest_numbered_base(base_name: str, save_type: str) -> str:
    """Suggest the next -NN variation for a profile or session base name."""
    if save_type not in ("profile", "session"):
        raise ValueError("save type must be 'profile' or 'session'")
    base = save_base_name(base_name)
    match = re.search(r"-(\d+)$", base)
    root = base[: match.start()] if match else base
    suffix = PROFILE_SUFFIX if save_type == "profile" else SESSION_SUFFIX
    highest = 0
    pattern = re.compile(rf"^{re.escape(root)}-(\d+){re.escape(suffix)}$")
    directory = saves_dir()
    if directory.exists():
        for path in directory.iterdir():
            if not path.is_file():
                continue
            match_existing = pattern.fullmatch(path.name)
            if match_existing:
                highest = max(highest, int(match_existing.group(1)))
    if match:
        highest = max(highest, int(match.group(1)))
    next_number = highest + 1 if highest else 1
    return f"{root}-{next_number:02d}"


@dataclass(frozen=True, slots=True)
class SaveSnapshot:
    """One versioned representation used by profile and session saves."""

    version: int
    channel_count: int
    bpm: float
    ticks_per_beat: int
    channels: tuple[dict[str, Any], ...]
    plugins: tuple[dict[str, Any], ...] = ()
    bindings: tuple[dict[str, Any], ...] = ()
    session: dict[str, Any] | None = None
    midi: dict[str, str] | None = None
    configuration: dict[str, Any] | None = None


def snapshot_performance(
    session: FourChannelSession,
    plugin_host: Any = None,
    *,
    midi_clock_mode: str | None = None,
    midi_transport_mode: str | None = None,
    skipped_channels: frozenset[int] = frozenset(),
) -> SaveSnapshot:
    """Capture performance configuration and session musical state."""
    if not isinstance(session, FourChannelSession):
        raise TypeError("session must be a FourChannelSession")

    channels: list[dict[str, Any]] = []
    for index, tape in enumerate(session.tapes):
        notes = [
            {
                "start": interval.start,
                "duration": interval.duration,
                "pitch": interval.pitch,
                "velocity": interval.velocity,
                "gesture_id": interval.gesture_id,
            }
            for interval in tape.snapshot().intervals
        ]
        route = session.routes[index]
        channels.append(
            {
                "label": route.label,
                "midi_channel": route.midi_channel,
                "port_index": route.port_index,
                "length_ticks": tape.length_ticks,
                "notes": notes,
                "phase_offset_ticks": session.phase_offset_tick(index),
                "transposition": session.transpose_offset(index),
                "mute": session.is_muted(index),
                "phase_locked": session.phase_locked(index),
            }
        )

    plugins: list[dict[str, Any]] = []
    bindings: list[dict[str, Any]] = []
    if plugin_host is not None:
        for item in plugin_host.configurations():
            plugins.append(
                {
                    "id": item.plugin_id,
                    "enabled": item.enabled,
                    "config": dict(item.config),
                }
            )
        for item in plugin_host.bindings:
            bindings.append(
                {
                    "key": item.key,
                    "plugin_id": item.plugin_id,
                    "action_id": item.action_id,
                }
            )

    return SaveSnapshot(
        version=SAVE_FORMAT_VERSION,
        channel_count=session.channel_count,
        bpm=session.bpm,
        ticks_per_beat=TICKS_PER_BEAT,
        channels=tuple(channels),
        plugins=tuple(plugins),
        bindings=tuple(bindings),
        session={
            "mute": [session.is_muted(index) for index in range(session.channel_count)],
            "transposition": [
                session.transpose_offset(index)
                for index in range(session.channel_count)
            ],
            "phase_offsets": [
                session.phase_offset_tick(index)
                for index in range(session.channel_count)
            ],
        },
        midi={
            "clock": midi_clock_mode or "off",
            "transport": midi_transport_mode or "off",
        },
        configuration={
            "recording_mode": session.mode.name,
            "coalesce": session.coalesce,
            "recording_start": {
                "mode": session.start_mode.name,
                "reference_channel": session.reference_channel,
                "beat_count": getattr(session, "_start_beat_count", None),
                "gesture_count": getattr(session, "_start_gesture_count", None),
            },
            "recording_stop": {
                "mode": session.stop_mode.name,
                "gesture_count": getattr(session, "_stop_gesture_count", None),
                "gesture_cycle": getattr(session, "_stop_gesture_cycle", False),
                "after_ticks": getattr(session, "_stop_after_ticks", None),
            },
            "reset": {
                "mode": session.reset_mode.name,
                "interval_beats": session.reset_interval_beats,
            },
            "skip": sorted(skipped_channels),
            "phase_lock": [
                session.phase_locked(index)
                for index in range(session.channel_count)
            ],
        },
    )


def _serialize_save_snapshot(snapshot: SaveSnapshot) -> dict[str, Any]:
    data: dict[str, Any] = {
        "version": snapshot.version,
        "channel_count": snapshot.channel_count,
        "bpm": snapshot.bpm,
        "ticks_per_beat": snapshot.ticks_per_beat,
        "channels": list(snapshot.channels),
        "plugins": list(snapshot.plugins),
        "bindings": list(snapshot.bindings),
        "midi": dict(snapshot.midi or {}),
    }
    if snapshot.session is not None:
        data["session"] = dict(snapshot.session)
    data["configuration"] = dict(snapshot.configuration or {})
    return data


def read_save_snapshot(file_path: Path) -> SaveSnapshot:
    """Read and validate a unified profile/session JSON file."""
    if not isinstance(file_path, Path):
        raise TypeError("file_path must be a Path")
    if not file_path.exists():
        raise FileNotFoundError(f"save file not found: {file_path}")
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError(f"invalid save file format: {error}") from error
    if not isinstance(data, dict):
        raise ValueError("save data must be a JSON object")
    if type(data.get("version")) is not int or data["version"] != SAVE_FORMAT_VERSION:
        raise ValueError(f"unsupported save format version: {data.get('version')!r}")
    channel_count = data.get("channel_count")
    if type(channel_count) is not int or channel_count not in (2, CHANNEL_COUNT):
        raise ValueError("channel_count must be 2 or 4")
    channels = data.get("channels")
    if not isinstance(channels, list) or len(channels) != channel_count:
        raise ValueError("channels do not match channel_count")
    bpm = data.get("bpm")
    if isinstance(bpm, bool) or not isinstance(bpm, (int, float)) or not 0 < bpm <= 300:
        raise ValueError("bpm must be between 0 and 300")
    ticks_per_beat = data.get("ticks_per_beat")
    if ticks_per_beat != TICKS_PER_BEAT:
        raise ValueError(f"unsupported ticks_per_beat: {ticks_per_beat}")
    plugins = data.get("plugins", [])
    bindings = data.get("bindings", [])
    if not isinstance(plugins, list) or not isinstance(bindings, list):
        raise ValueError("plugins and bindings must be lists")
    if len(plugins) > 1:
        raise ValueError("only one plugin may be loaded")
    if not all(isinstance(item, dict) for item in plugins + bindings):
        raise ValueError("plugin and binding entries must be objects")
    if not all(isinstance(item, dict) for item in channels):
        raise ValueError("channel entries must be objects")
    configuration = data.get("configuration")
    midi = data.get("midi")
    musical_state = data.get("session")
    if not isinstance(configuration, dict) or not isinstance(midi, dict):
        raise ValueError("configuration and midi must be objects")
    if musical_state is not None and not isinstance(musical_state, dict):
        raise ValueError("session must be an object")
    for channel in channels:
        length = channel.get("length_ticks")
        if type(length) is not int or length < 0:
            raise ValueError("invalid loop length")
        if not isinstance(channel.get("phase_locked"), bool):
            raise ValueError("phase_locked must be a bool")
        if musical_state is not None:
            notes = channel.get("notes")
            phase = channel.get("phase_offset_ticks")
            if not isinstance(notes, list) or not all(isinstance(note, dict) for note in notes):
                raise ValueError("notes must be a list of objects")
            if type(phase) is not int or phase < 0 or (phase >= length if length else phase != 0):
                raise ValueError("invalid phase offset")
            if type(channel.get("transposition")) is not int:
                raise ValueError("transposition must be an integer")
            if not isinstance(channel.get("mute"), bool):
                raise ValueError("mute must be a bool")
    for mode in ("clock", "transport"):
        if not isinstance(midi.get(mode), str) or midi[mode].lower() not in ("off", "on", "auto"):
            raise ValueError(f"invalid MIDI {mode} mode")
    skips = configuration.get("skip")
    if not isinstance(skips, list) or any(
        type(index) is not int or not 0 <= index < channel_count for index in skips
    ) or len(set(skips)) != len(skips):
        raise ValueError("invalid skipped channels")
    return SaveSnapshot(
        version=SAVE_FORMAT_VERSION,
        channel_count=channel_count,
        bpm=float(bpm),
        ticks_per_beat=ticks_per_beat,
        channels=tuple(channels),
        plugins=tuple(plugins),
        bindings=tuple(bindings),
        session=musical_state,
        midi=midi,
        configuration=configuration,
    )


def _write_save_data(file_path: Path, data: dict[str, Any], *, overwrite: bool) -> None:
    if not isinstance(file_path, Path):
        raise TypeError("file_path must be a Path")
    file_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=file_path.parent,
        suffix=".tmp",
        delete=False,
    ) as tmp_file:
        tmp_path = Path(tmp_file.name)
        try:
            json.dump(data, tmp_file, indent=2, allow_nan=False)
            tmp_file.write("\n")
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    try:
        if overwrite:
            os.replace(tmp_path, file_path)
        else:
            os.link(tmp_path, file_path)
            tmp_path.unlink()
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def save_unified(
    session: FourChannelSession, file_path: Path, *, overwrite: bool = True, **kwargs: Any
) -> None:
    """Atomically save the unified profile/session format."""
    data = _serialize_save_snapshot(snapshot_performance(session, **kwargs))
    _write_save_data(file_path, data, overwrite=overwrite)


def save_profile(
    session: FourChannelSession, file_path: Path, *, overwrite: bool = True, **kwargs: Any
) -> None:
    snapshot = snapshot_performance(session, **kwargs)
    profile_channels = tuple(
        {
            key: value
            for key, value in channel.items()
            if key not in ("notes", "phase_offset_ticks", "transposition", "mute")
        }
        for channel in snapshot.channels
    )
    profile_snapshot = SaveSnapshot(
        version=snapshot.version,
        channel_count=snapshot.channel_count,
        bpm=snapshot.bpm,
        ticks_per_beat=snapshot.ticks_per_beat,
        channels=profile_channels,
        plugins=snapshot.plugins,
        bindings=snapshot.bindings,
        session=None,
        midi=snapshot.midi,
        configuration=snapshot.configuration,
    )
    _write_save_data(file_path, _serialize_save_snapshot(profile_snapshot), overwrite=overwrite)


def save_session_save(session: FourChannelSession, file_path: Path, **kwargs: Any) -> None:
    save_unified(session, file_path, **kwargs)


def _stage_plugin_snapshot(
    snapshot: SaveSnapshot, plugin_host: Any, *, channel_count: int | None = None
) -> Any:
    if plugin_host is None:
        return None
    configurations: list[PluginConfiguration] = []
    for item in snapshot.plugins:
        plugin_id = item.get("id")
        enabled = item.get("enabled", False)
        config = item.get("config", {})
        if not isinstance(plugin_id, str) or not isinstance(enabled, bool) or not isinstance(config, dict):
            raise PluginError("invalid plugin configuration in save file")
        configurations.append(PluginConfiguration(plugin_id, enabled, dict(config)))
    bindings: list[PluginBinding] = []
    for item in snapshot.bindings:
        try:
            bindings.append(
                PluginBinding(
                    item["key"],
                    item["plugin_id"],
                    item["action_id"],
                )
            )
        except (KeyError, TypeError, ValueError) as error:
            raise PluginError(f"invalid plugin binding in save file: {error}") from error
    return plugin_host._stage_configuration(
        tuple(configurations), tuple(bindings), channel_count=channel_count
    )


def _stage_session(session: FourChannelSession) -> FourChannelSession:
    # Route all staging output to inert sinks; callback owners can contain locks.
    memo: dict[int, Any] = {
        id(route.sink): UnassignedMidiSink() for route in session.routes
    }
    for callback in (
        session.coordinator._natural_onset_observer,
        session.coordinator._articulation_transform,
    ):
        if callback is not None:
            memo[id(callback)] = callback
    return deepcopy(session, memo)


def _commit_session(session: FourChannelSession, staged: FourChannelSession) -> None:
    for index, route in enumerate(staged.routes):
        staged.replace_output_route(
            index,
            MidiRoute(
                route.label, route.midi_channel, session.routes[index].sink, route.port_index
            ),
        )
    session.__dict__.update(staged.__dict__)
    for recorder in session.recorders:
        recorder._allocate_gesture = session._allocate_gesture_id


def _apply_save_configuration(session: FourChannelSession, snapshot: SaveSnapshot) -> None:
    session.set_bpm(snapshot.bpm)
    config = snapshot.configuration
    if config is None:
        raise ValueError("configuration is required")

    for index, channel in enumerate(snapshot.channels):
        label = channel.get("label")
        midi_channel = channel.get("midi_channel")
        port_index = channel.get("port_index")
        if not isinstance(label, str) or type(midi_channel) is not int:
            raise ValueError("invalid MIDI route")
        session.replace_output_route(
            index, MidiRoute(label, midi_channel, session.routes[index].sink, port_index)
        )
        locked = channel.get("phase_locked")
        if not isinstance(locked, bool):
            raise ValueError("phase_locked must be a bool")
        session.set_phase_locked(index, locked)

    try:
        session._set_mode(RecordMode[config["recording_mode"]])
    except (KeyError, TypeError) as error:
        raise ValueError("invalid recording mode") from error
    coalesce = config.get("coalesce")
    if not isinstance(coalesce, bool):
        raise ValueError("coalesce must be a bool")
    session.set_coalesce(coalesce)
    reset = config.get("reset")
    start = config.get("recording_start")
    stop = config.get("recording_stop")
    if not isinstance(reset, dict) or not isinstance(start, dict) or not isinstance(stop, dict):
        raise ValueError("recording and reset configuration must be objects")
    try:
        start_mode = RecordingStartMode[start["mode"]]
        stop_mode = RecordingStopMode[stop["mode"]]
        reset_mode = ResetMode[reset["mode"]]
    except (KeyError, TypeError) as error:
        raise ValueError("invalid recording or reset mode") from error
    cycle = stop.get("gesture_cycle")
    if not isinstance(cycle, bool):
        raise ValueError("gesture_cycle must be a bool")
    session.configure_reset(ResetMode.OFF)
    session._reference_channel = None
    session.configure_recording_sync(
        start_mode=start_mode,
        stop_mode=stop_mode,
        reference_channel=start.get("reference_channel"),
        start_beat_count=start.get("beat_count"),
        start_gesture_count=start.get("gesture_count"),
        stop_gesture_count=stop.get("gesture_count"),
        stop_gesture_cycle=cycle,
        stop_after_ticks=stop.get("after_ticks"),
    )
    interval_beats = reset.get("interval_beats")
    if reset_mode is ResetMode.BEAT:
        if isinstance(interval_beats, bool) or not isinstance(interval_beats, (int, float)):
            raise ValueError("invalid reset interval")
        session.configure_reset(reset_mode, interval_ticks=int(interval_beats * TICKS_PER_BEAT))
    else:
        if interval_beats is not None:
            raise ValueError("only beat reset accepts an interval")
        session.configure_reset(reset_mode)


def load_profile(session: FourChannelSession, file_path: Path, plugin_host: Any = None) -> None:
    """Apply unified performance configuration while preserving compatible musical state."""
    snapshot = read_save_snapshot(file_path)
    if snapshot.channel_count != session.channel_count:
        raise ValueError("profile channel count does not match the current session")
    if session.transport_running or session.recording_state is not RecordingState.IDLE:
        raise ValueError("cannot load profile while transport is running or recording")

    staged = _stage_session(session)
    for index, channel in enumerate(snapshot.channels):
        length = channel.get("length_ticks")
        if not isinstance(length, int) or isinstance(length, bool) or length < 0:
            raise ValueError("invalid saved loop length")
        current = staged.tape(index).length_ticks
        if length < current:
            staged.trim_loop(index, current - length, "end")
        elif length > current:
            staged.extend_loop(index, length - current, "end")

    _apply_save_configuration(staged, snapshot)
    staged.invalidate_undo()
    plugins = _stage_plugin_snapshot(snapshot, plugin_host, channel_count=session.channel_count)
    _commit_session(session, staged)
    if plugin_host is not None:
        plugin_host._commit_configuration(plugins)


def load_session_save(session: FourChannelSession, file_path: Path, plugin_host: Any = None) -> None:
    """Replace session configuration and musical state from a unified save."""
    snapshot = read_save_snapshot(file_path)
    if snapshot.channel_count != session.channel_count:
        raise ValueError("session channel count does not match the current session")
    if session.transport_running or session.recording_state is not RecordingState.IDLE:
        raise ValueError("cannot load session while transport is running or recording")

    staged = _stage_session(session)
    staged.set_bpm(snapshot.bpm)
    for index, channel in enumerate(snapshot.channels):
        tape = staged.tape(index)
        tape.clear()
        tape.set_empty_length_ticks(channel["length_ticks"])
        if snapshot.session is not None:
            for note in channel.get("notes", []):
                tape.insert(
                    IntervalInsert(
                        note["start"],
                        note["duration"],
                        note["pitch"],
                        note["velocity"],
                        note["gesture_id"],
                    )
                )
            staged.restore_phase_offset(
                index,
                channel.get("phase_offset_ticks", 0),
            )
            if isinstance(channel.get("transposition"), int):
                staged.set_transpose_offset(index, channel["transposition"])
            if isinstance(channel.get("mute"), bool):
                staged.set_mute(index, channel["mute"])
        else:
            staged.restore_phase_offset(index, 0)
            staged.set_transpose_offset(index, 0)
            staged.set_mute(index, False)

    _apply_save_configuration(staged, snapshot)
    staged.invalidate_undo()
    plugins = _stage_plugin_snapshot(snapshot, plugin_host, channel_count=session.channel_count)
    _commit_session(session, staged)
    if plugin_host is not None:
        plugin_host._commit_configuration(plugins)


__all__ = [
    "SessionSnapshot",
    "ChannelSnapshot",
    "NoteSnapshot",
    "snapshot_session",
    "save_session",
    "load_session",
    "read_session_snapshot",
    "sessions_dir",
    "session_file_path",
    "profile_file_path",
    "saves_dir",
    "save_file_path",
    "load_save_path",
    "list_save_files",
    "save_base_name",
    "suggest_numbered_base",
    "SaveSnapshot",
    "snapshot_performance",
    "read_save_snapshot",
    "save_unified",
    "save_profile",
    "save_session_save",
    "load_profile",
    "load_session_save",
]
