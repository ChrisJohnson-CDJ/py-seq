"""Tests for session persistence (save/load) functionality."""

import tempfile
from pathlib import Path
import json

import pytest

from pre_processor import MidiInputEvent, MidiInputEventType
from py_seq.four_channel_session import (
    FourChannelSession,
    MidiRoute,
    RecordingState,
    TICKS_PER_BEAT,
)
from py_seq.session_persistence import (
    ChannelSnapshot,
    NoteSnapshot,
    SessionSnapshot,
    load_session,
    save_session,
    session_file_path,
    sessions_dir,
    snapshot_session,
)
from midi_output import CollectingMidiSink
from tape import IntervalInsert


def make_session(
    lengths: tuple[int, int, int, int] | None = None,
) -> tuple[
    FourChannelSession,
    tuple[CollectingMidiSink, CollectingMidiSink, CollectingMidiSink, CollectingMidiSink],
]:
    sinks = (
        CollectingMidiSink(),
        CollectingMidiSink(),
        CollectingMidiSink(),
        CollectingMidiSink(),
    )
    routes = (
        MidiRoute("PORT1", 0, sinks[0], 0),
        MidiRoute("PORT2", 1, sinks[1], 1),
        MidiRoute("PORT3", 2, sinks[2], 2),
        MidiRoute("PORT4", 3, sinks[3], 3),
    )
    session = FourChannelSession(
        lengths if lengths is not None else (960, 1920, 2880, 3840),
        120,
        routes,
    )
    return session, sinks


def test_undo_checkpoints_survive_save_and_are_invalidated_only_by_successful_load(tmp_path):
    session, _ = make_session()
    session.extend_loop(0, 100)
    session.extend_loop(1, 100)
    path = tmp_path / "session.json"
    save_session(session, path)
    assert session.can_undo(0) and session.can_undo(1)
    assert "undo" not in path.read_text().lower()
    with pytest.raises(FileNotFoundError):
        load_session(session, tmp_path / "missing.json")
    assert session.can_undo(0) and session.can_undo(1)
    load_session(session, path)
    assert not session.can_undo(0) and not session.can_undo(1)


def test_two_channel_format_round_trips_and_cannot_overwrite_four_channel_file(tmp_path):
    four, _ = make_session()
    two = FourChannelSession((960, 1920), 100, four.routes[:2])
    two.tape(0).insert(IntervalInsert(10, 10, 60, 90, 1))
    path = tmp_path / "two.json"
    save_session(two, path)
    assert json.loads(path.read_text())["version"] == 4
    target = FourChannelSession((0, 0), 120, four.routes[:2])
    load_session(target, path)
    assert target.tape(0).intervals()[0].pitch == 60
    with pytest.raises(ValueError, match="channel count"):
        load_session(four, path)
    four_path = tmp_path / "four.json"
    save_session(four, four_path)
    original = four_path.read_bytes()
    with pytest.raises(ValueError, match="channel count"):
        save_session(two, four_path)
    assert four_path.read_bytes() == original


class TestSessionFilePathAndDirectory:
    def test_session_file_path_validation(self) -> None:
        with pytest.raises(TypeError):
            session_file_path(123)  # type: ignore

        with pytest.raises(ValueError, match="empty"):
            session_file_path("")

        with pytest.raises(ValueError, match="empty"):
            session_file_path("   ")

        with pytest.raises(ValueError, match="invalid characters"):
            session_file_path("my/session")

        with pytest.raises(ValueError, match="invalid characters"):
            session_file_path("my\\session")

        with pytest.raises(ValueError, match="invalid characters"):
            session_file_path(".hidden")

    def test_session_file_path_valid_names(self) -> None:
        path = session_file_path("my_session")
        assert path.suffix == ".json"
        assert "my_session" in path.name

        path = session_file_path("test-session-123")
        assert path.suffix == ".json"
        assert "test-session-123" in path.name

    def test_sessions_dir_exists(self) -> None:
        dir_path = sessions_dir()
        assert isinstance(dir_path, Path)


