from dataclasses import FrozenInstanceError
from typing import cast

import pytest

from tape import (
    DuplicateIntervalError,
    IntervalInsert,
    IntervalNotFoundError,
    InvalidIntervalError,
    Tape,
    TapeEdit,
    TapeOverlapError,
    VoiceInterval,
)


def insert(
    tape: Tape,
    start: int,
    duration: int,
    *,
    pitch: int = 60,
    velocity: int = 90,
    gesture_id: int = 1,
) -> VoiceInterval:
    return tape.insert(
        IntervalInsert(start, duration, pitch, velocity, gesture_id)
    )


def test_tape_and_interval_validation():
    for length in (-1,):
        with pytest.raises(ValueError):
            Tape(length)
    for length in (True, 1.5, "12"):
        with pytest.raises(TypeError):
            Tape(cast(int, length))
    empty = Tape(0)
    assert empty.snapshot().intervals == ()
    assert empty.at(0) is None
    with pytest.raises(ValueError):
        empty.overlaps(0, 1)
    with pytest.raises(InvalidIntervalError):
        insert(empty, 0, 1)

    with pytest.raises(TypeError):
        VoiceInterval(True, 0, 1, 60, 90, 1)
    with pytest.raises(InvalidIntervalError):
        VoiceInterval(1, 0, 0, 60, 90, 1)
    with pytest.raises(InvalidIntervalError):
        IntervalInsert(0, 1, 128, 90, 1)
    with pytest.raises(FrozenInstanceError):
        setattr(IntervalInsert(0, 1, 60, 90, 1), "start", 2)

def test_material_onsets_merge_cyclic_gestures_and_rests():
    tape = Tape(100)
    assert tape.material_onsets("rest") == (0,)
    assert tape.material_onsets("note") == ()
    insert(tape, 80, 30, gesture_id=1)
    insert(tape, 10, 10, gesture_id=1)
    insert(tape, 40, 10, gesture_id=2)
    assert tape.material_onsets("note") == (10, 40, 80)
    assert tape.material_onsets("gesture") == (40, 80)
    assert tape.material_onsets("rest") == (20, 50)

    tape = Tape(100)
    insert(tape, 20, 30, gesture_id=1)
    assert tape.material_onsets("rest") == (50,)
    insert(tape, 50, 70, gesture_id=1)
    assert tape.material_onsets("gesture") == (20,)
    assert tape.material_onsets("rest") == ()


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("id", True, TypeError),
        ("start", True, TypeError),
        ("duration", True, TypeError),
        ("pitch", True, TypeError),
        ("velocity", True, TypeError),
        ("gesture_id", True, TypeError),
        ("start", -1, InvalidIntervalError),
        ("duration", -1, InvalidIntervalError),
        ("pitch", -1, InvalidIntervalError),
        ("velocity", 0, InvalidIntervalError),
    ],
)
def test_voice_interval_rejects_invalid_fields(field, value, error):
    values = dict(id=1, start=0, duration=1, pitch=60, velocity=90, gesture_id=4)
    values[field] = value
    with pytest.raises(error):
        VoiceInterval(**values)


def test_insert_allocates_ids_and_preserves_query_semantics():
    tape = Tape(10)
    assert tape.revision == 0
    tail = insert(tape, 8, 2, pitch=72, velocity=111, gesture_id=43)
    assert tape.revision == 1
    head = insert(tape, 0, 8, pitch=40, velocity=1, gesture_id=43)
    assert tape.revision == 2

    assert (tail.id, head.id) == (1, 2)
    assert tape.intervals() == (head, tail)
    assert tape.at(8) == tail
    assert tape.at(10) == head
    assert tape.at(-1) == tail
    assert tape.overlaps(9, 3) == (head, tail)
    assert tape.by_gesture(43) == (head, tail)


def test_replace_contents_is_atomic_and_allocates_fresh_ids():
    tape = Tape(100)
    original = insert(tape, 0, 10)
    before = tape.snapshot()
    with pytest.raises(TapeOverlapError):
        tape.replace_contents(100, (
            IntervalInsert(0, 20, 60, 90, 1),
            IntervalInsert(10, 20, 62, 90, 2),
        ))
    assert tape.snapshot() == before
    tape.replace_contents(200, (IntervalInsert(190, 20, 64, 80, 3),))
    result = tape.intervals()[0]
    assert result.id > original.id
    assert (tape.length_ticks, result.start, result.duration) == (200, 190, 20)


def test_tape_revision_changes_only_when_content_changes():
    tape = Tape(10)
    tape.clear()
    assert tape.revision == 0

    interval = insert(tape, 2, 3)
    assert tape.revision == 1
    tape.remove(interval.id)
    assert tape.revision == 2
    tape.clear()
    assert tape.revision == 2


