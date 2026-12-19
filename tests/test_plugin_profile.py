from __future__ import annotations

import json

import pytest

from plugins.diagnostic import DIAGNOSTIC_DEFINITION, DiagnosticPlugin
from py_seq.plugin_api import (
    PluginBinding,
    PluginConfiguration,
    PluginError,
    PluginHost,
    PluginRegistry,
)
from py_seq.plugin_profile import (
    PerformanceProfile,
    load_performance_profile,
    save_performance_profile,
)
from typing import cast


def registry() -> PluginRegistry:
    result = PluginRegistry()
    result.register(DIAGNOSTIC_DEFINITION)
    return result


def test_profile_round_trip_preserves_order_bindings_and_declarative_settings(
    tmp_path,
):
    profile = PerformanceProfile(
        "Show",
        (
            PluginConfiguration(
                "DIAGNOSTIC",
                True,
                {"input_override": True, "input_velocity": 83},
            ),
        ),
        (
            PluginBinding("F1", "DIAGNOSTIC", "toggle_enabled"),
            PluginBinding("F2", "DIAGNOSTIC", "toggle_input_override"),
        ),
    )
    path = tmp_path / "performance.json"

    save_performance_profile(path, profile)

    loaded = load_performance_profile(path, registry())
    assert loaded.name == profile.name
    assert loaded.bindings == profile.bindings
    assert loaded.plugins[0].plugin_id == "DIAGNOSTIC"
    assert loaded.plugins[0].enabled
    assert loaded.plugins[0].config["input_override"] is True
    assert loaded.plugins[0].config["input_velocity"] == 83
    assert loaded.plugins[0].config["output_velocity"] == 60


def test_profile_rejects_invalid_binding_without_partial_result(tmp_path):
    path = tmp_path / "performance.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "name": None,
                "plugins": [{"id": "DIAGNOSTIC", "enabled": True, "config": {}}],
                "bindings": [
                    {"key": "F1", "plugin_id": "DIAGNOSTIC", "action_id": 7}
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(PluginError, match="requires string"):
        load_performance_profile(path, registry())


def test_runtime_toggles_are_saved_but_diagnostic_counters_are_not(tmp_path):
    host = PluginHost(registry())
    host.apply_configuration(
        (PluginConfiguration("DIAGNOSTIC", True),),
        (PluginBinding("F2", "DIAGNOSTIC", "toggle_input_override"),),
    )
    host.dispatch_action("DIAGNOSTIC", "toggle_input_override")
    plugin = cast(DiagnosticPlugin, host._instances["DIAGNOSTIC"].plugin)
    plugin.input_events = 99
    host._instances["DIAGNOSTIC"].fault = "callback failed"
    profile = PerformanceProfile(None, host.configurations(), host.bindings)
    path = tmp_path / "performance.json"

    save_performance_profile(path, profile)
    saved = json.loads(path.read_text(encoding="utf-8"))
    config = saved["plugins"][0]["config"]

    assert config["input_override"] is True
    assert saved["plugins"][0]["enabled"] is True
    assert "input_events" not in config
    assert "fault" not in saved["plugins"][0]
