# py-seq

A four-channel MIDI looper for capturing phrases, reshaping them, and letting
independent loops move against one another. Each channel has a monophonic
circular tape; all four share a transport while keeping their own loop lengths
and phases.

Overdub, overwrite, and pitch replacement develop recorded material; note or
gesture erasure and time-relative punching make silence performable. Copying,
trimming, transposition, phase navigation, and resets provide further ways to
vary a phrase. The Pygame interface displays the loops without driving their
playback clock.

<img width="1025" height="630" alt="Four Py-SEQ loop channels" src="./docs/assets/screenshot.jpg" />

## Documentation

Start with the [quickstart](docs/quickstart.md), then explore:

- [Concepts](docs/concepts.md) — tapes, gestures, playheads, and origins.
- [Recording](docs/recording.md) — lifecycle, synchronization, modes, and erasure.
- [Loop operations](docs/loop_operations.md) — length, edits, copying, and pitch.
- [Timing](docs/timing.md) — notation, phase, tempo, and resets.
- [Musical workflows](docs/musical_workflows.md) — ways to combine operations.
- [Pygame interface](docs/pygame_gui.md) and [command reference](docs/commands.md).
- [MIDI](docs/midi.md) — routing, configuration, transport, and clock.

For developers: [playback](docs/playback.md), the
[recording pipeline](docs/recording_pipeline_api.md), and the
[session persistence API](docs/session_persistence.md). The latter is not
currently exposed through the Pygame command prompt.

## Development

Tests use fake clocks and MIDI ports, so no MIDI hardware is needed. Some
worker and GUI integration tests use bounded real-time waits or polling. In
the project virtual environment, install the GUI and development extras:

```bash
python -m pip install -e ".[gui,dev]"
python -m pyright --pythonpath .venv/bin/python
python -m pytest -q
```

On Windows, use `.venv\Scripts\python.exe` in the Pyright command. Pyright
uses Node.js; install it locally or allow the Python wrapper to provision it.

The session owns transport and note handling; the GUI is a presentation and
control adapter. The playback and recording developer guides linked above
describe the corresponding module boundaries.

### Documentation assets

From the repository root, install the optional documentation dependencies and
regenerate the proof-of-concept illustrations and screenshots:

```bash
python -m pip install -e ".[docs]"
python -m tools.generate_doc_assets
```

The script uses fixed-tick sessions and in-memory MIDI sinks; it needs no MIDI
hardware or desktop. The shared scenarios are also exercised by tests without
generating assets. Concept diagrams remain Mermaid in the guides. SVG metadata
and IDs are stabilized, but exact output across platforms is not guaranteed:
Pygame's system font lookup and rendering libraries can differ. The screenshot
generator uses the current private GUI draw and snapshot helpers, so changes
to those helpers may require updating it. The proof-of-concept tape plot does
not yet render notes crossing the circular seam.

For the separate, application-independent SVG diagram proof of concept:

```bash
python -m pip install -e ".[diagrams]"
python -m tools.doc_diagrams.generate                    # all
python -m tools.doc_diagrams.generate tape_anatomy       # one diagram
python -m tools.doc_diagrams.generate style_reference
python -m tools.doc_diagrams.generate --png-from docs/assets/diagrams/tape_anatomy.svg
```

SVGs are canonical; PNGs are rasterized from them at twice the SVG dimensions.
Use `--output-dir PATH` to write elsewhere. The
[style reference](docs/assets/diagrams/style_reference.png) ([SVG](docs/assets/diagrams/style_reference.svg))
is generated from the same semantic styles and primitives as the diagrams.
The examples use explicit beat coordinates and are checked against session
behavior; the renderer itself does not import the application. New examples can
compose `Diagram` and `Lane` from `tools/doc_diagrams/drawing.py`, while
`tools/doc_diagrams/style.py` owns the appearance.

Concept diagrams use compact, stylized tape lanes on black backgrounds and a
shared palette rather than imitating the interface. Use clips from the Pygame
UI for illustrations of the actual interface.

CairoSVG needs the native Cairo library. Depending on the platform and
available wheels, installation may also need a compiler, Python and libffi
headers: see the [CairoSVG installation instructions](https://cairosvg.org/documentation/#installation).
Fonts and native libraries can affect PNG output across machines. The POC
currently uses MIDI pitches 60–72, fixed panel placements, and explicit source,
phase and playback coordinates; authors must place labels and gesture spans
and construct repeated loops themselves.

## License

Copyright (C) 2026 Christopher Johnson

Source code: https://github.com/ChrisJohnson-CDJ/py-seq

Py-SEQ is licensed under the GNU General Public License v3.0. See
[LICENSE](LICENSE) for the full text.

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

- `py_seq/four_channel_session.py` — four-channel loops, recording, and transport state
- `py_seq/gui_runtime.py` and `py_seq/pygame_gui.py` — host worker, UI, and controls
- `playback_scheduler/`, `playback_coordinator/`, `articulator/`, `midi_output/` — playback path
- `pre_processor/`, `recorder/`, `interval_resolver/`, `tape/` — recording path
- `tests/` — pytest suite

The session owns transport and note handling; the GUI is a presentation and
control adapter.

## License

Copyright (C) 2026 Christopher Johnson

Source code: https://github.com/ChrisJohnson-CDJ/py-seq

py-seq is licensed under the GNU General Public License v3.0. See
[LICENSE](./LICENSE) for the full text.
