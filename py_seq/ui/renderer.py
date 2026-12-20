"""Pygame rendering of immutable GUI snapshots."""

from __future__ import annotations

from contextlib import contextmanager
from fractions import Fraction
from math import ceil, floor, isfinite
from typing import Literal

from ..four_channel_session import TICKS_PER_BEAT
from ..gui_runtime import GuiChannelSnapshot, GuiSnapshot
from ..keyboard_composition import CompositionFeedback
from .layout import resolve_layout
from .theme import DEFAULT_THEME

VISIBLE_BEATS = 16.0
PLAYHEAD_POSITION = 0.35
NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
VerticalScaleMode = Literal["fixed", "auto"]
BACKGROUND = DEFAULT_THEME.background
PANEL = DEFAULT_THEME.panel
GRID = DEFAULT_THEME.grid
PRIMARY = DEFAULT_THEME.primary
SECONDARY = DEFAULT_THEME.secondary
PLAY = DEFAULT_THEME.play
PLAYHEAD = DEFAULT_THEME.playhead
LOOP_BOUNDARY = DEFAULT_THEME.loop_boundary
PHASE_ORIGIN = DEFAULT_THEME.phase_origin
PLUGIN_ACCENT = DEFAULT_THEME.plugin_accent
PLUGIN_AVAILABLE = DEFAULT_THEME.plugin_available
PLUGIN_ACTIVE = DEFAULT_THEME.plugin_active
PLUGIN_DISABLED = DEFAULT_THEME.plugin_disabled
CHANNEL_COLORS = DEFAULT_THEME.channel_colors

_RECORDING_MODE_LABELS = {
    "IMMEDIATE": "NOW",
    "NEXT_BEAT": "BEAT",
    "AFTER_DURATION": "AFTER",
    "NEXT_GESTURE": "GESTURE",
    "NEXT_REFERENCE_LOOP_START": "LOOP",
    "MIDI_TRANSPORT": "TRANSPORT",
}


def _intersect(pygame, first, second):
    if first is None:
        return second
    left = max(first.left, second.left)
    top = max(first.top, second.top)
    right = min(first.right, second.right)
    bottom = min(first.bottom, second.bottom)
    return pygame.Rect(left, top, max(0, right - left), max(0, bottom - top))


@contextmanager
def _clip(pygame, surface, rect):
    previous = surface.get_clip()
    surface.set_clip(_intersect(pygame, previous, rect))
    try:
        yield
    finally:
        surface.set_clip(previous)

def _note_name(pitch: int) -> str:
    return f"{NOTE_NAMES[pitch % 12]}{pitch // 12 - 1}"


def _format_beat_position(position_beats: float) -> str:
    subdivisions = floor(position_beats * 64 + 0.5)
    beats, fraction = divmod(subdivisions, 64)
    return f"{beats}:{fraction:02d}"


def _loop_label(position_beats: float, loop_beats: float) -> str:
    if loop_beats <= 0:
        return "--:-- ( --%)"
    phase = (position_beats % loop_beats) if loop_beats else 0.0
    percentage = min(99, max(0, int(phase / loop_beats * 100)))
    return f"{_format_beat_position(phase)} ({percentage:3d}%)"

def _format_phase_offset(ticks: int) -> str:
    beats, remainder = divmod(ticks, TICKS_PER_BEAT)
    if not remainder:
        return str(beats)
    fraction = Fraction(remainder, 4 * TICKS_PER_BEAT)
    return f"{beats}+{fraction}" if beats else str(fraction)


