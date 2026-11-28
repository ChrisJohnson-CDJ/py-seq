# Pygame interface

The Pygame interface shows four MIDI loop lanes on a shared transport. The
session and host worker own timing and recording state; the GUI submits
commands and renders snapshots. The display is not the playback clock.

## Keys

| Key | Action |
| --- | --- |
| Space | Start or stop the transport |
| Tab | Select the next channel |
| Enter | Arm recording, cancel a waiting start, stop recording, or cancel a pending stop |
| Backspace | Toggle overwrite for the selected channel; enabling overwrite also arms recording |
| Delete | Clear the selected channel's tape |
| D | Toggle loop-length display between beats and seconds |
| M | Toggle mute for the selected channel; muted channels stop sending output but recording and playback continue |
| R | Reset the global beat origin, grid, and all loop phases to zero |
| + | Arm positive MIDI transposition for the selected channel; the next MIDI note sets the interval (`+` again changes direction) |
| - | Arm negative MIDI transposition for the selected channel; the next MIDI note sets the interval (`-` again changes direction) |
| Esc | Open command entry; Esc in the prompt cancels; while awaiting a transposition note, Esc cancels the selection |
| Close window | Shut down the host and release MIDI resources |

Changing channels exits overwrite mode. A recording that is armed remains
armed on the newly selected channel. Transport and recording state are not
controlled by GUI redraws.

## Commands

Press **Esc**, type a command, and press **Enter**.
To shut down from the keyboard, enter the exact command `quit`.

While entering a command, **Up** and **Down** browse commands successfully
applied during the current application session. The history retains the most
recent 50 original command strings, suppresses consecutive duplicates, and
restores the current draft when moving past the newest entry. Recalled commands
can be edited; edits do not change saved entries. Rejected commands are not
added, and history is cleared when the application restarts.

Command keywords accept unique prefixes in their current grammar context.
Exact keywords take precedence; ambiguous prefixes report their matches, and
unknown prefixes list the valid choices for that position. For example,
`sta ges 6` is equivalent to `start gesture 6`, and `sto ges 5 cyc` is
equivalent to `stop gesture 5 cyc`; `st` is ambiguous between `start` and
`stop`. Prefix matching applies only to command keywords, not counts, musical
lengths, channel numbers, or MIDI port names. `t` is ambiguous between
`tempo` and `transport`; use `te` or `tr`.

| Command | Action |
| --- | --- |
| `quit` | Shut down the host and release MIDI resources |
| `pNNN` | Send a program change, from `000` to `127` |
| `pBBB:PPP` | Send bank MSB and program, each from `000` to `127` |
| `length {beats\|m/n\|beats+m/n}` | Set the selected empty channel's loop length |
| `bpm {value}` or `tempo {value}` | Set playback tempo in beats per minute |
| `start immediate` | Begin recording as soon as armed |
| `start beat` | Begin at the next eligible beat boundary from the current origin |
| `start beat N` | Align to the next eligible beat, then wait `N` complete beats |
| `start gesture [N]` | Begin on the next or `N`th incoming gesture start |
| `start loop` | Begin at the next wrap of the reference channel |
| `start transport` | Begin on an incoming MIDI Start message |
| `stop immediate` | Stop recording when Enter is pressed |
| `stop beat` | Stop at the next eligible beat boundary from the current origin |
| `stop after {beats\|m/n\|beats+m/n}` | Stop after this duration from recording start |
| `stop gesture [N]` | Automatically stop after the next or `N`th incoming gesture ends |
| `stop gesture [N] cycle` (also `cyc` or `cy`) | Record through the `N`th gesture end, then stop at the next incoming gesture start |
| `stop loop` | Stop at the next wrap of the reference channel |
| `stop transport` | Automatically stop on an incoming MIDI Stop message |
| `reference N` | Select reference channel `1`-`4` for loop-synchronized start/stop |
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
| `+N` | Transpose the selected channel up by N semitones (relative to its current offset) |
| `-N` | Transpose the selected channel down by N semitones (relative to its current offset) |
| `+0` or `-0` | Reset the selected channel's transposition to zero |

MIDI command channels are numbered 1–16 and are independent of loop selection.
Device names are exact Mido names and may contain spaces. Command keywords
accept unique prefixes; device names and label text are literal. In command
entry, after `midi in 1` or `midi out 3`, Tab cycles through discovered input
or output devices respectively, wrapping around. Enter applies the displayed
device and Esc cancels. If no devices are available, the entry is unchanged
and an error is displayed. Outside command entry, Tab still selects the next
loop.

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

