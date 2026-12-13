# Loop operations

Shape a phrase by changing its extent, copying it to another channel, or
shifting its pitch. These are distinct from [recording](recording.md): resizing
changes tape length, while [phase navigation](timing.md#phase) changes a reset
target without moving the recorded material.

## Loop length

`length` sets an empty channel's initial loop length, using
[beat and loop-length notation](timing.md#beat-and-loop-length-notation) (for example
`length 4`, `length 1/64`, or `length 3+3/16`, which is 3.75 beats).
It requires stopped transport, an empty selected channel, and no active or
pending recording on that channel. It keeps that channel's phase origin and does
not reset musical position or change other channels. Resizing a loop that
contains notes is not supported.

## Extend and trim loop

`extend [=]duration [start|end]` adds empty tape; `trim
[=](duration|Nn|Ng) [start|end] [retain|discard]` removes tape.
The default edge is `end`, and the default rest policy is `retain`. A duration
without `=` is a relative change; with `=`, it is the desired resulting loop
length. `extend 2` appends two beats, `extend 1/8 start` prepends half a beat,
and `extend =8` grows the loop to eight beats. Absolute targets that would need
the opposite operation are rejected with an error.

`trim 2` removes two beats from the end, while `trim =4` shortens the loop to
four beats. Count suffixes select notes (`n`) or gestures (`g`): `trim 2n`
removes the last two notes, `trim =4n` retains the first four, `trim 1g start`
removes the first gesture, and `trim =3g start` retains the last three gestures.
Material-relative trimming resolves a temporal boundary; it does not selectively
delete events. `retain` keeps the adjacent rest. `discard` also removes the rest
between the trim boundary and the nearest surviving material. This is mirrored
for start-edge trims. An absolute note or gesture target greater than the
available material count is rejected rather than adding material.

`trim start`, `trim end`, and `trim both` instead remove all unoccupied space
before the first stored note onset, after the last note end, or at both sequence
boundaries. These content-relative operations preserve note durations, internal
rests, and gesture IDs; `trim both` computes both boundaries from the same
original tape. They do not quantize the resulting length. An empty tape or a
boundary with no unoccupied space is unchanged. If a trim would make the loop
shorter than one of its notes, it is rejected rather than shortening that note.
A note crossing the existing loop end leaves no trailing space for `trim end`;
`trim both` still uses the stored note end and onset to compute its resulting
extent. Boundary detection uses stored tape positions, not the phase offset or
current playhead. During playback, the existing loop-edit reconciliation keeps
a surviving sounding note active and maps the playhead onto the rebased sequence.

Duration/count trimming and extension preserve the time spacing of surviving
material rather than scaling it. Notes cut by a duration/count trim boundary
are shortened; material crossing an extended former loop seam is split while
retaining its gesture identity.
Duration/count trimming and extending are allowed during playback, but not while
that channel is armed or participating in a pending or active recording. The
playhead phase is reconciled against the changed extent, and a duration trim
that reaches zero length empties the loop.

## Copy loop

`copy {1-4}` run on a focused channel overwrites that channel's loop with the
source channel's length and notes. The destination adopts the source's phase
origin and transpose offset, and new gesture IDs are assigned to the copied
notes. It works while transport is running or stopped. Copying is rejected when
the source or destination channel is armed or has a pending or active recording,
and when the source equals the destination. Copying from an empty channel clears
the destination. The copy is not undoable.

If transport is running and the source is in the middle of a note, the
destination stays silent until the next note start in the copied timeline.

## Transposition

Transposition shifts the pitch of live and playback notes on one channel. It is
non-destructive: recordings, loop lengths, and timing are unchanged, and
offsets are session-local (not saved).

Each channel has a signed semitone offset, starting at zero. Notes sent after
a change use the new offset. Notes already sounding keep their pitch until their
note-off. Transposed pitches outside MIDI 0–127 are suppressed, not clamped.

#### Numeric commands

- `+N` / `-N` changes the offset relative to its current value. Any integer is accepted.
- `+0` or `-0` resets the offset to zero.

Examples on a channel at `+0`:

```text
+3      → +3
+3      → +6   (relative, cumulative)
-12     → -6
-0      → +0
```

#### MIDI-assisted selection

1. Press the **`+`** or **`-`** hotkey (keyboard or keypad) for the selected channel. The channel shows `TRANSPOSE +?` or `TRANSPOSE -?`.
2. Play a MIDI note. Only its pitch class (`note % 12`) is used; octave and velocity are ignored.
3. The offset becomes that interval, with the chosen direction, replacing the previous offset. The selection is then complete.

Playing C always sets the offset to zero, in either direction. Selection notes
are consumed: they do not reach playback, recording, or gesture processing.
Their NoteOff is consumed too, and other MIDI messages continue normally.

| Hotkey, then note | Resulting offset |
| --- | --- |
| `+`, then E | +4 |
| `+`, then G | +7 |
| `-`, then D | -2 |
| `-`, then B | -11 |
| `+` or `-`, then C | 0 |

While selection is pending:

- **Esc** cancels without opening the command prompt.
- Changing channels cancels.
- Pressing `+` or `-` again changes the pending direction.
- Playback and recording continue normally.

Hotkeys are the only way to arm selection. Typing `+` or `-` alone at the command
prompt is rejected. Use `+N` or `-N` for numeric changes.

MIDI-assisted selection covers only -11 to +11 semitones. Numeric commands are
not limited to that range.
