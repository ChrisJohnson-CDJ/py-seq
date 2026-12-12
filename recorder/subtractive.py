"""Circular erasure with independent identities for split gestures."""

from collections.abc import Callable

from interval_resolver import EraseRegion, IntervalResolver, RecordMode
from tape import IntervalInsert, Tape, TapeEdit, VoiceInterval


def _gesture_groups(
    intervals: tuple[VoiceInterval, ...], length: int
) -> list[tuple[tuple[VoiceInterval, ...], bool]]:
    if not intervals:
        return []
    starts = [
        index for index, interval in enumerate(intervals)
        if (previous := intervals[index - 1]).gesture_id != interval.gesture_id
        or (previous.start + previous.duration) % length != interval.start
    ]
    if not starts:
        return [(intervals, True)]
    start = starts[0]
    ordered = intervals[start:] + intervals[:start]
    groups: list[list[VoiceInterval]] = []
    for interval in ordered:
        if (
            not groups
            or groups[-1][-1].gesture_id != interval.gesture_id
            or (groups[-1][-1].start + groups[-1][-1].duration) % length
            != interval.start
        ):
            groups.append([])
        groups[-1].append(interval)
    return [(tuple(group), False) for group in groups]


def erase_region(
    tape: Tape,
    resolver: IntervalResolver,
    start: int,
    duration: int,
    allocate_gesture: Callable[[], int],
) -> None:
    """Subtract coverage and assign a fresh identity to each trailing fragment."""
    snapshot = tape.snapshot()
    edit = resolver.resolve(
        snapshot, EraseRegion(start, duration), RecordMode.OVERWRITE, 0
    )
    if not edit.remove_ids:
        return
    tape.replace(edit)
    reassign: dict[int, int] = {}
    length = tape.length_ticks
    for group, circular in _gesture_groups(snapshot.intervals, length):
        if not any(item.id in edit.remove_ids for item in group):
            continue
        origin = group[0].start
        span = sum(item.duration for item in group)
        survivors = sorted(
            (
                ((item.start - origin) % length, item)
                for item in tape.intervals()
                if item.gesture_id == group[0].gesture_id
                and (item.start - origin) % length < span
            ),
            key=lambda entry: entry[0],
        )
        runs: list[list[tuple[int, VoiceInterval]]] = []
        for offset, interval in survivors:
            if not runs or runs[-1][-1][0] + runs[-1][-1][1].duration != offset:
                runs.append([])
            runs[-1].append((offset, interval))
        if (
            circular and len(runs) > 1 and runs[0][0][0] == 0
            and runs[-1][-1][0] + runs[-1][-1][1].duration == length
        ):
            runs[0] = runs[-1] + runs[0]
            runs.pop()
        for run in runs[1:]:
            gesture_id = allocate_gesture()
            reassign.update((interval.id, gesture_id) for _, interval in run)
    if reassign:
        tape.replace(TapeEdit(
            frozenset(reassign),
            tuple(
                IntervalInsert(
                    item.start, item.duration, item.pitch, item.velocity,
                    reassign[item.id], item.id,
                )
                for item in tape.intervals() if item.id in reassign
            ),
        ))


def gesture_region(tape: Tape, target: VoiceInterval) -> tuple[int, int]:
    """Return the contiguous circular gesture containing the target."""
    first = target
    seen = {target.id}
    while True:
        previous = tape.at(first.start - 1)
        if (
            previous is None or previous.gesture_id != target.gesture_id
            or previous.id in seen
        ):
            break
        seen.add(previous.id)
        first = previous
    duration = first.duration
    current = first
    while True:
        following = tape.at(current.start + current.duration)
        if (
            following is None or following.gesture_id != target.gesture_id
            or following.id == first.id
        ):
            break
        duration += following.duration
        current = following
    return first.start, duration