def test_only_provisional_loops_can_grow_and_finalized_loops_cannot_resize():
    tape = Tape(0)
    tape.extend_length_ticks(10)
    tape.insert(IntervalInsert(2, 3, 60, 90, 1))
    tape.extend_length_ticks(12)
    tape.finalize_length()

    with pytest.raises(RuntimeError, match="unfinalized"):
        tape.extend_length_ticks(13)
    with pytest.raises(ValueError, match="contains intervals"):
        tape.truncate()


def test_empty_tape_length_can_be_set_and_rejects_occupied_tapes():
    tape = Tape(100)
    tape.set_empty_length_ticks(240)
    assert tape.length_ticks == 240
    assert tape.revision == 1

    tape.set_empty_length_ticks(240)
    assert tape.revision == 1
    tape.set_empty_length_ticks(0)
    assert tape.length_ticks == 0
    assert tape.revision == 2
    tape.extend_length_ticks(10)

    occupied = Tape(100)
    insert(occupied, 10, 20)
    with pytest.raises(ValueError, match="containing intervals"):
        occupied.set_empty_length_ticks(200)
    assert occupied.length_ticks == 100


def test_trim_end_clips_and_removes_nonwrapping_notes():
    tape = Tape(100)
    unchanged = insert(tape, 10, 20)
    clipped = insert(tape, 50, 40)
    removed = insert(tape, 95, 5)

    assert tape.trim_end(20) == 80

    intervals = tape.intervals()
    assert intervals[0] == unchanged
    assert (intervals[1].id, intervals[1].start, intervals[1].duration) == (
        clipped.id,
        50,
        30,
    )
    assert len(intervals) == 2
    assert all(interval.id != removed.id for interval in intervals)


def test_trim_end_preserves_wrapped_note_endpoint_when_start_is_in_bounds():
    tape = Tape(100)
    interval = insert(tape, 80, 30)

    assert tape.trim_end(10) == 90

    trimmed, = tape.intervals()
    assert (trimmed.id, trimmed.start, trimmed.duration) == (
        interval.id,
        80,
        20,
    )
    assert tape.at(85) == trimmed
    assert tape.at(5) == trimmed
    assert tape.at(10) is None


def test_trim_end_moves_out_of_bounds_wrapped_note_to_loop_start():
    tape = Tape(100)
    interval = insert(tape, 90, 20)

    assert tape.trim_end(15) == 85

    trimmed, = tape.intervals()
    assert (trimmed.id, trimmed.start, trimmed.duration) == (
        interval.id,
        0,
        10,
    )
    assert tape.at(0) == trimmed
    assert tape.at(9) == trimmed
    assert tape.at(10) is None


@pytest.mark.parametrize("trim_ticks", [100, 120])
def test_trim_end_to_or_past_loop_length_empties_tape(trim_ticks):
    tape = Tape(100)
    insert(tape, 10, 20)

    assert tape.trim_end(trim_ticks) == 0
    assert tape.length_ticks == 0
    assert tape.intervals() == ()


def test_trim_end_caps_wrapped_note_that_would_exceed_new_loop_length():
    tape = Tape(100)
    interval = insert(tape, 90, 95)

    assert tape.trim_end(20) == 80

    trimmed, = tape.intervals()
    assert (trimmed.id, trimmed.start, trimmed.duration) == (
        interval.id,
        0,
        80,
    )


def test_trim_start_rebases_surviving_material_and_clips_wrapped_interval():
    tape = Tape(100)
    insert(tape, 10, 10)
    wrapped = insert(tape, 90, 20, gesture_id=4)

    assert tape.trim_extent(20, "start") == 80
    kept, = tape.intervals()
    assert (kept.id, kept.start, kept.duration, kept.gesture_id) == (
        wrapped.id,
        70,
        10,
        4,
    )


def test_trim_content_start_removes_leading_space_and_preserves_internal_rest():
    tape = Tape(100)
    first = insert(tape, 20, 5, pitch=64, velocity=83, gesture_id=12)
    second = insert(tape, 60, 10, pitch=67, velocity=101, gesture_id=13)

    assert tape.trim_content("start") == (80, 20)
    assert tape.intervals() == (
        VoiceInterval(first.id, 0, 5, 64, 83, 12),
        VoiceInterval(second.id, 40, 10, 67, 101, 13),
    )


def test_trim_content_end_removes_trailing_space_without_moving_notes():
    tape = Tape(100)
    first = insert(tape, 20, 5, pitch=64, velocity=83, gesture_id=12)
    second = insert(tape, 60, 10, pitch=67, velocity=101, gesture_id=13)

    assert tape.trim_content("end") == (70, 0)
    assert tape.intervals() == (first, second)