def _footer_lines(
    snapshot: GuiSnapshot,
    display_beats: float,
    command_mode: bool,
    command_text: str,
    status_text: str,
) -> tuple[str, str]:
    reference = snapshot.recording_reference_channel_id or "-"
    start_mode = _RECORDING_MODE_LABELS.get(
        snapshot.recording_start_mode, snapshot.recording_start_mode
    )
    stop_mode = _RECORDING_MODE_LABELS.get(
        snapshot.recording_stop_mode, snapshot.recording_stop_mode
    )
    if snapshot.recording_start_beat_count is not None:
        start_mode = f"{start_mode} {snapshot.recording_start_beat_count}"
    if snapshot.recording_stop_after_ticks is not None:
        stop_mode = (
            f"{stop_mode} "
            f"{snapshot.recording_stop_after_ticks / TICKS_PER_BEAT:g}"
        )
    if snapshot.recording_start_gesture_count is not None:
        start_mode = f"{start_mode} {snapshot.recording_start_gesture_count}"
    if snapshot.recording_stop_gesture_count is not None:
        stop_mode = f"{stop_mode} {snapshot.recording_stop_gesture_count}"
    if snapshot.recording_stop_gesture_cycle:
        stop_mode = f"{stop_mode} CYCLE"
    configuration = (
        f"BEAT {_format_beat_position(display_beats)} | REC {snapshot.recording_state} | "
        f"START {start_mode} | STOP {stop_mode} | REF {reference} | "
        f"RESET {_reset_mode_label(snapshot)} | "
        f"MIDI TRN {snapshot.midi_transport_mode}/"
        f"{'PENDING' if snapshot.midi_transport_start_pending else 'ON' if snapshot.midi_transport_active else 'OFF'} | "
        f"CLK {snapshot.midi_clock_mode}/"
        f"{'ON' if snapshot.midi_clock_active else 'OFF'}"
    )
    if command_mode:
        channel_number = next(
            index + 1
            for index, channel in enumerate(snapshot.channels)
            if channel.channel_id == snapshot.selected_channel_id
        )
        status = f"CHAN {channel_number}> {command_text}"
    else:
        status = status_text
    return configuration, status


def _reset_mode_label(snapshot: GuiSnapshot) -> str:
    if snapshot.reset_mode == "BEAT":
        if snapshot.reset_interval_beats is None:
            return "BEAT"
        return f"BEAT {snapshot.reset_interval_beats:g}"
    return snapshot.reset_mode



def _draw_text(surface, text, font, color, position) -> None:
    surface.blit(font.render(text, True, color), position)


def _pitch_to_y(
    pitch: int, timeline, pitch_range: tuple[int, int] = (6, 66), margin: int = 8
) -> int:
    low, high = pitch_range
    if high == low:
        pitch_fraction = 0.5 if pitch == low else float(pitch > high)
    else:
        pitch_fraction = min(1.0, max(0.0, (pitch - low) / (high - low)))
    return timeline.bottom - margin - round(
        pitch_fraction * (timeline.height - 2 * margin)
    )


def _beat_to_x(beat: float, view_start: float, timeline) -> int:
    pixels_per_beat = timeline.width / VISIBLE_BEATS
    return timeline.x + round((beat - view_start) * pixels_per_beat)


