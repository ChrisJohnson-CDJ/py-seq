# Pygame interface

The Pygame interface shows four MIDI loop lanes on a shared transport. The
session and host worker own timing and recording state; the GUI submits
commands and renders snapshots. The display is not the playback clock, and
GUI redraws do not control transport or recording.

## Keys

| Key | Action |
| --- | --- |
| Space | Start or stop the transport |
| Tab | Select the next channel not excluded by `skip` |
| Page Down | Select the next channel not excluded by `skip` |
| Page Up | Select the previous channel not excluded by `skip` |
| Enter | Arm recording, cancel a waiting start, stop recording, or cancel a pending stop |
| Backspace | Toggle overwrite for the selected channel; enabling overwrite also arms recording |
| `\` | Toggle pitch replace mode; enabling it also arms recording |
| Delete | Clear the selected channel's tape and immediately stop any sounding playback note |
| D | Toggle loop-length display between beats and seconds |
| M | Toggle mute for the selected channel; any sounding note is stopped immediately, while recording and playback continue silently |
| R | Reset the global beat origin and unlocked playheads to their stored phase origins |
| P | Toggle phase lock for the selected channel; locked channels keep their playhead across resets |
| `+` / `-` (including keypad) | Arm positive or negative MIDI transposition for the selected channel (see [Transposition](#transposition)) |
| Esc | Open command entry; clear a command or exit on an empty prompt; cancel a pending transposition |
| Close window | Shut down the host and release MIDI resources |

Changing channels exits overwrite mode and cancels a pending transposition. Pitch
replace mode is preserved. A recording that is armed remains armed on the newly
selected channel.

The GUI does not predict host state. Toggle keys (Space, Tab, Enter, Backspace,
backslash, and M) are resolved by the host when the request is applied, so repeated presses
within one frame take effect in order. Keys that target the displayed channel
(Delete, and channel-targeted command-entry commands) carry that channel's id. If
Tab changes the channel before such a request is applied, the host rejects it
with "selected channel changed before command was applied" rather than
retargeting it. Mute is tracked per channel. Muting immediately sends a note-off
for any sounding note on that channel. Playback and recording continue while
muted, but the channel sends no output. Pressing M toggles only the selected
channel, so after `mute all` pressing M unmutes that channel and leaves the
others muted.

The `skip` command affects Tab and Page Up/Down navigation. Skipping the
selected channel does not immediately change the selection. If every channel is
skipped, navigation leaves the selection unchanged. Skip settings last for the
application session. Skipped channels display a red `SKIPPED` label on their
channel bar, alongside `MUTED` when applicable.

## Commands

Press **Esc**, type a command, and press **Enter**. Enter `q` or `quit` to shut
down from the keyboard; `q` alone outside command entry does nothing.
After Enter, command entry stays open with an empty prompt for the next command.
Esc clears a nonempty prompt; press Esc on an empty prompt to leave command entry.

Examples:

```text
bpm 120
start beat 4
stop after 4
+3
```

### Editing and history

While entering a command, **Up** and **Down** browse commands successfully
applied during the current application session. The history keeps the 50 most
recent commands, skips consecutive duplicates, and restores the current draft
when you move past the newest entry. Recalled commands can be edited without
changing saved entries. Rejected commands are not added, and history is cleared
when the application restarts.

In command entry, **Backspace** removes the last whitespace-delimited token and
any trailing spaces, leaving the preceding separator in place for replacement.
This also applies to recalled commands and words in MIDI device names or labels.

### Completion

**Tab** previews matching keywords for the current command position; repeated
presses cycle through matches. After a command word, Tab also suggests keywords
for an empty token (for example, `midi `). It does nothing at an empty prompt.
**Right Arrow** accepts the preview and adds a space; **Left Arrow** cancels it
without changing the typed text. Enter accepts and submits a preview that forms
a complete command; otherwise it submits the typed text. Any other key accepts
the preview with a trailing space, then applies that key normally. For example,
`mi`, Tab, `l`, Tab, Right Arrow produces `midi label `. Cancel the preview to
keep the typed text unchanged.

### Keyword prefixes

Keywords accept unique prefixes in their grammar context. Exact keywords take
precedence. An ambiguous prefix lists its matches, and an unknown prefix lists
the valid choices for that position.

- `sta ges 6` means `start gesture 6`.
- `sto ges 5 cyc` means `stop gesture 5 cycle`.
- `st` is ambiguous between `start` and `stop`.
- `t` is ambiguous between `trim`, `tempo`, `transport`, and `tune`; use `tri`,
  `te`, `tra`, or `tu`.

Prefixes apply only to keywords, not to counts, musical lengths, channel
numbers, or MIDI device names.

### Command reference

| Command | Action |
| --- | --- |
| `q` or `quit` | Shut down the host and release MIDI resources |
| `length {beats\|m/n\|beats+m/n\|beats-m/n}` | Set the selected empty channel's loop length |
| `extend [=]duration [start\|end]` | Add empty tape at the selected edge |
| `trim [=](duration\|Nn\|Ng) [start\|end] [retain\|discard]` | Shorten the selected loop or retain a material count |
| `copy {1-4}` | Copy another channel's loop, phase and transpose to the selected channel |
| `forward duration\|Nn\|Ng\|Nr [immediate]` | Advance the selected channel's phase origin |
| `rewind duration\|Nn\|Ng\|Nr [immediate]` | Move the selected channel's phase origin backward |
| `position duration\|Nn\|Ng\|Nr [immediate]` | Set the selected channel's phase origin relative to the source origin |
| `bpm {value} [seconds]` or `tempo {value} [seconds]` | Set tempo immediately or transition over the given seconds |
| `record erase note` | Select note erasure and arm recording |
| `record erase gesture` | Select contiguous-gesture erasure and arm recording |
| `record punch` | Select time-relative erasure and arm recording |
| `record overdub` | Select overdub without changing the armed state |
| `start immediate` | Begin recording as soon as armed |
| `start beat` | Begin at the next eligible beat boundary from the current origin |
| `start beat N` | Align to the next eligible beat, then wait `N` complete beats |
| `start gesture [N]` | Begin on the next or `N`th incoming gesture start |
| `start loop` | Begin at the next wrap of the reference channel |
| `start transport` | Begin on an incoming MIDI Start message |
| `stop immediate` | Stop recording when Enter is pressed |
| `stop beat` | Stop at the next eligible beat boundary from the current origin |
| `stop after {beats\|m/n\|beats+m/n\|beats-m/n}` | Stop after this duration from recording start |
| `stop gesture [N]` | Automatically stop after the next or `N`th incoming gesture ends |
| `stop gesture [N] cycle` (also `cyc` or `cy`) | Record through the `N`th gesture end, then stop at the next incoming gesture start |
| `stop loop` | Stop at the next wrap of the reference channel |
| `stop transport` | Automatically stop on an incoming MIDI Stop message |
| `reference` | Use the selected channel as the reference for loop-synchronized start/stop |
| `reset` | Reset unlocked playheads to their stored phase origins |
| `reset hard` | Clear unlocked phase offsets and reset their playheads to source zero |
| `reset off` | Disable automatic resets without changing position |
| `reset beat [length]` | Reset at interval multiples from the current beat origin (default: 1 beat) |
| `reset loop` | Reset at each future wrap of the reference channel |
| `reset transport` | Reset on each incoming MIDI Start message |
| `transport off\|on\|auto` | Set outgoing MIDI transport behavior |
| `clock off\|on\|auto` | Set outgoing MIDI Clock behavior |
| `midi in {channel} {device}` | Configure the MIDI input device and MIDI channel |
| `midi out {channel} {device}` | Configure the selected loop's output device and MIDI channel |
| `midi label {text}` | Set the selected loop's display label (up to 8 characters) |
| `midi label clear` | Clear the selected loop's display label |
| `mute all` | Mute all channels; output is suppressed but recording and playback continue internally |
| `mute off` | Unmute all channels |
| `coalesce` | Enable gesture coalescing for overdubs (see [Gesture coalescing](#gesture-coalescing)) |
| `coalesce off` | Disable gesture coalescing for subsequent overdubs |
| `skip` | Exclude the selected channel from Tab and Page Up/Down navigation; repeating the command has no further effect |
| `skip none` | Include all channels in Tab and Page Up/Down navigation again |
| `scale vertical fixed\|auto` | Set vertical note scaling for all loop displays |
| `tune C0` through `tune C4` | Hold a tuning note on all configured MIDI outputs |
| `+N` | Transpose the selected channel up by N semitones (relative to its current offset) |
| `-N` | Transpose the selected channel down by N semitones (relative to its current offset) |
| `+0` or `-0` | Reset the selected channel's transposition to zero |

## Command details

### Tuning

Type `tune C0` through `tune C4` to sound the note immediately on every active
MIDI output and channel. Shared device-and-channel routes receive one note. Tab
after `tune` starts at C0 and cycles through C4,
wrapping to C0. Each change releases the previous note before sounding the next.
Enter or Esc closes the note and clears the prompt. Editing away from a valid
tuning note also releases it. While a tuning note is sounding, normal note output
on the configured MIDI routes is suppressed; playback and recording continue.

### MIDI devices and configuration

MIDI command channels are numbered 1–16 and are independent of loop selection.
Device names are exact Mido names and may contain spaces. Command keywords
accept unique prefixes; device names and label text are literal. In command
entry, after `midi in 1` or `midi out 3`, Tab previews discovered input or
output devices respectively, cycling through the names. Enter applies the
previewed device; Left Arrow cancels the preview and Esc cancels the prompt. If
no devices are available, the entry is unchanged and an error is displayed.
Outside command entry, Tab still selects the next loop.

MIDI configuration is saved automatically to
`$XDG_CONFIG_HOME/py-seq/midi.json`, or `~/.config/py-seq/midi.json` when
`XDG_CONFIG_HOME` is unset or not absolute. At startup, explicit MIDI
command-line options override only their corresponding saved settings; other
settings are restored. With no saved setting, the default is unassigned,
channel 1, and no label. The existing `--midi-in` and `--midi-out` options
still use current zero-based device indexes, and `--midi-out` still uses a
zero-based MIDI channel. Resolved device names, not indexes, are saved.
An index that cannot be resolved is reported and leaves that saved assignment
unchanged.

Configured devices and active connections are separate: an unavailable device
is reported and remains configured, but its runtime route is disconnected.
Its name and channel are retained for a future startup; no device is substituted
or automatically reconnected. Input note messages are accepted on the
configured MIDI channel; MIDI clock and transport messages remain channel
independent. Changing a route does not reset transport, recording, or tapes.
Labels are descriptive and appear alongside the A–D loop identities.

### Gesture coalescing

Coalescing is off by default and applies to all channels; changing the selected
channel does not reset it. When enabled, an overdub can adopt the gesture ID of
an overlapped interval if some of that interval survives the edit. If the
incoming gesture starts in empty space and crosses an interval's beginning,
the surviving trailing fragment instead adopts the incoming ID. Fully covered
intervals do not supply an ID. The status bar shows a red `COALESCE` label while
the setting is on, including in overwrite and pitch replace modes, where it has
no effect.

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

### Recording start and stop

Pitch replace changes only the pitch of existing notes intersected by live input;
their timing, velocity and gesture identity are unchanged. It does not create
notes or define an empty loop. Live input still sounds over silence. A held live
note replaces every note it intersects, and the last live pitch within each
recorded note's half-open boundaries wins. If live input ends inside a replaced
note, its sound continues until the recorded note ends. A voice change at or
after the recorded end does not alter that note. Press backslash again to return
to overdub; Backspace switches to overwrite. Recording start and stop settings
also apply to pitch replace.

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

Overdub:       Keep existing notes; add the live G4 note.
Overwrite:     Replace tape material in the live window, including silence.
Pitch replace: Keep note timing; change intersected notes to the live pitch.
```