def test_trim_content_both_uses_original_boundaries_atomically():
    tape = Tape(100)
    first = insert(tape, 20, 5, pitch=64, velocity=83, gesture_id=12)
    second = insert(tape, 60, 10, pitch=67, velocity=101, gesture_id=13)

    assert tape.trim_content("both") == (50, 20)
    assert tape.intervals() == (
        VoiceInterval(first.id, 0, 5, 64, 83, 12),
        VoiceInterval(second.id, 40, 10, 67, 101, 13),
    )


def test_trim_content_single_empty_and_untrimmable_sequences():
    empty = Tape(100)
    empty_revision = empty.revision
    assert empty.trim_content("both") == (100, 0)
    assert empty.revision == empty_revision

    single = Tape(100)
    only = insert(single, 25, 10, pitch=72, velocity=99, gesture_id=8)
    assert single.trim_content("both") == (10, 25)
    assert single.intervals() == (
        VoiceInterval(only.id, 0, 10, 72, 99, 8),
    )

    full = Tape(100)
    interval = insert(full, 90, 100)
    full_revision = full.revision
    assert full.trim_content("start") == (100, 0)
    assert full.trim_content("end") == (100, 0)
    assert full.trim_content("both") == (100, 0)
    assert full.revision == full_revision
    assert full.intervals() == (interval,)


def test_trim_content_handles_wrapped_note_boundaries_without_shortening_it():
    tape = Tape(100)
    wrapped = insert(tape, 90, 20)
    before = tape.snapshot()
    assert tape.trim_content("end") == (100, 0)
    assert tape.snapshot() == before

    assert tape.trim_content("both") == (20, 90)
    assert tape.intervals() == (
        VoiceInterval(wrapped.id, 0, 20, 60, 90, 1),
    )

    start_only = Tape(100)
    insert(start_only, 90, 20)
    start_before = start_only.snapshot()

    with pytest.raises(InvalidIntervalError, match="below a note duration"):
        start_only.trim_content("start")
    assert start_only.snapshot() == start_before


def test_extend_splits_seam_spanning_interval_and_preserves_gesture_id():
    for edge, expected in (
        ("end", ((0, 10), (90, 10))),
        ("start", ((10, 10), (100, 10))),
    ):
        tape = Tape(100)
        original = insert(tape, 90, 20, gesture_id=9)

        assert tape.extend_extent(10, edge) == 110
        intervals = tape.intervals()
        assert tuple((item.start, item.duration) for item in intervals) == expected
        assert {item.gesture_id for item in intervals} == {original.gesture_id}
        assert original.id in {item.id for item in intervals}
        assert tape.at(105 if edge == "end" else 5) is None


def test_trim_count_resolves_edge_and_adjacent_rest_policies():
    tape = Tape(100)
    insert(tape, 10, 10)
    insert(tape, 30, 10)
    insert(tape, 60, 10)

    assert tape.trim_count(1, "note", "end") == 40
    assert tape.trim_count(1, "note", "end", rest_policy="discard") == 60
    assert tape.trim_count(1, "note", "start") == 20
    assert tape.trim_count(1, "note", "start", rest_policy="discard") == 30
    assert tape.trim_count(2, "note", "end", absolute=True) == 40
    assert tape.trim_count(
        2, "note", "end", absolute=True, rest_policy="discard"
    ) == 60
    assert tape.trim_count(2, "note", "start", absolute=True) == 20
    assert tape.trim_count(
        2, "note", "start", absolute=True, rest_policy="discard"
    ) == 30
    with pytest.raises(ValueError, match="exceeds the 3 available notes"):
        tape.trim_count(4, "note", "end", absolute=True)


def test_trim_count_groups_contiguous_gesture_intervals_and_handles_empty_tape():
    tape = Tape(100)
    insert(tape, 10, 10, gesture_id=1)
    insert(tape, 20, 10, gesture_id=1)
    insert(tape, 40, 10, gesture_id=2)

    assert tape.trim_count(1, "gesture", "end") == 60
    assert tape.trim_count(2, "gesture", "end") == 90
    assert tape.trim_count(1, "gesture", "start") == 30
    assert tape.trim_count(
        1, "gesture", "start", rest_policy="discard"
    ) == 40
    assert Tape(100).trim_count(1, "note", "end") == 0
    with pytest.raises(ValueError, match="0 available notes"):
        Tape(100).trim_count(1, "note", "end", absolute=True)


