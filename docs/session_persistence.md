# Session persistence API

The Python API and Pygame command entry can save and load session state.
Use `session save NAME` or `session load NAME` in command entry. Loading offers
to save the current session and switches to the saved channel mode.

## What is saved

A session file contains:

- **Loop lengths** (in ticks) for each of the two or four channels
- **Normalized phase offsets** (in ticks) for each channel
- **Recorded note data** for each loop:
  - Pitch (0–127)
  - Velocity (1–127)
  - Start time (relative to loop origin, in ticks)
  - Duration (in ticks)
  - Gesture ID (preserved exactly, including shared IDs across notes)
- **Global tempo** (BPM)
- **Format version** (for compatibility)

## What is NOT saved

- Playback position (global tick)
- Transport state (running or stopped)
- Recording state (armed, idle, or recording)
- Pending recording operations
- MIDI device configuration (managed separately)
- Per-channel MIDI program or bank settings
- Transposition, mute, recording mode, and synchronization settings
- Articulator/voice state
- An in-progress tempo transition (only its current stepped BPM is saved)

## Python API

Use an existing `FourChannelSession` and a `pathlib.Path`. For this example,
stop transport and recording before loading. The helper `session_file_path`
constructs a path in the standard session directory:

```python
from py_seq.session_persistence import load_session, save_session, session_file_path

path = session_file_path("my_session")
save_session(session, path)
load_session(session, path)
```

`save_session` does not require the transport to be stopped or recording to be
idle. It snapshots committed tape contents and the current BPM, not pending
recording operations. A file is written atomically using a temporary file and
rename. Save and load propagate errors to the caller.
Saving refuses to overwrite a session file with a different channel count.
The Python `load_session` target must have the same count as the file; the GUI
prepares a matching session when loading a different mode.

`load_session` replaces the current loops and tempo and requires stopped
transport and recording state `IDLE`. Playback position is not restored; the
saved phase offset is placed at the current tick. **A failed load is not
guaranteed to leave the session unchanged.** For example, overlapping notes in
an otherwise valid file can fail during insertion after tempo or tape contents
have already been changed. Keep a separate backup before loading.

## Session storage location

`sessions_dir()` uses `$XDG_DATA_HOME/py-seq/sessions` if `XDG_DATA_HOME` is
absolute, otherwise `~/.local/share/py-seq/sessions`, on all platforms.
`session_file_path(name)` adds `.json`; names cannot be empty, start with a
dot, or contain `/` or `\`. The save and load functions also accept other
explicit paths.

## Session file format

Session files are JSON with the following structure:

```jsonc
{
  "version": 3,
  "bpm": 120.0,
  "ticks_per_beat": 960,
  "channels": [
    {
      "length_ticks": 3840,
      "phase_offset_ticks": 240,
      "notes": [
        {
          "start": 0,
          "duration": 480,
          "pitch": 60,
          "velocity": 90,
          "gesture_id": 1
        }
      ]
    },
    // ... three more channels
  ]
}
```

The format is versioned. Version 4 stores two-channel sessions; versions 2 and
3 store four-channel sessions. Versions 3 and 4 save phase offsets; version 2 remains
readable and defaults each offset to zero. All require a `gesture_id` for
every note.

## Implementation details

### Round-trip fidelity

Saving and loading a session preserves:

- Note pitch, velocity, start time, and duration exactly
- Gesture IDs, including gesture associations shared across notes or channels
- Loop lengths (down to individual ticks)
- Global tempo (floating-point BPM)
- Note timings that cross loop boundaries (not split or retriggered)

Fractional-beat note positions are preserved exactly.

### Phase behavior

Loading places each saved phase position at the load tick; source zero is
correspondingly offset by the saved amount. Global playback position is not
restored. Older version 2 sessions load with zero offsets.

### Atomic writes

Session files are written atomically using a temporary file and rename operation. This ensures that a failed save does not corrupt an existing session file.

### Compatibility

Sessions saved with py-seq format version 2, 3 or 4 require:

- The same `ticks_per_beat` resolution (currently fixed at 960)
- Compatible BPM range (greater than 0 and at most 300)
- Valid MIDI note data (pitch 0–127, velocity 1–127)

An incompatible version or invalid data raises an error; see the partial-load
warning above.

## Notes on musical content

- **Silence** (zero-length loops) is preserved and can be loaded.
- **Empty loops** (nonzero length, no notes) are supported.
- **Polyphonic content** is not supported; each loop is monophonic and stores individual note events.
- **Note IDs** (tape storage IDs) are not preserved; each load assigns new IDs
  from the tape's allocation sequence. Gesture IDs are distinct and are preserved.

## Limitations

- **Autosave** is not implemented; callers must save explicitly.
- **MIDI file import/export** is not supported; sessions use the native JSON format.
- **Individual channel import/export** is not supported; sessions are all-or-nothing.
- **Session metadata** (creation date, author, tags) is not stored.
- **Undo/versioning** is not built in; save and load are discrete operations.

---

For command syntax and GUI controls, see [docs/pygame_gui.md](pygame_gui.md).