### Subtractive recording

`record erase note`, `record erase gesture`, and `record punch` select mutually
exclusive recording modes and arm recording. The usual start and stop settings
apply; an armed session may contain any number of erasures. Use `record overdub`
to return to overdubbing. The selected mode remains selected when disarmed.
MIDI notes are silent control input while a subtractive mode is selected, even
when recording is waiting or disarmed. An undefined loop is left unchanged.

In note or gesture erase mode, each nonzero-velocity `note_on` deletes the note
or contiguous same-gesture material under the playhead. Pitch and velocity do
not select the target; a trigger in a rest does nothing. Repeated note-ons
trigger independently, while note-offs and zero-velocity note-ons do not erase.

In punch mode, the first held input note starts erasing at the playhead; the
last corresponding note-off ends the punch. Repeated note-ons of the same
pitch each require a corresponding note-off. The erased interval may cross the
loop boundary or span multiple loops. Stopping recording closes an active punch
at the stop position. The sounding note stops at punch-in; a surviving suffix
sounds at punch-out. Erasures preserve loop length and all material outside the
erased region. A split contiguous gesture keeps its original ID on the leading
fragment and assigns new IDs to trailing fragments.
For a gesture occupying the entire circular loop, a single hole leaves one
connected fragment around the origin, which keeps its ID.