def test_circular_queries_are_half_open_unique_and_validate_arguments():
    tape = Tape(10)
    tail = insert(tape, 8, 2, gesture_id=2)
    head = insert(tape, 0, 2, gesture_id=1)
    middle = insert(tape, 4, 2, gesture_id=1)

    assert tape.at(2) is None
    assert tape.at(-1) == tail
    assert tape.at(14) == middle
    assert tape.overlaps(9, 3) == (head, tail)
    assert tape.overlaps(4, 2) == (middle,)
    assert tape.overlaps(6, 2) == ()
    assert tape.by_gesture(1) == (head, middle)
    assert tape.by_gesture(999) == ()

    for bad_tick in (True, 1.5, "1"):
        with pytest.raises(TypeError):
            tape.at(cast(int, bad_tick))
    with pytest.raises(TypeError):
        tape.overlaps(True, 1)
    with pytest.raises(ValueError):
        tape.overlaps(0, 11)
    with pytest.raises(TypeError):
        tape.by_gesture(cast(int, True))


def test_replace_splits_and_preserves_only_designated_ids():
    tape = Tape(20)
    original = insert(tape, 0, 10, gesture_id=77)
    edit = TapeEdit(
        frozenset({original.id}),
        (
            IntervalInsert(0, 4, 60, 90, 77, preserve_id=original.id),
            IntervalInsert(7, 3, 60, 90, 77),
            IntervalInsert(4, 3, 64, 80, 88),
        ),
    )
    tape.replace(edit)

    onset, incoming, ending = tape.intervals()
    assert onset.id == original.id
    assert (onset.start, onset.duration, onset.gesture_id) == (0, 4, 77)
    assert (incoming.start, incoming.duration, incoming.pitch) == (4, 3, 64)
    assert (ending.start, ending.duration, ending.gesture_id) == (7, 3, 77)
    assert ending.id != original.id


def test_replace_can_reuse_one_removed_id_or_remove_without_insertion():
    tape = Tape(20)
    original = insert(tape, 0, 6, gesture_id=77)
    tape.replace(
        TapeEdit(
            frozenset({original.id}),
            (
                IntervalInsert(
                    5, 6, 64, 80, 77, preserve_id=original.id
                ),
            ),
        )
    )
    replacement, = tape.intervals()
    assert replacement.id == original.id
    assert tape.by_gesture(77) == (replacement,)

    tape.replace(TapeEdit(frozenset({replacement.id}), ()))
    assert tape.intervals() == ()


def test_replace_is_atomic_and_does_not_consume_ids_on_failure():
    tape = Tape(12)
    existing = insert(tape, 2, 4)
    before = tape.intervals()

    with pytest.raises(TapeOverlapError):
        tape.replace(
            TapeEdit(
                frozenset(),
                (IntervalInsert(5, 2, 70, 90, 3),),
            )
        )
    assert tape.intervals() == before

    following = insert(tape, 8, 2)
    assert following.id == existing.id + 1


def test_replace_validates_ids_and_arguments_atomically():
    tape = Tape(20)
    original = insert(tape, 2, 4)
    before = tape.intervals()

    with pytest.raises(IntervalNotFoundError):
        tape.replace(
            TapeEdit(frozenset({404}), (IntervalInsert(10, 2, 60, 90, 1),))
        )
    with pytest.raises(DuplicateIntervalError):
        tape.replace(
            TapeEdit(
                frozenset({original.id}),
                (
                    IntervalInsert(2, 1, 60, 90, 1, preserve_id=original.id),
                    IntervalInsert(3, 1, 60, 90, 1, preserve_id=original.id),
                ),
            )
        )
    with pytest.raises(DuplicateIntervalError):
        tape.replace(
            TapeEdit(frozenset(), (IntervalInsert(10, 1, 60, 90, 1, 77),))
        )
    with pytest.raises(TypeError):
        TapeEdit(cast(frozenset[int], {original.id}), ())
    assert tape.intervals() == before


def test_circular_overlap_bounds_and_full_length_interval():
    tape = Tape(10)
    crossing = insert(tape, 8, 4)
    assert tape.overlaps(9, 3) == (crossing,)
    assert tape.at(1) == crossing
    assert tape.at(2) is None

    full = Tape(10)
    all_ticks = insert(full, 6, 10)
    assert full.overlaps(9, 10) == (all_ticks,)
    with pytest.raises(TapeOverlapError):
        insert(full, 0, 1)
    with pytest.raises(InvalidIntervalError):
        insert(Tape(10), 0, 11)


def test_failed_removal_and_clear_do_not_reuse_storage_ids():
    tape = Tape(8)
    first = insert(tape, 1, 2)
    with pytest.raises(IntervalNotFoundError):
        tape.remove(999)
    assert tape.remove(first.id) == first

    second = insert(tape, 4, 2)
    tape.clear()
    assert tape.intervals() == ()
    third = insert(tape, 0, 1)
    assert third.id > second.id
    tape.replace(TapeEdit(frozenset(), ()))
    assert tape.intervals() == (third,)
