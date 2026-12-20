"""Resolve the existing session presentations into non-overlapping regions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .theme import DEFAULT_THEME

if TYPE_CHECKING:
    from pygame import Rect


MINIMUM_SIZE = (800, 600)


@dataclass(frozen=True, slots=True)
class ViewLayout:
    transport: Rect
    channels: tuple[Rect, ...]
    plugin_feedback: Rect | None
    plugin_controls: Rect | None
    command_feedback: Rect


def resolve_layout(
    pygame, size: tuple[int, int], channel_count: int, has_controls: bool,
    has_plugin: bool = True,
) -> ViewLayout:
    """Reserve footer and controls first; distribute remaining pixels deterministically.

    Below MINIMUM_SIZE, regions shrink to fit and may have zero height. Text and
    other content must still be clipped by the renderer.
    """
    if channel_count not in (2, 4):
        raise ValueError("the GUI supports two or four channels")
    width, height = (max(0, value) for value in size)
    inset = min(DEFAULT_THEME.inset, width // 2)
    inner_width = max(0, width - 2 * inset)
    footer_height = min(DEFAULT_THEME.footer_height, height)
    footer_top = height - footer_height
    header_height = min(DEFAULT_THEME.transport_height, footer_top)
    remaining = footer_top - header_height
    channel_minimum = channel_count * 32 + (channel_count - 1) * DEFAULT_THEME.gap
    controls_height = (
        min(DEFAULT_THEME.controls_height, max(0, remaining - channel_minimum))
        if has_controls else 0
    )
    controls_top = footer_top - controls_height
    top = header_height
    content_bottom = max(top, controls_top - min(DEFAULT_THEME.gap, controls_top - top))
    available = content_bottom - top
    gap = min(DEFAULT_THEME.gap, available // max(1, channel_count - 1))
    if channel_count == 2 and has_plugin:
        lane_area = max(available // 2, min(available, channel_minimum))
        gap = min(gap, lane_area)
    else:
        lane_area = available
    lane_pixels = max(0, lane_area - gap * (channel_count - 1))
    lane_height, remainder = divmod(lane_pixels, channel_count)
    y = top
    channels = []
    for index in range(channel_count):
        current_height = lane_height + (index < remainder)
        channels.append(pygame.Rect(inset, y, inner_width, current_height))
        y += current_height + (gap if index + 1 < channel_count else 0)
    panel = None
    if channel_count == 2 and has_plugin:
        panel_top = min(content_bottom, y + min(DEFAULT_THEME.gap, content_bottom - y))
        panel = pygame.Rect(inset, panel_top, inner_width, content_bottom - panel_top)
    controls = (
        pygame.Rect(inset, controls_top, inner_width, controls_height)
        if has_controls else None
    )
    return ViewLayout(
        pygame.Rect(0, 0, width, top), tuple(channels), panel, controls,
        pygame.Rect(0, footer_top, width, footer_height),
    )
