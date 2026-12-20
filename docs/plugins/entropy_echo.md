# Entropy Echo

Entropy Echo offers three independent ways to work with a destination channel:

- **Echo:** copy a phrase from another channel, shifted in time.
- **CV decay:** make its played note velocities fade over repetitions.
- **Gate erosion:** remove pieces of notes to create rests and rhythms.

You can use decay or erosion on material recorded directly into the destination;
a transfer is not required. The source remains untouched.

## Get started

1. Open command entry with Escape and run `plugin add entropy_echo`.
2. Record a phrase on Channel 1 and close command entry.
3. Press **F1** to replace Channel 2 with a delayed copy. Start playback if
   it is stopped.
4. Listen as the copied notes fade. Try **F3** to enable gate erosion and
   **F4** to freeze an interesting result.
5. Save a profile or session to keep the plugin settings and bindings. See
   [plugins](../plugins.md) and [profiles and sessions](../session_persistence.md).

By default, Channel 1 is the source and Channel 2 the destination; CV decay
is on and erosion is off. Adding the plugin installs these settings and the
bindings below, replacing any currently loaded plugin and its bindings.
Re-adding it restores the defaults. Saved profiles or sessions retain their own
settings and bindings.

## Performance controls

| Default key | Action | What it does |
| --- | --- | --- |
| F1 | Replace echo | Replace the destination with a fresh delayed copy |
| F2 | CV | Enable or bypass velocity decay |
| F3 | Erosion | Enable or suspend gate removal |
| F4 | Freeze | Pause decay and erosion at their current state |
| F5 | Restore | Reset decay counters, restoring original dynamics |
| F6 | Capture baseline | Set the current gate material as the reference for the retained-material meter |

Keys work outside command entry. You can edit bindings in a saved profile or
session; see the [plugin guide](../plugins.md). Freeze does not restore lost
gates. Restore affects dynamics only.

## Echo: a delayed copy

![Source phrase and delayed copy wrapping around the loop](../assets/entropy-echo-transfer.svg)

Transfer takes a snapshot, not a continuous audio delay. The default `1/8`
delay moves each note forward by an eighth note, wrapping at the loop end.
The destination takes the source loop length and playback phase, but keeps its
own transpose. Pitch, stored velocity and note duration are preserved.

**Transfer replaces the destination**, rather than mixing with it. Later
source edits do not change the copy; transfer again to refresh it. The source
must contain committed notes, and the destination must not be armed or
recording. If the source is recording, an open note is not included.
Transfer makes a manual undo checkpoint, but successful erosion later
invalidates the destination's manual undo checkpoint.

## Decay: fading velocity/CV

Each natural repetition reduces a note's effective MIDI velocity by the
retention factor. The first onset uses its original velocity; at the default
85% retention, a note starting at 100 evolves approximately as shown:

![Velocity decreasing from 100 at 85 percent retention](../assets/entropy-echo-decay.svg)

Lower retention fades faster. Velocity can control loudness, or, through a
MIDI-to-CV converter, filter cutoff, FM amount, sample position or effect
modulation. The stored velocity is not changed. **F2** bypasses decay and
pauses its counters; turning it back on resumes them. **F5** resets them.
Other active velocity transformations can still affect the result.
Stop, reset and seek do not restore dynamics.

## Erosion: rhythmic fragments

![A sustained gate progressively broken into fragments](../assets/entropy-echo-erosion.svg)

Erosion removes sections of the destination's recorded gates, creating rests
without adding pitches. At each completed destination loop, the default rate
of `0.12` earns removal credit equal to 12% of the currently sounding
duration. Credit carries over until a selected fragment fits, so some passes
may not change and others may remove several fragments. The default `1/16`
subdivision defines the selection grid: coarser grids generally make larger
changes, finer grids allow smaller holes. The illustration is one possible
result, not a preset or a predicted random sequence.

Unlike decay, erosion **changes the tape**. Turning it off or freezing stops
further removal but does not restore holes. Preserve material in the source or
in a session save. Erosion pauses while the destination is unavailable for
editing, including recording.

## The retained-material baseline

The baseline measures sounding gate duration, not loop length, note count or
velocity. Suppose a four-beat loop has three beats of gates and one beat of
silence. Capturing it sets those three beats to 100%; if erosion leaves
1.5 beats of gates, the meter reads 50%. The loop remains four beats long.

![Gate material and recaptured baseline](../assets/entropy-echo-baseline.svg)

A successful transfer captures a baseline automatically. For material recorded
directly into the destination, press **F6** before erosion. Capturing again
sets the remaining material to 100%; it does not restore notes, reset decay,
or create an undo checkpoint. It does reset accumulated erosion credit and the
erosion epoch, which can affect when the next removal occurs. An empty
destination cannot be captured. Other destination edits invalidate the meter;
capture again to establish a new reference.

## Musical starting points

These are suggestions, not built-in presets. Change settings by editing a saved
profile or session and loading it while stopped.

- **Fading echo:** record a melody on Channel 1, transfer to Channel 2, and
  route it to a different voice. Use delay `1/8`, retention `0.85`, CV on,
  erosion off.
- **Disintegrating drone:** record a sustained note directly on Channel 2,
  capture a baseline, and enable erosion. Use rate `0.12`, subdivision
  `1/16`, CV off. Freeze a pattern you like.
- **Ghost melody:** transfer a phrase and combine CV decay and erosion. Try
  delay `3/16`, retention `0.92`, rate `0.08`, subdivision `1/16`; route
  velocity CV to cutoff or timbre.
- **Generative rhythm:** use Channel 2 gates to trigger percussion or
  envelopes. Start with long gates, rate `0.05`, subdivision `1/32`, CV
  off and erosion on; freeze the result.

## Configuration reference

Channel indices are zero-based, must differ, and must be available in the
current session. Durations use Py-SEQ's musical-length syntax.

| Setting | Default | Purpose |
| --- | --- | --- |
| `source_channel` | `0` | Channel to copy from |
| `destination_channel` | `1` | Channel to transform |
| `retention` | `0.85` | Velocity retained per repetition, from 0 to 1 |
| `velocity_floor` | `1` | Minimum output velocity, from 1 to 127 |
| `delay` | `"1/8"` | Transfer offset |
| `erosion_rate` | `0.12` | Fraction of occupied gate earned as removal credit per loop, from 0 to 1 |
| `subdivision` | `"1/16"` | Erosion selection grid |
| `random_seed` | `null` | Optional integer for repeatable random selection |
| `cv_enabled` | `true` | Enable decay |
| `erosion_enabled` | `false` | Enable erosion |
| `frozen` | `false` | Pause evolution |

Session saves preserve actual tape material, plugin settings and bindings;
runtime decay counters, baseline, erosion credit and random state are not
resumed on load. See the [technical reference](entropy_echo_technical.md) for
the precise scheduling, editing and recovery rules.
