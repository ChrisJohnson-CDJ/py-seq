# Performance keyboard

Outside command entry, physical keys control the selected channel or begin a
key sequence. Press **Esc** to open command entry; type `q` or `quit` there to
exit. **Q** outside command entry begins a global composition; it does not quit.

## Direct controls

| Press | Effect |
| --- | --- |
| Space | Start or stop transport |
| Tab / Page Down / Page Up | Select next / next / previous non-skipped channel |
| Enter | Arm, cancel a waiting start, or apply the configured stop condition |
| Escape | Cancel a composition or pending transpose; otherwise open command entry |
| Backspace | Edit a pending composition; otherwise toggle overwrite |
| Delete | Clear the selected tape and stop its sounding playback note |
| R / Shift+R | Normal / hard reset |
| C | Clear trigger configuration |
| U / Shift+U | Select overdub / enable gesture coalescing |
| I / H | Select overwrite / toggle pitch replace |
| K | Undo the selected channel's last available musical edit |
| N | Arm positive MIDI-assisted transposition; play a note to choose the offset |
| M / Shift+M | Toggle selected-channel mute / unmute all |
| P / L | Toggle phase lock / select reference channel |
| F1–F8 | Invoke configured plugin actions, when bound |

These controls do not operate as performance keys while command entry is open.
Changing channel, Space, reset, and Delete cancel a pending composition.
Backspace removes its last key. Escape cancels it. Enter rejects an incomplete
sequence rather than supplying a missing unit.

## Compose a command

Press an operation key, then any modifier, quantity, and musical unit. Most
complete sequences execute when the unit is pressed. Tempo sequences require
Enter. Values and units are interpreted in the operation's context.

| Start with | Purpose |
| --- | --- |
| W / E | Configure start / stop condition |
| F | Configure automatic reset |
| T / V | Trim / extend |
| Y / B / G | Move phase forward / backward / to an absolute position |
| J | Select erase mode |
| Q | Global tempo or mute-all command |

For example, with the selected channel ready:

![Two key sequences: E F 4 D and Y A 2 S](assets/key-sequences.svg)

| Physical key sequence | Equivalent text command | Result |
| --- | --- | --- |
| **E F 4 D** | `stop gesture 4 cycle` | Stop at the next gesture start after four ends |
| **Y A 2 S** | `forward 2 immediate` | Advance phase by two beats immediately |
| **T G 4 Z** | `trim =4n` | Retain four notes using an absolute count |
| **V 8 S** | `extend 8` | Extend by eight beats |
| **J J** | `record punch` | Select and arm punch mode |
| **Q 120 Enter** | `bpm 120` | Set tempo to 120 BPM |
| **Q M** | `mute all` | Mute all channels |

Here **A** means immediate, **F** is the cyclic modifier in `E F`, **G**
selects an absolute trim target after `T` or `V`, and **S**, **D**, **Z**,
and **O** represent beats, gestures, notes, and rests where supported. **L**
and **X** select reference-loop and MIDI-transport triggers. Pressing **J Z**
or **J D** selects note or gesture erase.

### Fractions

Hold Shift and press a digit to enter a denominator and finish a fractional
duration. For example, **T Shift+8** means `trim 1/8`; **T 1 - 3 Shift+9**
means `trim 1-3/16`. The hyphen separates whole beats from the fraction; it
does not subtract it. See [duration notation](timing.md#beat-and-loop-length-notation).

| Shift + digit | Denominator | Shift + digit | Denominator |
| --- | ---: | --- | ---: |
| 1 | 12 | 6 | 6 |
| 2 | 2 | 7 | 24 |
| 3 | 3 | 8 | 8 |
| 4 | 4 | 9 | 16 |
| 5 | 5 | 0 | 32 |

See [command entry](pygame_gui.md#commands) for editing and completion and
the [command reference](commands.md) for all text commands.
