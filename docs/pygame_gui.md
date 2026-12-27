# Pygame interface

The interface shows two or four loop lanes on a shared transport. The display
does not drive the playback clock.

The resizable window opens at 1366 × 768. Larger windows scale the existing
1024 × 600 interface proportionally; the layout can use any additional logical
width. Smaller windows retain the responsive, clipped fallback.

Start with `--channels 2` or `--channels 4`; without the option, the last-used
mode is restored (four channels on first use). Two-channel mode has only two
session channels and uses the remaining display space for plugin feedback.
It does not play or hide additional channels.

Use `channels 2` or `channels 4` in command entry to start an empty session,
or `session load NAME` to load a saved session and switch to its channel count.
The interface offers `session save NAME`, `no` to discard, or `cancel` before
replacing the current session. Stop transport and recording before switching
or loading. `profile load NAME` applies configuration while preserving
compatible musical state. Save commands also work without switching; see
[profile and session persistence](session_persistence.md).

## Reading the display

This capture shows a four-channel session; values and controls vary by session.

![Four-channel interface showing transport, loop lanes, playheads and footer](assets/phase-01-before.png)

Read from top to bottom:

1. The header shows transport, tempo, and MIDI status.
2. Each lane shows its channel, route, loop length, phase, and position. The
   outlined lane is selected. Note blocks show pitch and duration; the vertical
   white line is the playhead. Red lines mark source loop boundaries.
3. The footer shows beat position, recording and trigger status, and feedback or
   command entry.

