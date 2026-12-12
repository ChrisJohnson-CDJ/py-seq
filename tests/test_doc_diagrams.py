import struct
import subprocess
import sys
from xml.etree import ElementTree as ET

import mido
import pytest

from interval_resolver import RecordMode
from py_seq.four_channel_session import TICKS_PER_BEAT
from tape import IntervalInsert
from tools.doc_diagrams import style
from tools.doc_diagrams.drawing import Diagram
from tools.doc_diagrams.examples import (
    DIAGRAMS,
    GESTURE_AFTER,
    GESTURE_BEFORE,
    PHASE_NOTES,
    PHASE_STATES,
    PUNCH_AFTER,
    PUNCH_BEFORE,
)
from tools.doc_scenarios import _session, phase_scenario, punch_scenario


def _musical_notes(intervals):
    return tuple(
        (note.start / TICKS_PER_BEAT, note.duration / TICKS_PER_BEAT, note.pitch)
        for note in intervals
    )


def _geometry(notes):
    return tuple(note[:3] for note in notes)


def test_punch_diagram_matches_actual_recording():
    scenario = punch_scenario()
    assert _musical_notes(scenario.before.intervals) == _geometry(PUNCH_BEFORE)
    assert _musical_notes(scenario.after.intervals) == _geometry(PUNCH_AFTER)
    assert scenario.punch_start / TICKS_PER_BEAT == 1.5
    assert scenario.punch_end / TICKS_PER_BEAT == 2.5
    assert scenario.after.intervals[0].gesture_id == scenario.before.intervals[0].gesture_id
    assert scenario.after.intervals[-1].gesture_id != scenario.before.intervals[0].gesture_id


def test_gesture_erasure_diagram_matches_actual_recording():
    beat = TICKS_PER_BEAT
    session, _ = _session((4 * beat, 4 * beat, 4 * beat, 4 * beat))
    try:
        for index, (start, duration, pitch, _) in enumerate(GESTURE_BEFORE):
            session.tape(0).insert(
                IntervalInsert(int(start * beat), int(duration * beat), pitch, 90,
                               1 if index < 2 else 2)
            )
        session.toggle_transport()
        session.set_subtractive_mode(RecordMode.ERASE_GESTURE)
        session.process_midi_message(
            mido.Message("note_on", note=99, velocity=1), 9 * beat // 4
        )
        assert _musical_notes(session.tape(0).intervals()) == _geometry(GESTURE_AFTER)
        assert session.tape(0).length_ticks == 4 * beat
    finally:
        session.close()


def test_phase_diagram_positions_match_actual_reset():
    scenario = phase_scenario()
    positions = tuple(
        (
            snapshot.channels[0].phase_offset_ticks / TICKS_PER_BEAT,
            (snapshot.transport.position_ticks - snapshot.channels[0].phase_origin_tick)
            / TICKS_PER_BEAT,
        )
        for snapshot in (scenario.before, scenario.deferred, scenario.reset)
    )
    assert positions == PHASE_STATES
    assert scenario.before.channels[0].intervals == scenario.reset.channels[0].intervals
    assert _musical_notes(scenario.before.channels[0].intervals) == _geometry(PHASE_NOTES)


def test_note_geometry_and_wrap_use_musical_coordinates():
    d = Diagram(200)
    lane = d.lane(30, 4, "A", width=400)
    d.note(lane, 3.5, 1, 64, "E4", wrap=True)
    root = ET.fromstring(d.svg())
    rects = [
        item for item in root.iter("{http://www.w3.org/2000/svg}rect")
        if item.get("fill") == style.STYLE["note.normal"]["fill"]
    ]
    assert [(float(item.get("x", "0")), float(item.get("width", "0"))) for item in rects] == [
        (lane.time(3.5), 50), (lane.time(0), 50)
    ]
    assert lane.pitch(67) < lane.pitch(60)
    with pytest.raises(ValueError):
        d.note(lane, 3.5, 1, 64, "E4")


def test_style_changes_propagate_to_all_diagrams(monkeypatch):
    monkeypatch.setitem(style.STYLE["note.normal"], "fill", "#123456")
    for build in DIAGRAMS.values():
        assert b"#123456" in build().svg()
    reference = DIAGRAMS["style_reference"]().svg().decode()
    assert all(name in reference for name in style.STYLE)


def test_concept_diagrams_remain_compact():
    for name, build in DIAGRAMS.items():
        if name == "style_reference":
            continue
        root = ET.fromstring(build().svg())
        assert int(root.attrib["width"]) <= 340
        assert int(root.attrib["height"]) <= 260


def test_diagrams_have_opaque_black_backgrounds():
    for build in DIAGRAMS.values():
        root = ET.fromstring(build().svg())
        background = root.find("{http://www.w3.org/2000/svg}rect")
        assert background is not None
        assert background.attrib["fill"] == "#000000"
        assert "fill-opacity" not in background.attrib
        assert background.attrib["width"] == root.attrib["width"]
        assert background.attrib["height"] == root.attrib["height"]


def test_cli_png_is_rasterized_from_svg_and_reproducible(tmp_path):
    pytest.importorskip("cairosvg")
    image_module = pytest.importorskip("PIL.Image")
    command = [sys.executable, "-m", "tools.doc_diagrams.generate"]
    subprocess.run(command + ["tape_anatomy", "--output-dir", str(tmp_path)], check=True)
    svg, png = tmp_path / "tape_anatomy.svg", tmp_path / "tape_anatomy.png"
    first = (svg.read_bytes(), png.read_bytes())
    assert first[1][:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", first[1][16:24]) == (style.WIDTH * style.PNG_SCALE, 132 * style.PNG_SCALE)
    lane = Diagram(132).lane(42, 4, "A")
    with image_module.open(png) as image:
        assert image.convert("RGBA").getpixel((0, 0)) == (0, 0, 0, 255)
        pixel = image.convert("RGB").getpixel(
            (round(lane.time(2.375) * style.PNG_SCALE),
             round((lane.pitch(67) + style.NOTE_HEIGHT / 2) * style.PNG_SCALE))
        )
    assert pixel == tuple(bytes.fromhex(style.STYLE["note.normal"]["fill"].lstrip("#")))
    subprocess.run(command + ["--png-from", str(svg)], check=True)
    assert png.read_bytes() == first[1]
    subprocess.run(command + ["tape_anatomy", "--output-dir", str(tmp_path)], check=True)
    assert (svg.read_bytes(), png.read_bytes()) == first
