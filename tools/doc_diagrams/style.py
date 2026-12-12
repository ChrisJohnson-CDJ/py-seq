"""Semantic visual styles for the documentation diagram proof of concept."""

WIDTH = 340
MARGIN = 8
LABEL_WIDTH = 82
LANE_HEIGHT = 32
PITCH_LOW = 60
PITCH_HIGH = 72
NOTE_HEIGHT = 9
PNG_SCALE = 2
FONT = "DejaVu Sans, sans-serif"
FONT_SIZES = {"title": 12, "subtitle": 11, "label": 10, "small": 8}

# SVG presentation attributes are kept here so all diagrams share the vocabulary.
STYLE: dict[str, dict[str, str]] = {
    "canvas": {"fill": "#000000"},
    "text": {"fill": "#f1f5f9"},
    "text.secondary": {"fill": "#b0bdc7"},
    "text.note": {"fill": "#102024"},
    "tape": {"fill": "#182126", "stroke": "#8496a3", "stroke-width": "0.8", "rx": "3"},
    "grid.beat": {"stroke": "#718690", "stroke-width": "0.6"},
    "grid.subdivision": {"stroke": "#526670", "stroke-width": "0.6", "stroke-dasharray": "1 2"},
    "boundary.loop": {"stroke": "#a3b5c1", "stroke-width": "1.2"},
    "note.normal": {"fill": "#2dd4bf", "rx": "2"},
    "note.new": {"fill": "#2dd4bf", "stroke": "#ccfbf1", "stroke-width": "1", "stroke-dasharray": "4 2", "rx": "2"},
    "note.modified": {"fill": "#fbbf24", "stroke": "#fef3c7", "stroke-width": "1", "stroke-dasharray": "3 2", "rx": "2"},
    "note.selected": {"fill": "#2dd4bf", "stroke": "#c4b5fd", "stroke-width": "1.5", "rx": "2"},
    "note.erased": {"fill": "#fecaca", "stroke": "#fb7185", "stroke-width": "1", "stroke-dasharray": "3 2", "rx": "2"},
    "note.retained": {"fill": "#2dd4bf", "rx": "2"},
    "gesture.boundary": {"stroke": "#5eead4", "stroke-width": "1", "stroke-dasharray": "3 2", "fill": "none", "rx": "3"},
    "region.rest": {"fill": "#475569", "fill-opacity": "0.35", "stroke": "#94a3b8", "stroke-width": "0.6", "stroke-dasharray": "2 2"},
    "region.erased": {"fill": "#fb7185", "fill-opacity": "0.16", "stroke": "#fb7185", "stroke-width": "0.8", "stroke-dasharray": "3 3"},
    "region.retained": {"fill": "#2dd4bf", "fill-opacity": "0.12", "stroke": "#2dd4bf", "stroke-width": "0.8", "stroke-dasharray": "2 2"},
    "region.recording": {"fill": "#60a5fa", "fill-opacity": "0.16", "stroke": "#60a5fa", "stroke-width": "0.8", "stroke-dasharray": "4 2 1 2"},
    "region.punch": {"fill": "#fb7185", "fill-opacity": "0.16", "stroke": "#fb7185", "stroke-width": "0.8", "stroke-dasharray": "3 3"},
    "marker.source_origin": {"stroke": "#b0bdc7", "stroke-width": "1.5", "stroke-dasharray": "4 2"},
    "marker.phase_origin": {"stroke": "#fbbf24", "stroke-width": "2"},
    "marker.playhead": {"stroke": "#60a5fa", "stroke-width": "1.5"},
    "marker.playhead.head": {"fill": "#60a5fa"},
    "marker.record_start": {"stroke": "#4ade80", "stroke-width": "1", "stroke-dasharray": "4 2"},
    "marker.record_end": {"stroke": "#fb7185", "stroke-width": "1", "stroke-dasharray": "2 2"},
    "annotation": {"stroke": "#b0bdc7", "stroke-width": "0.8", "fill": "none"},
    "arrow.head": {"fill": "#b0bdc7"},
    "arrow": {"stroke": "#b0bdc7", "stroke-width": "0.8", "fill": "none", "marker-end": "url(#arrow)"},
}