Start and stop modes default to immediate. Configure a reference channel before
using loop-synchronized recording or loop reset; the recording channel cannot
reference itself for synchronized recording. Loop reset requires a defined
positive-length reference loop, which may contain no notes. Changing its
reference channel or phase selects the next future wrap. Clearing the
reference loop so its length becomes undefined disables loop reset. Recording
beat counts align to the next eligible beat boundary from the current global
beat origin; any partial beat before alignment is excluded. A count of `N`
waits `N` full beats after alignment. While stopped exactly on a not-yet-
processed beat boundary, the boundary is eligible when transport starts. Beat
counts pause with transport.

`stop beat` stops at the next eligible beat boundary from the current global
beat origin; numeric counts are not accepted with this command. `stop after`
accepts the same whole and fractional beat syntax as `length` (for example
`stop after 4+3/16` or `stop after 1/8`). Its positive duration is converted
to exact 960-PPQN ticks and measured from the actual recording start tick,
without beat alignment. Its timer starts only when recording begins, including
when a synchronized start is used.

Gesture starts count incoming `VOICE_START` events; a gesture already in
progress when recording is armed does not count toward a gesture-synchronized
start. Gesture stops count incoming `VOICE_END` events after recording starts,
including ends from gestures that were already in progress. The start and stop
counters are independent, so the gesture that triggers a start may also
produce the first counted end. `VOICE_CHANGE` events never affect either
counter. A normal gesture stop automatically disarms recording on its Nth end.
Selecting gesture stop or changing its count during recording starts a fresh
count; the end of a gesture already in progress counts. Changing unrelated
settings or only the cycle option preserves the current count.
With `cycle` (or `cyc`), the Nth end completes the recorded gesture but
recording continues through the following silence; the next incoming gesture
start commits the tape at its onset without recording that gesture. The start
still passes through live MIDI articulation. Enter immediately commits and
disarms recording, including while waiting for the cycle-closing start.

Transport start and stop triggers are independently configured. MIDI Start
begins an armed, waiting recording; MIDI Stop commits an active recording.
Enter cancels a waiting start or immediately commits a recording waiting for
MIDI Stop. These messages do not start or stop playback, and MIDI Continue and
Clock do not control recording or timing. Recording notes still requires the
internal playback transport to be running.

**Transposition** adjusts the pitch of all live and playback notes for the
selected channel without altering recordings or loop lengths. Each channel
maintains an independent signed semitone offset, initially zero. Numerical
commands (`+N`, `-N`) change the offset relative to its current value. Positive offsets transpose up;
negative offsets transpose down. `+0` or `-0` resets to zero. Already-sounding
notes retain their transmitted pitch until their normal note-off; subsequent
notes use the updated offset. Transposed pitches outside the valid MIDI range
of 0–127 are suppressed. Numerical commands accept any integer value, not just
the MIDI interval range of ±11 semitones.

MIDI-assisted transposition allows selecting an interval using an incoming note:
press the `+` or `-` hotkey to arm positive or negative transposition for the
selected channel. The next MIDI note determines the interval using `note % 12`; octave and velocity
are ignored. Pressing C resets the offset to zero. The selection note is consumed
and does not enter playback, recording, or other processing. Pressing `Esc` or
changing channels cancels pending selection without opening the command prompt.
Pressing `+` or `-` again while awaiting selection changes the pending direction.
The `+` and `-` keys are hotkeys only; typing `+` or `-` alone at the command
prompt is rejected.

Beat reset intervals use the same notation as `length`, for example
`reset beat 1/8` or `reset beat 1+1/16` (1.25 beats); `reset beat` and
`reset beat 1` both mean every beat. Reset also accepts other power-of-two
denominators when the result is exactly representable at 960 PPQN.
Reset events are aligned to positive
multiples of the interval from the current beat origin. Changing the interval
selects the next future multiple and does not immediately reset. A manual reset
establishes a new beat origin and restarts this schedule from that origin.

The `length` command accepts whole beats (`4`), a fraction (`1/64`), or
whole beats plus a fraction (`3+3/16`). The denominator is required.
`3+3/16` means 3 quarter-note beats plus 3 sixteenth notes, or 3.75 beats.
The fraction is a whole-note duration and must be less than one beat:
for a nonzero numerator `m`, `m < n/4`. A zero numerator is also accepted.
For `length` and `stop after`, denominators must be 2, 4, 8, 16, 32, or
64; the rule means nonzero fractions require 8 or greater. Lengths are
converted exactly to 960-PPQN ticks. The command requires stopped transport, an empty
selected channel, and no active or pending recording on that channel. It preserves
that channel's phase origin and does not reset musical position or change other
channels. Resizing loops containing notes is not supported.

Previously accepted `4+1` must now be written with a denominator, and `0+1/8`
is written `1/8`. Fractional durations are now interpreted as whole-note
fractions: for example, `1+1/8` is 1.5 beats, not 1.125 beats.

