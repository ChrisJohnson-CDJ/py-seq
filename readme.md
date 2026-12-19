# py-seq

A two- or four-channel MIDI looper for capturing phrases, reshaping them, and
letting independent loops move against one another. Each channel has a
monophonic circular tape; the channels share a transport while keeping their
own loop lengths and phases.

Layer or replace notes, carve out silence, and change pitch or phase as the
loops play. Independent loop lengths let phrases drift apart and meet again.

<img width="1025" height="630" alt="Four Py-SEQ loop channels" src="./docs/assets/screenshot.jpg" />

## Documentation

Start at the [documentation index](docs/index.md) or go directly to the
[quickstart](docs/quickstart.md), then explore:

- [Concepts](docs/concepts.md) — tapes, gestures, playheads, and origins.
- [Recording](docs/recording.md) — lifecycle, synchronization, modes, and erasure.
- [Loop operations](docs/loop_operations.md) — length, edits, copying, and pitch.
- [Timing](docs/timing.md) — notation, phase, tempo, and resets.
- [Musical workflows](docs/musical_workflows.md) — ways to combine operations.
- [Pygame interface](docs/pygame_gui.md) and [command reference](docs/commands.md).
- [Keyboard controls](docs/keyboard.md) — physical keys and composition.
- [MIDI](docs/midi.md) — routing, configuration, transport, and clock.
- [Profiles and sessions](docs/session_persistence.md) — save and restore performances.
- [Cheatsheet](docs/py-seq-cheatsheet.html)

For developers: [playback](docs/playback.md), the
[recording pipeline](docs/recording_pipeline_api.md),
[plugin API](docs/plugin_api.md), and
[persistence API](docs/persistence_api.md).

## Development

See [Testing](#testing) for local checks and [Code boundaries](#code-boundaries)
for the main modules.

### Documentation assets

From the repository root, install the optional documentation dependencies and
regenerate the proof-of-concept illustrations and screenshots:

```bash
python -m pip install -e ".[docs]"
python -m tools.generate_doc_assets
```

The script regenerates the punch diagram and three phase screenshots from
fixed-tick sessions. It needs no MIDI hardware or desktop. The other SVG
diagrams are maintained separately. Rendering can vary by platform; the
generated tape plot does not yet show notes crossing the circular seam.

## Testing

Tests use fake clocks, the in-memory diagnostic MIDI output, and mocked Mido
ports; they do not require MIDI hardware. Some worker and GUI integration tests
use bounded real-time waits or polling to coordinate threads.

In the project virtual environment, install the GUI and development extras to
run the local checks:

```bash
python -m pip install -e ".[gui,dev]"
python -m pyright --pythonpath .venv/bin/python
python -m pytest -q
```

On Windows, replace `.venv/bin/python` in the Pyright command with
`.venv\Scripts\python.exe`. Pyright uses Node.js; install Node.js locally or
allow its Python wrapper to provision it.

## Code boundaries

- `py_seq/four_channel_session.py` — two- or four-channel loops, recording, and transport state
- `py_seq/gui_runtime.py` and `py_seq/pygame_gui.py` — host worker, UI, and controls
- `playback_scheduler/`, `playback_coordinator/`, `articulator/`, `midi_output/` — playback path
- `pre_processor/`, `recorder/`, `interval_resolver/`, `tape/` — recording path
- `plugins/` — discovered plugin implementations
- `tests/` — pytest suite

The session owns transport and note handling; the GUI is a presentation and
control adapter.

## License

Copyright (C) 2026 Christopher Johnson

Source code: https://github.com/ChrisJohnson-CDJ/py-seq

py-seq is licensed under the GNU General Public License v3.0. See
[LICENSE](./LICENSE) for the full text.