def _draw_note_lane(
    pygame,
    surface,
    channel: GuiChannelSnapshot,
    color: tuple[int, int, int],
    timeline,
    display_beats: float,
    recent_occurrences: set[tuple[str, int, int]],
    note_font,
    vertical_scale: VerticalScaleMode = "auto",
) -> None:
    loop_beats = channel.loop_length_ticks / TICKS_PER_BEAT
    phase_beats = channel.phase_origin_tick / TICKS_PER_BEAT
    view_start = display_beats - VISIBLE_BEATS * PLAYHEAD_POSITION
    pixels_per_beat = timeline.width / VISIBLE_BEATS
    pitch_range = (6, 66)
    margin = 8
    if vertical_scale == "auto" and channel.intervals:
        pitches = [interval.pitch for interval in channel.intervals]
        pitch_range = (min(pitches), max(pitches))
        margin = 10
    previous_clip = surface.get_clip()
    lane_clip = _intersect(pygame, previous_clip, timeline)
    try:
        surface.set_clip(lane_clip)
        first_grid = floor(view_start)
        last_grid = ceil(view_start + VISIBLE_BEATS)
        for beat in range(first_grid, last_grid + 1):
            x = _beat_to_x(beat, view_start, timeline)
            if timeline.left <= x < timeline.right:
                pygame.draw.line(
                    surface, GRID, (x, timeline.y), (x, timeline.bottom)
                )

        if loop_beats > 0:
            for interval in channel.intervals:
                onset_in_loop = interval.start / TICKS_PER_BEAT
                duration = interval.duration / TICKS_PER_BEAT
                first_cycle = floor(
                    (view_start - phase_beats - onset_in_loop - duration)
                    / loop_beats
                )
                last_cycle = ceil(
                    (view_start + VISIBLE_BEATS - phase_beats - onset_in_loop)
                    / loop_beats
                )
                for cycle in range(first_cycle, last_cycle + 1):
                    onset = phase_beats + onset_in_loop + cycle * loop_beats
                    x = _beat_to_x(onset, view_start, timeline)
                    width = max(2, round(duration * pixels_per_beat))
                    center_y = _pitch_to_y(interval.pitch, timeline, pitch_range, margin)
                    note_rect = pygame.Rect(x, center_y - 9, width, 18)
                    pygame.draw.rect(surface, color, note_rect, border_radius=3)

                    occurrence_key = (channel.channel_id, interval.id, cycle)
                    is_recent = (
                        occurrence_key in recent_occurrences and onset < display_beats
                    )
                    if is_recent:
                        playhead_x = timeline.x + round(
                            timeline.width * PLAYHEAD_POSITION
                        )
                        surface.set_clip(
                            _intersect(pygame, lane_clip, pygame.Rect(
                                timeline.left,
                                timeline.top,
                                max(0, playhead_x - timeline.left),
                                timeline.height,
                            ))
                        )
                        dark = tuple(round(component * 0.55) for component in color)
                        pygame.draw.rect(surface, dark, note_rect, border_radius=3)
                        surface.set_clip(lane_clip)

                    label = _note_name(interval.pitch)
                    if width >= note_font.size(label)[0] + 8:
                        _draw_text(
                            surface,
                            label,
                            note_font,
                            PRIMARY if is_recent else BACKGROUND,
                            (x + 4, note_rect.y + 2),
                        )

        if channel.live_pitch is not None and channel.live_start_tick is not None:
            onset = channel.live_start_tick / TICKS_PER_BEAT
            duration = max(0.12, display_beats - onset)
            x = _beat_to_x(onset, view_start, timeline)
            width = max(3, round(duration * pixels_per_beat))
            center_y = _pitch_to_y(channel.live_pitch, timeline, pitch_range, margin)
            pygame.draw.rect(
                surface,
                PRIMARY,
                pygame.Rect(x, center_y - 10, width, 20),
                width=1,
            )

        if channel.loop_definition_active:
            x = _beat_to_x(phase_beats, view_start, timeline)
            if timeline.left <= x < timeline.right:
                pygame.draw.line(
                    surface,
                    LOOP_BOUNDARY,
                    (x, timeline.top),
                    (x, timeline.bottom),
                    1,
                )
        elif loop_beats > 0:
            first_boundary = ceil((view_start - phase_beats) / loop_beats)
            last_boundary = floor(
                (view_start + VISIBLE_BEATS - phase_beats) / loop_beats
            )
            for cycle in range(first_boundary, last_boundary + 1):
                boundary = phase_beats + cycle * loop_beats
                x = _beat_to_x(boundary, view_start, timeline)
                if timeline.left <= x < timeline.right:
                    pygame.draw.line(
                        surface,
                        LOOP_BOUNDARY,
                        (x, timeline.top),
                        (x, timeline.bottom),
                        1,
                    )

        playhead_x = timeline.x + round(timeline.width * PLAYHEAD_POSITION)
        pygame.draw.line(
            surface,
            PLAYHEAD,
            (playhead_x, timeline.top),
            (playhead_x, timeline.bottom),
            2,
        )
        if loop_beats > 0 and channel.phase_offset_ticks:
            offset_origin = phase_beats + channel.phase_offset_ticks / TICKS_PER_BEAT
            if channel.loop_definition_active:
                first_cycle = last_cycle = 0
            else:
                first_cycle = ceil((view_start - offset_origin) / loop_beats)
                last_cycle = floor(
                    (view_start + VISIBLE_BEATS - offset_origin) / loop_beats
                )
            for cycle in range(first_cycle, last_cycle + 1):
                x = _beat_to_x(offset_origin + cycle * loop_beats, view_start, timeline)
                if timeline.left <= x < timeline.right:
                    pygame.draw.line(
                        surface,
                        PHASE_ORIGIN,
                        (x, timeline.top),
                        (x, timeline.bottom),
                        1,
                    )
    finally:
        surface.set_clip(previous_clip)


