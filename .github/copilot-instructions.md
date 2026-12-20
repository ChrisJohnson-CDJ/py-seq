# Py-SEQ repository context

Py-SEQ is a Python MIDI looper with a Pygame interface. A session has two or
four monophonic circular tapes, independent loop lengths and phases, and one
transport. See `readme.md` and `docs/index.md` for the wider documentation.

## Development and verification

Use Python 3.12.3 through 3.12.x. From the repository root, with the project
virtual environment active, install the applicable extras when needed:

```sh
python -m pip install -e ".[gui,dev,docs]"
python -m pytest -q
python -m pyright --pythonpath .venv/bin/python
```

On Windows, use `.venv\Scripts\python.exe` for the Pyright `--pythonpath`.
Pyright also needs Node.js or its Python wrapper's provisioned Node.js. Prefer
focused pytest paths for a small change; for example:

```sh
python -m pytest -q tests/test_gui_runtime.py plugins/tests/test_entropy_echo.py
```

Tests use fake clocks and MIDI sinks, not MIDI hardware. Some worker tests use
bounded real-time waits. Pygame tests can run headlessly with
`SDL_VIDEODRIVER=dummy`.

## Documentation and visual assets

- Documentation is maintained as Markdown in `docs/`; there is no configured
  full-site build. Some Markdown contains Mermaid diagrams.
- `python -m tools.generate_doc_assets` uses the `docs` extra and headless
  Matplotlib/Pygame to overwrite `docs/assets/punch-before-after.svg` and the
  three `phase-0*.png` screenshots. Other SVGs are maintained separately;
  this command does not regenerate them. Rendering can vary by platform.
- `python -m tools.render_ui_specimens OUTPUT_DIRECTORY` exports synthetic
  two- and four-channel Pygame views and component crops without MIDI hardware.
  It defaults to headless SDL; run it as a module from the repository root.
- `python -m pytest -q tests/test_doc_scenarios.py tests/test_ui_layout.py`
  checks the documentation scenarios and UI layout/rendering behavior.

## Architecture and invariants

- `py_seq/four_channel_session.py` owns transport, channel state, recording
  coordination, phases, and undo. `py_seq/gui_runtime.py` serializes runtime
  work; the UI renders immutable snapshots and does not drive playback timing.
- Recording flows through `pre_processor/`, `recorder/`,
  `interval_resolver/`, and `tape/`. Tape intervals are immutable, monophonic,
  half-open, and circular; wrapped notes can remain single intervals. Reuse
  existing tape-edit and subtractive/punch logic for structural changes.
- Playback flows from `tape/` through `playback_scheduler/`,
  `playback_coordinator/`, `articulator/`, and `midi_output/`. Timing is 960
  ticks per beat. Preserve the distinction between natural onsets and
  synthetic seek/reset/resume articulation, and release sounding MIDI notes
  when edits or failures require it.
- Plugins use `py_seq/plugin_api.py` and `plugins/`. The application currently
  supports one loaded plugin. Hooks and host operations run on the serialized
  runtime worker; plugins must not mutate tape directly, send MIDI, start
  musical worker threads, or render custom surfaces.
- A natural onset is observed before its matching velocity transform, including
  when a scheduler batch contains multiple onsets. Unchanged intervals retain
  runtime object identity; edited or restored intervals do not. Interval and
  gesture IDs are not durable across restores.
- Structural plugin operations are requested through the host and validated
  again at execution. Drain them after a complete scheduler batch or current
  stopped command/event. Performer transfer uses manual undo; autonomous
  erosion invalidates the affected checkpoint. Preserve fault isolation,
  cancellation, and stop/panic recovery; do not assume rollback after a core
  failure.
- Profiles and unified session saves include plugin configuration and
  bindings; runtime counters, pending operations, and PRNG state are not saved.
  Loading is staged and stopped-only. See `docs/plugin_api.md`,
  `docs/session_persistence.md`, and `docs/plugins/entropy_echo.md`.
- The host renders plugin feedback in the two-channel panel or compact
  four-channel status, using `py_seq/ui/` components. Function-key bindings are
  configurable, inactive during command entry, and do not repeat one-shot
  actions.
