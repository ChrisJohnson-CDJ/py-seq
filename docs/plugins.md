# Plugin architecture (provisional)

Plugins add optional performance behavior to Py-SEQ. They extend the looper
without replacing its recording, keyboard, transport, or musical operations.

Plugins are trusted Python code that runs inside the application. The API is
provisional: the diagnostic plugin is the only current plugin, and there is
no production musical transformation or general transformation language yet.

## Host and lifecycle

The host API is in `py_seq.plugin_api`. Each plugin supplies a descriptor,
an implementation based on `PluginBase`, and an exported `PLUGIN_DEFINITION`.
The descriptor includes a unique ID and a display name.

The application scans `./plugins` and imports its Python modules during
discovery. Only use trusted plugins: their code runs in the application process.
The host supports an ordered collection, but the application currently allows
at most one loaded plugin. A disabled plugin still counts. Profiles and
sessions containing more than one plugin are rejected.

Plugin implementations live in `plugins/`, separate from the host API.
Plugin-specific unit tests belong in `plugins/tests/`; cross-layer integration
tests remain in the main `tests/` suite. Individual plugin documentation
belongs in `docs/plugins/`.

All plugin work runs on the GUI runtime worker, one callback at a time. This
includes initialization, configuration, lifecycle callbacks, actions,
transformations, operation requests, and result/change callbacks. Plugins must
not create their own threads for musical callbacks.

The GUI submits intents to the worker and renders immutable snapshots. A redraw
does not call plugin code.

### Plugin state

The host reports one of these states:

| State | Meaning |
| --- | --- |
| `enabled` | Configured on and accepting musical callbacks |
| `disabled` | Intentionally configured off |
| `faulted` | A callback contract failure suspended this instance |

Faults do not change the saved enabled flag, and failed actions are not retried.
To recover, reload the plugin or a saved configuration. This creates a new
instance. If a function key is bound to `toggle_enabled`, it can also
re-enable a faulted plugin.

The host initializes a replacement before activating it. If staging fails, the
previous plugin remains active.

## Musical extension points

### Input transformation

The input hook runs after MIDI channel normalization and before preprocessing.
It receives a normalized `MidiInputEvent`, not the original MIDI message or
channel value.

Currently, the hook may change only the velocity of a note-on event. It must
leave the event kind, channel, pitch, and timestamp unchanged. The result
continues through normal preprocessing, affecting both live monitoring and
recording. A zero-velocity note-on is still treated as note-off.

### Natural scheduled onset recurrence

A recurrence is a stored note's natural scheduled onset. It is counted each
time playback crosses that onset, even on a muted channel. A natural onset at
the initial transport position also counts.

Starting, seeking, resetting, or resuming inside an already-active note does
not create a recurrence. The onset callback belongs to the scheduler batch
that produced it; an operation requested by the callback cannot retroactively
suppress articulation in that batch.

Runtime tape interval IDs and gesture IDs may be used for in-session
references. They are not persistent identities: session restoration may
reassign them. Plugins must not serialize them as durable associations.

### Effective articulation velocity

The synchronous velocity hook composes in configured plugin order. It may
change the effective note-on velocity but never changes stored tape velocity.
The host retains MIDI range validation, output gating, and note-off handling.

## Structural operations

Plugins do not edit tapes directly. They request an operation through
`context.request_operation(operation)`. The only supported request is a
validated `DeleteNoteOperation`.

The session and coordinator validate the target, edit the tape, reconcile
playback, and manage undo. A deletion target consists of a channel index and
a runtime interval ID. The performer must deliberately configure that target;
loading the diagnostic plugin alone cannot delete material.

Requests run in the order received. The worker processes them after the
current scheduler batch and before the next advance. When transport is stopped,
it processes them after the current command or event without waiting for a
future tick. Targets are checked again at execution.

Plugin actions and recurrence callbacks may request operations. Input and
articulation transformations, lifecycle callbacks, change/result observers,
and GUI rendering may not. Observers cannot create recursive operation cascades.

### Undo and recovery

- Performer-invoked deletion uses the normal manual undo checkpoint.
- Autonomous structural operations invalidate the affected channel's checkpoint.
- Rejected or cancelled requests and non-structural transformations do not
  change undo.

