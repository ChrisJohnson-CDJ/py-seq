"""Diagnostic plugin exercising the initial musical extension points."""

from __future__ import annotations

from dataclasses import replace
from typing import Mapping

from pre_processor import MidiInputEvent, MidiInputEventType
from tape import VoiceInterval

from py_seq.plugin_api import (
    DeleteNoteOperation,
    PluginAction,
    PluginActionKind,
    PluginActionRejected,
    PluginBase,
    PluginDefinition,
    PluginDescriptor,
    PluginError,
    PluginFeedbackItem,
    PluginOperationResult,
    PluginOperationStatus,
)


class DiagnosticPlugin(PluginBase):
    descriptor = PluginDescriptor(
        plugin_id="DIAGNOSTIC",
        name="Diagnostic",
        description="Exercises the Py-SEQ plugin extension points.",
        version="1.0",
        api_version=1,
        default_config={
            "input_velocity": 100,
            "output_velocity": 60,
            "input_override": False,
            "output_override": False,
            "mutation_enabled": False,
            "target_channel": 0,
            "target_interval_id": 0,
        },
        actions=(
            PluginAction("toggle_enabled", "ENABLE", PluginActionKind.TOGGLE),
            PluginAction("toggle_input_override", "INPUT", PluginActionKind.TOGGLE),
            PluginAction("toggle_output_override", "OUTPUT", PluginActionKind.TOGGLE),
            PluginAction("test_mutation", "TEST", PluginActionKind.ACTION),
        ),
        default_bindings={
            "F1": "toggle_enabled",
            "F2": "toggle_input_override",
            "F3": "toggle_output_override",
            "F4": "test_mutation",
        },
    )

    def __init__(self) -> None:
        self.input_events = 0
        self.notes_created = 0
        self.recurrences = 0
        self.articulations = 0
        self.mutations_requested = 0
        self.mutations_committed = 0
        self.last_operation_result: str | None = None

    def validate_config(self, config: Mapping[str, object]) -> dict[str, object]:
        values = super().validate_config(config)
        for key in ("input_velocity", "output_velocity"):
            value = values[key]
            if type(value) is not int or not 1 <= value <= 127:
                raise PluginError(f"{key} must be an integer between 1 and 127")
        for key in ("target_channel", "target_interval_id"):
            value = values[key]
            if type(value) is not int or value < 0:
                raise PluginError(f"{key} must be a nonnegative integer")
        return values

    def transform_input(
        self, event: MidiInputEvent, recording_channel: int
    ) -> MidiInputEvent:
        del recording_channel
        self.input_events += 1
        if event.kind is MidiInputEventType.NOTE_ON and self.config["input_override"]:
            velocity = self.config["input_velocity"]
            if type(velocity) is int:
                return replace(event, velocity=velocity)
        return event

    def on_recurrence(
        self, channel: int, interval: VoiceInterval, tick: int
    ) -> None:
        del channel, interval, tick
        self.recurrences += 1

    def transform_velocity(
        self,
        velocity: int,
        channel: int,
        interval: VoiceInterval | None,
    ) -> int:
        del channel, interval
        self.articulations += 1
        if self.config["output_override"]:
            configured_velocity = self.config["output_velocity"]
            if type(configured_velocity) is int:
                return configured_velocity
        return velocity

    def on_action(self, action_id: str) -> None:
        if action_id == "toggle_input_override":
            self.config["input_override"] = not self.config["input_override"]
        elif action_id == "toggle_output_override":
            self.config["output_override"] = not self.config["output_override"]
        elif action_id == "test_mutation":
            if not self.config["mutation_enabled"]:
                raise PluginActionRejected("enable diagnostic mutation before using F4")
            interval_id = self.config["target_interval_id"]
            target_channel = self.config["target_channel"]
            if type(interval_id) is not int or type(target_channel) is not int:
                raise PluginActionRejected(
                    "configure integer mutation targets before using F4"
                )
            if interval_id < 1:
                raise PluginActionRejected(
                    "configure a valid target_interval_id before using F4"
                )
            self.mutations_requested += 1
            self.context.request_operation(
                DeleteNoteOperation(
                    target_channel,
                    interval_id,
                )
            )

    def control_state(
        self, action_id: str
    ) -> tuple[str | None, bool | None]:
        if action_id == "toggle_input_override":
            return (
                str(self.config["input_velocity"]),
                bool(self.config["input_override"]),
            )
        if action_id == "toggle_output_override":
            return (
                str(self.config["output_velocity"]),
                bool(self.config["output_override"]),
            )
        if action_id == "test_mutation":
            return "ACTION", None
        return None, None

    def feedback(self) -> tuple[PluginFeedbackItem, ...]:
        input_velocity = self.config["input_velocity"]
        output_velocity = self.config["output_velocity"]
        if type(input_velocity) is not int or type(output_velocity) is not int:
            raise PluginError("diagnostic velocities must be integers")
        return (
            PluginFeedbackItem(
                "Input velocity", str(input_velocity),
                "ON" if self.config["input_override"] else "OFF", input_velocity / 127,
            ),
            PluginFeedbackItem(
                "Output velocity", str(output_velocity),
                "ON" if self.config["output_override"] else "OFF", output_velocity / 127,
            ),
            PluginFeedbackItem("Input events", str(self.input_events)),
            PluginFeedbackItem("Notes created", str(self.notes_created)),
        )

    def on_musical_change(
        self,
        channel: int,
        created_intervals: tuple[VoiceInterval, ...],
        changed_intervals: tuple[VoiceInterval, ...],
        removed_interval_ids: tuple[int, ...],
    ) -> None:
        del channel, changed_intervals, removed_interval_ids
        self.notes_created += len(created_intervals)

    def on_operation_result(self, result: PluginOperationResult) -> None:
        self.last_operation_result = result.message
        if result.status is PluginOperationStatus.COMMITTED:
            self.mutations_committed += 1

    def reset(self) -> None:
        self.input_events = 0
        self.notes_created = 0
        self.recurrences = 0
        self.articulations = 0
        self.mutations_requested = 0
        self.mutations_committed = 0
        self.last_operation_result = None


DIAGNOSTIC_DEFINITION = PluginDefinition(
    DiagnosticPlugin.descriptor,
    DiagnosticPlugin,
)

PLUGIN_DEFINITION = DIAGNOSTIC_DEFINITION
