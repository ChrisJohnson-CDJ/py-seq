"""Small SVG drawing vocabulary using beats and MIDI pitches for tape lanes."""

from dataclasses import dataclass
from xml.etree import ElementTree as ET

from . import style


@dataclass(frozen=True)
class Lane:
    x: float
    y: float
    width: float
    beats: float
    height: float = style.LANE_HEIGHT

    def time(self, beat: float) -> float:
        return self.x + beat * self.width / self.beats

    def pitch(self, pitch: int) -> float:
        if not style.PITCH_LOW <= pitch <= style.PITCH_HIGH:
            raise ValueError("pitch is outside the diagram pitch range")
        return self.y + 4 + (style.PITCH_HIGH - pitch) * (
            self.height - 8 - style.NOTE_HEIGHT
        ) / (style.PITCH_HIGH - style.PITCH_LOW)


class Diagram:
    def __init__(self, height: int, width: int = style.WIDTH) -> None:
        self.width = width
        self.height = height
        self.root = ET.Element(
            "svg",
            {"xmlns": "http://www.w3.org/2000/svg", "width": str(width),
             "height": str(height), "viewBox": f"0 0 {width} {height}",
             "role": "img"},
        )
        defs = ET.SubElement(self.root, "defs")
        marker = ET.SubElement(
            defs, "marker",
            {"id": "arrow", "viewBox": "0 0 10 10", "refX": "9", "refY": "5",
             "markerWidth": "7", "markerHeight": "7", "orient": "auto"},
        )
        ET.SubElement(marker, "path", {"d": "M 0 0 L 10 5 L 0 10 Z",
                                       **style.STYLE["arrow.head"]})
        self.rect(0, 0, width, height, "canvas")

    def element(self, tag: str, kind: str, **attributes: object) -> ET.Element:
        values = {key.replace("_", "-"): str(value) for key, value in attributes.items()}
        return ET.SubElement(self.root, tag, {**style.STYLE[kind], **values})

    def rect(self, x: float, y: float, width: float, height: float, kind: str) -> None:
        self.element("rect", kind, x=x, y=y, width=width, height=height)

    def line(self, x1: float, y1: float, x2: float, y2: float, kind: str) -> None:
        self.element("line", kind, x1=x1, y1=y1, x2=x2, y2=y2)

    def text(
        self, x: float, y: float, text: str, *, size: str = "label",
        anchor: str = "start", kind: str = "text", bold: bool = False,
    ) -> None:
        node = self.element(
            "text", kind, x=x, y=y, text_anchor=anchor, font_family=style.FONT,
            font_size=style.FONT_SIZES[size], font_weight="bold" if bold else "normal",
        )
        node.text = text

    def title(self, title: str, subtitle: str = "") -> None:
        ET.SubElement(self.root, "title").text = title
        self.text(style.MARGIN, 14, title, size="title", bold=True)
        if subtitle:
            self.text(style.MARGIN, 28, subtitle, size="small", kind="text.secondary")

    def lane(self, y: float, beats: float, label: str, *, width: float | None = None) -> Lane:
        if beats <= 0:
            raise ValueError("a diagram lane needs a positive time span")
        left = style.MARGIN + style.LABEL_WIDTH
        lane = Lane(left, y, width if width is not None else self.width - left - style.MARGIN,
                    beats)
        self.text(style.MARGIN, y + lane.height / 2 + 3, label)
        return lane

    def tape(self, lane: Lane, *, subdivisions: int = 0, loop_length: float | None = None) -> None:
        if subdivisions < 0:
            raise ValueError("subdivisions must be nonnegative")
        if loop_length is not None and loop_length <= 0:
            raise ValueError("loop length must be positive")
        self.rect(lane.x, lane.y, lane.width, lane.height, "tape")
        for i in range(1, int(lane.beats * subdivisions)):
            beat = i / subdivisions
            kind = "grid.beat" if i % subdivisions == 0 else "grid.subdivision"
            self.line(lane.time(beat), lane.y, lane.time(beat), lane.y + lane.height, kind)
        boundary = loop_length or lane.beats
        i = 0
        while i * boundary <= lane.beats:
            x = lane.time(i * boundary)
            self.line(x, lane.y, x, lane.y + lane.height, "boundary.loop")
            i += 1

    def ticks(self, lane: Lane) -> None:
        for beat in range(int(lane.beats) + 1):
            self.text(lane.time(beat), lane.y + lane.height + 10, str(beat),
                      size="small", anchor="middle", kind="text.secondary")

    def region(self, lane: Lane, start: float, end: float, kind: str, label: str = "") -> None:
        if not 0 <= start < end <= lane.beats:
            raise ValueError("region must lie within its lane")
        self.rect(lane.time(start), lane.y, lane.time(end) - lane.time(start),
                  lane.height, f"region.{kind}")
        if label:
            self.text((lane.time(start) + lane.time(end)) / 2, lane.y + lane.height - 3,
                      label, size="small", anchor="middle")

    def note(
        self, lane: Lane, start: float, duration: float, pitch: int,
        label: str, kind: str = "normal", *, wrap: bool = False,
    ) -> None:
        if not 0 <= start < lane.beats or not 0 < duration <= lane.beats:
            raise ValueError("invalid note position or duration")
        if not wrap and start + duration > lane.beats:
            raise ValueError("note extends beyond lane; request wrap explicitly")
        segments = [(start, min(duration, lane.beats - start))]
        if start + duration > lane.beats:
            segments.append((0, start + duration - lane.beats))
        for index, (onset, length) in enumerate(segments):
            x, y = lane.time(onset), lane.pitch(pitch)
            self.rect(x, y, lane.time(length) - lane.time(0), style.NOTE_HEIGHT,
                      f"note.{kind}")
            if index == 0 and label:
                self.text(x + 3, y + 8, label, size="small", kind="text.note", bold=True)

    def gesture(self, lane: Lane, start: float, end: float, label: str) -> None:
        if not 0 <= start < end <= lane.beats:
            raise ValueError("gesture must lie within its lane")
        self.rect(lane.time(start), lane.y + 1, lane.time(end) - lane.time(start),
                  lane.height - 2, "gesture.boundary")
        if label:
            self.text((lane.time(start) + lane.time(end)) / 2, lane.y - 3, label,
                      size="small", anchor="middle")

    def marker(self, lane: Lane, beat: float, kind: str, label: str = "") -> None:
        if not 0 <= beat <= lane.beats:
            raise ValueError("marker must lie within its lane")
        x = lane.time(beat)
        self.line(x, lane.y, x, lane.y + lane.height, f"marker.{kind}")
        if kind == "playhead":
            self.element("polygon", "marker.playhead.head",
                         points=f"{x - 3},{lane.y} {x + 3},{lane.y} {x},{lane.y + 5}")
        if label:
            self.text(x + 3, lane.y - 3, label, size="small")

    def arrow(self, x1: float, y1: float, x2: float, y2: float, label: str = "") -> None:
        self.line(x1, y1, x2, y2, "arrow")
        if label:
            self.text((x1 + x2) / 2, min(y1, y2) - 5, label, size="small", anchor="middle")

    def callout(self, x: float, y: float, target_x: float, target_y: float, label: str) -> None:
        self.text(x, y, label, size="small")
        self.arrow(x + 65, y + 4, target_x, target_y)

    def legend(self, x: float, y: float, entries: tuple[tuple[str, str], ...]) -> None:
        for index, (kind, label) in enumerate(entries):
            left = x + index * 105
            attrs = style.STYLE[kind]
            if "stroke" in attrs and attrs.get("fill", "none") == "none":
                self.line(left, y, left + 14, y, kind)
            else:
                self.rect(left, y - 5, 14, 8, kind)
            self.text(left + 19, y + 3, label, size="small")

    def duration(self, lane: Lane, start: float, end: float, y: float, label: str) -> None:
        self.line(lane.time(start), y, lane.time(end), y, "annotation")
        for beat in (start, end):
            self.line(lane.time(beat), y - 4, lane.time(beat), y + 4, "annotation")
        self.text((lane.time(start) + lane.time(end)) / 2, y - 5, label,
                  size="small", anchor="middle")

    def wrap(self, lane: Lane, start: float, end: float, y: float) -> None:
        self.element(
            "path", "annotation",
            d=f"M {lane.time(end)} {y} Q {(lane.time(start) + lane.time(end)) / 2} {y - 28} {lane.time(start)} {y}",
        )
        x = lane.time(start)
        self.element("polygon", "arrow.head", points=f"{x},{y} {x + 9},{y - 5} {x + 9},{y + 5}")

    def svg(self) -> bytes:
        return ET.tostring(self.root, encoding="utf-8", xml_declaration=True)