Start and stop modes default to immediate. Configure a reference channel before
using loop-synchronized recording or loop reset. A recording channel cannot
reference itself for synchronized recording. Loop reset requires a defined
positive-length reference loop, which may contain no notes. Changing the
reference channel or phase selects the next future wrap. Clearing the reference
loop so its length is undefined disables loop reset.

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

Gesture starts count incoming `VOICE_START` events. A gesture already in
progress when recording is armed does not count toward a gesture-synchronized
start. Gesture stops count incoming `VOICE_END` events after recording starts,
including ends from gestures already in progress. The start and stop counters
are independent, so the gesture that triggers a start may also produce the
first counted end. `VOICE_CHANGE` events never affect either counter.

- `stop gesture 2`: a normal gesture stop disarms recording on its second end.
- `stop gesture 2 cycle` (or `cyc`, `cy`): the second end completes the
  recorded gesture, recording continues through the following silence, and the
  next incoming gesture start commits the tape at its onset. That start is not
  recorded, but it still passes through live MIDI articulation.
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

Transport start and stop triggers are configured independently. MIDI Start
begins an armed, waiting recording. MIDI Stop commits an active recording.
Enter cancels a waiting start or immediately commits a recording waiting for
MIDI Stop. These messages do not start or stop playback, and MIDI Continue and
Clock do not control recording or timing. Recording requires the internal
playback transport to be running.

