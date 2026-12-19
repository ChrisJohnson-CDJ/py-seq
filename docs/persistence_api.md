# Persistence API

This is a developer reference. For interactive commands and the saved-data
comparison, see [profiles and sessions](session_persistence.md).

`save_profile`, `save_session_save`, `load_profile`, and `load_session_save`
in `py_seq.session_persistence` use the unified format and accept explicit
`pathlib.Path` paths. Load helpers require a matching channel count. The GUI
prepares a matching session when necessary and restores MIDI output modes;
session-level load helpers do not own MIDI realtime output.

Saves are atomic and accept an `overwrite` keyword. Pass `overwrite=False` to
require exclusive creation. Lower-level helpers default to overwriting, so
interactive callers must obtain confirmation themselves.

The older `save_session` and `load_session` helpers use a separate legacy
format; they do not implement unified profile/session semantics. Older files
are not automatically migrated or restored by the GUI.
