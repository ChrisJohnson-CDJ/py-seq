"""Discover trusted plugin definitions from the working directory."""

from __future__ import annotations

import importlib.util
import logging
from pathlib import Path

from .plugin_api import PluginDefinition, PluginError, PluginRegistry

logger = logging.getLogger(__name__)


def discover_plugins(directory: Path = Path("plugins")) -> tuple[PluginRegistry, dict[str, str]]:
    """Load exported PLUGIN_DEFINITION values and associate IDs with filenames."""
    registry = PluginRegistry()
    filenames: dict[str, str] = {}
    if not directory.exists():
        return registry, filenames
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"plugins.{path.stem}", path)
        if spec is None or spec.loader is None:
            logger.warning("Cannot load plugin module %s", path)
            continue
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except Exception:
            logger.exception("Cannot import plugin module %s", path)
            continue
        definition = getattr(module, "PLUGIN_DEFINITION", None)
        if definition is None:
            continue
        if not isinstance(definition, PluginDefinition):
            logger.warning("Invalid PLUGIN_DEFINITION in %s", path)
            continue
        try:
            registry.register(definition)
        except PluginError:
            logger.exception("Cannot register plugin from %s", path)
            continue
        filenames[definition.descriptor.plugin_id] = path.stem
    return registry, filenames