After a core failure, tape edits are not guaranteed to roll back. Even if the
tape snapshot is unchanged, scheduler or MIDI state may have changed. The host
therefore stops transport, or panics MIDI output if already stopped. If recovery
fails, it shuts down through the normal cleanup path.

## Failure behavior

An unexpected callback exception faults the plugin and cancels its pending,
uncommitted operations. Other host plugins and their requests remain available.

- Earlier valid transformations are kept; later plugins receive the last valid
  value. An invalid return is discarded and faults its producer.
- Scheduler observation errors do not abort the current event batch.
- Change and result callbacks observe operations; they cannot reverse a commit.
- A rejected performer action is reported without faulting the plugin. An
  unexpected action callback failure is reported as a failed command.

Core operation validation fails closed. A failure detected after partial
mutation follows the core recovery behavior described above; arbitrary
plugin-owned state is not rolled back.

## Managing and configuring a plugin

Use `plugin add diagnostic` to load the diagnostic plugin with its complete
default configuration, replacing any loaded plugin. The plugin is enabled by
default. `plugin remove` unloads it, clears its bindings and feedback, and
reports an error if nothing is loaded. `plugin status` reports its health.
There are no plugin enable or disable commands. A plugin can expose function-key
actions for its own controls.

The add command accepts an exact ID, display name, or filename without `.py`,
or an unambiguous prefix. Tab cycles through discovered filenames without the
extension. Discovery registers modules with a valid exported definition;
plugin initialization and configuration are validated when loaded.
The diagnostic plugin's ID is `DIAGNOSTIC` and its display name is `Diagnostic`.

Plugin configuration and function-key bindings are part of the common
profile/session format. Use `profile save`, `profile load`, `session save`,
and `session load`. Plugin commands affect only the active configuration: they
do not save automatically, and plugins are not restored automatically at
startup. Runtime counters, faults, pending requests, and active transport state
are not persisted.

To configure the diagnostic plugin from a fresh profile:

1. Run `plugin add diagnostic`, then `profile save sound`.
2. Edit `./saves/sound.profile.json`. Change the plugin's `config` values and
   add bindings to the top-level `bindings` array. For example, to bind F1 to
   the input override, use:

   ```json
   "bindings": [
     {"key": "F1", "plugin_id": "DIAGNOSTIC", "action_id": "toggle_input_override"}
   ]
   ```

3. Stop transport and recording, then run `profile load sound`.

The same workflow works with session saves and loads. Bindings use F1 through
F8 and must target an action on the loaded plugin; duplicate keys and invalid
configuration are rejected. No keys are bound automatically. See
[profile and session persistence](session_persistence.md) for overwrite
prompts and cross-type loading, and [diagnostic plugin](plugins/diagnostic.md)
for parameters and action IDs.

## Function keys and host UI

F1–F8 bindings support toggles and one-shot actions. They do not operate during
command entry, and keyboard repeat does not repeat one-shot actions. Existing
primary keyboard clusters remain unchanged.

The header shows a compact plugin label and status. Bound controls appear below
the channels and distinguish available, active, disabled, and faulted states.
Long labels may be shortened. The row is hidden when no keys are bound, and
controls appear disabled during command entry.

### Plugin feedback

In a two-channel session, the plugin panel also displays structured feedback.
An enabled plugin can implement `feedback()` and return a tuple of immutable
`PluginFeedbackItem` values. Each item has a label and value, plus optional state
and progress from 0 to 1.

The worker calls `feedback()`, not the renderer. Disabled and faulted plugins
are not polled; invalid returns or callback failures fault the plugin. Plugins
do not provide custom drawing or surfaces, and the current control/status model
is not a general feedback toolkit.

The [diagnostic plugin](plugins/diagnostic.md) demonstrates the extension
points. Its deletion action is guarded by `mutation_enabled` and an explicitly
configured target. Counters are runtime-only.

## Deferred

Phase 1 does not provide persistent note or lineage identities, production
transformation policies, autonomous structural-transformation policies,
plugin-owned GUI components, plugin threads, or rollback of arbitrary
plugin-owned state. A configuration editor and interactive function-key
binding are deferred.
