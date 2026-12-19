# Recording

Recording is a performance window, not a single note. Choose whether incoming
material layers into the loop, replaces material, changes pitch, or removes
material. The selected mode and the recording window are separate: being armed
does not necessarily mean that capture has started.

Each completed recording window is one per-channel undoable edit, including
overdub, overwrite, pitch replacement, and erasure. `undo` restores the material
from before the entire window; a window with no net musical change preserves
the previous checkpoint. Undo is rejected while that channel is recording.

## Recording lifecycle and synchronization

An armed session may be waiting to start, actively recording, or waiting to
stop. For an undefined channel, the first recording window establishes its
loop length. Time spent waiting for a synchronized start is not included.
Subtractive modes and pitch replace do not define an empty loop.

When no keyboard command is pending, Enter does one of three things:

- From `IDLE`, it arms recording.
- From `WAITING_START`, it cancels the waiting start.
- While recording, it applies the configured manual-stop behavior.

When a keyboard command is pending, Enter commits that command instead.
Escape cancels it before Enter can control recording.

Press C to set start and stop to immediate and turn automatic reset off. A
waiting start becomes active immediately (capture still requires the transport);
a waiting stop is canceled and recording continues until stopped.

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> RECORDING: Enter; immediate start
    IDLE --> WAITING_START: Enter; synchronized start
    WAITING_START --> IDLE: Enter; cancel
    WAITING_START --> RECORDING: start trigger
    RECORDING --> IDLE: Enter; immediate, after, gesture or transport stop
    RECORDING --> boundary_wait: Enter; beat or loop stop
    boundary_wait --> RECORDING: Enter; cancel pending stop
    boundary_wait --> IDLE: beat or loop boundary
    RECORDING --> IDLE: automatic after, gesture or MIDI stop
    RECORDING --> cycle_wait: gesture cycle count reached
    cycle_wait --> IDLE: Enter or next gesture start
```

`boundary_wait` and `cycle_wait` both display as `WAITING_STOP`. Recording
continues while a stop is pending. Enter cancels a beat- or loop-pending stop,
but commits immediately while waiting for the gesture-cycle closing start.
The transport must run for capture to advance, even if the status is
`RECORDING`; synchronized boundaries pause with the stopped transport.

### Changing channels

Changing channels commits the old recording window. If recording is armed,
the request moves to the new channel and applies the configured start condition
again. Changing channels does not arm a disarmed session.

At the switch, a pending stop is canceled and an active punch ends. Overwrite
changes to overdub; other modes remain selected. The switch is rejected if the
new channel would reference itself for a loop-synchronized recording.

### Choosing start and stop conditions

Start and stop modes default to immediate. Configure a reference channel before
using loop-synchronized recording. A recording channel cannot reference
itself for synchronized recording; the reference must have a defined positive
length, but may contain no notes. For loop reset, see [resets](timing.md#resets).

```mermaid
flowchart LR
    Arm["Arm recording"] --> Start{"Start condition"}
    Start -->|"Immediate"| Active["Recording window"]
    Start -->|"Beat or reference loop boundary"| Active
    Start -->|"Incoming gesture start or MIDI Start"| Active
    Active --> Stop{"Stop condition"}
    Stop -->|"Enter: immediate, after, gesture, or transport"| Done["Commit and disarm"]
    Stop -->|"Enter then beat or loop boundary"| Done
    Stop -->|"After duration, gesture end, or MIDI Stop"| Done
    Stop -->|"Gesture cycle: counted end then next start"| Done