### Beat and loop-length notation

Beat intervals and lengths use the same notation:

| Form | Meaning | Example |
| --- | --- | --- |
| `N` | Whole beats | `4` is 4 beats |
| `m/n` | A nonzero whole-note fraction smaller than one whole note | `1/8` is 0.5 beats |
| `N+m/n` | Whole beats plus a fraction | `3+3/16` is 3.75 beats |
| `N-m/n` | Whole beats followed by a fractional duration; `-` is a delimiter | `2-1/8` is 2.5 beats |

The denominator is required. A fraction is of a whole note, which is 4 beats in
4/4, so `m/n` means `4m/n` beats. The numerator must satisfy `0 < m < n`, and
the denominator must be a positive divisor of 960. These fractions are exact at
the internal 960 PPQN resolution and need not be reduced.

Both `+` and `-` work as compound delimiters and add the fraction:
`1+1/8` and `1-1/8` are both 1.5 beats. A fraction always needs a denominator,
so `4+1` is invalid. Omit zero beats: write `1/8`, not `0+1/8`.

### Transposition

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

### Loop length

`length` sets an empty channel's initial loop length, using
[beat and loop-length notation](#beat-and-loop-length-notation) (for example
`length 4`, `length 1/64`, or `length 3+3/16`, which is 3.75 beats).
It requires stopped transport, an empty selected channel, and no active or
pending recording on that channel. It keeps that channel's phase origin and does
not reset musical position or change other channels. Resizing a loop that
contains notes is not supported.

### Extend and trim loop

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

Both operations preserve the time spacing of surviving material rather than
scaling it. Notes cut by a trim boundary are shortened; material crossing an
extended former loop seam is split while retaining its gesture identity.
Trimming and extending are allowed during playback, but not while that channel
is armed or participating in a pending or active recording. The playhead phase
is reconciled against the changed extent, and a trim that reaches zero length
empties the loop.

### Copy loop

`copy {1-4}` run on a focused channel overwrites that channel's loop with the
source channel's length and notes. The destination adopts the source's phase
origin and transpose offset, and new gesture IDs are assigned to the copied
notes. It works while transport is running or stopped. Copying is rejected when
the source or destination channel is armed or has a pending or active recording,
and when the source equals the destination. Copying from an empty channel clears
the destination. The copy is not undoable.

