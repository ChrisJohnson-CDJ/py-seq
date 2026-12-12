# Session Persistence

py-seq supports saving and loading session state, allowing recorded MIDI loops to persist between application restarts.

## What is saved

A session file contains:

- **Loop lengths** (in ticks) for each of the four channels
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
- Articulator/voice state
- An in-progress tempo transition (only its current stepped BPM is saved)

## Commands

### Save a session

```text
session save {name}
```

Saves the current session with the given name. The session must have:

- Transport stopped
- Recording inactive (not armed, not waiting to start, not recording)

The file is written atomically to `~/.local/share/py-seq/sessions/{name}.json` (Linux) or the Windows equivalent under `%APPDATA%`.

Errors (e.g., invalid session state, I/O failures) are reported but do not modify existing saved sessions.

### Load a session

```text
session load {name}
```

Replaces the current session with a saved session file. The session must have:

- Transport stopped
- Recording inactive

After loading:

- All loops have their saved content, lengths, phase offsets, and tempo
- Each loop's source origin is anchored at the current tick
- Transport remains stopped
- The current transport position is not saved or restored

If the load fails (e.g., file not found, incompatible format), the current session is not modified.

## Session storage location

Sessions are stored in a user-specific directory:

- **Linux**: `~/.local/share/py-seq/sessions/`
- **Windows**: `%APPDATA%\py-seq\sessions\` (usually `C:\Users\{username}\AppData\Roaming\py-seq\sessions\`)
- **macOS**: `~/Library/Application Support/py-seq/sessions/`

Sessions use the directory defined by `XDG_DATA_HOME` on Linux if set.

## Session file format

Session files are JSON with the following structure:

```json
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

The format is versioned. Version 3 saves phase offsets; version 2 remains
readable and defaults each offset to zero. Both require a `gesture_id` for
every note.

## Usage from the GUI

In the Pygame GUI, use the **Session** menu or type commands directly:

- `session save my_session` — Save
- `session load my_session` — Load

A confirmation message indicates success or failure.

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

Loading restores each stored phase offset relative to the load tick. Global
playback position is not restored. Older version 2 sessions load with zero
offsets.

### Atomic writes

Session files are written atomically using a temporary file and rename operation. This ensures that a failed save does not corrupt an existing session file.

### Compatibility

Sessions saved with py-seq format version 2 require:

- The same `ticks_per_beat` resolution (currently fixed at 960)
- Compatible BPM range (1–300)
- Valid MIDI note data (pitch 0–127, velocity 1–127)

Loading a session with an incompatible version or invalid data reports an error and leaves the current session unchanged.

## Notes on musical content

- **Silence** (zero-length loops) is preserved and can be loaded.
- **Empty loops** (nonzero length, no notes) are supported.
- **Polyphonic content** is not supported; each loop is monophonic and stores individual note events.
- **Note IDs** (tape storage IDs) are not preserved; each load assigns new IDs
  from the tape's allocation sequence. Gesture IDs are distinct and are preserved.

## Limitations

- **Autosave** is not implemented; save manually or on exit.
- **MIDI file import/export** is not supported; sessions use the native JSON format.
- **Individual channel import/export** is not supported; sessions are all-or-nothing.
- **Session metadata** (creation date, author, tags) is not stored.
- **Undo/versioning** is not built in; save and load are discrete operations.

---

For command syntax and GUI controls, see [docs/pygame_gui.md](pygame_gui.md).
