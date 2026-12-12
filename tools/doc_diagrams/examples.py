"""Compact concept diagrams composed from the shared SVG primitives."""

from math import ceil

from . import style
from .drawing import Diagram, Lane


GESTURE_BEFORE = ((0, 1, 60, "C4"), (1, 1, 64, "E4"),
                  (2, 0.75, 67, "G4"), (2.75, 0.75, 65, "F4"))
GESTURE_AFTER = GESTURE_BEFORE[:2]
PUNCH_BEFORE = ((0, 1.25, 60, "C4"), (1.25, 1, 64, "E4"),
                (2.25, 1.25, 67, "G4"))
PUNCH_AFTER = ((0, 1.25, 60, "C4"), (1.25, 0.25, 64, "E4"),
               (2.5, 1, 67, "G4"))
PHASE_NOTES = ((0, 1, 60, "C4"), (1, 1, 64, "E4"), (2, 1, 67, "G4"))
PHASE_STATES = ((0, 3), (1, 3), (1, 1))


def _notes(d: Diagram, lane: Lane, notes: tuple[tuple[float, float, int, str], ...],
           kind: str = "normal") -> None:
    for start, duration, pitch, _ in notes:
        d.note(lane, start, duration, pitch, "", kind)


def tape_anatomy() -> Diagram:
    d = Diagram(132)
    d.title("Tape anatomy")
    lane = d.lane(42, 4, "Tape")
    d.tape(lane, subdivisions=2)
    d.region(lane, 3, 4, "rest")
    _notes(d, lane, GESTURE_BEFORE[:3])
    d.gesture(lane, 0, 2, "gesture")
    d.marker(lane, 0, "source_origin")
    d.marker(lane, 2, "phase_origin")
    d.marker(lane, 3.25, "playhead")
    d.text(lane.time(0), 88, "source", size="small", anchor="middle")
    d.text(lane.time(2), 88, "phase", size="small", anchor="middle")
    d.text(lane.time(3.25), 88, "playhead", size="small", anchor="middle")
    d.text(lane.time(3.7), 70, "rest", size="small", anchor="middle")
    d.legend(8, 111, (("note.normal", "note"), ("gesture.boundary", "gesture"),
                      ("grid.subdivision", "half-beat")))
    return d


def subtractive() -> Diagram:
    d = Diagram(260)
    d.title("Subtractive recording")
    d.text(8, 32, "Erase a gesture", size="subtitle", bold=True)
    before = d.lane(44, 4, "Before")
    after = d.lane(87, 4, "After")
    for lane in (before, after):
        d.tape(lane)
    _notes(d, before, GESTURE_BEFORE[:2])
    _notes(d, before, GESTURE_BEFORE[2:], "selected")
    d.gesture(before, 2, 3.5, "G2")
    d.region(before, 2, 3.5, "erased")
    _notes(d, after, GESTURE_AFTER, "retained")
    d.region(after, 2, 3.5, "rest", "rest")

    d.text(8, 147, "Punch a time interval", size="subtitle", bold=True)
    before = d.lane(159, 4, "Before")
    after = d.lane(202, 4, "After")
    for lane in (before, after):
        d.tape(lane)
    _notes(d, before, PUNCH_BEFORE)
    _notes(d, after, PUNCH_AFTER, "retained")
    d.gesture(after, 0, 1.5, "G7")
    d.gesture(after, 2.5, 3.5, "new ID")
    d.region(before, 1.5, 2.5, "punch")
    d.region(after, 1.5, 2.5, "punch")
    d.text((after.time(1.5) + after.time(2.5)) / 2, 251,
           "punch interval", size="small", anchor="middle")
    return d


def phase_navigation() -> Diagram:
    d = Diagram(189)
    d.title("Deferred phase and reset")
    for y, label, (phase, playhead) in zip(
        (40, 92, 144), ("Initial", "Deferred", "Reset"), PHASE_STATES
    ):
        lane = d.lane(y, 4, label)
        d.tape(lane)
        _notes(d, lane, PHASE_NOTES)
        d.marker(lane, 0, "source_origin")
        d.marker(lane, phase, "phase_origin")
        d.marker(lane, playhead, "playhead")
    d.text(94, 34, "source = phase", size="small")
    d.text(270, 34, "playhead", size="small")
    d.text(94, 86, "source", size="small")
    d.text(153, 86, "phase", size="small")
    d.text(270, 86, "playhead", size="small")
    d.text(94, 138, "source", size="small")
    d.text(153, 138, "phase = playhead", size="small")
    return d


