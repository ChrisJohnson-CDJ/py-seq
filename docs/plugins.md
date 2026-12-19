# Plugin architecture (provisional)

Py-SEQ plugins are trusted, in-process Python implementations of optional
performance behaviors. They extend the looper; they do not replace its
recording, keyboard, transport, or musical-operation model. The API is
provisional until it has been exercised by a production musical plugin.
Phase 1 registers only the diagnostic plugin and does not implement a general
transformation language or a production transformation.

## Host and lifecycle

The public host contracts are in `py_seq.plugin_api`. A plugin supplies a
`PluginDescriptor` and a `PluginBase` implementation through an explicit
`PluginRegistry`; there is no directory scanning or dynamic code loading.
There is one active instance per plugin ID. The ordered plugin list is the
deterministic order for synchronous transformations.

Plugin implementations live in `plugins/`, separate from the host API.
Plugin-specific unit tests belong in `plugins/tests/`; cross-layer integration
tests remain in the main `tests/` suite. Individual plugin documentation
belongs in `docs/plugins/`.

Initialization, configuration, lifecycle callbacks, actions, transformations,
operation requests, and result/change callbacks run on the serialized GUI
runtime worker. Plugins must not create plugin-owned threads for musical
callbacks. The GUI submits intents and renders immutable snapshots; redraws
never invoke plugin callbacks.

Runtime health is one of:

| State | Meaning |
| --- | --- |
| `enabled` | Configured on and accepting musical callbacks |
| `disabled` | Intentionally configured off |
| `faulted` | A callback contract failure suspended this instance |

Faulting does not change the persisted configured-enabled flag. A plugin must
be explicitly re-enabled; failed actions are not retried. Staged configuration
initializes the complete replacement stack before activation. A failed stage
leaves the previous stack active.

## Musical extension points

### Input transformation

The synchronous hook receives the normalized `MidiInputEvent` after MIDI
channel normalization and before preprocessing. Phase 1 permits velocity
changes to note-on events only; event kind, channel, pitch, and timestamp must
remain unchanged. The transformed event proceeds through normal preprocessing,
so the hook affects both live monitoring and recording. Existing
note-on-with-zero-velocity handling remains note-off behavior. Original raw
MIDI messages and channel values are not exposed.

### Natural scheduled onset recurrence

A recurrence is a natural scheduled onset of stored tape material. It counts
each onset crossing, including on muted channels. It does not count
articulation synthesized because playback starts, seeks, resets, or resumes
while a note is already active. A natural onset at the initial transport
position is counted. An onset callback belongs to the scheduler batch that
produced it; an operation it requests cannot retroactively suppress that
batch's articulation.

Runtime tape interval IDs and gesture IDs may be used for in-session
references. They are not persistent identities: session restoration may
reassign them. Plugins must not serialize them as durable associations.

### Effective articulation velocity

The synchronous velocity hook composes in configured plugin order. It may
change the effective note-on velocity but never changes stored tape velocity.
The host retains MIDI range validation, output gating, and note-off handling.

## Structural operations

Plugins never mutate tapes directly. The plugin-facing
`context.request_operation(operation)` entry point currently accepts only a
validated `DeleteNoteOperation`. The session/coordinator owns target
validation, tape mutation, scheduler and articulator reconciliation, and undo.
The deletion target is a channel index and a runtime interval ID; it must be
selected deliberately by the performer through diagnostic configuration.
Loading the diagnostic plugin alone cannot delete material.

Requests are processed FIFO after the complete current scheduler event batch
and before the next scheduler advance. When transport is inactive, the worker
drains requests at the safe boundary after the current command or event; a
future scheduler tick is not required. Targets are checked again at execution.
Explicit plugin actions and recurrence callbacks may request operations.
Input/articulation transformations, lifecycle callbacks, change/result
observers, and GUI rendering may not. Observer callbacks cannot create
recursive operation cascades.

Performer-invoked deletion uses the existing manual undo checkpoint.
Autonomous structural operations invalidate the affected channel checkpoint.
Rejected or cancelled requests do not change undo. A non-structural
transformation does not affect undo. If a core failure occurs after tape
mutation, Py-SEQ does not claim transactional rollback. Unexpected core
operation failures trigger recovery even when the tape snapshot is unchanged,
because scheduler or MIDI output state may have changed. The host stops
transport (or panics MIDI output if already stopped) rather than continuing
through potentially inconsistent playback state. If that recovery fails, the
host shuts down through its normal cleanup path.