class TestSnapshotAndSerialization:
    def test_note_snapshot_validation(self) -> None:
        with pytest.raises(ValueError, match="start"):
            NoteSnapshot(-1, 100, 60, 90, 1)

        with pytest.raises(ValueError, match="duration"):
            NoteSnapshot(0, 0, 60, 90, 1)

        with pytest.raises(ValueError, match="pitch"):
            NoteSnapshot(0, 100, 128, 90, 1)

        with pytest.raises(ValueError, match="velocity"):
            NoteSnapshot(0, 100, 60, 0, 1)

        with pytest.raises(TypeError, match="gesture_id"):
            NoteSnapshot(0, 100, 60, 90, True)

        NoteSnapshot(0, 100, 60, 90, 1)

    def test_channel_snapshot_validation(self) -> None:
        with pytest.raises(ValueError, match="length_ticks"):
            ChannelSnapshot(-1, ())

        with pytest.raises(ValueError, match="zero-length"):
            ChannelSnapshot(0, (NoteSnapshot(0, 100, 60, 90, 1),))

        ChannelSnapshot(960, (NoteSnapshot(0, 100, 60, 90, 1),))
        ChannelSnapshot(0, ())

    def test_session_snapshot_validation(self) -> None:
        channels = tuple(
            ChannelSnapshot(960, ()) for _ in range(4)
        )

        with pytest.raises(ValueError, match="channels"):
            SessionSnapshot(2, 120.0, 960, channels + (channels[0],))

        with pytest.raises(ValueError, match="bpm"):
            SessionSnapshot(2, 0, 960, channels)

        with pytest.raises(ValueError, match="bpm"):
            SessionSnapshot(2, 301, 960, channels)

        SessionSnapshot(2, 120.0, 960, channels)


class TestSnapshotSessionState:
    def test_snapshot_empty_session(self) -> None:
        session, _ = make_session()
        snapshot = snapshot_session(session)

        assert snapshot.version == 3
        assert snapshot.bpm == 120.0
        assert snapshot.ticks_per_beat == TICKS_PER_BEAT
        assert len(snapshot.channels) == 4

        for i, channel in enumerate(snapshot.channels):
            assert channel.length_ticks == (960, 1920, 2880, 3840)[i]
            assert channel.notes == ()

        session.close()

    def test_phase_round_trip_and_legacy_session(self, tmp_path: Path) -> None:
        source, _ = make_session()
        source.set_phase_offset(0, 240)
        source.shift_phase(1, -120)
        assert source.phase_origin_tick(0) == 0
        path = tmp_path / "phase.json"
        save_session(source, path)

        target, _ = make_session()
        target.advance(1500)
        load_session(target, path)
        assert [target.phase_offset_tick(i) for i in range(4)] == [240, 1800, 0, 0]
        assert target.phase_origin_tick(0) == 1260
        assert target.recorder(0).phase_origin_tick == 1260
        target.copy_loop(0, 2)
        assert target.phase_offset_tick(2) == 240
        target.set_phase_offset(2, 0)
        assert target.phase_offset_tick(0) == 240

        data = json.loads(path.read_text())
        data["version"] = 2
        for channel in data["channels"]:
            del channel["phase_offset_ticks"]
        path.write_text(json.dumps(data))
        load_session(target, path)
        assert [target.phase_offset_tick(i) for i in range(4)] == [0, 0, 0, 0]
        source.close()
        target.close()

    def test_snapshot_session_with_notes(self) -> None:
        session, _ = make_session()

        tape0 = session.tapes[0]
        tape0.insert(IntervalInsert(0, 100, 60, 90, 17))
        tape0.insert(IntervalInsert(100, 50, 64, 85, 17))

        tape1 = session.tapes[1]
        tape1.insert(IntervalInsert(50, 200, 72, 100, 29))

        session.set_bpm(140.5)

        snapshot = snapshot_session(session)

        assert snapshot.bpm == 140.5
        assert len(snapshot.channels[0].notes) == 2
        assert len(snapshot.channels[1].notes) == 1
        assert len(snapshot.channels[2].notes) == 0
        assert len(snapshot.channels[3].notes) == 0

        note0 = snapshot.channels[0].notes[0]
        assert note0.start == 0
        assert note0.duration == 100
        assert note0.pitch == 60
        assert note0.velocity == 90
        assert note0.gesture_id == 17

        note1 = snapshot.channels[1].notes[0]
        assert note1.start == 50
        assert note1.duration == 200
        assert note1.pitch == 72
        assert note1.velocity == 100
        assert note1.gesture_id == 29

        session.close()

    def test_snapshot_with_different_bpm(self) -> None:
        session, _ = make_session()
        session.set_bpm(90)
        snapshot = snapshot_session(session)
        assert snapshot.bpm == 90

        session.set_bpm(300)
        snapshot = snapshot_session(session)
        assert snapshot.bpm == 300

        session.close()


