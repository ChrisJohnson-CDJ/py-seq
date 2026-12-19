# Command reference

Open command entry with Esc, then type a command and press Enter. See the
[interface guide](pygame_gui.md#commands) for editing, completion, prefixes,
and tuning interaction. Brackets mean optional arguments; `Nn`, `Ng`, and
`Nr` are note, gesture, and rest counts. Durations use the
[musical notation](timing.md#beat-and-loop-length-notation).

## Recording and synchronization

| Command | Action |
| --- | --- |
| `record erase note` | Select note erasure and arm recording |
| `record erase gesture` | Select contiguous-gesture erasure and arm recording |
| `record punch` | Select time-relative erasure and arm recording |
| `record overdub` | Select overdub without changing the armed state |
| `start immediate` | Begin recording as soon as armed |
| `start beat` | Begin at the next eligible beat boundary |
| `start beat N` | Align to the next eligible beat, then wait `N` complete beats |
| `start gesture [N]` | Begin on the next or `N`th incoming gesture start |
| `start loop` | Begin at the next wrap of the reference channel |
| `start transport` | Begin on an incoming MIDI Start message |
| `stop immediate` | Stop recording when Enter is pressed |
| `stop beat` | Stop at the next eligible beat boundary after Enter |
| `stop after {beats\|m/n\|beats+m/n\|beats-m/n}` | Stop automatically after a duration |
| `stop gesture [N]` | Stop automatically after the next or `N`th incoming gesture ends |
| `stop gesture [N] cycle` | Record through that end, then stop at the next incoming gesture start |
| `stop loop` | Stop at the next reference-channel wrap after Enter |
| `stop transport` | Stop automatically on incoming MIDI Stop |
| `reference` | Set the selected channel as the loop reference |
| `coalesce` | Enable gesture coalescing for overdubs |
| `coalesce off` | Disable gesture coalescing |

See [recording](recording.md) for mode, start, stop, and coalescing behavior.

## Loop material and pitch

| Command | Action |
| --- | --- |
| `length {beats\|m/n\|beats+m/n\|beats-m/n}` | Set the selected empty channel's loop length |
| `extend [=]duration [start\|end]` | Add empty tape at the selected edge |
| `trim [=](duration\|Nn\|Ng) [start\|end] [retain\|discard]` | Shorten the loop or retain a material count |
| `trim start\|end\|both` | Remove unoccupied space at the sequence boundaries |
| `copy {1-4}` | Copy the specified source into the selected destination |
| `undo` | Restore and consume the selected channel's most recent musical checkpoint |
| `+N` / `-N` | Change the selected channel's transposition relatively |
| `+0` / `-0` | Reset transposition to zero |

See [loop operations](loop_operations.md) for restrictions and examples.
Undo is available during playback, but not during an active recording on the
target channel. It has one level per channel and no redo. No-op or failed edits
leave the checkpoint intact; saving does not clear it, but undo checkpoints
are not saved and loading a profile or session clears them.
Phase, mute, transport, and other performance settings are not undone.

## Phase, tempo, and reset

| Command | Action |
| --- | --- |
| `forward duration\|Nn\|Ng\|Nr [immediate]` | Advance the stored phase offset |
| `rewind duration\|Nn\|Ng\|Nr [immediate]` | Move the stored phase offset backward |
| `position duration\|Nn\|Ng\|Nr [immediate]` | Set the stored phase offset from source zero |
| `bpm value [seconds]` / `tempo value [seconds]` | Set tempo or transition over seconds |
| `reset` | Reset unlocked channels to their stored phase origins |
| `reset hard` | Clear unlocked offsets and reset to source zero |
| `reset off` | Disable automatic resets |
| `reset beat [length]` | Reset at beat-origin interval multiples; default one beat |
| `reset loop` | Reset on reference-channel wraps |
| `reset transport` | Reset on incoming MIDI Start |

See [timing](timing.md) for the effect on playback, recording, and phase lock.

## MIDI, output, and interface

| Command | Action |
| --- | --- |
| `midi in {channel} {device}` | Configure the MIDI input device and MIDI channel |
| `midi out {channel} {device}` | Configure the selected loop's output device and MIDI channel |
| `midi label {text}` | Set the selected loop's display label, up to 8 characters |
| `midi label clear` | Clear that label |
| `transport off\|on\|auto` | Set outgoing MIDI transport behavior |
| `clock off\|on\|auto` | Set outgoing MIDI Clock behavior |
| `mute all` | Mute all channels |
| `mute off` | Unmute all channels |
| `skip` | Exclude the selected channel from keyboard channel navigation |
| `skip none` | Include all channels in navigation again |
| `scale vertical fixed\|auto` | Select vertical note-display scaling |
| `display beats\|seconds` | Select displayed loop-length units |
| `channels 2\|4` | Start a new session with two or four channels, after a save prompt |
| `profile save [NAME]` | Save performance configuration |
| `profile load NAME` | Load configuration while preserving compatible musical state |
| `session save [NAME]` | Save configuration and musical state |
| `session load NAME` | Replace the session, after a save prompt |
| `tune C0` through `tune C4` | Hold a tuning note on configured outputs |
| `q` / `quit` | Shut down from command entry |

MIDI routing and timing details are in [MIDI](midi.md). Individual channel
mute, overwrite, and pitch replace also have [keyboard controls](pygame_gui.md#keys).

## Plugins

| Command | Action |
| --- | --- |
| `plugin add NAME` | Load a plugin with defaults, replacing any loaded plugin |
| `plugin remove` | Unload the current plugin and remove its bindings |
| `plugin status` | Inspect loaded plugin health and callback errors |

Plugin commands do not save changes automatically. See
[profile and session persistence](session_persistence.md) for filenames,
overwrite prompts, and cross-type loading, and the [plugin guide](plugins.md)
for configuration and bindings.
