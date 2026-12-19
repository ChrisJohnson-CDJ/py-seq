# Loop operations

Add space, shorten a phrase, copy it, or shift its pitch. Unlike resizing,
[phase navigation](timing.md#phase) changes the reset target without moving notes.

## Loop length

`length` sets an empty channel's loop length, for example `length 4` or
`length 1/64`. Stop transport first; the selected channel cannot be armed or
have a pending or active recording. The command preserves its phase origin
and leaves other channels and musical position unchanged. To resize a loop
containing notes, use `trim` or `extend` instead. See
[duration notation](timing.md#beat-and-loop-length-notation).

## Extend and trim loop

`extend [=]duration [start|end]` adds empty tape. `trim
[=](duration|Nn|Ng) [start|end] [retain|discard]` removes tape.
Both default to the `end` edge. Trim defaults to the `retain` rest policy.

A duration without `=` is a relative change; with `=`, it is the desired
resulting length:

- `extend 2` appends two beats.
- `extend 1/8 start` prepends half a beat.
- `extend =8` grows the loop to eight beats.
- `trim 2` removes two beats from the end.
- `trim =4` shortens the loop to four beats.

An absolute target is rejected if it would require the opposite operation.

Here, trimming removes a beat of rest; extending gives the phrase room to breathe.

![A four-beat tape trimmed to three beats or extended to six](assets/trim-extend.svg)

### Trim by note or gesture count

The `n` and `g` suffixes count notes and gestures:

- `trim 2n` removes the last two notes; `trim =4n` retains the first four.
- `trim 1g start` removes the first gesture; `trim =3g start` retains the last
  three gestures.

These counts select a time boundary; they do not selectively delete events.
`retain` keeps the adjacent rest, while `discard` also removes the rest between
the boundary and the nearest surviving material. Start-edge trims mirror this
behavior. An absolute count greater than the available material is rejected.

The first example compares rest policies; the second contrasts removing a
single note with removing a two-note gesture.

![Note-count rest policies and a comparison with trimming a two-note gesture](assets/trim-count.svg)

### Trim empty space

`trim start`, `trim end`, and `trim both` instead remove all unoccupied space
before the first stored note onset, after the last note end, or at both sequence
boundaries. They preserve note durations, internal rests, and gesture IDs.
`trim both` computes both boundaries from the same original tape. The resulting
length is not quantized.

Trimming the start moves the remaining notes to a new tape origin:

![The same tape after trim start, trim end, and trim both](assets/trim-empty-space.svg)

An empty tape or a boundary with no unoccupied space is unchanged. A trim is
rejected if it would make the loop shorter than one of its notes.
A note crossing the existing loop end leaves no trailing space for `trim end`;
`trim both` still uses the stored note end and onset to compute its resulting
extent. Boundary detection uses stored tape positions, not the phase offset or
current playhead. During playback, the existing loop-edit reconciliation keeps
a surviving sounding note active and maps the playhead onto the rebased sequence.

### Effects and restrictions

Duration/count trimming and extension preserve the time spacing of surviving
material rather than scaling it. Notes cut by a duration/count trim boundary
are shortened; material crossing an extended former loop seam is split while
retaining its gesture identity.
Duration/count trimming and extending are allowed during playback, but not while
that channel is armed or participating in a pending or active recording. The
playhead phase is reconciled against the changed extent, and a duration trim
that reaches zero length empties the loop.

## Copy loop

Select channel B and enter `copy 1` to copy channel A into B.
**This replaces B's tape, phase and transpose settings.** Undo restores the
previous tape, but not the previous phase or transpose settings.

`copy {1-4}` copies the source's length, notes, phase origin and transpose to
the selected destination; copied notes receive new gesture IDs. It works while
transport is running or stopped, but neither channel can be armed or involved
in pending or active recording. Source and destination must differ. Copying an
empty channel clears the destination.

If transport is running and the source is in the middle of a note, the
destination stays silent until the next note start in the copied timeline.

## Transposition

Transposition shifts the pitch of live and playback notes on one channel. It is
non-destructive: recordings, loop lengths, and timing are unchanged. Session
saves include transposition offsets; profile loads preserve compatible offsets.

Each channel has a signed semitone offset, starting at zero. Notes sent after
a change use the new offset. Notes already sounding keep their pitch until their
note-off. Transposed pitches outside MIDI 0–127 are suppressed, not clamped.

### Numeric commands

- `+N` / `-N` changes the offset relative to its current value. Any integer is accepted.
- `+0` or `-0` resets the offset to zero.

Examples on a channel at `+0`:

```text
+3      → +3
+3      → +6   (relative, cumulative)
-12     → -6
-0      → +0
```

### MIDI-assisted selection

1. Outside command entry, press **N**. The selected channel shows `TRANSPOSE +?`.
2. Play a MIDI note. Only its pitch class (`note % 12`) is used; octave and velocity are ignored.
3. The offset becomes that positive interval, replacing the previous offset.

Playing C sets the offset to zero. The selection note and its release are
consumed rather than played or recorded; other MIDI messages continue normally.

| Press N, then play | Resulting offset |
| --- | --- |
| E | +4 |
| G | +7 |
| C | 0 |

While selection is pending:

- **Esc** cancels without opening the command prompt.
- Changing channels cancels.
- Playback and recording continue normally.

Typing `+` or `-` alone at the command prompt is rejected. Despite the
resulting prompt mentioning `+` and `-` keys, the current performance keyboard
maps **N** to positive MIDI-assisted selection. For negative offsets, enter a
numeric command such as `-2`. Numeric commands are not limited to 11 semitones.
