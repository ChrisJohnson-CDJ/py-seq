from copy import deepcopy
from dataclasses import replace

import pytest

pygame = pytest.importorskip("pygame")

from py_seq.ui.layout import resolve_layout
from py_seq.ui import renderer
from py_seq.ui.renderer import _draw_ui
from py_seq.keyboard_composition import KeyboardComposer
from py_seq.pygame_gui import parse_keyboard_command
from tools.render_ui_specimens import specimen_snapshot


@pytest.mark.parametrize("count", [2, 4])
def test_echo_feedback_and_controls_render_from_immutable_snapshot(count, monkeypatch):
    from plugins.entropy_echo import PLUGIN_DEFINITION
    from py_seq.plugin_api import PluginBinding, PluginConfiguration, PluginHost, PluginRegistry

    registry = PluginRegistry()
    registry.register(PLUGIN_DEFINITION)
    host = PluginHost(registry, channel_count=lambda: count)
    host.apply_configuration(
        (PluginConfiguration("entropy_echo", True),),
        (
            PluginBinding("F1", "entropy_echo", "transfer_replace"),
            PluginBinding("F2", "entropy_echo", "toggle_cv"),
            PluginBinding("F4", "entropy_echo", "toggle_freeze"),
            PluginBinding("F5", "entropy_echo", "restore_dynamics"),
        ),
    )
    snapshot = replace(specimen_snapshot(count, "playing"), plugin_ui=host.ui_state())
    before = deepcopy(snapshot)
    pygame.font.init()
    font = pygame.font.Font(None, 17)
    fonts = dict.fromkeys(("title", "small", "small_bold", "note"), font)
    surface = pygame.Surface((800, 600))
    texts = []
    draw_text = renderer._draw_text

    def capture(surface, text, font, color, position):
        texts.append(text)
        draw_text(surface, text, font, color, position)

    monkeypatch.setattr(renderer, "_draw_text", capture)
    _draw_ui(pygame, surface, fonts, snapshot, 2, False, False, "", "Ready", set())
    assert snapshot == before
    assert any(("CH1 > CH2" if count == 2 else "CH1>CH2") in text for text in texts)
    assert any("85%" in text for text in texts)
    assert any("1/8" in text for text in texts)
    assert any("F1" in text for text in texts)
    assert any("F2" in text for text in texts)
    host.shutdown()


def test_four_channel_echo_compact_status_fits_minimum_width(monkeypatch):
    from plugins.entropy_echo import PLUGIN_DEFINITION
    from py_seq.plugin_api import PluginConfiguration, PluginHost, PluginRegistry

    registry = PluginRegistry()
    registry.register(PLUGIN_DEFINITION)
    host = PluginHost(registry, channel_count=lambda: 4)
    host.configure((PluginConfiguration("entropy_echo", True),))
    snapshot = replace(specimen_snapshot(4, "playing"), plugin_ui=host.ui_state())
    pygame.font.init()
    font = pygame.font.SysFont("dejavusansmono", 12)
    fonts = dict.fromkeys(("title", "small", "small_bold", "note"), font)
    texts = []
    draw_text = renderer._draw_text

    def capture(surface, text, font, color, position):
        texts.append(text)
        draw_text(surface, text, font, color, position)

    monkeypatch.setattr(renderer, "_draw_text", capture)
    _draw_ui(pygame, pygame.Surface((800, 600)), fonts, snapshot, 2, False, False, "", "Ready", set())
    row = next(text for text in texts if "CH1>CH2" in text)
    for value in ("Delay:1/8", "CV:85%ON", "Erode:12%OFF", "Grid:1/16", "Epoch:0", "Gate:N/A", "ACTIVE"):
        assert value in row
    assert "…" not in row
    host.shutdown()


@pytest.mark.parametrize("size", [(800, 600), (801, 601), (1920, 1081), (100, 60)])
@pytest.mark.parametrize("count", [2, 4])
@pytest.mark.parametrize("controls", [False, True])
def test_layout_regions_fit_without_overlap(size, count, controls):
    layout = resolve_layout(pygame, size, count, controls)
    regions = [layout.transport, *layout.channels]
    if layout.plugin_feedback is not None:
        regions.append(layout.plugin_feedback)
    if layout.plugin_controls is not None:
        regions.append(layout.plugin_controls)
    regions.append(layout.command_feedback)
    bounds = pygame.Rect((0, 0), size)
    for region in regions:
        assert region.width >= 0 and region.height >= 0
        assert bounds.contains(region)
    for i, first in enumerate(regions):
        assert not any(first.colliderect(second) for second in regions[i + 1:])
    heights = [region.height for region in layout.channels]
    assert max(heights) - min(heights) <= 1
    assert (layout.plugin_feedback is not None) == (count == 2)