class TestSaveSessionFile:
    def test_save_session_creates_file(self) -> None:
        session, _ = make_session()
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "test_session.json"
            save_session(session, file_path)

            assert file_path.exists()
            assert file_path.suffix == ".json"

        session.close()

    def test_save_session_atomic_write(self) -> None:
        session, _ = make_session()
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "test_session.json"

            tape = session.tapes[0]
            tape.insert(IntervalInsert(0, 100, 60, 90, 1))

            save_session(session, file_path)
            first_content = file_path.read_text()

            tape.insert(IntervalInsert(100, 50, 64, 85, 1))
            save_session(session, file_path)
            second_content = file_path.read_text()

            assert first_content != second_content

        session.close()

    def test_save_session_requires_valid_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "test.json"
            with pytest.raises(TypeError):
                save_session("not a session", file_path)  # type: ignore

    def test_save_session_requires_valid_path(self) -> None:
        session, _ = make_session()
        with pytest.raises(TypeError):
            save_session(session, "not a path")  # type: ignore

        session.close()

    def test_save_session_creates_parent_directories(self) -> None:
        session, _ = make_session()
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "a" / "b" / "c" / "session.json"
            save_session(session, file_path)
            assert file_path.exists()

        session.close()


class TestLoadSessionFile:
    def test_load_session_into_empty_session(self) -> None:
        session1, _ = make_session()

        tape0 = session1.tapes[0]
        tape0.insert(IntervalInsert(0, 100, 60, 90, 1))
        tape0.insert(IntervalInsert(100, 50, 64, 85, 1))

        tape1 = session1.tapes[1]
        tape1.insert(IntervalInsert(50, 200, 72, 100, 1))

        session1.set_bpm(140.5)

        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "saved_session.json"
            save_session(session1, file_path)

            session2, _ = make_session()
            load_session(session2, file_path)

            assert session2.bpm == 140.5
            assert len(session2.tapes[0].intervals()) == 2
            assert len(session2.tapes[1].intervals()) == 1
            assert len(session2.tapes[2].intervals()) == 0

            notes0 = session2.tapes[0].intervals()
            assert notes0[0].pitch == 60
            assert notes0[0].start == 0
            assert notes0[1].pitch == 64
            assert notes0[1].start == 100

            notes1 = session2.tapes[1].intervals()
            assert notes1[0].pitch == 72
            assert notes1[0].start == 50

            session1.close()
            session2.close()

    def test_load_session_requires_stopped_transport(self) -> None:
        session1, _ = make_session()

        session2, _ = make_session()
        session2.toggle_transport()

        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "test.json"
            save_session(session1, file_path)

            with pytest.raises(ValueError, match="transport"):
                load_session(session2, file_path)

            session2.toggle_transport()
            load_session(session2, file_path)

        session1.close()
        session2.close()

    def test_load_session_requires_idle_recording(self) -> None:
        session1, _ = make_session()
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "test.json"
            save_session(session1, file_path)

            session2, _ = make_session()
            session2.toggle_recording()
            session2.advance(100)

            with pytest.raises(ValueError, match="recording"):
                load_session(session2, file_path)

            session2.close()

        session1.close()

    def test_load_session_clears_existing_content(self) -> None:
        session1, _ = make_session()
        tape0 = session1.tapes[0]
        tape0.insert(IntervalInsert(0, 100, 60, 90, 1))

        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "test.json"
            save_session(session1, file_path)

            session2, _ = make_session()
            tape2 = session2.tapes[0]
            tape2.insert(IntervalInsert(50, 150, 72, 100, 1))

            assert len(session2.tapes[0].intervals()) == 1

            load_session(session2, file_path)

            assert len(session2.tapes[0].intervals()) == 1
            loaded_note = session2.tapes[0].intervals()[0]
            assert loaded_note.pitch == 60
            assert loaded_note.start == 0

            session1.close()
            session2.close()

    def test_load_nonexistent_session(self) -> None:
        session, _ = make_session()

        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "nonexistent.json"

            with pytest.raises(FileNotFoundError):
                load_session(session, file_path)

        session.close()

    def test_load_invalid_json_file(self) -> None:
        session, _ = make_session()

        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "invalid.json"
            file_path.write_text("{invalid json")

            with pytest.raises(ValueError, match="invalid"):
                load_session(session, file_path)

        session.close()

    def test_load_incompatible_session_format(self) -> None:
        session1, _ = make_session()

        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "test.json"
            save_session(session1, file_path)

            session2, _ = make_session()

            for version in (1, 999):
                data = __import__("json").loads(file_path.read_text())
                data["version"] = version
                file_path.write_text(__import__("json").dumps(data))

                with pytest.raises(ValueError, match="version"):
                    load_session(session2, file_path)

            session1.close()
            session2.close()

    def test_load_requires_gesture_id(self) -> None:
        session1, _ = make_session()
        session1.tapes[0].insert(IntervalInsert(0, 100, 60, 90, 27))

        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "missing_gesture_id.json"
            save_session(session1, file_path)
            data = __import__("json").loads(file_path.read_text())
            data["channels"][0]["notes"][0].pop("gesture_id")
            file_path.write_text(__import__("json").dumps(data))

            session2, _ = make_session()
            with pytest.raises(ValueError, match="gesture_id"):
                load_session(session2, file_path)

            session1.close()
            session2.close()

    def test_load_does_not_modify_on_error(self) -> None:
        session, _ = make_session()
        tape = session.tapes[0]
        original_note = tape.insert(IntervalInsert(0, 100, 60, 90, 1))

        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "invalid.json"
            file_path.write_text("{}")

            with pytest.raises(ValueError):
                load_session(session, file_path)

            assert len(session.tapes[0].intervals()) == 1
            assert session.tapes[0].intervals()[0].id == original_note.id

        session.close()

    def test_load_requires_valid_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "test.json"
            with pytest.raises(TypeError):
                load_session("not a session", file_path)  # type: ignore

    def test_load_requires_valid_path(self) -> None:
        session, _ = make_session()
        with pytest.raises(TypeError):
            load_session(session, "not a path")  # type: ignore

        session.close()


