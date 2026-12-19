# Profile and session persistence

Profiles and sessions use a common versioned JSON format in `./saves`.
Profile files end in `.profile.json` and session files in `.session.json`.
Either load command can load either kind of file.
Both file types appear in load completion. If a name is given without a suffix
and both files exist, the profile is selected; specify the full suffix to
choose the session.

## Saving and loading

| Command | Purpose |
| --- | --- |
| `profile save [NAME]` | Save configuration |
| `session save [NAME]` | Save configuration and musical state |
| `profile load NAME` | Apply configuration and preserve compatible musical state |
| `session load NAME` | Replace musical state and configuration |

When saving without a name, the application reuses the most recent name for
that command type. If there is no associated name, it asks for one. Profile and
session associations are independent.

Existing files require overwrite confirmation. If you decline, the application
suggests the next numbered name; you can edit it. Escape cancels the prompt.

Stop transport and recording before loading. A profile load applies
configuration while preserving compatible musical state. A session load
replaces musical state; when loading a profile, it creates empty loops instead.
The application validates and stages a load before replacing the active
configuration and plugin.

## Saved data

Both file types include:

- Channel count, tempo, loop lengths, and phase-lock settings.
- Logical MIDI routes and MIDI clock and transport output modes.
- Recording and reset configuration, and skipped channels.
- Plugin configuration and function-key bindings.

Sessions also contain loop notes, phase offsets, transposition, and mute state.
Plugin configuration includes effective default values. You can edit a saved
file and reload it to change plugin settings or bindings; invalid edits are
rejected.

Neither file type stores active transport or recording state, playback
position, pending operations, articulator voices, or an in-progress tempo
transition. The application manages MIDI device configuration separately.

### MIDI output on load

Loading restores the output modes while transport is stopped. Transport `on`
sends a MIDI Start message; `off` and `auto` send Stop. If a MIDI output fails,
the load remains applied and a warning reports that external devices may not
have received the message.
Plugin add and remove commands change only the active configuration. Save
explicitly to persist those changes.

## Python API

`save_profile`, `save_session_save`, `load_profile`, and `load_session_save`
in `py_seq.session_persistence` use the unified format. They accept explicit
`pathlib.Path` paths, and load helpers require a matching channel count.
The GUI prepares a matching session when necessary and restores the MIDI
output modes; the session-level load helpers do not own MIDI realtime output.

Saves are atomic and accept an `overwrite` keyword. Pass `overwrite=False` to
require exclusive creation. The lower-level helpers default to overwriting, so
interactive callers must obtain confirmation themselves.

The older `save_session` and `load_session` helpers use a separate legacy
format; they do not implement unified profile/session semantics. Older files
are not automatically migrated or restored by the GUI.

## Notes

- Session notes retain pitch, velocity, timing, and gesture IDs; runtime tape
  IDs are reassigned on loading.
- Empty and zero-length loops are supported.
- There is no autosave, MIDI file import/export, or undo for a load.

For command syntax and GUI controls, see [pygame_gui.md](pygame_gui.md).