See [recording and display](#recording-and-display) for other markers, including
the gold phase-origin line.

## Keys

| Key | Action |
| --- | --- |
| Space | Start or stop the transport |
| Tab | Select the next channel not excluded by `skip` |
| Page Down | Select the next channel not excluded by `skip` |
| Page Up | Select the previous channel not excluded by `skip` |
| Enter | Commit a complete pending command; otherwise arm, cancel arming, or stop recording |
| Escape | Cancel composition; otherwise open command entry |
| Backspace | Edit pending composition; toggle overwrite when no composition is pending |
| Delete | Clear the selected channel's tape and immediately stop any sounding playback note |
| F1–F8 | Invoke configured plugin actions, when bound; inactive in command entry |
| Q, M | `Q M` mutes all channels; `M` toggles mute for the selected channel |
| Shift+M | Unmute all channels |
| W, E | Compose start and stop conditions |
| R, F, C | Reset, configure automatic reset, or clear trigger configuration |
| T, V | Compose trim and extend operations |
| Y, B, G | Compose forward, backward, and absolute phase operations |
| U, I, H | Select overdub, overwrite, and pitch-replace modes |
| J, K, N, P, L | Erase modes, undo, MIDI transpose, phase lock, and reference loop |
| Shift+digits | Fast fractional duration denominators |
| Close window | Shut down the host and release MIDI resources |

## Compositional keyboard

Outside command entry, combine operation keys with quantities and musical units.
For example:

```text
E F 4 D       Stop cyclically after four gestures
T G 4 Z       Trim to four notes
Y A 2 S       Immediately advance two beats
V 8 S         Extend by eight beats
J J           Select punch mode
Q 120 Enter   Set tempo to 120 BPM
```

Shift+numeric keys finish fractional durations: Shift+8 is 1/8, Shift+9 is
1/16, and `1 - 3 Shift+9` is one beat plus 3/16. Complete commands usually
execute when their unit is pressed; tempo commands require Enter. Enter does
not supply a missing unit. See [keyboard controls](keyboard.md) for all
sequences and denominator keys.

Escape cancels a pending composition. Tab and Page Up/Down cancel it before
changing channels. Space, reset, and Delete cancel it before performing their
usual direct action. Enter commits only a complete pending command; an
incomplete or invalid command is rejected without changing recording state.
When no command is pending, Enter arms recording, cancels a waiting start, or
applies the configured stop condition. Feedback shows the result.

Mute is tracked per channel. Muting immediately sends a note-off for any
sounding note on that channel; playback and recording continue silently.
`M` changes only the selected channel. `Q M` explicitly mutes every channel,
and Shift+M explicitly unmutes every channel. These global actions are
idempotent and do not alter transport or phase.

The `skip` command affects Tab and Page Up/Down navigation. Skipping the
selected channel does not immediately change the selection. If every channel is
skipped, navigation leaves the selection unchanged. Skip settings can be saved
in a profile or session. Skipped channels display a red `SKIPPED` label on
their channel bar, alongside `MUTED` when applicable.

## Commands

Press **Esc**, type a command, and press **Enter**. Enter `q` or `quit` to shut
down from the keyboard. Outside command entry, **Q** starts a global keyboard
composition; it is not a quit shortcut.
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

In command entry, **Backspace** removes the previous character. **Shift-Backspace**
removes the last whitespace-delimited token and any trailing spaces, leaving the
preceding separator in place. This also applies to recalled commands and words
in MIDI device names or labels.

### Completion

**Tab** previews matches for the current command position. Press it again to
cycle through them. After a command word, Tab can also suggest an empty token,
for example after `midi `. At an empty prompt, Tab does nothing.

When a preview is visible:

- **Right Arrow** accepts it and adds a space.
- **Left Arrow** cancels it without changing the typed text.
- **Enter** accepts and submits a complete preview; otherwise it submits the
  typed text.
- Any other key accepts the preview with a trailing space, then acts normally.

For example, `mi`, Tab, `l`, Tab, Right Arrow produces `midi label `. Cancel
the preview to keep the typed text unchanged.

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

See the [command reference](commands.md) for all command syntax and the
[plugin guide](plugins.md) for plugin commands and configuration.

## Tuning

Type `tune C0` through `tune C4` to sound the note immediately on every active
MIDI output and channel. Shared device-and-channel routes receive one note. Tab
after `tune` starts at C0 and cycles through C4,
wrapping to C0. Each change releases the previous note before sounding the next.
Enter or Esc closes the note and clears the prompt. Editing away from a valid
tuning note also releases it. While a tuning note is sounding, normal note output
on the configured MIDI routes is suppressed; playback and recording continue.

## Recording and display

The title bar shows the internal looper BPM and `MIDI IN BPM`, plus
`OVERWRITE`, `REPLACE`, `ERASE NOTE`, `ERASE GESTURE`, or `PUNCH` when that
mode is selected, even while disarmed. See [MIDI input clock](midi.md#incoming-transport-and-clock)
and [recording modes](recording.md#recording-modes).

Recording status is shown as `IDLE`, `WAITING_START`, `RECORDING`, or
`WAITING_STOP`; see the [state diagram](recording.md#recording-lifecycle-and-synchronization).

The footer has two lines:

1. The first shows the zero-based beat position, recording status, start and
   stop modes and counts, reference channel, reset mode, and MIDI output modes.
   The beat is rounded to 1/64 for display, for example `BEAT 127:32`; the
   internal tick stays exact. Fields are separated by `|` and may be truncated
   in narrow windows.
2. The second shows status messages or the command prompt. During keyboard
   composition, the entered keycaps and context prompt share it with the
   status. The composer does not suggest continuation keys.

The interface supports displays of at least 800 × 600 pixels. Smaller windows
use a deterministic clipped fallback and may not show all status details.
Regions are recalculated when the window size or displayed controls change.
In two-channel sessions the plugin panel presents available structured
feedback; the function-key controls remain below it.

To export synthetic full-view and channel/plugin component specimens without
MIDI hardware, install the GUI extra and run
`python -m tools.render_ui_specimens OUTPUT_DIRECTORY`. The exporter defaults
to SDL's headless video and audio drivers and uses Pygame's bundled font.

Each channel's label line shows its letter identifier, name, transposition
offset (a signed value such as `+0`, `+7`, or `-12`), MIDI channel,
bank and program numbers, loop length, and playback position. While a
transposition selection is pending, the channel shows `TRANSPOSE +?` or
`TRANSPOSE -?` instead of its current offset. Recorded notes keep their
original pitches.

An informational `UNDO` indicator occupies a fixed position in each channel
label when that channel has a checkpoint, including when its loop is empty.
It is not clickable. The `undo` command consumes the selected channel's
checkpoint; loading a session clears all indicators.

Use `display beats` or `display seconds` to change the loop-length units.
Display configuration remains a text command and is not saved between sessions.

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
these remain visible over the playhead. See [timing](timing.md) for phase,
beat-origin, and reset behavior.

For MIDI device selection and launch instructions, see the
[quickstart](quickstart.md) or run `python -m py_seq.pygame_gui --help`.
