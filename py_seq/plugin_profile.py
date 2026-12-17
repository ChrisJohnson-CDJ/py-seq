"""Declarative performance-profile persistence for plugins and key bindings."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .plugin_api import (
    PluginBinding,
    PluginConfiguration,
    PluginError,
    PluginRegistry,
)

PROFILE_SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class PerformanceProfile:
    name: str | None
    plugins: tuple[PluginConfiguration, ...]
    bindings: tuple[PluginBinding, ...]

    def __post_init__(self) -> None:
        if self.name is not None and not isinstance(self.name, str):
            raise TypeError("profile name must be a string or None")
        if not isinstance(self.plugins, tuple) or not all(
            isinstance(item, PluginConfiguration) for item in self.plugins
        ):
            raise TypeError("plugins must be a tuple of PluginConfiguration")
        if not isinstance(self.bindings, tuple) or not all(
            isinstance(item, PluginBinding) for item in self.bindings
        ):
            raise TypeError("bindings must be a tuple of PluginBinding")
        plugin_ids = tuple(item.plugin_id for item in self.plugins)
        if len(set(plugin_ids)) != len(plugin_ids):
            raise PluginError("profile contains duplicate plugin IDs")
        keys = tuple(item.key for item in self.bindings)
        if len(set(keys)) != len(keys):
            raise PluginError("profile contains conflicting function key bindings")

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": PROFILE_SCHEMA_VERSION,
            "name": self.name,
            "plugins": [
                {
                    "id": item.plugin_id,
                    "enabled": item.enabled,
                    "config": dict(item.config),
                }
                for item in self.plugins
            ],
            "bindings": [
                {
                    "key": item.key,
                    "plugin_id": item.plugin_id,
                    "action_id": item.action_id,
                }
                for item in self.bindings
            ],
        }

    @classmethod
    def from_dict(
        cls, data: object, registry: PluginRegistry
    ) -> PerformanceProfile:
        if not isinstance(data, dict):
            raise PluginError("performance profile must be a JSON object")
        unknown = set(data).difference({"version", "name", "plugins", "bindings"})
        if unknown:
            raise PluginError(
                f"unknown performance profile fields: {', '.join(sorted(unknown))}"
            )
        if type(data.get("version")) is not int or data["version"] != PROFILE_SCHEMA_VERSION:
            raise PluginError(
                f"unsupported performance profile version: {data.get('version')!r}"
            )
        name = data.get("name")
        if name is not None and not isinstance(name, str):
            raise PluginError("profile name must be a string or null")

        plugins_data = data.get("plugins")
        if not isinstance(plugins_data, list):
            raise PluginError("profile plugins must be a list")
        plugins: list[PluginConfiguration] = []
        for item in plugins_data:
            if not isinstance(item, dict):
                raise PluginError("each plugin entry must be an object")
            unknown = set(item).difference({"id", "enabled", "config"})
            if unknown:
                raise PluginError(
                    f"unknown plugin entry fields: {', '.join(sorted(unknown))}"
                )
            plugin_id = item.get("id")
            if not isinstance(plugin_id, str):
                raise PluginError("plugin entry requires a string id")
            definition = registry.get(plugin_id)
            enabled = item.get("enabled", False)
            if not isinstance(enabled, bool):
                raise PluginError(f"plugin {plugin_id!r} enabled must be a bool")
            config = item.get("config", {})
            if not isinstance(config, dict):
                raise PluginError(f"plugin {plugin_id!r} config must be an object")
            defaults = definition.descriptor.default_config
            merged = dict(defaults)
            merged.update(config)
            plugins.append(PluginConfiguration(plugin_id, enabled, merged))

        plugin_ids = {item.plugin_id for item in plugins}
        bindings_data = data.get("bindings", [])
        if not isinstance(bindings_data, list):
            raise PluginError("profile bindings must be a list")
        bindings: list[PluginBinding] = []
        for item in bindings_data:
            if not isinstance(item, dict):
                raise PluginError("each binding must be an object")
            unknown = set(item).difference({"key", "plugin_id", "action_id"})
            if unknown:
                raise PluginError(
                    f"unknown binding fields: {', '.join(sorted(unknown))}"
                )
            key = item.get("key")
            plugin_id = item.get("plugin_id")
            action_id = item.get("action_id")
            if (
                not isinstance(key, str)
                or not isinstance(plugin_id, str)
                or not isinstance(action_id, str)
            ):
                raise PluginError(
                    "each binding requires string key, plugin_id, and action_id"
                )
            try:
                binding = PluginBinding(key, plugin_id, action_id)
            except (TypeError, ValueError) as error:
                raise PluginError(f"invalid plugin binding: {error}") from error
            definition = registry.get(binding.plugin_id)
            if binding.plugin_id not in plugin_ids:
                raise PluginError(
                    f"binding targets plugin {binding.plugin_id!r} not in profile"
                )
            if binding.action_id not in {
                action.action_id for action in definition.descriptor.actions
            }:
                raise PluginError(
                    f"plugin {binding.plugin_id!r} has no action "
                    f"{binding.action_id!r}"
                )
            bindings.append(binding)
        return cls(name, tuple(plugins), tuple(bindings))


def default_profile_path() -> Path:
    root = os.environ.get("XDG_CONFIG_HOME")
    base = (
        Path(root)
        if root and Path(root).is_absolute()
        else Path.home() / ".config"
    )
    return base / "py-seq" / "performance.json"


def load_performance_profile(
    path: Path, registry: PluginRegistry
) -> PerformanceProfile:
    if not isinstance(path, Path):
        raise TypeError("path must be a Path")
    try:
        with path.open(encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise PluginError(f"cannot read performance profile {path}: {error}") from error
    return PerformanceProfile.from_dict(data, registry)


def save_performance_profile(path: Path, profile: PerformanceProfile) -> None:
    if not isinstance(path, Path):
        raise TypeError("path must be a Path")
    if not isinstance(profile, PerformanceProfile):
        raise TypeError("profile must be a PerformanceProfile")
    temporary: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".performance-",
            delete=False,
        ) as file:
            temporary = file.name
            json.dump(profile.to_dict(), file, indent=2, allow_nan=False)
            file.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