def _draw_channel(pygame, screen, fonts, snapshot, channel, rect, index,
                  display_beats, show_seconds, recent_occurrences, vertical_scale):
    with _clip(pygame, screen, rect):
        color = CHANNEL_COLORS[index % len(CHANNEL_COLORS)]
        selected = channel.channel_id == snapshot.selected_channel_id
        pygame.draw.rect(screen, PANEL, rect, border_radius=5)
        pygame.draw.rect(screen, color if selected else GRID, rect, 2 if selected else 1, 5)

        loop_beats = channel.loop_length_ticks / TICKS_PER_BEAT
        relative_position = display_beats - channel.phase_origin_tick / TICKS_PER_BEAT
        phase = (
            (relative_position % loop_beats) / loop_beats
            if loop_beats and not channel.loop_definition_active
            else 0.0
        )
        if not loop_beats:
            length_label = "UNSET"
        elif (
            show_seconds
            and snapshot.transport.tempo_bpm > 0
            and isfinite(snapshot.transport.tempo_bpm)
        ):
            loop_length = loop_beats * 60 / snapshot.transport.tempo_bpm
            length_label = f"{loop_length:.1f} SEC"
        else:
            length_label = f"{loop_beats:g} BEATS"
        loop_label = (
            "--:-- ( --%)"
            if channel.loop_definition_active
            else _loop_label(relative_position, loop_beats)
        )
        if channel.pending_transpose_direction is not None:
            offset_display = f"TRANSPOSE {channel.pending_transpose_direction}?"
        else:
            offset_display = f"{channel.transpose_offset:+d}" if channel.transpose_offset != 0 else "+0"
        metadata = (
            f"{chr(ord('A') + index)} {channel.name}   {offset_display}   "
            f"MIDI CH {channel.midi_channel + 1:02d}   "
            f"BANK {channel.bank_msb:03d}  PRG {channel.program:03d}   "
            f"LOOP {length_label}   PHASE {_format_phase_offset(channel.phase_offset_ticks)}   {loop_label}"
        )
        state_label = ""
        if selected and snapshot.recording_state == "WAITING_START":
            state_label = (
                "ARMED / OVR"
                if channel.channel_id == snapshot.overwrite_channel_id
                else "ARMED / PITCH"
                if channel.channel_id == snapshot.pitch_replace_channel_id
                else "ARMED"
            )
        elif selected and snapshot.recording_state == "WAITING_STOP":
            state_label = (
                "STOP PENDING / OVR"
                if channel.channel_id == snapshot.overwrite_channel_id
                else "STOP PENDING / PITCH"
                if channel.channel_id == snapshot.pitch_replace_channel_id
                else "STOP PENDING"
            )
        elif channel.channel_id == snapshot.overwrite_channel_id:
            state_label = "OVERWRITE"
        elif channel.channel_id == snapshot.pitch_replace_channel_id:
            state_label = "PITCH REPLACE"
        elif selected and snapshot.recording_state == "RECORDING":
            state_label = {
                "ERASE_NOTE": "ERASE NOTE",
                "ERASE_GESTURE": "ERASE GESTURE",
                "PUNCH": "PUNCH",
            }.get(snapshot.record_mode, "RECORDING")
        if channel.phase_locked:
            state_label = "LOCKED / " + state_label if state_label else "LOCKED"
        if channel.channel_id in snapshot.muted_channel_ids:
            state_label = (
                "MUTED / " + state_label if state_label else "MUTED"
            )
        if channel.channel_id in snapshot.skipped_channel_ids:
            state_label = (
                "SKIPPED / " + state_label if state_label else "SKIPPED"
            )
        indicator_x = rect.x + 12
        metadata_x = indicator_x + fonts["small_bold"].size("UNDO")[0] + 8
        label_x = rect.right - 12
        if state_label:
            state_label = _truncate_text(state_label, fonts["small_bold"], rect.width - 24)
            label_x -= fonts["small_bold"].size(state_label)[0]
        metadata_font = fonts["small_bold"] if selected else fonts["small"]
        metadata = _truncate_text(
            metadata, metadata_font, max(0, label_x - metadata_x - 8)
        )
        _draw_text(
            screen,
            metadata,
            metadata_font,
            color if selected else SECONDARY,
            (metadata_x, rect.y + 7),
        )
        if state_label:
            _draw_text(
                screen,
                state_label,
                fonts["small_bold"],
                LOOP_BOUNDARY,
                (label_x, rect.y + 7),
            )
        if channel.can_undo:
            _draw_text(
                screen, "UNDO", fonts["small_bold"], LOOP_BOUNDARY,
                (indicator_x, rect.y + 7),
            )

        gauge = pygame.Rect(rect.x + 12, rect.y + 28, rect.width - 24, 3)
        pygame.draw.rect(screen, GRID, gauge)
        pygame.draw.rect(
            screen,
            color,
            pygame.Rect(gauge.x, gauge.y, round(gauge.width * phase), gauge.height),
        )
        timeline = pygame.Rect(
            rect.x + 12,
            rect.y + 38,
            rect.width - 24,
            max(24, rect.height - 45),
        )
        pygame.draw.rect(screen, BACKGROUND, timeline)
        _draw_note_lane(
            pygame,
            screen,
            channel,
            color,
            timeline,
            display_beats,
            recent_occurrences,
            fonts["note"],
            vertical_scale,
        )


