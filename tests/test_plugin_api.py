from __future__ import annotations

from dataclasses import replace
from typing import cast

import pytest

from pre_processor import MidiInputEvent, MidiInputEventType
from py_seq.plugin_api import (
    DeleteNoteOperation,
    ErodeGateOperation,
    PluginAction,
    PluginActionKind,
    PluginBase,
    PluginBinding,
    PluginActionRejected,
    PluginCallbackError,
    PluginConfiguration,
    PluginDefinition,
    PluginDescriptor,
    PluginError,
    PluginFeedbackItem,
    PluginHost,
    PluginOperationResult,
    PluginOperationStatus,
    PluginRegistry,
    PluginState,
    TransferEchoOperation,
)
from tape import VoiceInterval


class ProbePlugin(PluginBase):
    descriptor = PluginDescriptor(
        "probe",
        "Probe",
        "Test plugin",
        "1.0",
        1,
        {"input_velocity": 90, "output_velocity": 60},
        (
            PluginAction("change", "Change", PluginActionKind.ACTION),
            PluginAction("toggle_enabled", "Enable", PluginActionKind.TOGGLE),
        ),
    )

    def __init__(self) -> None:
        self.calls: list[object] = []
        self.config = {}
        self.fail_transform = False
        self.request_on_recurrence = False
        self.request_on_action = False
        self.request_on_input = False
        self.fail_action_after_request = False
        self.request_on_articulation = False
        self.reject_action_after_request = False
        self.reject_input = False

    def enable(self) -> None:
        self.calls.append("enable")

    def disable(self) -> None:
        self.calls.append("disable")

    def shutdown(self) -> None:
        self.calls.append("shutdown")

    def transform_input(self, event, recording_channel):
        self.calls.append(("input", recording_channel))
        if self.reject_input:
            raise PluginActionRejected("input callbacks cannot reject actions")
        if self.request_on_input:
            self.context.request_operation(DeleteNoteOperation(0, 1))
        return replace(event, velocity=self.config["input_velocity"])

    def transform_velocity(self, velocity, channel, interval):
        self.calls.append(("velocity", channel))
        if self.request_on_articulation:
            self.context.request_operation(DeleteNoteOperation(0, 1))
        if self.fail_transform:
            return 0
        return self.config["output_velocity"]

    def on_recurrence(self, channel, interval, tick):
        self.calls.append(("recurrence", channel, tick))
        if self.request_on_recurrence:
            self.context.request_operation(DeleteNoteOperation(channel, interval.id))

    def on_action(self, action_id):
        self.calls.append(("action", action_id))
        if self.fail_action_after_request:
            self.context.request_operation(DeleteNoteOperation(0, 1))
            raise RuntimeError("action failed")
        if self.reject_action_after_request:
            self.context.request_operation(DeleteNoteOperation(0, 2))
            raise PluginActionRejected("test action declined")
        if self.request_on_action:
            self.context.request_operation(DeleteNoteOperation(0, 1))


def build_registry(factory=ProbePlugin):
    registry = PluginRegistry()
    registry.register(PluginDefinition(ProbePlugin.descriptor, factory))
    return registry


def enabled_host(factory=ProbePlugin):
    host = PluginHost(build_registry(factory))
    host.configure((PluginConfiguration("probe", True),))
    return host


def test_registry_rejects_duplicate_ids_and_host_rejects_unknown_plugins():
    registry = build_registry()
    with pytest.raises(PluginError, match="already registered"):
        registry.register(PluginDefinition(ProbePlugin.descriptor, ProbePlugin))

    host = PluginHost(registry)
    with pytest.raises(PluginError, match="not registered"):
        host.configure((PluginConfiguration("missing", True),))


@pytest.mark.parametrize(
    ("bindings", "message"),
    [({"F9": "change"}, "F1 through F8"), ({"F1": "missing"}, "plugin action")],
)
def test_descriptor_rejects_invalid_default_bindings(bindings, message):
    with pytest.raises(ValueError, match=message):
        replace(ProbePlugin.descriptor, default_bindings=bindings)


def test_traversal_fault_cancels_pending_erosion():
    class FaultyTraversal(ProbePlugin):
        def traversal_channels(self):
            return (1,)

        def on_traversal(self, channel, tick):
            self.context.request_operation(ErodeGateOperation(channel, 0, ((0, 1),), 1))
            raise RuntimeError("traversal failed")

    host = enabled_host(FaultyTraversal)
    host.observe_traversal(1, 960)
    assert host.statuses()[0][1] is PluginState.FAULTED
    assert not host._operations


