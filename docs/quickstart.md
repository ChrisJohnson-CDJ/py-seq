# Quickstart

## Install

Python 3.12 and a MIDI input and output are needed for this walkthrough.
Connect your MIDI devices before launching. From the project directory, create
a virtual environment and install the application with its GUI:

### Windows PowerShell

```powershell
py -3.12 --version
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[gui]"
```

If activation is blocked, invoke `.venv\Scripts\python.exe` directly instead.

### Linux

Use an installed Python 3.12 interpreter and its `venv` package.

```bash
python3.12 --version
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[gui]"
```

If `python-rtmidi` cannot find a compatible wheel, pip may attempt a source
build. Install a C/C++ compiler and the system ALSA development headers first.
On Debian/Ubuntu these are commonly provided by `build-essential` and
`libasound2-dev`; package names vary by distribution.

## Launch and connect

```bash
python -m py_seq.pygame_gui
```

The application starts with empty loops. For a fresh installation, MIDI routes
are unassigned:

1. Press **Esc** to open command entry.
2. Type `midi in 1 ` (including the trailing space), then press **Tab** to
   cycle through input devices. Press **Enter** to select your MIDI-channel-1
   controller.
3. Type `midi out 1 `, then use **Tab** and **Enter** to select the output
   device for the selected loop and MIDI channel 1.
4. Enter `bpm 120`, then press **Esc** on the empty prompt to return to
   performance controls.

The selected device names and channels are remembered separately from saved
loops. For other channels, device troubleshooting, and startup options, see
[MIDI routing](midi.md).

## Make a first loop

1. With an undefined loop selected and default immediate triggers, press
   **Space** to start transport, then **Enter** to arm recording.
2. Play a phrase, then press **Enter** again. The recording window defines the
   loop length; the phrase repeats on the selected output.
3. Press **Space** to stop. Press **Esc**, enter `session save first`, and
   press **Enter**. Confirm if asked before replacing an existing file.

The session is now saved in `./saves`. To restore it later, stop transport and
recording, open command entry, and enter `session load first.session.json`
(the suffix also avoids ambiguity with a profile of the same name). See
[recording](recording.md) for other modes and [profiles and sessions](session_persistence.md)
for save/load behavior.