def _draw_plugin_feedback(pygame, screen, fonts, rect, plugin_ui):
    with _clip(pygame, screen, rect):
        pygame.draw.rect(screen, PANEL, rect, border_radius=5)
        pygame.draw.rect(screen, GRID, rect, 1, 5)
        font = fonts["small_bold"]
        x, y = rect.x + 12, rect.y + 8
        width = max(0, rect.width - 24)
        _draw_text(screen, _truncate_text("PLUGIN FEEDBACK", font, width), font, SECONDARY, (x, y))
        y += 20
        summary = " · ".join(part for part in (plugin_ui.label, plugin_ui.status) if part)
        if not summary:
            summary = "No plugins"
        if y + 14 <= rect.bottom:
            _draw_text(screen, _truncate_text(summary, font, width), font, PLUGIN_ACCENT, (x, y))
            y += 18
        for plugin in plugin_ui.feedback:
            for item in plugin.items:
                if y + 14 > rect.bottom:
                    break
                state = f" · {item.state}" if item.state else ""
                text = f"{item.label}: {item.value}{state}"
                has_meter = item.progress is not None and width >= 180
                text_width = width - 90 if has_meter else width
                _draw_text(screen, _truncate_text(text, font, text_width), font, PRIMARY, (x, y))
                if item.progress is not None and has_meter:
                    meter = pygame.Rect(x + width - 80, y + 5, 80, 5)
                    pygame.draw.rect(screen, GRID, meter)
                    pygame.draw.rect(screen, PLUGIN_ACCENT,
                                     pygame.Rect(meter.x, meter.y, round(80 * item.progress), meter.height))
                y += 18


