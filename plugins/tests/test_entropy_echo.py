from dataclasses import replace

import pytest

from plugins.entropy_echo import PLUGIN_DEFINITION
from py_seq.plugin_api import (
    PluginBase,
    PluginConfiguration,
    PluginDefinition,
    PluginDescriptor,
    PluginError,
    PluginHost,
    PluginRegistry,
)
from tape import IntervalInsert, Tape


def make_host(config=None, channel_count=2):
    registry = PluginRegistry()
    registry.register(PLUGIN_DEFINITION)
    host = PluginHost(registry, channel_count=lambda: channel_count)
    host.configure((PluginConfiguration("entropy_echo", True, config or {}),))
    return host


@pytest.mark.parametrize(
    "config",
    [
        {"source_channel": 1}, {"destination_channel": 2},
        {"destination_channel": True}, {"retention": float("nan")},
        {"retention": -0.1}, {"retention": 1.1},
        {"velocity_floor": 0}, {"velocity_floor": 128},
        {"delay": "0"}, {"delay": "1/7"}, {"delay": "not a duration"},
        {"erosion_rate": float("inf")}, {"erosion_rate": -0.1},
        {"erosion_rate": 1.1}, {"subdivision": "1/7"},
        {"random_seed": True}, {"erosion_enabled": 1},
    ],
)
def test_invalid_configuration_preserves_the_active_plugin(config):
    host = make_host()
    before = host._instances["entropy_echo"].plugin
    with pytest.raises((PluginError, ValueError)):
        host.configure((PluginConfiguration("entropy_echo", True, config),))
    assert host._instances["entropy_echo"].plugin is before


def test_identity_replacement_restore_and_unaffected_interval_continuity():
    tape = Tape(100)
    first = tape.insert(IntervalInsert(0, 10, 60, 100, 1))
    other = tape.insert(IntervalInsert(30, 10, 62, 100, 2))
    host = make_host()
    for tick in (0, 100):
        host.observe_recurrence(1, first, tick)
        host.observe_recurrence(1, other, tick)
    snapshot = tape.snapshot()
    tape.remove(first.id)
    tape.restore(snapshot)
    restored, unchanged = tape.intervals()
    assert restored is not first
    assert unchanged is other
    host.observe_recurrence(1, restored, 200)
    host.observe_recurrence(1, unchanged, 200)
    assert host.transform_velocity(100, 1, restored) == 100
    assert host.transform_velocity(100, 1, unchanged) == 72


def test_disable_discards_stale_identities_and_floor_never_produces_zero():
    host = make_host({"retention": 0.0, "velocity_floor": 3})
    tape = Tape(100)
    interval = tape.insert(IntervalInsert(0, 10, 60, 50, 1))
    host.observe_recurrence(1, interval, 0)
    host.observe_recurrence(1, interval, 100)
    assert host.transform_velocity(50, 1, interval) == 3
    host.disable("entropy_echo")
    host.enable("entropy_echo")
    assert host.transform_velocity(50, 1, interval) == 50


def test_decay_scales_the_preceding_plugin_transform():
    class Earlier(PluginBase):
        descriptor = PluginDescriptor("earlier", "Earlier", "Earlier", "1", 1)

        def transform_velocity(self, velocity, channel, interval):
            return velocity - 20

    registry = PluginRegistry()
    registry.register(PluginDefinition(Earlier.descriptor, Earlier))
    registry.register(PLUGIN_DEFINITION)
    host = PluginHost(registry, channel_count=lambda: 2)
    host.configure((
        PluginConfiguration("earlier", True),
        PluginConfiguration("entropy_echo", True),
    ))
    interval = Tape(100).insert(IntervalInsert(0, 10, 60, 100, 1))
    host.observe_recurrence(1, interval, 0)
    host.observe_recurrence(1, interval, 100)
    assert host.transform_velocity(100, 1, interval) == 68
    replacement = replace(interval, velocity=90)
    assert host.transform_velocity(90, 1, replacement) == 70