class TestRoundTripPersistence:
    def test_round_trip_all_channels_independent_lengths(self) -> None:
        session1, _ = make_session((960, 1920, 2880, 3840))

        for ch_idx, notes_config in enumerate([
            [(0, 100, 60, 90, 17), (100, 50, 64, 85, 17)],
            [(50, 200, 72, 100, 29)],
            [],
            [(0, 480, 48, 70, 41), (480, 240, 52, 75, 42)],
        ]):
            tape = session1.tapes[ch_idx]
            for start, duration, pitch, velocity, gesture_id in notes_config:
                tape.insert(
                    IntervalInsert(start, duration, pitch, velocity, gesture_id)
                )

        session1.set_bpm(130.5)

        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "round_trip.json"
            save_session(session1, file_path)

            session2, _ = make_session()
            load_session(session2, file_path)

            assert session2.bpm == 130.5

            for ch_idx in range(4):
                intervals1 = session1.tapes[ch_idx].intervals()
                intervals2 = session2.tapes[ch_idx].intervals()

                assert len(intervals1) == len(intervals2)
                assert session1.tapes[ch_idx].length_ticks == session2.tapes[ch_idx].length_ticks

                for iv1, iv2 in zip(intervals1, intervals2):
                    assert iv1.start == iv2.start
                    assert iv1.duration == iv2.duration
                    assert iv1.pitch == iv2.pitch
                    assert iv1.velocity == iv2.velocity
                    assert iv1.gesture_id == iv2.gesture_id

            next_gesture = session2.preprocessor.process(
                MidiInputEvent(
                    MidiInputEventType.NOTE_ON,
                    channel=0,
                    pitch=60,
                    velocity=90,
                )
            )
            assert next_gesture is not None
            assert next_gesture.gesture_id == 43

        session1.close()
        session2.close()

    def test_round_trip_fractional_beat_positions(self) -> None:
        session1, _ = make_session((960, 960, 960, 960))

        tape = session1.tapes[0]
        tape.insert(IntervalInsert(0, 60, 60, 90, 1))
        tape.insert(IntervalInsert(240, 120, 64, 85, 1))
        tape.insert(IntervalInsert(480, 90, 72, 100, 1))

        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "fractional.json"
            save_session(session1, file_path)

            session2, _ = make_session()
            load_session(session2, file_path)

            intervals1 = session1.tapes[0].intervals()
            intervals2 = session2.tapes[0].intervals()

            for iv1, iv2 in zip(intervals1, intervals2):
                assert iv1.start == iv2.start
                assert iv1.duration == iv2.duration

        session1.close()
        session2.close()

    def test_round_trip_notes_crossing_loop_boundary(self) -> None:
        session1, _ = make_session((1000, 1000, 1000, 1000))

        tape = session1.tapes[0]
        tape.insert(IntervalInsert(900, 200, 60, 90, 1))

        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "boundary.json"
            save_session(session1, file_path)

            session2, _ = make_session()
            load_session(session2, file_path)

            intervals1 = session1.tapes[0].intervals()
            intervals2 = session2.tapes[0].intervals()

            assert len(intervals1) == 1
            assert len(intervals2) == 1

            assert intervals1[0].start == intervals2[0].start == 900
            assert intervals1[0].duration == intervals2[0].duration == 200

        session1.close()
        session2.close()

    def test_zero_length_loops_persist(self) -> None:
        session1, _ = make_session((0, 0, 0, 0))

        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "zero_loops.json"
            save_session(session1, file_path)

            session2, _ = make_session((0, 0, 0, 0))
            load_session(session2, file_path)

            for ch_idx in range(4):
                assert session2.tapes[ch_idx].length_ticks == 0

        session1.close()
        session2.close()
