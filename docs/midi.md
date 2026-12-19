# MIDI routing and timing

MIDI connects input gestures and control events to the selected channel, and
routes each channel's output to a device and MIDI channel. The internal
transport owns playback timing; incoming MIDI Clock is measured for display,
not used as a clock source.

```mermaid
flowchart LR
    Input["MIDI input"] --> Notes["Notes on configured MIDI channel"]
    Notes --> Selected["Selected channel and recording"]
    Selected --> Tapes["Four channel tapes"]
    Selected -->|"Live audition in non-subtractive modes"| Outputs["Per-channel MIDI outputs"]
    Tapes --> Outputs
    Input --> Realtime["Channel-independent MIDI realtime"]
    Realtime --> Triggers["Configured recording and reset triggers"]
    Realtime --> Estimate["Clock BPM display only"]
    Internal["Internal transport and tempo"] --> Tapes
    Internal --> OutClock["Optional outgoing clock and transport"]
    OutClock --> Outputs
```

## MIDI devices and configuration

MIDI command channels are numbered 1–16. They are separate from loop selection.
Device names are exact Mido names and can contain spaces. Command keywords
accept unique prefixes, but device names and label text are literal.

To select a device in command entry:

1. Type a command prefix such as `midi in 1` or `midi out 3`.
2. Press Tab to preview discovered devices; press it again to cycle.
3. Press Enter to apply the preview, Left Arrow to cancel it, or Esc to cancel
   the prompt.

If no devices are available, the entry is unchanged and an error is displayed.
Outside command entry, Tab selects the next loop.

### Saved device settings

MIDI configuration is saved automatically to
`$XDG_CONFIG_HOME/py-seq/midi.json`, or `~/.config/py-seq/midi.json` when
`XDG_CONFIG_HOME` is unset or not absolute. At startup, explicit MIDI
command-line options override their corresponding saved settings; other
settings are restored. With no saved setting, the device is unassigned,
the channel is 1, and the label is empty.

The `--midi-in` and `--midi-out` options use current zero-based device indexes.
`--midi-out` also uses a zero-based MIDI channel. Resolved device names, not
indexes, are saved. An unresolvable index is reported and leaves the saved
assignment unchanged.

### Configured devices and connections

A configured device can be unavailable. In that case, the application reports
it and leaves its runtime route disconnected. The name and channel remain
configured for a future startup; no device is substituted or automatically
reconnected.

Input notes use the configured MIDI channel. MIDI clock and transport messages
are channel-independent. Changing a route does not reset transport, recording,
or tapes. Labels are descriptive and appear alongside loop identities A–D.

## Incoming transport and clock

MIDI Start can trigger a configured recording start or reset; MIDI Stop can
trigger a configured recording stop. These messages do not start or stop the
internal playback transport. MIDI Continue and Clock do not drive playback or
recording timing. See [recording synchronization](recording.md#recording-lifecycle-and-synchronization)
and [resets](timing.md#resets).

The title bar estimates input BPM over four beats, with 24 clocks per beat.
The two halves of the window must agree within 5%; the result is rounded to a
whole BPM. Before the estimate locks, the display shows `---`.

After two seconds without clocks, the last locked value remains with
`(no clock)`. New clocks clear that indicator. Four consistent beats establish
a fresh estimate.

## Outgoing MIDI transport and clock

Outgoing MIDI transport and clock modes are independent settings that both
default to `off`. They do not change playback, recording, or the application's
transport. Profiles and sessions save and restore both modes; see
[profile and session persistence](session_persistence.md).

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
