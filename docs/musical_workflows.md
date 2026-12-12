# Musical workflows

These are examples of how to combine existing operations, not additional
features or automatic arrangements. Use any MIDI input and output.

```mermaid
flowchart LR
    Capture["Capture a motif"] --> Copy["Copy to another channel"]
    Copy --> Vary["Replace pitch or transpose"]
    Vary --> Sculpt["Erase or punch rests"]
    Sculpt --> Rephase["Adjust phase and reset"]
```

## Capture and develop a motif

Record a short gesture into an undefined loop, then stop recording to establish
its length. Add material with overdub, or enable coalescing before overdubbing
to influence how the incoming gesture joins surviving material. To create a
related phrase, stop recording, select another channel, and copy from the
original. Copying is destructive to the destination and requires both channels
to be free of active or pending recording.

Use pitch replace to retain the copied rhythm while performing different notes,
or transpose the channel for a non-destructive pitch shift. See
[recording modes](recording.md#recording-modes) and
[copy and transposition](loop_operations.md#copy-loop).

## Sculpt rhythm with silence

On an existing loop, arm note erase and trigger at a note to remove it; gesture
erase removes the contiguous gesture under the playhead. Punch instead holds a
gate over the time to remove, making rests that can cut through notes and
gestures. These operations preserve the loop length. Work in a rest with an
erase trigger and nothing is removed.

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

![Three-beat and four-beat loops aligned on a common twelve-beat timeline](assets/diagrams/parallel_loops.png)

Give two channels different loop lengths and let them repeat against the shared
transport. Their boundaries diverge and later meet according to those lengths.
Set phase offsets, lock a channel to keep its playhead through a reset, and reset
the others to their stored phase origins. A hard reset clears only unlocked
offsets. See [resets](timing.md#resets).

Between recording passes, use a timed tempo transition to change the pace of
the arrangement without changing recorded note offsets or loop lengths.
Transitions pause during active recording. See [tempo](timing.md#tempo).
