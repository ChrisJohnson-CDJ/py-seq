# Plugin architecture (provisional)

Plugins add optional performance behavior to Py-SEQ. They extend the looper
without replacing its recording, keyboard, transport, or musical operations.

Plugins are trusted Python code that runs inside the application. The API is
provisional. Entropy Echo supplies CV decay and gate erosion; there is no
general transformation language.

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

Descriptors can declare `default_bindings` as a mapping of F1–F8 keys to
their action IDs. The add command installs these along with the default
configuration, replacing the previous plugin's bindings. Explicitly saved
profile and session bindings are loaded as saved, not supplemented by defaults.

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
time playback crosses that onset, even on a muted channel. A natural onset at the initial transport position also counts. Starting
transport again or resuming a suspended channel is synthetic, even at an onset.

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
Within a scheduler batch, each natural onset is observed before the matching
articulation is transformed; operations still wait until the batch finishes.
Each articulation receives its own interval, including when a batch crosses
multiple onsets.

Within one tape lifetime an unchanged `VoiceInterval` retains its object
identity. An edited interval or one restored after removal has a new object
identity, even if its numerical ID is reused. Object identity is runtime-only;
do not serialize it. Disabled plugins do not observe tape changes and must
invalidate any identity-based state on re-enable.

### Loop traversals

An enabled plugin can return a tuple of channel indices from
`traversal_channels()` and receive `on_traversal(channel, tick)` after a
subscribed channel completes a loop. The runtime divides catch-up into
complete scheduler batches at loop and internal scheduling boundaries, and
drains operations between batches. Suspended channels do not traverse.
Subscriptions are validated; callback failures fault the plugin. The runtime
stops transport and reports an error if catch-up exceeds 1,024 sub-batches.

## Structural operations

Plugins do not edit tapes directly. They request an operation through
`context.request_operation(operation)`. Supported requests are a validated
`DeleteNoteOperation`, performer-action-only `TransferEchoOperation`, and
traversal-only `ErodeGateOperation`.
Echo transfer replaces a destination with a delayed source tape snapshot;
the host validates recording state, aligns the phase, reconciles playback, and
creates a manual undo checkpoint.
Erosion carries a tape revision, ordered non-overlapping tick ranges and a
budget. The host rejects stale or unavailable targets, checks the requested
ranges against occupied gate, applies the batch through existing tape editing
and reports the actual removed ticks. Autonomous erosion invalidates the
affected manual undo checkpoint.

The session and coordinator validate the target, edit the tape, reconcile
playback, and manage undo. A deletion target consists of a channel index and
a runtime interval ID. The performer must deliberately configure that target;
loading the diagnostic plugin alone cannot delete material.

Requests run in the order received. The worker processes them after the
current scheduler batch and before the next advance. When transport is stopped,
it processes them after the current command or event without waiting for a
future tick. Targets are checked again at execution.

Plugin actions and recurrence or traversal callbacks may request deletion;
only actions may request an echo transfer and only traversal callbacks may
request erosion. Actions, traversal callbacks and result callbacks can read
immutable tape state. An action can cancel its plugin's pending erosion
requests. Change callbacks can inspect the causal request ID.
Input and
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

See the [performer guide](plugins.md) for discovery, commands, configuration,
and function-key bindings.

## Function keys and host UI

F1–F8 bindings support toggles and one-shot actions. They do not operate during
command entry, and keyboard repeat does not repeat one-shot actions. Existing
primary keyboard clusters remain unchanged.

The header shows a compact plugin label and status. Bound controls appear below
the channels and distinguish available, active, disabled, and faulted states.
Long labels may be shortened. The row is hidden when no keys are bound, and
controls appear disabled during command entry.

### Plugin feedback

In a two-channel session, the plugin panel also displays structured feedback;
the panel is hidden when no plugin is relevant.
An enabled plugin can implement `feedback()` and return a tuple of immutable
`PluginFeedbackItem` values. Each item has a label and value, plus optional state
and progress from 0 to 1.
An optional compact string supplies the corresponding four-channel status
text; rendering remains entirely host-owned.

The worker calls `feedback()`, not the renderer. Disabled and faulted plugins
are not polled; invalid returns or callback failures fault the plugin. Plugins
do not provide custom drawing or surfaces, and the current control/status model
is not a general feedback toolkit.

The [diagnostic plugin](plugins/diagnostic.md) demonstrates the extension
points. Its deletion action is guarded by `mutation_enabled` and an explicitly
configured target. Counters are runtime-only.

## Deferred

The API does not provide persistent note or lineage identities, a general
structural-transformation language,
plugin-owned GUI components, plugin threads, or rollback of arbitrary
plugin-owned state. A configuration editor and interactive function-key
binding are deferred.
