from pathlib import Path

import pytest

from midi_output import CollectingMidiSink
from py_seq.four_channel_session import FourChannelSession, MidiRoute
from py_seq.gui_runtime import FourChannelGuiRuntime, GuiIntent, GuiIntentKind
from py_seq.plugin_discovery import discover_plugins
from py_seq.pygame_gui import CommandCompletion, parse_gui_command
from py_seq.session_persistence import read_save_snapshot, save_profile


def test_discovery_and_completion():
    registry, filenames = discover_plugins()
    assert filenames["DIAGNOSTIC"] == "diagnostic"
    assert registry.get("DIAGNOSTIC").descriptor.name == "Diagnostic"
    assert filenames["entropy_echo"] == "entropy_echo"
    completion = CommandCompletion(lambda: tuple(filenames.values()))
    assert completion.complete("plugin add di")[0] == "plugin add diagnostic"
    assert parse_gui_command(
        "plugin add diagnostic", selected_channel_id="channel-1"
    ).kind is GuiIntentKind.PLUGIN_ADD


def test_add_replaces_and_remove_cleans_bindings(tmp_path: Path):
    sink = CollectingMidiSink()
    session = FourChannelSession(
        (960, 960), 120, (MidiRoute("A", 0, sink), MidiRoute("B", 1, sink))
    )
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.PLUGIN_ADD, value="diagnostic"), 0)
    assert runtime.plugin_host.order == ("DIAGNOSTIC",)
    configuration = runtime.plugin_host.configurations()[0]
    assert configuration.enabled and configuration.config["input_velocity"] == 100
    path = tmp_path / "test.profile.json"
    save_profile(session, path, plugin_host=runtime.plugin_host)
    assert read_save_snapshot(path).plugins[0]["config"]["input_velocity"] == 100
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.PLUGIN_ADD, value="DIAGNOSTIC"), 0)
    runtime._apply_intent(GuiIntent(3, 0, GuiIntentKind.PLUGIN_REMOVE), 0)
    assert runtime.plugin_host.order == ()
    assert runtime.plugin_host.bindings == ()
    with pytest.raises(ValueError, match="no plugin"):
        runtime._apply_intent(GuiIntent(4, 0, GuiIntentKind.PLUGIN_REMOVE), 0)
    runtime.close()
