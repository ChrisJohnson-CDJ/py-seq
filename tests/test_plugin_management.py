from pathlib import Path

import pytest

from midi_output import CollectingMidiSink
from py_seq.four_channel_session import FourChannelSession, MidiRoute
from py_seq.gui_runtime import FourChannelGuiRuntime, GuiIntent, GuiIntentKind
from py_seq.plugin_api import (
    PluginAction,
    PluginBase,
    PluginBinding,
    PluginCallbackError,
    PluginConfiguration,
    PluginDefinition,
    PluginDescriptor,
)
from py_seq.plugin_discovery import discover_plugins
from py_seq.pygame_gui import CommandCompletion, parse_gui_command
from py_seq.session_persistence import (
    load_profile,
    load_session_save,
    read_save_snapshot,
    save_profile,
    save_session_save,
)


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
    assert runtime.plugin_host.bindings[0] == PluginBinding("F1", "DIAGNOSTIC", "toggle_enabled")
    path = tmp_path / "test.profile.json"
    save_profile(session, path, plugin_host=runtime.plugin_host)
    assert read_save_snapshot(path).plugins[0]["config"]["input_velocity"] == 100
    runtime.plugin_host.apply_configuration(
        (PluginConfiguration("DIAGNOSTIC", True),),
        (PluginBinding("F1", "DIAGNOSTIC", "toggle_output_override"),),
    )
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.PLUGIN_ADD, value="diagnostic"), 0)
    assert runtime.plugin_host.bindings[0] == PluginBinding("F1", "DIAGNOSTIC", "toggle_enabled")
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.PLUGIN_ADD, value="entropy_echo"), 0)
    assert runtime.plugin_host.bindings[0] == PluginBinding("F1", "entropy_echo", "transfer_replace")
    assert all(binding.plugin_id == "entropy_echo" for binding in runtime.plugin_host.bindings)
    runtime._apply_intent(GuiIntent(3, 0, GuiIntentKind.PLUGIN_REMOVE), 0)
    assert runtime.plugin_host.order == ()
    assert runtime.plugin_host.bindings == ()
    with pytest.raises(ValueError, match="no plugin"):
        runtime._apply_intent(GuiIntent(4, 0, GuiIntentKind.PLUGIN_REMOVE), 0)
    runtime.close()


@pytest.mark.parametrize(
    ("save", "load"),
    [(save_profile, load_profile), (save_session_save, load_session_save)],
)
def test_add_echo_saves_and_restores_defaults_and_bindings(tmp_path: Path, save, load):
    sink = CollectingMidiSink()
    session = FourChannelSession(
        (960, 960), 120, (MidiRoute("A", 0, sink), MidiRoute("B", 1, sink))
    )
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.PLUGIN_ADD, value="entropy_echo"), 0)
    config = runtime.plugin_host.configurations()[0].config
    expected_actions = (
        "transfer_replace", "toggle_cv", "toggle_erosion",
        "toggle_freeze", "restore_dynamics", "capture_baseline",
    )
    bindings = runtime.plugin_host.bindings
    assert tuple((b.key, b.action_id) for b in bindings) == tuple(
        (f"F{i}", action) for i, action in enumerate(expected_actions, 1)
    )
    assert config == dict(runtime.plugin_host.registry.get("entropy_echo").descriptor.default_config)

    path = tmp_path / "test.json"
    save(session, path, plugin_host=runtime.plugin_host)
    snapshot = read_save_snapshot(path)
    assert snapshot.plugins[0]["config"] == config
    assert tuple(item["action_id"] for item in snapshot.bindings) == expected_actions
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.PLUGIN_REMOVE), 0)
    load(session, path, runtime.plugin_host)
    assert runtime.plugin_host.configurations()[0].config == config
    assert runtime.plugin_host.bindings == bindings
    runtime.close()


@pytest.mark.parametrize(
    ("save", "load"),
    [(save_profile, load_profile), (save_session_save, load_session_save)],
)
def test_loading_explicitly_empty_bindings_does_not_restore_defaults(tmp_path: Path, save, load):
    sink = CollectingMidiSink()
    session = FourChannelSession(
        (960, 960), 120, (MidiRoute("A", 0, sink), MidiRoute("B", 1, sink))
    )
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime.plugin_host.apply_configuration((PluginConfiguration("entropy_echo", True),), ())
    path = tmp_path / "test.json"
    save(session, path, plugin_host=runtime.plugin_host)
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.PLUGIN_ADD, value="entropy_echo"), 0)
    assert runtime.plugin_host.bindings
    load(session, path, runtime.plugin_host)
    assert runtime.plugin_host.bindings == ()
    runtime.close()


def test_failed_add_preserves_previous_plugin_and_bindings():
    class Broken(PluginBase):
        descriptor = PluginDescriptor(
            "broken", "Broken", "Test failure", "1", 1,
            actions=(PluginAction("test", "Test"),),
            default_bindings={"F1": "test"},
        )

        def enable(self):
            raise RuntimeError("cannot enable")

    registry, _ = discover_plugins()
    registry.register(PluginDefinition(Broken.descriptor, Broken))
    sink = CollectingMidiSink()
    session = FourChannelSession(
        (960, 960), 120, (MidiRoute("A", 0, sink), MidiRoute("B", 1, sink))
    )
    runtime = FourChannelGuiRuntime(session, plugin_registry=registry, clock_ns=lambda: 0)
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.PLUGIN_ADD, value="entropy_echo"), 0)
    bindings = runtime.plugin_host.bindings
    with pytest.raises(PluginCallbackError, match="cannot enable"):
        runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.PLUGIN_ADD, value="broken"), 0)
    assert runtime.plugin_host.order == ("entropy_echo",)
    assert runtime.plugin_host.bindings == bindings
    runtime.close()
