# Quickstart

## Install

Python 3.12 is required (`.python-version` pins 3.12.3). Create a project virtual environment, then install the project in editable mode. This installs the application dependencies Mido and python-rtmidi; testing and development tools are optional.

### Windows PowerShell

From the project directory:

```powershell
py -3.12 --version
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
```

If PowerShell blocks virtual-environment activation, allow activation for the
current user or invoke `.venv\Scripts\python.exe` directly for the pip and run
commands.

### Linux

Use an installed Python 3.12 interpreter. On Debian/Ubuntu, the `venv` package may need to be installed for that Python version first.

```bash
python3.12 --version
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
```

If `python-rtmidi` cannot install a compatible wheel and pip attempts a source build, install a C/C++ compiler and the system ALSA development headers first. For Debian/Ubuntu these are commonly provided by `build-essential` and `libasound2-dev`; package names vary by distribution. MIDI hardware is not needed to install the project or run its tests.

After installation on either OS, verify the application setup with:

```text
python -m py_seq.pygame_gui --help
```

## Run with MIDI devices

### Pygame GUI

Install the optional GUI dependency with the project, then start the GUI with
four-channel MIDI routing and loop-length options (use `--channels 2` with two
loop lengths for a two-channel session):

```bash
python -m pip install -e ".[gui]"
python -m py_seq.pygame_gui --list-midi
python -m py_seq.pygame_gui \
  --midi-in 0 \
  --midi-out 1 0 0 CASIO \
  --midi-out 2 0 1 CASIO \
  --midi-out 3 1 0 DRUMS \
  --midi-out 4 1 1 BASS \
  --length 16 16 8 32 \
  --bpm 120 \
  --fps 15
```

All of these options are optional. Running `python -m py_seq.pygame_gui` with
no arguments starts the GUI with empty loops and 10 BPM. With no saved settings,
MIDI routes are unassigned.
MIDI settings saved from earlier sessions are restored, and loop lengths, tempo,
and MIDI routing can also be set from command mode in the GUI.

The GUI defaults to 15 FPS. Its host worker advances playback independently of
redraws; MIDI timing does not use GUI-interpolated position. GUI quit requests
orderly looper shutdown, MIDI panic/release, and port cleanup. See
[Pygame controls](pygame_gui.md) and [MIDI routing](midi.md) for details.

## Make a first loop

1. Connect a MIDI input and output and select their routes, but omit `--length`
   to let the first recording define the loop. The launch options above use
   zero-based device indexes; alternatively, use the
   [MIDI configuration commands](midi.md#midi-devices-and-configuration).
2. Select an undefined channel with Tab. With the default immediate start and
   stop settings, press Space to start the transport, then Enter to arm.
3. Play a phrase, then press Enter again to stop. The first recording window
   defines the loop length; the phrase repeats on that channel's output.
4. Press Enter to arm another overdub pass. Press Enter again to stop recording.
   The transport continues until you press Space.

For a predictable first pass, enter `bpm 120` in command mode; without a
startup override the default is 10 BPM. See [recording](recording.md) for
synchronized starts, stops, and other modes. The GUI does not currently expose
session save/load commands, so do not assume loops will survive quitting.