def parallel_loops() -> Diagram:
    d = Diagram(140)
    d.title("Parallel loops")
    for y, label, length in ((36, "3 beats", 3), (90, "4 beats", 4)):
        lane = d.lane(y, 12, label)
        d.tape(lane, loop_length=length)
        for start in range(0, 12, length):
            d.note(lane, start, 1, 60, "")
            d.note(lane, start + 1, 1, 67, "")
        d.marker(lane, 5, "playhead")
    d.text(90, 133, "0", size="small")
    d.text(332, 133, "12 beats", size="small", anchor="end")
    return d


def style_reference() -> Diagram:
    styles = list(style.STYLE)
    rows = ceil(len(styles) / 2)
    examples_y = 49 + rows * 17
    d = Diagram(examples_y + 345)
    d.title("Visual vocabulary")
    d.text(8, 29, "title", size="title", bold=True)
    d.text(55, 29, "subtitle", size="subtitle")
    d.text(120, 29, "label", size="label")
    d.text(165, 29, "small", size="small")
    for index, name in enumerate(styles):
        col, row = divmod(index, rows)
        x, y = 8 + col * 166, 46 + row * 17
        attrs = style.STYLE[name]
        if "stroke" in attrs and attrs.get("fill", "none") == "none":
            d.line(x, y, x + 24, y, name)
        else:
            d.rect(x, y - 6, 24, 10, "tape")
            d.rect(x + 1, y - 5, 22, 8, name)
        d.text(x + 29, y + 3, name, size="small")

    d.text(8, examples_y, "Tape, notes, gesture and markers", size="label", bold=True)
    lane = d.lane(examples_y + 19, 6, "Primitives")
    d.tape(lane, subdivisions=2)
    for index, kind in enumerate(("normal", "new", "modified", "selected", "erased", "retained")):
        d.note(lane, index, 0.7, 64 + index, "", kind)
    d.gesture(lane, 0, 2, "")
    d.marker(lane, 0, "source_origin")
    d.marker(lane, 2, "phase_origin")
    d.marker(lane, 4, "playhead")
    d.marker(lane, 5, "record_start")
    d.marker(lane, 6, "record_end")
    d.text(8, examples_y + 66, "source  |  phase  |  playhead  |  record start/end",
           size="small")
    d.duration(lane, 0, 2, examples_y + 82, "duration")
    d.arrow(lane.time(3), examples_y + 82, lane.time(4), examples_y + 82, "move")
    d.wrap(lane, 0, 6, examples_y + 110)
    d.text(8, examples_y + 117, "wrap", size="small")
    d.callout(8, examples_y + 136, 155, examples_y + 136, "callout")
    d.legend(175, examples_y + 136, (("note.normal", "note"),))
    for offset, label, after in ((155, "Before", False), (198, "After", True)):
        lane = d.lane(examples_y + offset, 4, label)
        d.tape(lane)
        d.note(lane, 0, 1, 60, "", "retained")
        if not after:
            d.note(lane, 1, 1, 64, "", "selected")
        d.note(lane, 2, 1, 67, "", "new" if after else "normal")
        if after:
            d.region(lane, 1, 2, "rest")
    lane = d.lane(examples_y + 241, 4, "Parallel")
    d.tape(lane, loop_length=2)
    for start in (0, 2):
        d.note(lane, start, 1, 60, "")
        d.note(lane, start + 1, 1, 67, "")
    lane = d.lane(examples_y + 284, 4, "Seam note")
    d.tape(lane)
    d.note(lane, 3.5, 1, 67, "", wrap=True)
    return d


DIAGRAMS = {
    "style_reference": style_reference,
    "tape_anatomy": tape_anatomy,
    "subtractive": subtractive,
    "phase_navigation": phase_navigation,
    "parallel_loops": parallel_loops,
}
