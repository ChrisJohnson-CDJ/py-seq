# Diagnostic plugin

The diagnostic plugin is a proof of concept for the
[plugin API](../plugin_api.md), not a musical transformation. It observes input,
counts scheduled recurrences and articulations, and can override input and
effective output velocities. Counters and operation results are runtime-only.

The plugin can be loaded with `plugin add diagnostic`. Its ID is `DIAGNOSTIC`
and its display name is `Diagnostic`. Its configuration supports:

| Parameter | Default | Meaning |
| --- | --- | --- |
| `input_velocity` | `100` | Note-on velocity used by the input override (1–127) |
| `output_velocity` | `60` | Effective note-on velocity used by the output override (1–127) |
| `input_override` | `false` | Enable the input velocity override |
| `output_override` | `false` | Enable the effective output velocity override |
| `mutation_enabled` | `false` | Permit the diagnostic deletion action |
| `target_channel` | `0` | Zero-based target channel |
| `target_interval_id` | `0` | Runtime interval ID; must be positive to delete |

The plugin exposes four actions:

- `toggle_enabled` enables or disables the plugin.
- `toggle_input_override` and `toggle_output_override` control the overrides.
- `test_mutation` requests a performer-initiated deletion.

Adding the plugin binds F1 to enable, F2 to input override, F3 to output
override, and F4 to test mutation. Bindings can be changed in a saved profile
or session. `test_mutation` requires mutation to be enabled and a positive
target interval ID. The host validates the target when it executes the request
and applies normal undo semantics. Runtime interval IDs are not persistent
across session restoration.