def test_invalid_traversal_subscription_faults_even_during_notification():
    class BadSubscription(ProbePlugin):
        def traversal_channels(self):
            return [1]

    host = enabled_host(BadSubscription)
    host.observe_traversal(1, 960)
    assert host.statuses()[0][1] is PluginState.FAULTED


def test_ordered_transformations_compose_and_invalid_values_fault_only_plugin():
    class First(ProbePlugin):
        descriptor = replace(ProbePlugin.descriptor, plugin_id="first")

        def transform_velocity(self, velocity, channel, interval):
            return velocity - 10

    class Invalid(ProbePlugin):
        descriptor = replace(ProbePlugin.descriptor, plugin_id="invalid")

        def transform_velocity(self, velocity, channel, interval):
            return 0

    class Last(ProbePlugin):
        descriptor = replace(ProbePlugin.descriptor, plugin_id="last")

        def transform_velocity(self, velocity, channel, interval):
            self.received = velocity
            return velocity - 5

    registry = PluginRegistry()
    for plugin in (First, Invalid, Last):
        registry.register(PluginDefinition(plugin.descriptor, plugin))
    host = PluginHost(registry)
    host.configure(
        tuple(PluginConfiguration(plugin, True) for plugin in ("first", "invalid", "last"))
    )

    assert host.transform_velocity(100, 0, None) == 85
    assert host.statuses()[1][1] is PluginState.FAULTED
    assert host.statuses()[2][1] is PluginState.ENABLED
    last_instance = cast(Last, host._instances["last"].plugin)
    assert last_instance.received == 90


def test_input_transform_preserves_unmodified_event_and_rejects_operation_requests():
    host = enabled_host()
    plugin = cast(ProbePlugin, host._instances["probe"].plugin)
    event = MidiInputEvent(MidiInputEventType.NOTE_ON, 0, 60, 75)

    transformed = host.transform_input(event, recording_channel=2)

    assert transformed.velocity == 90
    assert transformed.pitch == event.pitch
    plugin.request_on_input = True
    rejected = host.transform_input(event, recording_channel=2)
    assert rejected.velocity == event.velocity
    assert not host._operations
    assert host.statuses()[0][1] is PluginState.FAULTED


def test_action_rejection_only_cancels_requests_from_that_action_invocation():
    host = enabled_host()
    plugin = cast(ProbePlugin, host._instances["probe"].plugin)
    plugin.request_on_recurrence = True
    interval = VoiceInterval(8, 0, 60, 60, 90, 1)
    host.observe_recurrence(2, interval, 240)
    plugin.reject_action_after_request = True

    with pytest.raises(PluginActionRejected, match="test action declined"):
        host.dispatch_action("probe", "change")

    assert [request.operation for request in host._operations] == [
        DeleteNoteOperation(2, 8)
    ]
    assert host.statuses()[0][1] is PluginState.ENABLED


def test_plugin_action_rejection_from_transform_faults_the_plugin():
    host = enabled_host()
    plugin = cast(ProbePlugin, host._instances["probe"].plugin)
    plugin.reject_input = True
    event = MidiInputEvent(MidiInputEventType.NOTE_ON, 0, 60, 75)

    assert host.transform_input(event, recording_channel=0) == event
    assert host.statuses()[0][1] is PluginState.FAULTED


def test_action_and_recurrence_can_queue_operations_in_fifo_order():
    host = enabled_host()
    plugin = cast(ProbePlugin, host._instances["probe"].plugin)
    plugin.request_on_action = True
    plugin.request_on_recurrence = True
    host.dispatch_action("probe", "change")
    interval = VoiceInterval(8, 0, 60, 60, 90, 1)
    host.observe_recurrence(2, interval, 240)

    requests = []
    results = host.drain_operations(
        lambda request: (
            requests.append(request.operation),
            PluginOperationResult(
                request.request_id,
                request.plugin_id,
                PluginOperationStatus.COMMITTED,
                "deleted",
            ),
        )[1]
    )

    assert requests == [DeleteNoteOperation(0, 1), DeleteNoteOperation(2, 8)]
    assert [result.status for result in results] == [
        PluginOperationStatus.COMMITTED,
        PluginOperationStatus.COMMITTED,
    ]