def _draw_transport(pygame, screen, fonts, snapshot, rect):
    width, _ = screen.get_size()
    with _clip(pygame, screen, rect):
        _draw_text(screen, "PY-SEQ", fonts["title"], PRIMARY, (20, 12))
        connected_outputs = sum(channel.output_connected for channel in snapshot.channels)
        input_state = "IN OK" if snapshot.input_connected else "IN --"
        output_state = f"OUT {connected_outputs}/{len(snapshot.channels)}"
        if snapshot.lifecycle == "failed":
            midi_status = "HOST ERROR"
            status_color = LOOP_BOUNDARY
        else:
            midi_status = f"MIDI {input_state}  {output_state}"
            status_color = PLAY
        status_x = max(20, width - fonts["small"].size(midi_status)[0] - 25)
        mute_indicator = " [MUTE ALL]" if snapshot.mute_all else ""
        state_text = ("PLAYING" if snapshot.transport.playing else "PAUSED") + mute_indicator
        state_text = _truncate_text(state_text, fonts["small_bold"], max(0, status_x - 162))
        _draw_text(
            screen,
            state_text,
            fonts["small_bold"],
            LOOP_BOUNDARY if snapshot.mute_all else (PLAY if snapshot.transport.playing else SECONDARY),
            (150, 21),
        )
        tempo_text = f"{snapshot.transport.tempo_bpm:g} BPM"
        tempo_x = max(245, 150 + fonts["small_bold"].size(state_text)[0] + 12)
        tempo_text = _truncate_text(tempo_text, fonts["small"], max(0, status_x - tempo_x - 12))
        _draw_text(
            screen,
            tempo_text,
            fonts["small"],
            PRIMARY,
            (tempo_x, 21),
        )
        midi_in_bpm = (
            "---" if snapshot.midi_in_bpm is None else str(snapshot.midi_in_bpm)
        )
        midi_in_text = f"MIDI IN BPM {midi_in_bpm}"
        if snapshot.midi_in_no_clock:
            midi_in_text += " (no clock)"
        midi_in_x = max(340, tempo_x + fonts["small"].size(tempo_text)[0] + 20)
        midi_in_text = _truncate_text(
            midi_in_text, fonts["small"], max(0, status_x - midi_in_x - 12)
        )
        _draw_text(screen, midi_in_text, fonts["small"], PRIMARY, (midi_in_x, 21))
        next_x = midi_in_x + fonts["small"].size(midi_in_text)[0] + 20
        mode_text = {
            "OVERWRITE": "OVERWRITE",
            "REPLACE_PITCH": "REPLACE",
            "ERASE_NOTE": "ERASE NOTE",
            "ERASE_GESTURE": "ERASE GESTURE",
            "PUNCH": "PUNCH",
        }.get(snapshot.record_mode)
        if mode_text is not None:
            mode_text = _truncate_text(mode_text, fonts["small_bold"], max(0, status_x - next_x - 12))
            _draw_text(screen, mode_text, fonts["small_bold"], LOOP_BOUNDARY, (next_x, 21))
            next_x += fonts["small_bold"].size(mode_text)[0] + 20
        if snapshot.coalesce:
            coalesce_text = _truncate_text(
                "COALESCE", fonts["small_bold"], max(0, status_x - next_x - 12)
            )
            _draw_text(screen, coalesce_text, fonts["small_bold"], LOOP_BOUNDARY, (next_x, 21))
            next_x += fonts["small_bold"].size(coalesce_text)[0] + 20
        plugin_ui = snapshot.plugin_ui
        plugin_label = plugin_ui.label
        if plugin_ui.status:
            plugin_label = f"{plugin_label} · {plugin_ui.status}".strip(" ·")
        if plugin_ui.feedback and len(snapshot.channels) == 4:
            compact = [
                item.compact if item.compact is not None else
                f"{item.label}:{item.value}" + (f" {item.state}" if item.state else "")
                for item in plugin_ui.feedback[0].items
            ]
            plugin_label = " ".join(
                part for part in (plugin_ui.label, plugin_ui.status, *compact) if part
            )
        elif plugin_ui.feedback:
            details = " · ".join(
                f"{item.label}: {item.value}" + (f" {item.state}" if item.state else "")
                for item in plugin_ui.feedback[0].items
            )
            plugin_label = f"{plugin_label} · {details}".strip(" ·")
        if len(snapshot.channels) == 4:
            plugin_label = _truncate_text(
                plugin_label, fonts["small"], max(0, rect.width - 40)
            )
            if plugin_label:
                _draw_text(screen, plugin_label, fonts["small"], PLUGIN_ACCENT, (20, 35))
        else:
            plugin_label = _truncate_text(
                plugin_label, fonts["small_bold"], max(0, status_x - next_x - 12)
            )
            if plugin_label:
                _draw_text(screen, plugin_label, fonts["small_bold"], PLUGIN_ACCENT, (next_x, 21))
        midi_status = _truncate_text(midi_status, fonts["small"], width - status_x - 20)
        _draw_text(screen, midi_status, fonts["small"], status_color, (status_x, 21))


