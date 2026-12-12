# Musical and temporal concepts

Py-SEQ treats a performance as four independent circular tapes sharing a
transport. You can record a phrase, listen to it repeat, and develop it without
requiring the other loops to have the same length.

```mermaid
flowchart LR
    Input["MIDI input"] --> Focus["Selected channel"]
    Focus --> Tape["Circular tape"]
    Tape --> Playhead["Channel playhead"]
    Playhead --> Output["MIDI output route"]
    Transport["Shared transport and tempo"] --> Playhead
    Beat["Global beat origin"] --> Transport
    Reference["Optional reference channel"] --> Sync["Loop-synchronized events"]
    Tape --> Sync
```

## Tape, loops, and material

- A **channel** has a tape, a playhead, and a MIDI output route. A **loop** is
  the repeated traversal of that tape. The four loops can have different lengths.
- A **note** is one monophonic interval with a pitch, velocity, onset, and
  duration. An interval can cross the tape seam. A channel cannot store
  overlapping notes, though different channels can sound together.
- A **rest** is a span of tape not occupied by a note. An undefined loop has
  length zero; a defined empty loop has a length but contains only rest.
- An input **gesture** begins with the first held note and ends when the last
  held note is released. Held-note changes can produce successive notes in the
  same gesture. Stored gesture IDs represent this provenance; a *contiguous
  gesture* is adjacent material with the same ID. The same ID can also occur
  in disconnected material.

The input voice uses the most recently pressed distinct held pitch. For the
effect of recording modes on this material, see [Recording](recording.md).

![Tape showing notes, gestures, rest, beat grid and distinct origin and playhead markers](assets/diagrams/tape_anatomy.png)

## Playheads and origins

- The **playhead** is the current position in a channel's loop. It moves as
  the shared transport runs; each channel's loop length determines when it wraps.
- The **source origin** is position zero of the recorded tape material.
  Recorded notes are addressed relative to it.
- The **phase offset** is a stored position relative to source zero. The
  **phase origin** is that offset position used as the reset target. It can
  differ from the current playhead position: a non-immediate phase change
  changes the next reset target without moving playback now.
- The **beat origin** is global. Beat-synchronized recording and the beat grid
  use it; a reset establishes a new beat origin.
- A **reference channel** supplies its loop wrap for loop-synchronized
  recording or reset. It is not necessarily the selected channel; a recording
  channel cannot use itself as the reference for a loop-synchronized start or stop.

The [timing guide](timing.md) explains how phase, phase lock, and resets
interact. The [Pygame guide](pygame_gui.md#recording-and-display) describes
their visual markers.