def test_transform_cannot_request_operations_and_keeps_last_valid_value():
    host = enabled_host()
    plugin = cast(ProbePlugin, host._instances["probe"].plugin)
    plugin.request_on_articulation = True

    assert host.transform_velocity(77, 0, None) == 77
    assert not host._operations
    assert host.statuses()[0][1] is PluginState.FAULTED


def test_transfer_cannot_be_requested_from_recurrence():
    class AutonomousTransfer(ProbePlugin):
        def on_recurrence(self, channel, interval, tick):
            self.context.request_operation(TransferEchoOperation(0, 1, 480))

    host = enabled_host(AutonomousTransfer)
    host.observe_recurrence(0, VoiceInterval(1, 0, 10, 60, 90, 1), 0)
    assert host.statuses()[0][1] is PluginState.FAULTED
    assert not host._operations


def test_action_fault_cancels_its_requests_and_reenable_does_not_retry():
    host = enabled_host()
    plugin = cast(ProbePlugin, host._instances["probe"].plugin)
    plugin.fail_action_after_request = True

    with pytest.raises(PluginCallbackError, match="action failed"):
        host.dispatch_action("probe", "change")

    assert not host._operations
    assert host.statuses()[0][1] is PluginState.FAULTED
    assert plugin.calls.count(("action", "change")) == 1
    host.dispatch_action("probe", "toggle_enabled")
    assert host.statuses()[0][1] is PluginState.ENABLED
    assert plugin.calls.count(("action", "change")) == 1


def test_result_callback_fault_preserves_commit_and_cancels_remaining_requests():
    class BrokenResult(ProbePlugin):
        descriptor = replace(ProbePlugin.descriptor, plugin_id="broken_result")

        def on_action(self, action_id):
            del action_id
            self.context.request_operation(DeleteNoteOperation(0, 1))
            self.context.request_operation(DeleteNoteOperation(0, 2))

        def on_operation_result(self, result):
            raise RuntimeError(f"observer failed after {result.status.value}")

    registry = PluginRegistry()
    registry.register(PluginDefinition(BrokenResult.descriptor, BrokenResult))
    host = PluginHost(registry)
    host.configure((PluginConfiguration("broken_result", True),))
    host.dispatch_action("broken_result", "change")
    executed = []

    results = host.drain_operations(
        lambda request: (
            executed.append(request.operation),
            PluginOperationResult(
                request.request_id,
                request.plugin_id,
                PluginOperationStatus.COMMITTED,
                "committed",
            ),
        )[1]
    )

    assert executed == [DeleteNoteOperation(0, 1)]
    assert [result.status for result in results] == [PluginOperationStatus.COMMITTED]
    assert host.statuses()[0][1] is PluginState.FAULTED


def test_staged_configuration_failure_preserves_previous_plugin_stack():
    class BadPlugin(ProbePlugin):
        descriptor = replace(ProbePlugin.descriptor, plugin_id="bad")

        def initialize(self, context):
            raise RuntimeError("initialization failed")

    registry = build_registry()
    registry.register(PluginDefinition(BadPlugin.descriptor, BadPlugin))
    host = PluginHost(registry)
    host.configure((PluginConfiguration("probe", True),))

    with pytest.raises(RuntimeError, match="initialization failed"):
        host.configure((PluginConfiguration("bad", True),))

    assert host.order == ("probe",)
    assert host.statuses()[0][1] is PluginState.ENABLED


def test_staged_enable_failure_disables_and_shuts_down_activation_attempts():
    created = {}

    class First(ProbePlugin):
        descriptor = replace(ProbePlugin.descriptor, plugin_id="first")

        def __init__(self):
            super().__init__()
            created["first"] = self

    class BadEnable(ProbePlugin):
        descriptor = replace(ProbePlugin.descriptor, plugin_id="bad_enable")

        def __init__(self):
            super().__init__()
            created["bad_enable"] = self

        def enable(self):
            self.calls.append("enable")
            raise RuntimeError("activation failed")

    registry = PluginRegistry()
    registry.register(PluginDefinition(First.descriptor, First))
    registry.register(PluginDefinition(BadEnable.descriptor, BadEnable))
    host = PluginHost(registry)

    with pytest.raises(PluginCallbackError, match="activation failed"):
        host.apply_configuration(
            (
                PluginConfiguration("first", True),
                PluginConfiguration("bad_enable", True),
            ),
            (),
        )

    assert created["first"].calls[-2:] == ["disable", "shutdown"]
    assert created["bad_enable"].calls[-3:] == [
        "enable",
        "disable",
        "shutdown",
    ]
    assert host.order == ()