If transport is running and the source is in the middle of a note, the
destination stays silent until the next note start in the copied timeline.

### Phase

`forward` and `rewind` move the selected channel's stored phase offset
relative to its current value; `position` sets it relative to the source
origin. For example, `forward 2`, `rewind 1/8` and `position 0` advance two
beats, retreat half a beat and restore the original phase. Rewind does not
reverse playback. Durations use the same notation as `length`, including
`forward 2-1/8` (2.5 beats).

Alternatively, append `n`, `g`, or `r` to a positive integer to navigate
note, contiguous gesture, or rest onsets: `forward 2n`, `rewind 1g`,
`position 1r`. Relative navigation counts strictly beyond the stored offset,
not the moving playhead; from inside material, rewind counts its onset.
Absolute material positions are one-based in source order. Notes and gestures
that span the seam have one onset, as does a seam-spanning rest. A defined
empty loop has one rest at zero; a fully occupied loop has none. Navigation
counts cyclically, even for counts larger than the number of onsets.

The resulting offset is normalized to the loop length and shown as `PHASE` in
the channel status. Crossing the loop boundary, including a complete rotation,
shows a brief wrap warning. Phase remains a duration even when it was selected
by material count, so later edits do not make it follow an onset. Source notes,
gesture IDs, loop length, other channels and global timing are unchanged.
By default, changes affect the stored origin only: playback and sounding notes
continue uninterrupted, and the next reset uses the new origin. Add `immediate`
to also move the playhead by the phase change and release sounding playback notes.
This works while running or stopped, including when muted.

Navigation is rejected for undefined loop lengths, unavailable material, or
active or pending recording involving the channel. Normal resets, copy, and
session save/load preserve the offset; `reset hard` clears unlocked offsets.

### Tempo

`bpm` and `tempo` accept 1 to 300 BPM, including fractional values, for example
`bpm 97.5`. The `--bpm` startup option accepts positive values up to 300 BPM.
Tempo can change while playback runs or while waiting for a recording trigger,
without restarting notes or moving the playhead. Tempo changes are rejected
during active recording, including a pending stop.

Add a positive duration in seconds to transition at a constant rate:
`bpm 140 4` moves from the current tempo to 140 BPM over four seconds.
Updates are stepped by the host, so timing is approximate. A new tempo command
replaces any ongoing transition. Transitions continue while transport is stopped,
pause during active recording, and resume when recording becomes idle; paused
time does not count toward their duration.

Recorded loop lengths, note offsets, and phases are unchanged. Outgoing MIDI
clock changes rate without restarting its phase, including with `clock on`
while stopped.

### Resets

The **R** key and `reset` perform one normal reset without changing the configured
automatic reset mode. `reset hard` additionally clears stored phase offsets for
unlocked channels. A reset commits active recording at the reset tick,
cancels a waiting start (except as noted below), and rephases unlocked lanes to
their stored phase origins, releasing their playback notes. Phase-locked channels
keep their offsets, loop-relative playhead and sounding playback notes, even on a
hard reset. The reset preserves live MIDI
input, tapes, tempo, and transport state. It also establishes the new global beat
origin: the beat grid and beat-synchronized recording align to the reset,
regardless of earlier loop or recording offsets.

Beat reset intervals use the same notation as `length`, for example
`reset beat 1/8` or `reset beat 1+1/16` (1.25 beats). `reset beat` and
`reset beat 1` both mean every beat. Reset also accepts other power-of-two
denominators when the result is exactly representable at 960 PPQN.
Reset events fall on positive multiples of the interval from the current beat
origin. Changing the interval selects the next future multiple and does not
reset immediately. A manual reset establishes a new beat origin and restarts
this schedule from that origin.

An automatic beat reset repeats after its configured interval from each reset.
A loop reset follows the next actual reference-loop wrap after each reset.
With `reset transport`, an incoming MIDI Start resets the lanes and beat origin
as described above, even when playback is paused. If recording is armed with
`start transport`, it begins at that same reset. Other waiting starts are
canceled, and active recordings are committed, as with a manual reset. MIDI
Continue, Stop, and Clock do not trigger this reset.

### Outgoing MIDI transport and clock