```

`start loop` waits for the next reference wrap. `stop loop` waits for the
next reference wrap after Enter; `stop beat` similarly waits for a beat.

- `start beat N` aligns to the next eligible beat boundary from the global beat
  origin, then waits `N` full beats. Partial beats before alignment are excluded.
- `stop beat` stops at the next eligible beat boundary. Numeric counts are not
  accepted with this command.
- `stop after` takes a duration (for example `stop after 4+3/16` or
  `stop after 1/8`). It is converted to exact 960-PPQN ticks and measured from
  the actual recording start tick, without beat alignment. Its timer starts
  only when recording begins, including with a synchronized start.
- While stopped exactly on a not-yet-processed beat boundary, that boundary is
  eligible when transport starts. Beat counts pause with transport.

### Gesture triggers

Gesture starts count incoming `VOICE_START` events. A gesture already in
progress when recording is armed does not count as a start.

Gesture stops count `VOICE_END` events after recording begins, including the
end of a gesture that was already in progress. Start and stop counters are
independent: the gesture that starts recording may also provide the first
counted end. `VOICE_CHANGE` events do not affect either counter.

- `stop gesture 2`: a normal gesture stop disarms recording on its second end.
- `stop gesture 2 cycle` (or `cyc`, `cy`): the second end completes the
  recorded gesture, recording continues through the following silence, and the
  next incoming gesture start commits the tape at its onset. That start is not
  recorded; in modes with live audition it still passes through live MIDI
  articulation.
- Changing the gesture stop or its count during recording starts a fresh count;
  the end of a gesture already in progress counts. Changing unrelated settings,
  or only the cycle option, preserves the current count.
- Enter immediately commits and disarms recording, including while waiting for
  the cycle-closing start.

For example, `start beat 2` aligns to the next eligible beat, then waits two
complete beats. `stop after 1/8` measures half a beat from the actual recording
start:

```text
time →       now        B1         B2         B3       B3 + 1/2 beat
beat grid:   |----------|----------|----------|-------------|
recording:   WAIT_START ---------------------->| RECORDING --| STOP
                                      start at B3            stop
```

Gesture starts and ends are separate triggers. The gesture that starts
recording may also provide the first counted end; a voice change is not counted:

```text
MIDI events:     G1 START ---- VOICE_CHANGE ---- G1 END ---- G2 START
start gesture 1: WAIT_START -> RECORDING
stop gesture 1:                                  COMMIT
stop gesture 1 cycle:                            reached -- silence -- COMMIT
```

With the cycle option, recording continues through the silence after the
counted end; the closing gesture start commits at its onset and is not recorded.

### MIDI transport triggers

Transport start and stop triggers are configured independently. MIDI Start
begins an armed, waiting recording. MIDI Stop commits an active recording.
Enter cancels a waiting start or immediately commits a recording waiting for
MIDI Stop. These messages do not start or stop playback, and MIDI Continue and
Clock do not control recording or timing. Recording requires the internal
playback transport to be running.

## Recording modes

The default mode is overdub. Incoming notes replace only the portions of
existing notes they overlap; rests between incoming notes leave existing tape
material untouched. Overwrite also erases material traversed during input
silence throughout the recording window. Neither mode creates polyphony on a
single tape.

```mermaid
flowchart TD
    Modes["Recording modes"] --> Live["Live musical input"]
    Modes --> Control["Silent control input"]
    Live --> Overdub["Overdub"]
    Live --> Overwrite["Overwrite"]
    Live --> Pitch["Pitch replace"]
    Control --> Note["Erase note"]
    Control --> Gesture["Erase gesture"]
    Control --> Punch["Punch"]
```

### Pitch replace

Pitch replace changes the pitch of existing notes that intersect live input.
Their timing, velocity, and gesture identity stay unchanged. It does not create
notes or define an empty loop, but live input still sounds over silence.

A held live note replaces every note it intersects. If several live pitches
occur within a recorded note's half-open boundaries, the last one wins. If
live input ends inside a replaced note, its sound continues to the recorded
end. A voice change at or after that end does not change the note.

Backslash cycles through pitch replace, punch (free-form erase), erase note,
erase gesture, and overdub. Shift-backslash switches directly to overdub.
Configured recording start and stop settings also apply to pitch replace.

Overwrite and pitch replace are mutually exclusive: enabling either switches
off the other. Pressing its key again while armed returns to overdub without
disarming. The selected mode remains selected when recording is disarmed; its
key re-arms recording in that mode. The channel's mode label is shown only
while recording is armed.

These modes differ in what happens to existing notes inside the incoming
gesture's time window:

```text
time →       0          1          2          3
Existing:    |--- C4 ---|          |--- E4 ---|
Live G4:          |----------------------|

