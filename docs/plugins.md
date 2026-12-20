# Plugins

Plugins add optional behavior to Py-SEQ. Entropy Echo provides CV decay,
delayed snapshot transfer and gate erosion; the diagnostic plugin is a proof of concept.
Plugins are trusted Python code:
discovery imports modules from `./plugins` into the application process.
Only install plugins you trust.

## Add, check, and remove

Open command entry with Escape:

| Command | Effect |
| --- | --- |
| `plugin add diagnostic` | Load Diagnostic with its defaults, replacing any loaded plugin |
| `plugin status` | Show the loaded plugin's health |
| `plugin remove` | Unload it and clear its bindings and feedback |

Only one plugin can be loaded at a time; even a disabled plugin counts. Adding
a replacement is staged first, so an invalid replacement leaves the current
plugin active. `plugin remove` reports when no plugin is loaded.

The add command accepts an exact ID, display name, filename without `.py`, or
an unambiguous prefix. Tab cycles through discovered filenames. Discovery
registers modules with a valid exported definition; initialization and
configuration are validated on load. The diagnostic plugin's ID is
`DIAGNOSTIC` and its display name is `Diagnostic`.

There are no plugin enable or disable commands. A plugin may expose function-key
actions for its own controls. An added plugin is enabled by default.

## Configure and bind a function key

1. Run `plugin add diagnostic`, then `profile save sound`.
2. Edit `./saves/sound.profile.json` in a text editor. Modify the saved plugin
   `config` values and change the top-level `bindings` array. For example,
   to bind F1 to the input override:

   ```json
   "bindings": [
     {"key": "F1", "plugin_id": "DIAGNOSTIC", "action_id": "toggle_input_override"}
   ]
   ```

3. Stop transport and recording. Run `profile load sound`.
4. Outside command entry, press F1 to toggle the override.

Adding a plugin installs its declared default settings and bindings, replacing
the previous plugin and its bindings. Re-adding a plugin resets its settings
and bindings to its defaults. Saved profiles and sessions retain their own
bindings, including an empty list. Bindings use F1–F8, must reference an action
on the loaded plugin, and cannot duplicate a key. Invalid configuration is
rejected. The same workflow works with session saves and loads. See
[Diagnostic](plugins/diagnostic.md) for defaults and action IDs.

Plugin commands affect only the active configuration. Save explicitly to
persist changes; plugins are not automatically restored on startup. Runtime
counters, faults, pending requests, and active transport state are not saved.
See [Entropy Echo](plugins/entropy_echo.md) for its controls and current scope.
See [profiles and sessions](session_persistence.md) and the [plugin API](plugin_api.md).

## Developer reference

- <a id="host-and-lifecycle"></a><a id="plugin-state"></a>
  [Host, lifecycle and plugin state](plugin_api.md#host-and-lifecycle)
- <a id="musical-extension-points"></a><a id="input-transformation"></a><a id="natural-scheduled-onset-recurrence"></a><a id="effective-articulation-velocity"></a>
  [Musical extension points](plugin_api.md#musical-extension-points)
- <a id="structural-operations"></a><a id="undo-and-recovery"></a>
  [Structural operations and recovery](plugin_api.md#structural-operations)
- <a id="failure-behavior"></a>[Failure behavior](plugin_api.md#failure-behavior)
- <a id="function-keys-and-host-ui"></a><a id="plugin-feedback"></a>
  [Function keys and feedback](plugin_api.md#function-keys-and-host-ui)
- <a id="deferred"></a>[Deferred capabilities](plugin_api.md#deferred)