def _draw_plugin_controls(pygame, screen, fonts, plugin_ui, command_mode, rect):
    width, _ = screen.get_size()
    controls_y = rect.top
    with _clip(pygame, screen, rect):
        if plugin_ui.controls:
            control_x = 10
            font = fonts["small_bold"]
            for index, control in enumerate(plugin_ui.controls):
                remaining = len(plugin_ui.controls) - index
                available = width - 10 - control_x - 5 * (remaining - 1)
                value = f" {control.value}" if control.value else ""
                label = f"{control.key} {control.label}{value}"
                box_width = min(font.size(label)[0] + 12, available // remaining)
                text = _truncate_text(label, font, box_width - 12)
                if control.faulted:
                    fill, border, text_color = PLUGIN_DISABLED, LOOP_BOUNDARY, LOOP_BOUNDARY
                elif not control.enabled or command_mode:
                    fill, border, text_color = PLUGIN_DISABLED, SECONDARY, SECONDARY
                elif control.active:
                    fill, border, text_color = PLUGIN_ACTIVE, PLUGIN_ACCENT, PRIMARY
                else:
                    fill, border, text_color = PLUGIN_AVAILABLE, PLUGIN_ACCENT, PRIMARY
                rect = pygame.Rect(control_x, controls_y, box_width, 22)
                pygame.draw.rect(screen, fill, rect, border_radius=4)
                pygame.draw.rect(screen, border, rect, 1, 4)
                _draw_text(screen, text, font, text_color, (control_x + 6, controls_y + 4))
                control_x += box_width + 5



def _draw_command_feedback(pygame, screen, fonts, snapshot, rect, display_beats,
                           command_mode, command_text, status_text, completion_preview,
                           composition_feedback, confirmation_prompt):
    width, _ = screen.get_size()
    footer_y = rect.top
    with _clip(pygame, screen, rect):
        configuration, status = _footer_lines(
            snapshot, display_beats, command_mode, command_text, status_text
        )
        if confirmation_prompt is not None:
            configuration = confirmation_prompt
        _draw_footer_configuration(screen, configuration, fonts["small"], width - 40, footer_y)
        font = fonts["small_bold"]
        available_width = width - 40
        if command_mode and completion_preview is not None:
            typed = _truncate_text(status, font, max(0, available_width // 2))
            preview = _truncate_text(
                f"  [Tab: {completion_preview}]", font, available_width - font.size(typed)[0]
            )
            _draw_text(screen, typed, font, PRIMARY, (20, footer_y + 17))
            _draw_text(
                screen, preview, font, SECONDARY, (20 + font.size(typed)[0], footer_y + 17)
            )
        elif composition_feedback is not None and not command_mode:
            status = _truncate_text(status, font, available_width // 3)
            status_x = width - 20 - font.size(status)[0]
            _draw_composition_feedback(
                pygame, screen, font, composition_feedback, footer_y + 19, status_x - 8
            )
            _draw_text(screen, status, font, SECONDARY, (status_x, footer_y + 25))
        else:
            _draw_text(
                screen,
                _truncate_text(status, font, available_width),
                font,
                PRIMARY,
                (20, footer_y + 17),
            )


def _draw_ui(
    pygame,
    screen,
    fonts,
    snapshot: GuiSnapshot,
    display_beats: float,
    show_seconds: bool,
    command_mode: bool,
    command_text: str,
    status_text: str,
    recent_occurrences: set[tuple[str, int, int]],
    completion_preview: str | None = None,
    vertical_scale: VerticalScaleMode = "auto",
    composition_feedback: CompositionFeedback | None = None,
    confirmation_prompt: str | None = None,
) -> None:
    width, height = screen.get_size()
    screen.fill(BACKGROUND)
    plugin_ui = snapshot.plugin_ui
    has_plugin = bool(snapshot.plugin_status or plugin_ui.controls or plugin_ui.feedback)
    layout = resolve_layout(
        pygame, (width, height), len(snapshot.channels), bool(plugin_ui.controls),
        has_plugin,
    )
    _draw_transport(pygame, screen, fonts, snapshot, layout.transport)
    top = layout.transport.bottom
    pygame.draw.line(
        screen,
        GRID,
        (10, top - (1 if len(snapshot.channels) == 4 and has_plugin else 5)),
        (width - 10, top - (1 if len(snapshot.channels) == 4 and has_plugin else 5)),
    )

    for index, (channel, rect) in enumerate(zip(snapshot.channels, layout.channels)):
        _draw_channel(
            pygame, screen, fonts, snapshot, channel, rect, index, display_beats,
            show_seconds, recent_occurrences, vertical_scale,
        )

    if layout.plugin_feedback is not None:
        _draw_plugin_feedback(pygame, screen, fonts, layout.plugin_feedback, plugin_ui)

    if layout.plugin_controls is not None:
        _draw_plugin_controls(pygame, screen, fonts, plugin_ui, command_mode, layout.plugin_controls)

    _draw_command_feedback(
        pygame, screen, fonts, snapshot, layout.command_feedback, display_beats,
        command_mode, command_text, status_text, completion_preview,
        composition_feedback, confirmation_prompt,
    )

def _draw_footer_configuration(screen, configuration, font, available_width: int, y: int) -> None:
    parts = configuration.split(" | ")
    separator = " | "
    gaps = len(parts) - 1
    widths = [font.size(part)[0] for part in parts]
    separator_width = font.size(separator)[0]
    extra = available_width - sum(widths) - gaps * separator_width
    if extra < 0 or not gaps:
        _draw_text(
            screen, _truncate_text(configuration, font, available_width),
            font, SECONDARY, (20, y),
        )
        return

    spacing, remainder = divmod(extra, gaps)
    x = 20
    for index, (part, part_width) in enumerate(zip(parts, widths)):
        _draw_text(screen, part, font, SECONDARY, (x, y))
        x += part_width
        if index < gaps:
            gap = spacing + (index < remainder)
            _draw_text(screen, separator, font, SECONDARY, (x + gap // 2, y))
            x += separator_width + gap


def _truncate_text(text, font, available_width: int) -> str:
    if available_width <= 0 or font.size(text)[0] <= available_width:
        return text if available_width > 0 else ""
    ellipsis = "..."
    ellipsis_width = font.size(ellipsis)[0]
    if ellipsis_width > available_width:
        return ""
    prefix = text
    while prefix and font.size(prefix)[0] + ellipsis_width > available_width:
        prefix = prefix[:-1]
    return f"{prefix}{ellipsis}"


def _draw_composition_feedback(pygame, screen, font, feedback, y: int, right: int) -> None:
    if feedback is None:
        return
    x = 20
    scope_color = (216, 181, 75) if feedback.scope == "GLOBAL" else SECONDARY
    scope = _truncate_text(feedback.scope, font, min(70, max(0, right - x)))
    _draw_text(screen, scope, font, scope_color, (x, y + 6))
    x += font.size(scope)[0] + 10
    for keycap in feedback.keycaps:
        cap_width = max(32, font.size(keycap.physical)[0] + 10, font.size(keycap.concept)[0] + 10)
        if x + cap_width > right:
            break
        _draw_keycap(pygame, screen, font, keycap, x, y, cap_width,
                     selected=True, invalid=feedback.state == "invalid")
        x += cap_width + 3
    available = max(0, right - 5 - x)
    if available:
        color = LOOP_BOUNDARY if feedback.state == "invalid" else PRIMARY
        message = _truncate_text(feedback.message, font, available)
        _draw_text(screen, message, font, color, (x + 5, y + 6))


def _draw_keycap(pygame, screen, font, keycap, x, y, width, *, selected, invalid=False):
    cap = pygame.Rect(x, y, width, 29)
    if selected:
        pygame.draw.rect(screen, keycap.color, cap, border_radius=4)
    border = LOOP_BOUNDARY if invalid else keycap.color
    pygame.draw.rect(screen, border, cap, 1, border_radius=4)
    text_color = (PRIMARY if keycap.color == (82, 90, 102) else BACKGROUND) if selected else PRIMARY
    _draw_text(
        screen, keycap.physical, font, text_color,
        (x + (width - font.size(keycap.physical)[0]) // 2, y + 1),
    )
    if keycap.concept:
        _draw_text(
            screen, keycap.concept, font, text_color,
            (x + (width - font.size(keycap.concept)[0]) // 2, y + 14),
        )


