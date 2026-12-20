# Entropy Echo: technical reference

Entropy Echo applies CV decay and optional gate erosion to destination material.
A performer action can replace that material with a delayed snapshot of the
source. It does not transform stored pitch or velocity.

For a musical introduction, see the [performer guide](entropy_echo.md).
Channel indices in configuration are zero-based and must be distinct and
available in the session.

| Setting | Default | Meaning |
| --- | --- | --- |
| `source_channel` | `0` | Source channel |
| `destination_channel` | `1` | Channel receiving decay |
| `retention` | `0.85` | Finite floating-point factor from 0 to 1 |
| `velocity_floor` | `1` | Minimum output velocity, 1–127 |
| `delay` | `"1/8"` | Positive musical duration used for the snapshot shift |
| `erosion_rate` | `0.12` | Finite floating-point fraction of occupied gate ticks earned per traversal, 0 to 1 |
| `subdivision` | `"1/16"` | Positive musical duration defining candidate grid cells |
| `random_seed` | `null` | Optional integer for reproducible selection |
| `cv_enabled` | `true` | Enable decay and advance its counters |
| `erosion_enabled` | `false` | Enable autonomous erosion |
| `frozen` | `false` | Pause evolution while retaining current decay |

The default bindings installed on add are:

```json
[
  {"key": "F1", "plugin_id": "entropy_echo", "action_id": "transfer_replace"},
  {"key": "F2", "plugin_id": "entropy_echo", "action_id": "toggle_cv"},
  {"key": "F3", "plugin_id": "entropy_echo", "action_id": "toggle_erosion"},
  {"key": "F4", "plugin_id": "entropy_echo", "action_id": "toggle_freeze"},
  {"key": "F5", "plugin_id": "entropy_echo", "action_id": "restore_dynamics"},
  {"key": "F6", "plugin_id": "entropy_echo", "action_id": "capture_baseline"}
]
```

Transfer **replaces** the destination and creates a manual tape undo checkpoint.
It rejects an empty source or a destination that is armed, recording, or
otherwise cannot be rephased safely. It may snapshot an actively recording
source, but only committed tape is included; an open note is not copied.
Source edits after transfer do not replenish or change the destination.

The copied intervals move by the configured duration modulo source loop
length, including notes crossing the seam. Their durations, pitch, velocity,
and gesture groupings are preserved with fresh destination identities. The
destination adopts the source traversal phase but keeps its own transpose.
Undo restores the previous tape using the existing checkpoint; like ordinary
loop-copy undo, it does not restore the previous phase. Transfer resets decay
counters only after a successful commit. A rejected transfer leaves them alone.

The first natural onset uses exponent zero. Later natural onsets, including
those on a muted channel, advance the interval's exponent. Each note-on scales
the incoming effective velocity by `retention ** exponent`, rounds it, applies
the floor, and clamps to 1–127. Other plugins' earlier velocity transformations
therefore remain part of the calculation. Synthetic seek, reset and resume
articulations do not advance the count.

Freeze holds the current exponent. Switching CV off bypasses decay and pauses
the counters; switching it back on resumes them. Restore dynamics clears the
counters without editing tape. Stop, reset and seek do not clear them.
Editing an interval resets its counter; unaffected intervals retain theirs.
Disabling and re-enabling the whole plugin clears counters because tape edits
are not observed while it is disabled. Loading a profile or session creates a
new plugin instance, so runtime counters are not restored. Existing unified
session saves continue to include plugin settings and actual tape material.

## Gate erosion

When enabled, each completed destination loop traversal earns a budget of
`erosion_rate * currently occupied gate ticks`. Fractional ticks accumulate
exactly, capped at the current occupied duration. A seeded random selection
removes whole intersections of grid cells and surviving notes that fit the
available whole-tick budget. Unused credit carries forward. A zero rate
performs no removal. Notes shorter than a cell can still be removed, and
there is no minimum retained gate duration.

Only actual holes create rests and new onsets; adjacent surviving material
stays continuous, including across the loop seam. Pitch and stored velocity
are preserved. Edited fragments start with fresh decay counters; unaffected
intervals keep theirs. Actual removed ticks and the traversal epoch appear in
feedback. Erosion pauses while the destination is unavailable for editing,
including recording. At most 4,096 occupied cell intersections are inspected
and 256 intersections selected per epoch; exceeding the inspection limit
reports erosion unavailable without changing tape. A catch-up exceeding
1,024 scheduler sub-batches stops transport and reports an error.

Successful transfer captures a retained-material baseline automatically.
For manually recorded material, use **Capture baseline**; an empty tape cannot
be captured. Retained material is surviving gate ticks divided by baseline
gate ticks, not a note count. Other destination edits invalidate this metric
and accumulated erosion credit; capture a new baseline to compare again.
Capturing a baseline resets erosion credit and the traversal epoch.
Successful erosion invalidates that channel's manual undo checkpoint.

Freeze pauses both effects and cancels pending, uncommitted erosion. Turning
erosion off also cancels pending erosion and pauses its budget and epochs;
already committed holes remain. Restore dynamics only clears CV counters,
not holes. Transfer can replenish the destination. Counters, erosion credit,
random-generator state and pending operations are runtime-only.
