"""Session serialization and deserialization for MIDI loop persistence."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from .four_channel_session import CHANNEL_COUNT, TICKS_PER_BEAT, FourChannelSession
from tape import IntervalInsert


_SESSION_FORMAT_VERSION = 3
_TWO_CHANNEL_FORMAT_VERSION = 4


def sessions_dir() -> Path:
    """Return the directory where session files are stored.
    
    Uses XDG_DATA_HOME if set, otherwise ~/.local/share/py-seq/sessions
    """
    root = os.environ.get("XDG_DATA_HOME")
    base = Path(root) if root and Path(root).is_absolute() else Path.home() / ".local" / "share"
    return base / "py-seq" / "sessions"


def session_file_path(name: str) -> Path:
    """Return the full path for a session file given its name."""
    if not isinstance(name, str):
        raise TypeError("session name must be a string")
    if not name or not name.strip():
        raise ValueError("session name cannot be empty")
    if "/" in name or "\\" in name or name.startswith("."):
        raise ValueError("session name contains invalid characters")
    return sessions_dir() / f"{name}.json"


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
]
