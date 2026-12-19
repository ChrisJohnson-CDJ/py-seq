"""Shared visual constants for the Pygame interface."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Theme:
    background: tuple[int, int, int] = (11, 15, 20)
    panel: tuple[int, int, int] = (18, 26, 33)
    grid: tuple[int, int, int] = (32, 48, 60)
    primary: tuple[int, int, int] = (230, 238, 244)
    secondary: tuple[int, int, int] = (140, 161, 178)
    play: tuple[int, int, int] = (94, 201, 125)
    playhead: tuple[int, int, int] = (246, 248, 250)
    loop_boundary: tuple[int, int, int] = (224, 108, 117)
    phase_origin: tuple[int, int, int] = (255, 196, 86)
    plugin_accent: tuple[int, int, int] = (163, 120, 196)
    plugin_available: tuple[int, int, int] = (41, 32, 54)
    plugin_active: tuple[int, int, int] = (76, 43, 112)
    plugin_disabled: tuple[int, int, int] = (36, 43, 52)
    channel_colors: tuple[tuple[int, int, int], ...] = (
        (109, 182, 230),
        (212, 161, 94),
        (143, 193, 126),
        (183, 154, 227),
    )
    inset: int = 10
    gap: int = 5
    transport_height: int = 50
    footer_height: int = 51
    controls_height: int = 27
    font_family: str = "dejavusansmono"
    title_font_size: int = 22
    body_font_size: int = 12


DEFAULT_THEME = Theme()