def test_disabling_plugin_cancels_pending_operations_and_host_toggle_reenables():
    host = enabled_host()
    plugin = cast(ProbePlugin, host._instances["probe"].plugin)
    plugin.request_on_action = True
    host.dispatch_action("probe", "change")
    host.disable("probe")

    assert not host._operations
    assert host.statuses()[0][1] is PluginState.DISABLED
    host.dispatch_action("probe", "toggle_enabled")
    assert host.statuses()[0][1] is PluginState.ENABLED
    assert plugin.calls.count("enable") == 2


def test_ui_snapshot_exposes_only_configured_plugin_controls():
    host = PluginHost(build_registry())
    assert host.ui_state().label == ""
    host.apply_configuration(
        (PluginConfiguration("probe", True),),
        (
            PluginBinding("F1", "probe", "toggle_enabled"),
            PluginBinding("F2", "probe", "change"),
        ),
    )

    state = host.ui_state("Performance")

    assert state.label == "Performance"
    assert [control.key for control in state.controls] == ["F1", "F2"]
    assert state.controls[0].enabled and state.controls[0].active
    assert state.controls[1].enabled


def test_diagnostic_feedback_is_structured_and_disabled_plugins_are_not_polled():
    from plugins.diagnostic import DIAGNOSTIC_DEFINITION

    registry = PluginRegistry()
    registry.register(DIAGNOSTIC_DEFINITION)
    host = PluginHost(registry)
    host.configure((PluginConfiguration("DIAGNOSTIC", True),))
    state = host.ui_state()
    assert [entry.plugin_id for entry in state.feedback] == ["DIAGNOSTIC"]
    items = state.feedback[0].items
    assert items[0] == PluginFeedbackItem("Input velocity", "100", "OFF", 100 / 127)
    assert items[2] == PluginFeedbackItem("Input events", "0")
    host.disable("DIAGNOSTIC")
    assert host.ui_state().feedback == ()


def test_invalid_feedback_faults_producer():
    class InvalidFeedback(ProbePlugin):
        def feedback(self):
            return ["not immutable"]

    host = enabled_host(InvalidFeedback)
    assert host.ui_state().feedback == ()
    assert host.statuses()[0][1] is PluginState.FAULTED
    fault = host.statuses()[0][2]
    assert fault is not None and "feedback must return" in fault


def test_control_fault_removes_feedback_from_same_snapshot():
    class FaultingControl(ProbePlugin):
        def feedback(self):
            return (PluginFeedbackItem("State", "Ready"),)

        def control_state(self, action_id):
            raise RuntimeError("control failed")

    host = PluginHost(build_registry(FaultingControl))
    host.apply_configuration(
        (PluginConfiguration("probe", True),),
        (PluginBinding("F1", "probe", "change"),),
    )
    state = host.ui_state()
    assert state.feedback == ()
    assert state.controls[0].faulted


@pytest.mark.parametrize("progress", [-0.1, 1.1, float("nan"), True])
def test_feedback_rejects_invalid_progress(progress):
    with pytest.raises(ValueError):
        PluginFeedbackItem("Level", "bad", progress=progress)


def test_ui_controls_distinguish_faults_from_disabled_plugins():
    host = PluginHost(build_registry())
    host.apply_configuration(
        (PluginConfiguration("probe", True),),
        (
            PluginBinding("F1", "probe", "toggle_enabled"),
            PluginBinding("F2", "probe", "change"),
        ),
    )
    plugin = cast(ProbePlugin, host._instances["probe"].plugin)
    plugin.fail_transform = True
    host.transform_velocity(100, 0, None)

    controls = host.ui_state().controls
    assert all(control.faulted for control in controls)
    assert controls[0].enabled
    assert not controls[1].enabled

    host.disable("probe")
    host.dispatch_action("probe", "toggle_enabled")
    host.disable("probe")
    controls = host.ui_state().controls
    assert all(not control.faulted for control in controls)
    assert not controls[1].enabled


def test_host_shutdown_disables_and_shuts_down_active_plugin():
    host = enabled_host()
    plugin = cast(ProbePlugin, host._instances["probe"].plugin)

    host.shutdown()

    assert plugin.calls[-2:] == ["disable", "shutdown"]
    assert host.order == ()
