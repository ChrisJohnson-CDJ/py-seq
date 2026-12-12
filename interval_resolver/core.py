"""Stateless edit planning for circular tape intervals."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto

from tape import IntervalInsert, TapeEdit, TapeSnapshot, VoiceInterval


def _integer(value: object, name: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


class RecordMode(Enum):
    OVERDUB = auto()
    OVERWRITE = auto()
    REPLACE_PITCH = auto()
    ERASE_NOTE = auto()
    ERASE_GESTURE = auto()
    PUNCH = auto()


@dataclass(frozen=True)
class InsertCandidate:
    start_tick: int
    duration: int
    pitch: int
    velocity: int
    gesture_id: int

    def __post_init__(self) -> None:
        _integer(self.start_tick, "start_tick", minimum=0)
        _integer(self.duration, "duration", minimum=1)
        _integer(self.pitch, "pitch", minimum=0)
        _integer(self.velocity, "velocity", minimum=1)
        _integer(self.gesture_id, "gesture_id")
        if self.pitch > 127:
            raise ValueError("pitch must be between 0 and 127")
        if self.velocity > 127:
            raise ValueError("velocity must be between 1 and 127")


@dataclass(frozen=True)
class EraseRegion:
    start_tick: int
    duration: int

    def __post_init__(self) -> None:
        _integer(self.start_tick, "start_tick", minimum=0)
        _integer(self.duration, "duration", minimum=1)


class IntervalResolver:
    """Produce a declarative, circular interval edit without mutating Tape."""

    def resolve(
        self,
        snapshot: TapeSnapshot,
        operation: InsertCandidate | EraseRegion,
        mode: RecordMode,
        fragment_threshold_ticks: int,
        *,
        coalesce: bool = False,
    ) -> TapeEdit:
        if not isinstance(snapshot, TapeSnapshot):
            raise TypeError("snapshot must be a TapeSnapshot")
        if not isinstance(operation, (InsertCandidate, EraseRegion)):
            raise TypeError("operation must be an InsertCandidate or EraseRegion")
        if not isinstance(mode, RecordMode):
            raise TypeError("mode must be a RecordMode")
        if not isinstance(coalesce, bool):
            raise TypeError("coalesce must be a bool")
        if mode not in (RecordMode.OVERDUB, RecordMode.OVERWRITE):
            raise ValueError("this recording mode is handled by the recorder")
        threshold = _integer(
            fragment_threshold_ticks, "fragment_threshold_ticks", minimum=0
        )

        length = snapshot.length_ticks
        if length == 0:
            raise ValueError("cannot resolve an edit against a zero-length tape")
        start = operation.start_tick % length
        duration = min(operation.duration, length)
        coverage = _coverage_offsets(start, duration, length)
        removals: set[int] = set()
        retained: list[tuple[VoiceInterval, tuple[int, int]]] = []

        for interval in snapshot.intervals:
            covered = _intersections(interval, coverage, length)
            if not covered:
                continue
            survivors = [
                (left, right)
                for left, right in _subtract_coverage(interval.duration, covered)
                if right - left > threshold
            ]
            removals.add(interval.id)
            if len(survivors) > 2:
                raise RuntimeError("circular subtraction produced too many fragments")
            retained.extend((interval, offsets) for offsets in survivors)

        insertions: list[IntervalInsert] = []
        if isinstance(operation, InsertCandidate):
            gesture_id = operation.gesture_id
            fragments: list[tuple[VoiceInterval, tuple[int, int], int]] = [
                (interval, offsets, interval.gesture_id) for interval, offsets in retained
            ]
            if coalesce and mode is RecordMode.OVERDUB:
                gesture_id, fragments = _coalesce_gestures(
                    retained, start, duration, length, gesture_id
                )
            preserved: set[int] = set()
            for interval, offsets, fragment_gesture_id in fragments:
                preserve_id = None if interval.id in preserved else interval.id
                preserved.add(interval.id)
                insertions.append(
                    _fragment(
                        interval,
                        offsets,
                        length,
                        preserve_id=preserve_id,
                        gesture_id=fragment_gesture_id,
                    )
                )
            insertions.append(
                IntervalInsert(
                    start=start,
                    duration=duration,
                    pitch=operation.pitch,
                    velocity=operation.velocity,
                    gesture_id=gesture_id,
                )
            )
        else:
            preserved = set()
            for interval, offsets in retained:
                preserve_id = None if interval.id in preserved else interval.id
                preserved.add(interval.id)
                insertions.append(
                    _fragment(interval, offsets, length, preserve_id=preserve_id)
                )

        return TapeEdit(frozenset(removals), tuple(insertions))


def _coalesce_gestures(
    retained: list[tuple[VoiceInterval, tuple[int, int]]],
    start: int,
    duration: int,
    length: int,
    incoming_gesture_id: int,
) -> tuple[int, list[tuple[VoiceInterval, tuple[int, int], int]]]:
    """Return the incoming gesture ID and the gesture ID for each surviving fragment.

    Only fragments of the directly affected spans are reassigned. When one
    interval survives, its trailing fragment adopts the incoming ID if the
    incoming gesture crossed the interval's beginning. With two surviving
    spans, the leading span (the one ending just before the incoming start)
    keeps its ID; the incoming material and trailing span adopt it.
    """
    unchanged = [
        (interval, offsets, interval.gesture_id) for interval, offsets in retained
    ]
    spans = {interval.id: interval for interval, _ in retained}
    if not spans:
        return incoming_gesture_id, unchanged
    if len(spans) == 1:
        (interval,) = spans.values()
        interval_start_offset = (interval.start - start) % length
        if (
            0 < interval_start_offset < duration
            and interval_start_offset + interval.duration > duration
        ):
            return incoming_gesture_id, [
                (item, offsets, incoming_gesture_id)
                for item, offsets in retained
            ]
        return interval.gesture_id, unchanged
    # Tape intervals never overlap, so at most one span crosses each incoming boundary.
    assert len(spans) == 2, "surviving spans cannot exceed the two incoming boundaries"

    end = (start + duration) % length

    def position_after_incoming(entry: tuple[VoiceInterval, tuple[int, int]]) -> int:
        interval, (left, _) = entry
        return ((interval.start + left) - end) % length

    leading_interval, _ = max(retained, key=position_after_incoming)
    leading_gesture_id = leading_interval.gesture_id
    return leading_gesture_id, [
        (interval, offsets, leading_gesture_id) for interval, offsets in retained
    ]


def _coverage_offsets(
    start: int, duration: int, length: int
) -> tuple[tuple[int, int], ...]:
    if duration == length:
        return ((0, length),)
    end = start + duration
    if end <= length:
        return ((start, end),)
    return ((start, length), (0, end - length))


def _intersections(
    interval: VoiceInterval,
    coverage: tuple[tuple[int, int], ...],
    length: int,
) -> tuple[tuple[int, int], ...]:
    if coverage == ((0, length),):
        return ((0, interval.duration),)

    start = interval.start
    end = start + interval.duration
    intersections: list[tuple[int, int]] = []
    for offset in range(-2, 3):
        for covered_start, covered_end in coverage:
            shifted_start = covered_start + offset * length
            shifted_end = covered_end + offset * length
            left = max(start, shifted_start)
            right = min(end, shifted_end)
            if left < right:
                intersections.append((left - start, right - start))
    return _merge_ranges(intersections)


def _merge_ranges(ranges: list[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    merged: list[list[int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return tuple((start, end) for start, end in merged)


def _subtract_coverage(
    duration: int, covered: tuple[tuple[int, int], ...]
) -> tuple[tuple[int, int], ...]:
    survivors: list[tuple[int, int]] = []
    cursor = 0
    for start, end in covered:
        if cursor < start:
            survivors.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < duration:
        survivors.append((cursor, duration))
    return tuple(survivors)


def _fragment(
    interval: VoiceInterval,
    offsets: tuple[int, int],
    length: int,
    *,
    preserve_id: int | None = None,
    gesture_id: int | None = None,
) -> IntervalInsert:
    start_offset, end_offset = offsets
    return IntervalInsert(
        start=(interval.start + start_offset) % length,
        duration=end_offset - start_offset,
        pitch=interval.pitch,
        velocity=interval.velocity,
        gesture_id=interval.gesture_id if gesture_id is None else gesture_id,
        preserve_id=preserve_id,
    )