def test_layout_recomputes_for_resize_and_controls():
    original = resolve_layout(pygame, (800, 600), 4, True)
    resized = resolve_layout(pygame, (801, 701), 4, True)
    no_controls = resolve_layout(pygame, (800, 600), 4, False)
    assert resized.channels[-1].bottom > original.channels[-1].bottom
    assert no_controls.channels[-1].bottom > original.channels[-1].bottom
    assert resized.channels[0].width == original.channels[0].width + 1
    undersized = resolve_layout(pygame, (100, 60), 4, True)
    assert undersized.transport.height == 9
    assert undersized.plugin_controls is not None
    assert undersized.plugin_controls.height == 0


def test_two_channel_layout_reclaims_panel_when_no_plugin_is_loaded():
    with_plugin = resolve_layout(pygame, (800, 600), 2, False, True)
    without_plugin = resolve_layout(pygame, (800, 600), 2, False, False)
    assert with_plugin.plugin_feedback is not None
    assert without_plugin.plugin_feedback is None
    assert without_plugin.channels[0].height > with_plugin.channels[0].height


@pytest.mark.parametrize("count", [2, 4])
def test_undersized_surface_uses_clipped_fallback(count):
    pygame.font.init()
    font = pygame.font.Font(None, 17)
    fonts = dict.fromkeys(("title", "small", "small_bold", "note"), font)
    surface = pygame.Surface((100, 60))
    _draw_ui(pygame, surface, fonts, specimen_snapshot(count, "armed"),
             2, False, False, "", "Ready", set())
    assert surface.get_clip() == surface.get_rect()


@pytest.mark.parametrize("count", [2, 4])
def test_plugin_feedback_is_rendered_from_snapshot(count, monkeypatch):
    pygame.font.init()
    font = pygame.font.Font(None, 17)
    fonts = dict.fromkeys(("title", "small", "small_bold", "note"), font)
    surface = pygame.Surface((1920, 1080))
    texts = []
    draw_text = renderer._draw_text

    def capture(surface, text, font, color, position):
        texts.append(text)
        draw_text(surface, text, font, color, position)

    monkeypatch.setattr(renderer, "_draw_text", capture)
    _draw_ui(pygame, surface, fonts, specimen_snapshot(count, "playing"),
             2, False, False, "", "Ready", set())
    assert any("Input velocity" in text for text in texts)


def test_composition_feedback_renders_context_without_suggested_keycaps(monkeypatch):
    pygame.font.init()
    font = pygame.font.Font(None, 17)
    surface = pygame.Surface((600, 40))
    composer = KeyboardComposer(parse_keyboard_command)
    result = composer.press("E", shifted=False, selected_channel_id="channel-1")
    assert result.feedback is not None
    texts = []
    draw_text = renderer._draw_text

    def capture(surface, text, font, color, position):
        texts.append(text)
        draw_text(surface, text, font, color, position)

    monkeypatch.setattr(renderer, "_draw_text", capture)
    renderer._draw_composition_feedback(pygame, surface, font, result.feedback, 0, 590)
    assert "Awaiting trigger condition" in texts
    assert "NEXT" not in texts


@pytest.mark.parametrize("count,state", [(2, "armed"), (4, "recording"), (4, "playing")])
def test_render_is_observational_and_restores_clip(count, state):
    pygame.font.init()
    font = pygame.font.Font(None, 17)
    fonts = dict.fromkeys(("title", "small", "small_bold", "note"), font)
    snapshot = specimen_snapshot(count, state)
    before = deepcopy(snapshot)
    surface = pygame.Surface((800, 600))
    surface.fill((1, 2, 3))
    parent = pygame.Rect(30, 30, 400, 400)
    surface.set_clip(parent)
    _draw_ui(pygame, surface, fonts, snapshot, 2, False, False, "", "Ready", set())
    assert snapshot == before
    assert surface.get_clip() == parent
    assert surface.get_at((0, 0))[:3] == (1, 2, 3)
    assert surface.get_at((799, 599))[:3] == (1, 2, 3)
