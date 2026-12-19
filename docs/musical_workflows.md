# Musical workflows

Combine these operations to develop a performance. They are suggestions, not
automatic arrangements.

```mermaid
flowchart LR
    Capture["Capture a motif"] --> Copy["Copy to another channel"]
    Copy --> Vary["Replace pitch or transpose"]
    Vary --> Sculpt["Erase or punch rests"]
    Sculpt --> Rephase["Adjust phase and reset"]
```

## Capture and develop a motif

1. Record a short gesture into an undefined loop, then stop recording to
   establish its length.
2. Add material with overdub. Optionally enable coalescing first to influence
   how the incoming gesture joins surviving material.
3. To create a related phrase, stop recording, select another channel, and copy
   from the original.

Copying overwrites the destination. Neither channel can have active or pending
recording.

Use pitch replace to retain the copied rhythm while performing different notes,
or transpose the channel for a non-destructive pitch shift. See
[recording modes](recording.md#recording-modes) and
[copy and transposition](loop_operations.md#copy-loop).

## Sculpt rhythm with silence

On an existing loop, use note erase to remove a note, gesture erase to remove
a contiguous gesture, or punch to carve out a span of time. These operations
preserve the loop length; a note or gesture erase trigger in a rest does nothing.

For example, punch the middle of a sustained note to create two attacks
separated by silence. The surviving suffix sounds at punch-out. See
[subtractive recording](recording.md#subtractive-recording).

## Expand, contract, and rephrase

Extend a loop at its end to introduce empty space, then trim it when the
phrase should become shorter. Material-count trims provide note- or
gesture-relative boundaries; they are temporal trims, not selective deletion.
Stop recording on the affected channel before resizing. See
[extend and trim](loop_operations.md#extend-and-trim-loop).

For non-destructive rephrasing, set a phase offset by duration or by a note,
gesture, or rest onset. By default the sound continues until the next reset;
choose `immediate` when the playhead should move now. See
[phase](timing.md#phase).

## Polymeter and coordinated change

Different loop lengths let phrases fall out of alignment and meet again.
For example, aligned three- and four-beat loops meet at beat 12.
For a gradual shift, trim one of two aligned four-beat loops by `1/64`:
its wraps move 1/16 beat earlier per cycle. Both examples assume no resets
or further edits.

![Four- and three-beat loops realign at beat 12; a separate example shows gradual drift](assets/polymeter-drift.svg)

Use phase lock to keep one channel's playhead through a reset while the others
return to their stored origins. A hard reset clears only unlocked offsets.
See [resets](timing.md#resets).

Between recording passes, use a timed tempo transition to change the pace of
the arrangement without changing recorded note offsets or loop lengths.
Transitions pause during active recording. See [tempo](timing.md#tempo).