Overdub:       Replace overlapping portions only while live G4 is held.
Overwrite:     Replace tape material across the recording window, including silence.
Pitch replace: Keep note timing; change intersected notes to the live pitch.
```

## Subtractive recording

`record erase note`, `record erase gesture`, and `record punch` select mutually
exclusive recording modes and arm recording. The usual start and stop settings
apply; an armed session may contain any number of erasures. Use `record overdub`
to return to overdubbing. The selected mode remains selected when disarmed.
MIDI notes are intercepted as silent control input only while subtractive
recording is active. While recording is waiting to start or is disarmed, input
notes pass through to the output normally. An undefined loop is left unchanged.

In note or gesture erase mode, each nonzero-velocity `note_on` deletes the note
or contiguous same-gesture material under the playhead. Pitch and velocity do
not select the target; a trigger in a rest does nothing. Repeated note-ons
trigger independently, while note-offs and zero-velocity note-ons do not erase.

### Punch

The first held input note starts erasing at the playhead. The last corresponding
note-off ends the punch. Repeated note-ons of the same pitch each need a
corresponding note-off. Stopping recording also closes an active punch.

The erased interval can cross a loop boundary or span multiple loops. The
sounding note stops at punch-in; a surviving suffix sounds at punch-out.
Loop length and material outside the erased region are preserved.

When a contiguous gesture is split, its leading fragment keeps the original ID
and trailing fragments receive new IDs. If a gesture fills the entire circular
loop, one hole leaves one connected fragment around the origin; that fragment
keeps its ID.

![A punch removes part of a gesture, leaving two independently identified fragments](assets/punch-before-after.svg)

The illustration is generated from tape snapshots before and after a punch.
Dashed lines mark the input gate; colors and `G` labels distinguish gesture IDs.

## Gesture coalescing

Coalescing is off by default. It applies to all channels and stays set when
you change channels. When enabled, it affects gesture IDs during overdub:

- An incoming gesture can adopt the ID of an overlapped interval if part of
  that interval survives.
- If the incoming gesture starts in empty space and crosses an interval's
  beginning, the surviving trailing fragment instead adopts the incoming ID.
- A fully covered interval does not supply an ID.

The status bar shows a red `COALESCE` label while the setting is on. The label
also appears in overwrite and pitch replace modes, where coalescing has no effect.

Turning coalescing off affects subsequent overdubs; it does not undo earlier
gesture ID changes. Changing the setting during a held overdub closes the current
recorded segment and starts another. For the detailed ID assignment rules, see
the [recording pipeline](recording_pipeline_api.md#recording-and-circular-edits).

The examples below show gesture IDs, not individual note pitches. `A` and `C`
are existing IDs, `B` is the incoming ID, and `.` is empty loop space. Each
three-row example shares one timeline:

```text
Contained
Existing:   ..AAAAAAAA..
Incoming:   ....BBB.....
Result:     ..AAAAAAAA..

Crosses the beginning of an existing gesture
Existing:   .....AAAAAA.
Incoming:   ..BBBBBB....
Result:     ..BBBBBBBBB.

Crosses the end of an existing gesture
Existing:   ..AAAAAA....
Incoming:   .....BBBBBB.
Result:     ..AAAAAAAAA.

Completely covers an existing gesture
Existing:   ....AAAA....
Incoming:   ..BBBBBBBB..
Result:     ..BBBBBBBB..

Bridges two existing gestures
Existing:   .AAAA..CCCC.
Incoming:   ...BBBBBB...
Result:     .AAAAAAAAAA.

No overlap
Existing:   .AAAA.......
Incoming:   .......BBB..
Result:     .AAAA..BBB..
```
