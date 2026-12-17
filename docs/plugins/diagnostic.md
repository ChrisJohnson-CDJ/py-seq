# Diagnostic plugin

The diagnostic plugin is a proof of concept for the
[plugin API](../plugins.md), not a musical transformation. It observes input,
counts scheduled recurrences and articulations, and can override input and
effective output velocities. Counters and operation results are runtime-only.

The plugin is explicitly registered and is inactive unless included and
enabled in a performance profile. Its configuration supports:

| Parameter | Default | Meaning |
| --- | --- | --- |
| `input_velocity` | `100` | Note-on velocity used by the input override (1–127) |
| `output_velocity` | `60` | Effective note-on velocity used by the output override (1–127) |
| `input_override` | `false` | Enable the input velocity override |
| `output_override` | `false` | Enable the effective output velocity override |
| `mutation_enabled` | `false` | Permit the diagnostic deletion action |
| `target_channel` | `0` | Zero-based target channel |
| `target_interval_id` | `0` | Runtime interval ID; must be positive to delete |

The plugin exposes `toggle_enabled`, `toggle_input_override`,
`toggle_output_override`, and `test_mutation` actions. Function keys are
configured by the performance profile; no key is bound automatically.
`test_mutation` requests a performer-initiated deletion only when mutation is
enabled and a positive target interval ID is configured. The host validates the
target at execution and applies normal undo semantics. Runtime interval IDs
are not persistent across session restoration.
