# Musical and temporal concepts

Py-SEQ uses two or four circular tapes on a shared transport. Give them
different lengths to let phrases repeat against one another.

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

![A four-beat circular tape with C4 at beats 0–1 and E4 at beats 2–3](assets/circular-tape.svg)

- A **channel** has a tape, playhead, and MIDI output route. A **loop** is one
  traversal of the tape.
- A **note** has a pitch, velocity, onset, and duration. It can cross the tape
  seam. Notes cannot overlap on one channel, but channels can sound together.
- A **rest** is a span of tape not occupied by a note. An undefined loop has
  length zero; a defined empty loop has a length but contains only rest.
- An input **gesture** begins with the first held note and ends when the last
  held note is released. Changes between held notes can produce successive
  notes in the same gesture.
- A **gesture ID** identifies the gesture that produced material. A *contiguous
  gesture* is adjacent material with the same ID; the same ID can also occur
  in disconnected material.

The input voice uses the most recently pressed distinct held pitch. For the
effect of recording modes on this material, see [Recording](recording.md).

## Playheads and origins

- The **playhead** is the current position in a channel's loop. It moves as
  the shared transport runs; each channel's loop length determines when it wraps.
- The **source origin** is position zero of the recorded tape material.
  Recorded notes are addressed relative to it.
- The **phase offset** is a stored position relative to source zero.
- The **phase origin** is that offset position used as a reset target. It can
  differ from the playhead: a non-immediate phase change updates the next
  reset target without moving playback now.
- The **beat origin** is global. Beat-synchronized recording and the beat grid
  use it; a reset establishes a new beat origin.
- A **reference channel** supplies its loop wrap for loop-synchronized
  recording or reset. It is not necessarily the selected channel; a recording
  channel cannot use itself as the reference for a loop-synchronized start or stop.

The [timing guide](timing.md) explains how phase, phase lock, and resets
interact. The [Pygame guide](pygame_gui.md#recording-and-display) describes
their visual markers.