Outgoing MIDI transport and clock modes are independent, session-local
settings that both default to `off`. They do not change playback, recording, or
the application's transport.

- `transport on` immediately sends MIDI Start and ignores later application
  transport and reset events. `transport off` immediately sends MIDI Stop and
  likewise ignores those events.
- `transport auto` follows application start and stop: it sends Start at each
  reset while running, and sends Stop when selected while stopped. If selected
  during playback, its initial Start waits for the next 24-PPQN boundary.
  Transport messages use MIDI Start, not Continue.
- `clock on` sends MIDI Timing Clock at 24 PPQN while the application is running
  or stopped. Its phase continues through transport changes and resets, and tempo
  changes update its rate without restarting the phase.
- `clock auto` sends clock only while the application transport is running. If
  selected during playback, it starts at the next clock boundary. If selected
  while stopped, clock output stays inactive.
- `clock off` disables clock output. The clock grid is independent of whether
  clock messages are enabled.

The footer shows each configured mode and whether it is currently active.

## Recording and display

The title bar shows the internal looper BPM and `MIDI IN BPM`, plus `REPLACE`
or `OVERWRITE` while that mode is selected, even when recording is disarmed.
The input
estimate averages 24-clock MIDI beats over four beats, rounds to the nearest
whole BPM, and requires the two halves of the window to agree within 5%; it
shows `---` before a lock. After two seconds without MIDI clocks, the last
locked value remains visible with `(no clock)`. New clocks clear that indicator
and establish a fresh estimate after four consistent beats. Incoming clocks
never change the looper's tempo or timing.

Recording status is shown as `IDLE`, `WAITING_START`, `RECORDING`, or
`WAITING_STOP`. Waiting starts do not capture notes; recording begins at the
selected start trigger. Synchronized stops continue until their boundary or
gesture count is reached. MIDI input remains available for live audition.

An empty channel's first recording window defines its loop length. Waiting
time before a synchronized start is excluded. Overdub adds recorded notes to
the existing loop; overwrite replaces tape content over the recorded region,
including silence. Stopping the transport pauses pending synchronized
boundaries; they resume when transport starts again.

The footer has two lines. The first shows the zero-based musical beat position
rounded to 1/64 beat (for example, `BEAT 127:32`), recording status, start and
stop modes and counts, reference channel, reset mode, and MIDI output modes.
Fields are separated by `|` and spread across the available width; narrow
windows truncate the line. Rounding is display-only; the internal tick position
stays exact. The second line shows
status messages or the active command prompt.

Each channel's label line shows its letter identifier, name, transposition
offset (a signed value such as `+0`, `+7`, or `-12`), MIDI channel,
bank and program numbers, loop length, and playback position. While a
transposition selection is pending, the channel shows `TRANSPOSE +?` or
`TRANSPOSE -?` instead of its current offset. Recorded notes keep their
original pitches.

Vertical note scaling defaults to `auto` for each application session. An empty
loop starts with a 60-semitone scale centered on C2 (MIDI note 36). In auto
mode, each channel independently fits the lowest and highest recorded notes in
its entire loop, including notes outside the current view; a single pitch is
centered. The scale updates as the loop changes. Live notes use the same
scale but do not determine it. The displays are for relative comparison, so
the same vertical position can represent different pitches in different
channels.

Use `scale vertical fixed` to use the 60-semitone C2-centered scale for all
channels, or `scale vertical auto` to restore independent automatic scaling.
In fixed mode, pitches outside the scale are shown at its edges. This setting
applies to the display only and is not saved between application sessions.

Timeline beat grid lines follow the global beat origin used by `start beat` and
`stop beat`. Red lines mark each channel's source loop boundaries. When its
stored phase offset is nonzero, gold lines mark the offset origin in each loop;
these remain visible over the playhead. A reset places beat zero and unlocked
channels' stored phase origins under the playhead without changing recorded
note offsets or loop lengths.
Phase-locked channels retain their loop-relative playhead. Subsequent loop
boundaries diverge according to each loop's length. An immediate start can still
create a fractional-length loop even when its stop is beat-synchronized.

For MIDI device selection and command-line options, run
`python -m py_seq.pygame_gui --help` or see the launch example in
[`readme.md`](../readme.md).