The `bpm` and `tempo` commands accept values from 1 to 300 BPM, including
fractional values. The `--bpm` startup option accepts positive values up to
300 BPM. The commands require stopped application transport and idle
recording, with no active or waiting recording. Recorded loop lengths,
note offsets, and phases remain unchanged; their playback speed changes.
Outgoing `clock on` may remain active and changes rate without restarting its
clock phase. Outgoing transport mode is independent of this restriction.

The **R** key performs one immediate reset without changing the configured
automatic reset mode. A reset commits active recording at the reset tick,
cancels a waiting start (except as noted below), releases playback notes,
preserves live MIDI input, tapes, tempo, and transport state, and rephases all
lanes to zero. It also
establishes the new global beat origin: the beat grid and beat-synchronized
recording align to the reset, regardless of earlier loop or recording offsets.
An automatic beat reset repeats after its configured interval from each reset;
a loop reset waits for a complete reference-loop traversal after each reset.
With `reset transport`, an incoming MIDI Start resets all lanes and the beat
origin, even when playback is paused. If recording is armed with
`start transport`, it begins at that same reset; other waiting starts are
canceled and active recordings are committed, as with a manual reset. MIDI
Continue, Stop, and Clock do not trigger this reset.

Outgoing MIDI transport and clock modes are independent, session-local
settings that both default to `off`. `transport on` immediately sends MIDI
Start and ignores later application transport and reset events;
`transport off` immediately sends MIDI Stop and likewise ignores those events.
`transport auto` follows application start and stop, sends Start at each reset
while running, and sends Stop when selected while stopped. If selected during
playback, its initial Start waits for the next 24-PPQN boundary. Transport
messages use MIDI Start, not Continue.

`clock on` continuously sends MIDI Timing Clock at 24 PPQN while the
application is running or stopped. `clock auto` sends clock only while the
application transport is running; selecting it during playback starts at the
next clock boundary, while selecting it when stopped leaves clock output
inactive. `clock off` disables clock output. The clock grid is independent of
whether clock messages are enabled. In `clock on` mode, its phase continues
through transport changes and resets; tempo changes update its rate without
restarting the phase. In `clock auto` mode, clock follows the application's
musical timing. The footer shows each configured mode and whether it is
currently active. These output settings do not change playback, recording, or
the application's transport.

## Recording and display

The title bar shows the internal looper BPM and `MIDI IN BPM`. The input
estimate averages 24-clock MIDI beats over four beats, rounds to the nearest
whole BPM, and requires the two halves of the window to agree within 5%; it
shows `---` before a lock. After two seconds without MIDI clocks, the last
locked value remains visible with `(no clock)`. New clocks clear that indicator
and establish a fresh estimate after four consistent beats. Incoming clocks
never change the looper's tempo or timing.

Recording status is shown as `IDLE`, `WAITING_START`, `RECORDING`, or
`WAITING_STOP`. Waiting starts do not capture notes; recording begins at the
selected start trigger. Beat- and loop-synchronized stops continue recording
until their boundary. `stop after` counts from the actual recording start tick
without beat alignment. Gesture-synchronized stops automatically disarm after
the configured number of incoming gesture ends, or at the next incoming start
when cycle mode is enabled. The gesture that triggers a start is included from
its onset. MIDI input remains available for live audition.

An empty channel's first recording window defines its loop length. Waiting
time before a synchronized start is excluded. Overdub adds recorded notes to
the existing loop; overwrite replaces tape content over the recorded region,
including silence. Stopping the transport pauses pending synchronized
boundaries; they resume when transport starts again.

The configuration line shows zero-based musical beat position rounded to a
1/64-beat subdivision (for example, `BEAT 127:32`), recording status, start and
stop modes and beat counts, reference channel, and reset mode. Rounding is
display-only; the internal tick position remains precise. The second line
shows status messages or the active command prompt.

Each channel's label line displays its letter identifier, name, current
transposition offset (displayed as a signed semitone value like `+0`, `+7`, or
`-12`), MIDI channel, bank/program numbers, loop length, and playback position.
The transposition offset reflects the current semitone shift applied to all
live and playback notes for that channel; recorded notes remain at their
original pitches. The offset is updated immediately when modified via
transposition commands and is session-local (not persisted).

Timeline beat grid lines follow the global beat origin used by `start beat` and
`stop beat`. A reset places beat zero and every channel's loop phase zero under
the playhead without changing recorded note offsets or loop lengths. Subsequent
loop boundaries diverge according to each loop's length. An immediate start can
still create a fractional-length loop even when its stop is beat-synchronized.

For MIDI device selection and command-line options, run
`python -m py_seq.pygame_gui --help` or see the launch example in
[`readme.md`](../readme.md).
