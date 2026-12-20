"""Small in-process plugin API and deterministic plugin host."""

from __future__ import annotations

import json
import logging
from collections import deque
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum
from math import isfinite
from typing import Protocol

from pre_processor import MidiInputEvent, MidiInputEventType
from tape import TapeSnapshot, VoiceInterval

logger = logging.getLogger(__name__)

PLUGIN_API_VERSION = 1


class PluginError(ValueError):
    """Base class for plugin registration and configuration errors."""


class PluginCallbackError(RuntimeError):
    """Raised when a plugin callback fails or violates its contract."""


class PluginActionRejected(PluginError):
    """A valid action was declined without faulting its plugin."""


class PluginActionKind(str, Enum):
    TOGGLE = "toggle"
    ACTION = "action"


class PluginState(str, Enum):
    DISABLED = "disabled"
    ENABLED = "enabled"
    FAULTED = "faulted"


class PluginOperationStatus(str, Enum):
    COMMITTED = "committed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class PluginAction:
    action_id: str
    label: str
    kind: PluginActionKind = PluginActionKind.ACTION

    def __post_init__(self) -> None:
        if not self.action_id or not self.action_id.isidentifier():
            raise ValueError("action_id must be a non-empty identifier")
        if not self.label:
            raise ValueError("action label must not be empty")
        if not isinstance(self.kind, PluginActionKind):
            raise TypeError("kind must be a PluginActionKind")


@dataclass(frozen=True, slots=True)
class PluginDescriptor:
    plugin_id: str
    name: str
    description: str
    version: str
    api_version: int
    default_config: Mapping[str, object] = field(default_factory=dict)
    actions: tuple[PluginAction, ...] = ()
    default_bindings: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.plugin_id or not self.plugin_id.isidentifier():
            raise ValueError("plugin_id must be a non-empty identifier")
        for label, value in (
            ("name", self.name),
            ("description", self.description),
            ("version", self.version),
        ):
            if not isinstance(value, str) or not value:
                raise ValueError(f"{label} must be a non-empty string")
        if type(self.api_version) is not int or self.api_version < 1:
            raise ValueError("api_version must be a positive integer")
        if not isinstance(self.default_config, Mapping):
            raise TypeError("default_config must be a mapping")
        if not isinstance(self.actions, tuple) or not all(
            isinstance(action, PluginAction) for action in self.actions
        ):
            raise TypeError("actions must be a tuple of PluginAction values")
        action_ids = [action.action_id for action in self.actions]
        if len(set(action_ids)) != len(action_ids):
            raise ValueError("plugin action IDs must be unique")
        if not isinstance(self.default_bindings, Mapping):
            raise TypeError("default_bindings must be a mapping")
        for key, action_id in self.default_bindings.items():
            if not isinstance(key, str) or key not in {f"F{i}" for i in range(1, 9)}:
                raise ValueError("plugin bindings must use F1 through F8")
            if not isinstance(action_id, str) or action_id not in action_ids:
                raise ValueError("default binding must reference a plugin action")
        _validate_json_value(dict(self.default_config), "default_config")


@dataclass(frozen=True, slots=True)
class PluginBinding:
    key: str
    plugin_id: str
    action_id: str

    def __post_init__(self) -> None:
        if self.key not in {f"F{index}" for index in range(1, 9)}:
            raise ValueError("plugin bindings must use F1 through F8")
        if not self.plugin_id or not self.action_id:
            raise ValueError("plugin_id and action_id must not be empty")


@dataclass(frozen=True, slots=True)
class PluginControlState:
    key: str
    plugin_id: str
    action_id: str
    label: str
    value: str | None
    enabled: bool
    active: bool | None
    action_type: str
    faulted: bool = False


