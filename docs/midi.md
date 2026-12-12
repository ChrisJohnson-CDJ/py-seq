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

## Incoming transport and clock

MIDI Start can trigger a configured recording start or reset; MIDI Stop can
trigger a configured recording stop. These messages do not start or stop the
internal playback transport. MIDI Continue and Clock do not drive playback or
recording timing. See [recording synchronization](recording.md#recording-lifecycle-and-synchronization)
and [resets](timing.md#resets).

The title bar estimates input BPM from 24-clock beats over four beats, rounded
to the nearest whole BPM; the two window halves must agree within 5%. Before
lock it shows `---`. After two seconds without clocks the last locked value
remains with `(no clock)`; new clocks clear the indicator and establish a fresh
estimate after four consistent beats.

## Outgoing MIDI transport and clock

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
