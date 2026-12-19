"""Export deterministic, synthetic Pygame UI specimens without MIDI hardware."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame

from py_seq.gui_runtime import GuiChannelSnapshot, GuiSnapshot, GuiTransportSnapshot
from py_seq.keyboard_composition import CompositionFeedback, KeyboardComposer
from py_seq.plugin_api import PluginControlState, PluginFeedback, PluginFeedbackItem, PluginUIState
from py_seq.pygame_gui import parse_keyboard_command
from py_seq.ui.layout import resolve_layout
from py_seq.ui.renderer import _draw_ui
from tape import VoiceInterval


def specimen_snapshot(count: int, state: str) -> GuiSnapshot:
    channels = tuple(
        GuiChannelSnapshot(
            channel_id=f"channel-{index + 1}",
            name=f"OUTPUT {index + 1}",
            midi_channel=index,
            bank_msb=0,
            program=0,
            loop_length_ticks=7680,
            phase_origin_tick=0,
            tape_revision=1,
            intervals=(
                VoiceInterval(1, 960, 960, 36 + index * 2, 100, 1),
                VoiceInterval(2, 3840, 1440, 43 + index * 2, 100, 2),
            ),
            output_connected=True,
            phase_offset_ticks=960 if index == 0 else 0,
            can_undo=index == 0,
        )
        for index in range(count)
    )
    controls = (
        PluginControlState("F1", "diagnostic", "toggle_enabled", "ENABLE", None, True, True, "toggle"),
        PluginControlState("F2", "diagnostic", "toggle_input_override", "INPUT", "100", True, False, "toggle"),
        PluginControlState("F3", "diagnostic", "toggle_output_override", "OUTPUT", "60", False, None, "toggle", True),
    )
    return GuiSnapshot(
        revision=1,
        transport=GuiTransportSnapshot(1920, 120, state == "playing", 0, 0),
        selected_channel_id="channel-1",
        recording_armed=state == "armed",
        recording_state={"armed": "WAITING_START", "recording": "RECORDING"}.get(state, "IDLE"),
        recording_start_mode="IMMEDIATE",
        recording_stop_mode="IMMEDIATE",
        recording_reference_channel_id=None,
        overwrite_channel_id=None,
        channels=channels,
        input_connected=True,
        lifecycle="running",
        notification_overflow_count=0,
        midi_input_overflow_count=0,
        muted_channel_ids=("channel-2",) if state == "playing" else (),
        plugin_ui=PluginUIState(
            "Diagnostic", "ACTIVE", controls,
            (PluginFeedback("diagnostic", "Diagnostic", (
                PluginFeedbackItem("Input velocity", "100", "OFF", 100 / 127),
                PluginFeedbackItem("Output velocity", "60", "ON", 60 / 127),
                PluginFeedbackItem("Input events", "42"),
            )),),
        ),
    )


def render_specimens(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    pygame.font.init()
    fonts = {
        "title": pygame.font.Font(None, 28),
        "small": pygame.font.Font(None, 17),
        "small_bold": pygame.font.Font(None, 17),
        "note": pygame.font.Font(None, 17),
    }
    composer = KeyboardComposer(parse_keyboard_command)
    result = composer.press("E", shifted=False, selected_channel_id="channel-1")
    feedback: CompositionFeedback | None = result.feedback
    for count, state, size in (
        (4, "playing", (800, 600)),
        (4, "recording", (1024, 600)),
        (2, "armed", (1024, 600)),
        (2, "playing", (1920, 1080)),
    ):
        snapshot = specimen_snapshot(count, state)
        surface = pygame.Surface(size)
        _draw_ui(pygame, surface, fonts, snapshot, 2.0, False, False, "", "Ready", set(),
                 composition_feedback=feedback)
        stem = f"{count}-channel-{state}-{size[0]}x{size[1]}"
        pygame.image.save(surface, str(directory / f"{stem}.png"))
        layout = resolve_layout(pygame, size, count, True)
        pygame.image.save(surface.subsurface(layout.channels[0]), str(directory / f"{stem}-channel.png"))
        if layout.plugin_feedback is not None:
            pygame.image.save(surface.subsurface(layout.plugin_feedback), str(directory / f"{stem}-plugin.png"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="directory for exported PNGs")
    args = parser.parse_args()
    render_specimens(args.directory)


if __name__ == "__main__":
    main()