## Failure behavior

Unexpected plugin callback exceptions fault only that plugin, cancel its
pending uncommitted operations, and leave other plugins and their requests
available. Earlier valid transformations are retained; later plugins receive
the last valid value. An invalid transformation return is discarded and
faults its producer. Scheduler observation errors do not abort the current
event batch. Change and result callbacks are observational and cannot reverse
an already committed operation. A rejected performer action is reported
without faulting the plugin; an unexpected live-action callback failure is
surfaced as a failed command rather than a success notification.

Core operation validation fails closed. A failure detected after partial
mutation follows the core recovery behavior described above; arbitrary
plugin-owned state is not rolled back.

## Performance profile

Plugin configuration and bindings live outside the musical session file.
They are declarative JSON; runtime counters, fault details, pending requests,
and runtime identity associations are not serialized. The ordered `plugins`
array determines callback order. A profile supports each plugin ID once and
has at most one action per F1–F8 key.

The schema version 1 shape is:

```json
{
  "version": 1,
  "name": "Diagnostic",
  "plugins": [
    {
      "id": "diagnostic",
      "enabled": true,
      "config": {
        "input_override": false,
        "output_override": false,
        "mutation_enabled": false
      }
    }
  ],
  "bindings": [
    {
      "key": "F1",
      "plugin_id": "diagnostic",
      "action_id": "toggle_enabled"
    },
    {
      "key": "F4",
      "plugin_id": "diagnostic",
      "action_id": "test_mutation"
    }
  ]
}
```

`version` and `plugins` are required. The optional profile name defaults to
null, omitted plugin `enabled` defaults to false, omitted plugin `config`
uses the plugin's documented defaults, and omitted `bindings` means no
bindings. Unknown fields, unsupported versions, duplicate plugins, invalid
configuration, unknown plugin IDs/actions, invalid function keys, and
conflicting bindings reject the whole profile.

At startup the host loads the optional profile at
`$XDG_CONFIG_HOME/py-seq/performance.json` when `XDG_CONFIG_HOME` is absolute;
otherwise it uses `~/.config/py-seq/performance.json`. A missing startup file
is normal and gives plugin-free operation. A malformed profile or failed
staged initialization reports a diagnostic and also falls back to a
plugin-free stack. An explicitly requested missing file is an error. Profile
changes are staged on the worker and are accepted only while transport is
stopped. Saving writes a consistent declarative snapshot using a temporary
file and atomic replacement.

Use the command prompt for:

```text
plugin status
plugin profile load "path/to/performance.json"
plugin profile save "path/to/performance.json"
```

## Function keys and host UI

F1–F8 bindings support toggles and one-shot actions. They are inactive in
command entry; keyboard repeat does not repeat one-shot actions. Existing
primary keyboard clusters remain unchanged. The host renders a compact
profile label and status in the header, and configured function-key controls
below the channels. Buttons distinguish available, active, disabled and
faulted states; long labels may be shortened to fit. The control row is hidden
when no keys are bound, and buttons appear disabled during command entry.
In a two-channel session the host also displays structured feedback in the
plugin panel. An enabled plugin may implement `feedback()` to return a tuple of
immutable `PluginFeedbackItem` values (label, value, optional state, and
optional progress between 0 and 1). The callback runs on the runtime worker,
not during rendering; disabled and faulted plugins are not polled. Feedback
callback failures or invalid return values fault the producing plugin under the
normal plugin failure policy. Plugins provide no custom drawing or surfaces.
In two-channel mode, the interface reserves an area for future plugin feedback;
the current control/status model does not expose a general feedback toolkit.

The [diagnostic plugin](plugins/diagnostic.md) demonstrates the extension
points. Its deletion action is guarded by `mutation_enabled` and an explicitly
configured target. Counters are runtime-only.

## Deferred

Phase 1 does not provide persistent note or
lineage identities, production transformation policies, autonomous
structural-transformation policies, plugin-owned GUI components, plugin
threads, or rollback of arbitrary plugin-owned state. Channel configuration
and broader performance-profile management are reserved for later work.