@dataclass(frozen=True, slots=True)
class PluginFeedbackItem:
    label: str
    value: str
    state: str | None = None
    progress: float | None = None
    compact: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.label, str) or not self.label:
            raise ValueError("feedback label must be a non-empty string")
        if not isinstance(self.value, str):
            raise TypeError("feedback value must be a string")
        if self.state is not None and not isinstance(self.state, str):
            raise TypeError("feedback state must be a string or None")
        if self.compact is not None and not isinstance(self.compact, str):
            raise TypeError("compact feedback must be a string or None")
        if self.progress is not None and (
            isinstance(self.progress, bool)
            or not isinstance(self.progress, (int, float))
            or not isfinite(self.progress)
            or not 0 <= self.progress <= 1
        ):
            raise ValueError("feedback progress must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class PluginFeedback:
    plugin_id: str
    name: str
    items: tuple[PluginFeedbackItem, ...]


@dataclass(frozen=True, slots=True)
class PluginUIState:
    label: str = ""
    status: str | None = None
    controls: tuple[PluginControlState, ...] = ()
    feedback: tuple[PluginFeedback, ...] = ()


class PluginOperation(Protocol):
    """Marker protocol for validated application-level musical operations."""


@dataclass(frozen=True, slots=True)
class DeleteNoteOperation:
    channel: int
    interval_id: int

    def __post_init__(self) -> None:
        if type(self.channel) is not int or self.channel < 0:
            raise ValueError("channel must be a nonnegative integer")
        if type(self.interval_id) is not int or self.interval_id < 1:
            raise ValueError("interval_id must be a positive integer")


@dataclass(frozen=True, slots=True)
class TransferEchoOperation:
    source_channel: int
    destination_channel: int
    delay_ticks: int

    def __post_init__(self) -> None:
        for name in ("source_channel", "destination_channel"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")
        if self.source_channel == self.destination_channel:
            raise ValueError("source and destination channels must differ")
        if type(self.delay_ticks) is not int or self.delay_ticks < 1:
            raise ValueError("delay_ticks must be a positive integer")


@dataclass(frozen=True, slots=True)
class ErodeGateOperation:
    channel: int
    revision: int
    ranges: tuple[tuple[int, int], ...]
    budget_ticks: int

    def __post_init__(self) -> None:
        if type(self.channel) is not int or self.channel < 0:
            raise ValueError("channel must be a nonnegative integer")
        if type(self.revision) is not int or self.revision < 0:
            raise ValueError("revision must be a nonnegative integer")
        if type(self.budget_ticks) is not int or self.budget_ticks < 1:
            raise ValueError("budget_ticks must be a positive integer")
        if not isinstance(self.ranges, tuple) or not 1 <= len(self.ranges) <= 256:
            raise ValueError("erosion requires between 1 and 256 ranges")
        end = 0
        total = 0
        for item in self.ranges:
            if (
                not isinstance(item, tuple) or len(item) != 2
                or type(item[0]) is not int or type(item[1]) is not int
                or item[0] < end or item[1] < 1
            ):
                raise ValueError("erosion ranges must be ordered, disjoint and positive")
            end = item[0] + item[1]
            total += item[1]
        if total > self.budget_ticks:
            raise ValueError("erosion ranges exceed the budget")


@dataclass(frozen=True, slots=True)
class PluginTapeState:
    channel: int
    revision: int
    snapshot: TapeSnapshot
    editable: bool


@dataclass(frozen=True, slots=True)
class PluginOperationResult:
    request_id: int
    plugin_id: str
    status: PluginOperationStatus
    message: str
    removed_ticks: int | None = None


@dataclass(frozen=True, slots=True)
class PluginOperationRequest:
    request_id: int
    plugin_id: str
    invocation_id: int
    invocation_kind: str
    operation: PluginOperation


@dataclass(frozen=True, slots=True)
class PluginConfiguration:
    plugin_id: str
    enabled: bool
    config: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.plugin_id:
            raise ValueError("plugin_id must not be empty")
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be a bool")
        if not isinstance(self.config, Mapping):
            raise TypeError("config must be a mapping")
        _validate_json_value(dict(self.config), "config")


class PluginBase:
    """Optional-hook base class for trusted, explicitly registered plugins."""

    descriptor: PluginDescriptor

    def initialize(self, context: PluginContext) -> None:
        self.context = context

    def validate_config(self, config: Mapping[str, object]) -> dict[str, object]:
        defaults = dict(self.descriptor.default_config)
        unknown = set(config).difference(defaults)
        if unknown:
            raise PluginError(f"unknown configuration keys: {', '.join(sorted(unknown))}")
        values = deepcopy(defaults)
        values.update(config)
        for key, value in values.items():
            if type(value) is not type(defaults[key]):
                raise PluginError(
                    f"configuration value {key!r} must be "
                    f"{type(defaults[key]).__name__}"
                )
        return values

    def configure(self, config: Mapping[str, object]) -> None:
        self.config = deepcopy(dict(config))

    def enable(self) -> None:
        pass

    def disable(self) -> None:
        pass

    def reset(self) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def transform_input(
        self, event: MidiInputEvent, recording_channel: int
    ) -> MidiInputEvent:
        return event

    def on_recurrence(
        self, channel: int, interval: VoiceInterval, tick: int
    ) -> None:
        pass

    def traversal_channels(self) -> tuple[int, ...]:
        return ()

    def on_traversal(self, channel: int, tick: int) -> None:
        pass

    def transform_velocity(
        self,
        velocity: int,
        channel: int,
        interval: VoiceInterval | None,
    ) -> int:
        return velocity

    def on_action(self, action_id: str) -> None:
        pass

    def control_state(
        self, action_id: str
    ) -> tuple[str | None, bool | None]:
        del action_id
        return None, None

    def feedback(self) -> tuple[PluginFeedbackItem, ...]:
        """Return observational, immutable feedback on the runtime worker."""
        return ()

    def on_operation_result(self, result: PluginOperationResult) -> None:
        pass

    def on_musical_change(
        self,
        channel: int,
        created_intervals: tuple[VoiceInterval, ...],
        changed_intervals: tuple[VoiceInterval, ...],
        removed_interval_ids: tuple[int, ...],
    ) -> None:
        pass


@dataclass(frozen=True, slots=True)
class PluginDefinition:
    descriptor: PluginDescriptor
    factory: Callable[[], PluginBase]

    def __post_init__(self) -> None:
        if not isinstance(self.descriptor, PluginDescriptor):
            raise TypeError("descriptor must be a PluginDescriptor")
        if not callable(self.factory):
            raise TypeError("factory must be callable")
        if self.descriptor.api_version != PLUGIN_API_VERSION:
            raise PluginError(
                f"plugin {self.descriptor.plugin_id!r} requires API "
                f"{self.descriptor.api_version}; host supports {PLUGIN_API_VERSION}"
            )


class PluginRegistry:
    """Explicit registry; there is no dynamic plugin discovery."""

    def __init__(self) -> None:
        self._definitions: dict[str, PluginDefinition] = {}

    def register(self, definition: PluginDefinition) -> None:
        if not isinstance(definition, PluginDefinition):
            raise TypeError("definition must be a PluginDefinition")
        plugin_id = definition.descriptor.plugin_id
        if plugin_id in self._definitions:
            raise PluginError(f"plugin ID {plugin_id!r} is already registered")
        self._definitions[plugin_id] = definition

    def get(self, plugin_id: str) -> PluginDefinition:
        try:
            return self._definitions[plugin_id]
        except KeyError:
            raise PluginError(f"plugin {plugin_id!r} is not registered") from None

    def definitions(self) -> tuple[PluginDefinition, ...]:
        return tuple(self._definitions.values())


class PluginContext:
    """Restricted host capability object provided to one plugin instance."""

    __slots__ = ("_host", "plugin_id")

    def __init__(self, host: PluginHost, plugin_id: str) -> None:
        self._host = host
        self.plugin_id = plugin_id

    def request_operation(self, operation: PluginOperation) -> int:
        return self._host._request_operation(self.plugin_id, operation)

    @property
    def channel_count(self) -> int | None:
        return self._host._channel_count()

    def tape_state(self, channel: int) -> PluginTapeState:
        return self._host._tape_state(self.plugin_id, channel)

    def cancel_pending_erosion(self) -> tuple[int, ...]:
        return self._host._cancel_pending_erosion(self.plugin_id)

    @property
    def change_request_id(self) -> int | None:
        invocation = self._host._active_invocation
        if invocation is None or invocation[:2] != (self.plugin_id, "change"):
            raise PluginError("change origin is available only during change observation")
        return self._host._change_request_id


@dataclass(slots=True)
class _PluginInstance:
    definition: PluginDefinition
    plugin: PluginBase
    context: PluginContext
    config: dict[str, object]
    configured_enabled: bool
    fault: str | None = None

    @property
    def state(self) -> PluginState:
        if self.fault is not None:
            return PluginState.FAULTED
        return (
            PluginState.ENABLED
            if self.configured_enabled
            else PluginState.DISABLED
        )


@dataclass(slots=True)
class _StagedPluginConfiguration:
    instances: dict[str, _PluginInstance]
    order: tuple[str, ...]
    bindings: tuple[PluginBinding, ...]


class PluginHost:
    """Deterministic plugin lifecycle, callback dispatch, and operation queue."""

    def __init__(
        self, registry: PluginRegistry, *, channel_count: Callable[[], int] | None = None,
        tape_state: Callable[[int], PluginTapeState] | None = None,
    ) -> None:
        if not isinstance(registry, PluginRegistry):
            raise TypeError("registry must be a PluginRegistry")
        self.registry = registry
        self._channel_count_provider = channel_count
        self._tape_state_provider = tape_state
        self._staging_channel_count: int | None = None
        self._instances: dict[str, _PluginInstance] = {}
        self._order: tuple[str, ...] = ()
        self._active_invocation: tuple[str, str, int] | None = None
        self._change_request_id: int | None = None
        self._next_invocation_id = 1
        self._next_request_id = 1
        self._operations: deque[PluginOperationRequest] = deque()
        self._bindings: tuple[PluginBinding, ...] = ()
        self._error_handler: Callable[[str, str], None] | None = None

    def _channel_count(self) -> int | None:
        if self._staging_channel_count is not None:
            return self._staging_channel_count
        if self._channel_count_provider is not None:
            return self._channel_count_provider()
        return None

    def _tape_state(self, plugin_id: str, channel: int) -> PluginTapeState:
        invocation = self._active_invocation
        if invocation is None or invocation[0] != plugin_id or invocation[1] not in (
            "action", "traversal", "result", "change",
        ):
            raise PluginError("tape state is unavailable in this callback")
        if self._tape_state_provider is None:
            raise PluginError("tape state is unavailable in this host")
        return self._tape_state_provider(channel)

    def _cancel_pending_erosion(self, plugin_id: str) -> tuple[int, ...]:
        invocation = self._active_invocation
        if invocation is None or invocation[:2] != (plugin_id, "action"):
            raise PluginError("erosion cancellation requires a performer action")
        cancelled = tuple(
            request.request_id for request in self._operations
            if request.plugin_id == plugin_id and isinstance(request.operation, ErodeGateOperation)
        )
        cancelled_ids = set(cancelled)
        self._operations = deque(
            request for request in self._operations if request.request_id not in cancelled_ids
        )
        return cancelled

    def validate_channel_count(self, channel_count: int) -> None:
        if type(channel_count) is not int or channel_count < 1:
            raise ValueError("channel_count must be a positive integer")
        previous = self._staging_channel_count
        self._staging_channel_count = channel_count
        try:
            for configuration in self.configurations():
                instance = self._instances[configuration.plugin_id]
                instance.plugin.validate_config(configuration.config)
        finally:
            self._staging_channel_count = previous

    def set_error_handler(
        self, error_handler: Callable[[str, str], None] | None
    ) -> None:
        if error_handler is not None and not callable(error_handler):
            raise TypeError("error_handler must be callable or None")
        self._error_handler = error_handler

    def shutdown(self) -> None:
        for instance in reversed(tuple(self._instances.values())):
            self._shutdown_staged(
                instance,
                disable=(
                    instance.configured_enabled
                    and instance.fault is None
                ),
            )
        self._instances.clear()
        self._order = ()
        self._bindings = ()
        self._operations.clear()

    @property
    def order(self) -> tuple[str, ...]:
        return self._order

    @property
    def bindings(self) -> tuple[PluginBinding, ...]:
        return self._bindings

    def configurations(self) -> tuple[PluginConfiguration, ...]:
        configurations: list[PluginConfiguration] = []
        for plugin_id in self._order:
            instance = self._instances[plugin_id]
            config = getattr(instance.plugin, "config", instance.config)
            if not isinstance(config, Mapping):
                raise PluginError(
                    f"plugin {plugin_id!r} exposed invalid configuration for saving"
                )
            configurations.append(
                PluginConfiguration(
                    plugin_id,
                    instance.configured_enabled,
                    deepcopy(dict(config)),
                )
            )
        return tuple(configurations)

    def ui_state(self, profile_name: str | None = None) -> PluginUIState:
        feedback: list[PluginFeedback] = []
        for plugin_id in self._order:
            instance = self._instances[plugin_id]
            if instance.state is not PluginState.ENABLED:
                continue
            items = self._invoke(instance, "feedback", "ui")
            if instance.state is PluginState.FAULTED:
                continue
            if not isinstance(items, tuple) or not all(
                isinstance(item, PluginFeedbackItem) for item in items
            ):
                self._fault(instance, "feedback must return a tuple of PluginFeedbackItem values")
                continue
            if items:
                feedback.append(PluginFeedback(plugin_id, instance.definition.descriptor.name, items))
        controls: list[PluginControlState] = []
        for binding in self._bindings:
            instance = self._instances[binding.plugin_id]
            action = self._action(instance, binding.action_id)
            value: str | None = None
            active: bool | None = (
                instance.state is PluginState.ENABLED
                if binding.action_id == "toggle_enabled"
                else None
            )
            if binding.action_id != "toggle_enabled" and instance.fault is None:
                state = self._invoke(
                    instance, "control_state", "ui", binding.action_id
                )
                if (
                    isinstance(state, tuple)
                    and len(state) == 2
                    and (state[0] is None or isinstance(state[0], str))
                    and (state[1] is None or isinstance(state[1], bool))
                ):
                    value, active = state
            enabled = (
                instance.state is PluginState.ENABLED
                or binding.action_id == "toggle_enabled"
            )
            controls.append(
                PluginControlState(
                    binding.key,
                    binding.plugin_id,
                    binding.action_id,
                    action.label,
                    value,
                    enabled,
                    active,
                    action.kind.value,
                    instance.state is PluginState.FAULTED,
                )
            )
        active_names = [
            self._instances[plugin_id].definition.descriptor.name
            for plugin_id in self._order
            if self._instances[plugin_id].state is PluginState.ENABLED
        ]
        label = profile_name or (
            f"PLUGINS {len(self._order)}" if self._order else ""
        )
        status = (
            ", ".join(active_names)
            if active_names
            else "FAULTED"
            if any(
                self._instances[plugin_id].state is PluginState.FAULTED
                for plugin_id in self._order
            )
            else "DISABLED"
            if self._order
            else None
        )
        healthy_feedback = tuple(
            item for item in feedback
            if self._instances[item.plugin_id].state is PluginState.ENABLED
        )
        return PluginUIState(label, status, tuple(controls), healthy_feedback)

    def statuses(self) -> tuple[tuple[PluginDescriptor, PluginState, str | None], ...]:
        return tuple(
            (
                self._instances[plugin_id].definition.descriptor,
                self._instances[plugin_id].state,
                self._instances[plugin_id].fault,
            )
            for plugin_id in self._order
        )

    def configure(self, configuration: tuple[PluginConfiguration, ...]) -> None:
        """Stage and atomically replace the ordered plugin stack."""
        self.apply_configuration(configuration, ())

    def apply_configuration(
        self,
        configuration: tuple[PluginConfiguration, ...],
        bindings: tuple[PluginBinding, ...],
    ) -> None:
        """Stage plugins and bindings, then replace the active stack atomically."""
        self._commit_configuration(self._stage_configuration(configuration, bindings))

    def _stage_configuration(
        self,
        configuration: tuple[PluginConfiguration, ...],
        bindings: tuple[PluginBinding, ...],
        *,
        channel_count: int | None = None,
    ) -> _StagedPluginConfiguration:
        if not isinstance(configuration, tuple) or not all(
            isinstance(item, PluginConfiguration) for item in configuration
        ):
            raise TypeError("configuration must be a tuple of PluginConfiguration")
        if not isinstance(bindings, tuple) or not all(
            isinstance(item, PluginBinding) for item in bindings
        ):
            raise TypeError("bindings must be a tuple of PluginBinding")
        keys = tuple(binding.key for binding in bindings)
        if len(set(keys)) != len(keys):
            raise PluginError("a function key cannot have multiple plugin bindings")
        plugin_ids = tuple(item.plugin_id for item in configuration)
        if len(set(plugin_ids)) != len(plugin_ids):
            raise PluginError("plugin configuration contains duplicate IDs")

        staged: dict[str, _PluginInstance] = {}
        activation_attempted: set[str] = set()
        try:
            for item in configuration:
                definition = self.registry.get(item.plugin_id)
                plugin = definition.factory()
                if not isinstance(plugin, PluginBase):
                    raise PluginError(
                        f"factory for {item.plugin_id!r} did not return a PluginBase"
                    )
                context = PluginContext(self, item.plugin_id)
                instance = _PluginInstance(
                    definition,
                    plugin,
                    context,
                    {},
                    item.enabled,
                )
                staged[item.plugin_id] = instance
                plugin.initialize(context)
                previous_count = self._staging_channel_count
                self._staging_channel_count = channel_count
                try:
                    config = plugin.validate_config(item.config)
                finally:
                    self._staging_channel_count = previous_count
                plugin.configure(config)
                instance.config = config
            for binding in bindings:
                try:
                    instance = staged[binding.plugin_id]
                except KeyError:
                    raise PluginError(
                        f"binding targets unloaded plugin {binding.plugin_id!r}"
                    ) from None
                self._action(instance, binding.action_id)
            for plugin_id in plugin_ids:
                instance = staged[plugin_id]
                if instance.configured_enabled:
                    activation_attempted.add(plugin_id)
                    self._invoke_staged(instance, "enable")
        except Exception:
            for plugin_id, instance in reversed(tuple(staged.items())):
                self._shutdown_staged(
                    instance, disable=plugin_id in activation_attempted
                )
            raise

        return _StagedPluginConfiguration(staged, plugin_ids, bindings)

    def _commit_configuration(self, staged: _StagedPluginConfiguration) -> None:
        previous = self._instances
        self._instances = staged.instances
        self._order = staged.order
        self._bindings = staged.bindings
        self._operations.clear()
        for instance in previous.values():
            if instance.configured_enabled and instance.fault is None:
                self._shutdown_staged(instance, disable=True)
            else:
                self._shutdown_staged(instance)

    def _discard_configuration(self, staged: _StagedPluginConfiguration) -> None:
        for instance in reversed(tuple(staged.instances.values())):
            self._shutdown_staged(instance, disable=instance.configured_enabled)

    def enable(self, plugin_id: str) -> None:
        instance = self._require_instance(plugin_id)
        was_enabled = instance.configured_enabled and instance.fault is None
        instance.fault = None
        instance.configured_enabled = True
        if not was_enabled:
            self._invoke(instance, "enable", "enable")

    def disable(self, plugin_id: str) -> None:
        instance = self._require_instance(plugin_id)
        if instance.configured_enabled:
            instance.configured_enabled = False
            if instance.fault is None:
                self._invoke(instance, "disable", "disable")
        self._cancel_operations(plugin_id)

    def toggle_enabled(self, plugin_id: str) -> None:
        instance = self._require_instance(plugin_id)
        if instance.configured_enabled and instance.fault is None:
            self.disable(plugin_id)
        else:
            self.enable(plugin_id)

    def reset(self, plugin_id: str) -> None:
        instance = self._require_instance(plugin_id)
        self._invoke(instance, "reset", "action")

    def dispatch_action(self, plugin_id: str, action_id: str) -> None:
        instance = self._require_instance(plugin_id)
        if action_id == "toggle_enabled":
            self.toggle_enabled(plugin_id)
            return
        action = self._action(instance, action_id)
        if instance.state is not PluginState.ENABLED:
            raise PluginError(f"plugin {plugin_id!r} is not enabled")
        self._invoke(instance, "on_action", "action", action.action_id)

    def transform_input(
        self, event: MidiInputEvent, recording_channel: int
    ) -> MidiInputEvent:
        current = event
        for instance in self._enabled_instances():
            result = self._invoke(
                instance, "transform_input", "input", current, recording_channel
            )
            if instance.state is PluginState.FAULTED:
                continue
            if not isinstance(result, MidiInputEvent) or not _valid_input_transform(
                current, result
            ):
                self._fault(instance, "transform_input returned an invalid event")
                continue
            current = result
        return current

    def observe_recurrence(
        self, channel: int, interval: VoiceInterval, tick: int
    ) -> None:
        for instance in self._enabled_instances():
            self._invoke(
                instance, "on_recurrence", "recurrence", channel, interval, tick
            )

    def traversal_channels(self) -> frozenset[int]:
        channels: set[int] = set()
        for instance in self._enabled_instances():
            channels.update(self._traversal_subscription(instance))
        return frozenset(channels)

    def observe_traversal(self, channel: int, tick: int) -> None:
        for instance in self._enabled_instances():
            if channel in self._traversal_subscription(instance):
                self._invoke(instance, "on_traversal", "traversal", channel, tick)

    def _traversal_subscription(self, instance: _PluginInstance) -> tuple[int, ...]:
        result = self._invoke(instance, "traversal_channels", "subscription")
        if instance.state is PluginState.FAULTED:
            return ()
        count = self._channel_count()
        if not isinstance(result, tuple) or any(
            type(channel) is not int or channel < 0
            or (count is not None and channel >= count)
            for channel in result
        ):
            self._fault(instance, "traversal_channels returned invalid channels")
            return ()
        return result

    def transform_velocity(
        self,
        velocity: int,
        channel: int,
        interval: VoiceInterval | None,
    ) -> int:
        current = velocity
        for instance in self._enabled_instances():
            result = self._invoke(
                instance,
                "transform_velocity",
                "articulation",
                current,
                channel,
                interval,
            )
            if instance.state is PluginState.FAULTED:
                continue
            if type(result) is not int or not 1 <= result <= 127:
                self._fault(instance, "transform_velocity returned an invalid velocity")
                continue
            current = result
        return current

    def notify_change(
        self,
        channel: int,
        created_intervals: tuple[VoiceInterval, ...],
        changed_intervals: tuple[VoiceInterval, ...],
        removed_interval_ids: tuple[int, ...],
        *,
        request_id: int | None = None,
    ) -> None:
        previous = self._change_request_id
        self._change_request_id = request_id
        try:
            for instance in self._enabled_instances():
                self._invoke(
                    instance,
                    "on_musical_change",
                    "change",
                    channel,
                    created_intervals,
                    changed_intervals,
                    removed_interval_ids,
                )
        finally:
            self._change_request_id = previous

    def drain_operations(
        self,         executor: Callable[[PluginOperationRequest], PluginOperationResult]
    ) -> tuple[PluginOperationResult, ...]:
        if not callable(executor):
            raise TypeError("executor must be callable")
        results: list[PluginOperationResult] = []
        while self._operations:
            request = self._operations.popleft()
            instance = self._instances.get(request.plugin_id)
            if instance is None or instance.state is PluginState.FAULTED:
                result = PluginOperationResult(
                    request.request_id,
                    request.plugin_id,
                    PluginOperationStatus.CANCELLED,
                    "operation cancelled because the requesting plugin is unavailable",
                )
            else:
                result = executor(request)
                if (
                    not isinstance(result, PluginOperationResult)
                    or result.request_id != request.request_id
                    or result.plugin_id != request.plugin_id
                ):
                    raise RuntimeError("operation executor returned a mismatched result")
            results.append(result)
            if instance is not None and instance.state is not PluginState.FAULTED:
                self._invoke(instance, "on_operation_result", "result", result)
        return tuple(results)

    def _request_operation(
        self, plugin_id: str, operation: PluginOperation
    ) -> int:
        invocation = self._active_invocation
        if invocation is None or invocation[0] != plugin_id:
            raise PluginError("operations may only be requested during a plugin callback")
        if invocation[1] not in ("action", "recurrence", "traversal"):
            raise PluginError(
                f"operation requests are not allowed during {invocation[1]} callbacks"
            )
        if not isinstance(operation, (DeleteNoteOperation, TransferEchoOperation, ErodeGateOperation)):
            raise PluginError("unsupported plugin operation")
        if isinstance(operation, TransferEchoOperation) and invocation[1] != "action":
            raise PluginError("echo transfer requires a performer action")
        if isinstance(operation, ErodeGateOperation) and invocation[1] != "traversal":
            raise PluginError("erosion requires a traversal callback")
        request_id = self._next_request_id
        self._next_request_id += 1
        self._operations.append(
            PluginOperationRequest(
                request_id,
                plugin_id,
                invocation[2],
                invocation[1],
                operation,
            )
        )
        return request_id

    def _enabled_instances(self) -> tuple[_PluginInstance, ...]:
        return tuple(
            instance
            for plugin_id in self._order
            if (instance := self._instances[plugin_id]).state is PluginState.ENABLED
        )

    def _require_instance(self, plugin_id: str) -> _PluginInstance:
        try:
            return self._instances[plugin_id]
        except KeyError:
            raise PluginError(f"plugin {plugin_id!r} is not loaded") from None

    @staticmethod
    def _action(instance: _PluginInstance, action_id: str) -> PluginAction:
        for action in instance.definition.descriptor.actions:
            if action.action_id == action_id:
                return action
        raise PluginError(
            f"plugin {instance.definition.descriptor.plugin_id!r} "
            f"has no action {action_id!r}"
        )

    def _invoke(
        self,
        instance: _PluginInstance,
        method_name: str,
        invocation_kind: str,
        *args: object,
    ) -> object | None:
        if instance.state is PluginState.FAULTED:
            return None
        if instance.state is not PluginState.ENABLED and invocation_kind not in (
            "enable",
            "disable",
            "ui",
        ):
            return None
        method = getattr(instance.plugin, method_name)
        invocation_id = self._next_invocation_id
        self._next_invocation_id += 1
        previous = self._active_invocation
        self._active_invocation = (
            instance.definition.descriptor.plugin_id,
            invocation_kind,
            invocation_id,
        )
        try:
            return method(*args)
        except Exception as error:
            plugin_id = instance.definition.descriptor.plugin_id
            if (
                isinstance(error, PluginActionRejected)
                and invocation_kind == "action"
            ):
                self._cancel_invocation_operations(plugin_id, invocation_id)
                raise
            self._fault(instance, f"{method_name} failed: {error}")
            logger.exception(
                "plugin %s faulted during %s",
                plugin_id,
                method_name,
            )
            if invocation_kind in ("action", "enable", "disable"):
                raise PluginCallbackError(
                    f"plugin {plugin_id!r} {method_name} failed: {error}"
                ) from error
            return None
        finally:
            self._active_invocation = previous

    def _fault(self, instance: _PluginInstance, message: str) -> None:
        instance.fault = message
        plugin_id = instance.definition.descriptor.plugin_id
        self._cancel_operations(plugin_id)
        logger.error(
            "plugin %s faulted: %s",
            plugin_id,
            message,
        )
        if self._error_handler is not None:
            try:
                self._error_handler(plugin_id, message)
            except Exception:
                logger.exception("plugin error handler failed for %s", plugin_id)

    def _cancel_operations(self, plugin_id: str) -> None:
        self._operations = deque(
            request for request in self._operations if request.plugin_id != plugin_id
        )

    def _cancel_invocation_operations(
        self, plugin_id: str, invocation_id: int
    ) -> None:
        self._operations = deque(
            request
            for request in self._operations
            if (request.plugin_id, request.invocation_id) != (plugin_id, invocation_id)
        )

    def _invoke_staged(
        self,         instance: _PluginInstance, method_name: str
    ) -> None:
        method = getattr(instance.plugin, method_name)
        try:
            method()
        except Exception as error:
            raise PluginCallbackError(
                f"plugin {instance.definition.descriptor.plugin_id!r} "
                f"{method_name} failed: {error}"
            ) from error

    @staticmethod
    def _shutdown_staged(
        instance: _PluginInstance, *, disable: bool = False
    ) -> None:
        if disable:
            try:
                instance.plugin.disable()
            except Exception:
                logger.exception(
                    "plugin %s failed during disable",
                    instance.definition.descriptor.plugin_id,
                )
        try:
            instance.plugin.shutdown()
        except Exception:
            logger.exception(
                "plugin %s failed during shutdown",
                instance.definition.descriptor.plugin_id,
            )


def _validate_json_value(value: object, name: str) -> None:
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise PluginError(f"{name} must contain only finite JSON values") from error


def _valid_input_transform(
    original: MidiInputEvent, transformed: MidiInputEvent
) -> bool:
    if (
        transformed.kind is not original.kind
        or transformed.channel != original.channel
        or transformed.pitch != original.pitch
        or transformed.timestamp_ns != original.timestamp_ns
    ):
        return False
    if original.kind is MidiInputEventType.NOTE_ON:
        return (
            type(transformed.velocity) is int
            and 1 <= transformed.velocity <= 127
        )
    return transformed.velocity == original.velocity
