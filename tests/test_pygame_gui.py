from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Literal, cast

import mido
import pytest

from midi_output import CollectingMidiSink, MidoOutputPortSink
from py_seq.gui_runtime import (
    FourChannelGuiRuntime,
    GuiChannelSnapshot,
    GuiSnapshot,
    GuiTransportSnapshot,
)
from py_seq.pygame_gui import (
    CommandCompletion,
    CommandHistory,
    GuiCommandError,
    GRID,
    LOOP_BOUNDARY,
    LocalGuiIntentKind,
    _is_quit_command,
    _is_complete_command,
    PLAYHEAD,
    _beat_to_x,
    _draw_note_lane,
    _draw_footer_configuration,
    _draw_ui,
    _format_beat_position,
    _format_phase_offset,
    _footer_lines,
    _handle_notification,
    _loop_label,
    _open_outputs,
    _pitch_to_y,
    _truncate_text,
    build_parser,
    interpolated_position_beats,
    list_midi_ports,
    parse_gui_command,
    parse_keyboard_command,
    parse_program_command,
)
from py_seq.four_channel_session import (
    FourChannelSession,
    MidiRoute,
    RecordingStartMode,
    RecordingStopMode,
    ResetMode,
)
from py_seq.gui_runtime import GuiIntentKind, GuiNotification
from py_seq.keyboard_composition import CompositionFeedback, KeyboardComposer, Keycap
from py_seq.plugin_api import PluginControlState, PluginUIState
from py_seq.recording_commands import (
    BpmTransitionCommand,
    ContentTrimCommand,
    MidiConfigCommand,
    MidiOutputCommand,
    RecordingSyncCommand,
    ResetCommand,
    TapeExtentCommand,
    TransposeCommand,
    parse_bpm_command,
    parse_extend_command,
    parse_length_command,
    parse_midi_output_command,
    parse_musical_length,
    parse_phase_navigation_command,
    PhaseNavigationCommand,
    parse_recording_sync_command,
    parse_reset_command,
    parse_trim_command,
    TapeExtentCommand,
    resolve_keyword,
)
from tape import VoiceInterval


def test_composition_feedback_keeps_suggested_context_string():
    composer = KeyboardComposer(parse_keyboard_command)
    result = composer.press("E", shifted=False, selected_channel_id="channel-1")
    assert result.feedback is not None
    assert result.feedback.message == "Awaiting trigger condition"


def test_gui_parser_accepts_midi_routes_and_beat_lengths():
    args = build_parser().parse_args(
        [
            "--midi-in",
            "0",
            "--midi-out",
            "1",
            "0",
            "2",
            "CASIO",
            "--length",
            "4",
            "5",
            "6",
            "7",
            "--bpm",
            "120",
            "--fps",
            "30",
        ]
    )

    assert args.midi_in == 0
    assert args.midi_out == [(1, 0, 2, "CASIO")]
    assert args.length == [4 * 960, 5 * 960, 6 * 960, 7 * 960]
    assert args.bpm == 120
    assert args.fps == 30


def test_keyboard_composer_reuses_handlers_and_commits_contextually():
    def compose(keys, *, enter=False):
        composer = KeyboardComposer(parse_keyboard_command)
        result = None
        for key, shifted in keys:
            result = composer.press(
                key,
                shifted=shifted,
                selected_channel_id="channel-2",
            )
        assert result is not None
        return composer.commit() if enter else result

    cyclic_stop_result = compose(
        [("e", False), ("f", False), ("4", False), ("d", False)]
    )
    assert cyclic_stop_result.command is not None
    cyclic_stop = cyclic_stop_result.command
    assert cyclic_stop.kind is GuiIntentKind.RECORDING_SYNC
    assert isinstance(cyclic_stop.value, RecordingSyncCommand)
    assert cyclic_stop.value.stop_gesture_count == 4
    assert cyclic_stop.value.stop_gesture_cycle

    mixed_fraction_result = compose(
        [("t", False), ("1", False), ("-", False), ("3", False), ("9", True)]
    )
    assert mixed_fraction_result.command is not None
    mixed_fraction = mixed_fraction_result.command
    assert mixed_fraction.kind is GuiIntentKind.TRIM_TAPE
    assert isinstance(mixed_fraction.value, TapeExtentCommand)
    assert mixed_fraction.value.quantity == 1680
    assert mixed_fraction.channel_id == "channel-2"

    immediate_phase_result = compose(
        [("y", False), ("a", False), ("2", False), ("s", False)]
    )
    assert immediate_phase_result.command is not None
    immediate_phase = immediate_phase_result.command
    assert immediate_phase.kind is GuiIntentKind.PHASE_NAVIGATE
    assert isinstance(immediate_phase.value, PhaseNavigationCommand)
    assert immediate_phase.value.immediate
    assert immediate_phase.value.quantity == 2 * 960

    tempo_result = compose(
        [("q", False), ("1", False), ("2", False), ("0", False)],
        enter=True,
    )
    assert tempo_result.command is not None
    tempo = tempo_result.command
    assert tempo.kind is GuiIntentKind.BPM_CHANGE
    assert isinstance(tempo.value, float)
    assert tempo.value == 120

    transition_result = compose(
        [
            ("q", False), ("1", False), ("2", False), ("0", False),
            ("y", False), ("3", False), ("0", False),
        ],
        enter=True,
    )
    assert transition_result.command is not None
    transition = transition_result.command
    assert isinstance(transition.value, BpmTransitionCommand)
    assert transition.value.target == 120
    assert transition.value.seconds == 30

    transpose_result = compose([("n", False)])
    assert transpose_result.command is not None
    transpose = transpose_result.command
    assert transpose.kind is GuiIntentKind.TRANSPOSE
    assert isinstance(transpose.value, TransposeCommand)
    assert transpose.channel_id == "channel-2"

    shifted_phase_result = compose(
        [("y", True), ("3", False), ("z", False)]
    )
    assert shifted_phase_result.command is not None
    shifted_phase = shifted_phase_result.command
    assert isinstance(shifted_phase.value, PhaseNavigationCommand)
    assert shifted_phase.value.immediate
    assert shifted_phase.channel_id == "channel-2"


def test_keyboard_composer_rejects_incomplete_and_invalid_fractions_atomically():
    composer = KeyboardComposer(parse_keyboard_command)
    composer.press("t", shifted=False, selected_channel_id="channel-1")
    pending = composer.press("4", shifted=False, selected_channel_id="channel-1")
    assert pending.pending
    rejected = composer.commit()
    assert rejected.command is None
    assert rejected.error == "Missing musical unit"

    composer = KeyboardComposer(parse_keyboard_command)
    composer.press("t", shifted=False, selected_channel_id="channel-1")
    composer.press("9", shifted=False, selected_channel_id="channel-1")
    rejected = composer.press("8", shifted=True, selected_channel_id="channel-1")
    assert rejected.command is None
    assert rejected.error is not None
    assert rejected.feedback is not None
    assert rejected.feedback.state == "invalid"
    assert [cap.physical for cap in rejected.feedback.keycaps] == [
        "T", "9", "SHIFT+8"
    ]

    assert parse_gui_command(
        "skip none", selected_channel_id="channel-1"
    ).kind is GuiIntentKind.SKIP_CHANNEL


def test_gui_parser_rejects_invalid_routes_and_lengths():
    parser = build_parser()

    for args in (
        ["--length", "0", "1", "1", "1"],
        ["--midi-out", "5", "0", "0", "BAD"],
        ["--midi-out", "1", "0", "16", "BAD"],
        [
            "--midi-out",
            "1",
            "0",
            "0",
            "ONE",
            "--midi-out",
            "1",
            "1",
            "0",
            "TWO",
        ],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(args)


def test_gui_parser_limits_bpm_to_300():
    parser = build_parser()
    assert parser.parse_args(["--bpm", "300"]).bpm == 300
    assert parser.parse_args(["--bpm", "0.5"]).bpm == 0.5
    for bpm in ("300.001", "999.9", "inf", "0"):
        with pytest.raises(SystemExit):
            parser.parse_args(["--bpm", bpm])


def test_gui_opens_each_selected_output_once(monkeypatch):
    opened: list[str] = []

    class FakePort:
        messages: list[mido.Message] = []

        def send(self, message: mido.Message) -> None:
            self.messages.append(message)

        def close(self) -> None:
            pass

    monkeypatch.setattr(mido, "get_output_names", lambda: ["Keyboard Synth"])
    monkeypatch.setattr(
        mido, "open_output", lambda name: (opened.append(name) or FakePort())
    )
    args = build_parser().parse_args(
        [
            "--midi-out",
            "1",
            "0",
            "2",
            "CASIO",
            "--midi-out",
            "2",
            "0",
            "3",
            "CASIO",
        ]
    )
    output_sinks: list[MidoOutputPortSink] = []

    routes = _open_outputs(args, output_sinks)

    assert opened == ["Keyboard Synth"]
    assert routes[0].sink is routes[1].sink
    assert routes[0].midi_channel == 2
    assert routes[1].midi_channel == 3
    assert routes[2].label == "NO OUT"
    for sink in output_sinks:
        sink.close()


def test_gui_list_midi_prints_current_port_indices(monkeypatch, capsys):
    monkeypatch.setattr(mido, "get_input_names", lambda: ["Keyboard"])
    monkeypatch.setattr(mido, "get_output_names", lambda: ["Synth A", "Synth B"])

    assert list_midi_ports()
    output = capsys.readouterr().out

    assert "0: Keyboard" in output
    assert "0: Synth A" in output
    assert "1: Synth B" in output


def test_program_command_parser_supports_program_and_bank_msb_only():
    assert parse_program_command("p042") == parse_program_command(" P042 ")
    assert parse_program_command("p042").bank_msb is None
    assert parse_program_command("p007:042").bank_msb == 7
    assert parse_program_command("p007:042").program == 42

    for command in ("", "p12", "p128", "p000:128", "p001:1"):
        with pytest.raises(GuiCommandError):
            parse_program_command(command)


def test_gui_command_rejects_bare_transpose_arming_text():
    with pytest.raises(GuiCommandError, match="hotkeys|Press \\+ or -"):
        parse_gui_command("+", selected_channel_id="channel-1")
    with pytest.raises(GuiCommandError):
        parse_gui_command("-", selected_channel_id="channel-1")

    offset = parse_gui_command("+3", selected_channel_id="channel-1")
    assert offset.kind is GuiIntentKind.TRANSPOSE
    assert isinstance(offset.value, TransposeCommand)
    assert offset.value.offset == 3


def test_gui_command_parser_maps_text_to_typed_intents():
    selected_channel = "channel-2"

    sync = parse_gui_command("sta ges 6", selected_channel_id=selected_channel)
    assert sync.kind is GuiIntentKind.RECORDING_SYNC
    assert isinstance(sync.value, RecordingSyncCommand)
    assert sync.value.start_gesture_count == 6
    assert sync.channel_id is None

    reference = parse_gui_command("ref", selected_channel_id=selected_channel)
    assert reference.kind is GuiIntentKind.RECORDING_SYNC
    assert reference.channel_id == selected_channel
    assert reference.value == "reference"

    with pytest.raises(GuiCommandError, match="no arguments"):
        parse_gui_command("reference 4", selected_channel_id=selected_channel)

    reset = parse_gui_command("reset beat 2", selected_channel_id=selected_channel)
    assert reset.kind is GuiIntentKind.RESET_CONFIG
    assert isinstance(reset.value, ResetCommand)
    assert reset.value.interval_ticks == 2 * 960
    assert parse_gui_command("reset", selected_channel_id=selected_channel).kind is GuiIntentKind.RESET
    hard = parse_gui_command("reset hard", selected_channel_id=selected_channel)
    assert hard.kind is GuiIntentKind.RESET and hard.value is True

    length = parse_gui_command("length 1+1/8", selected_channel_id=selected_channel)
    assert length.kind is GuiIntentKind.LOOP_LENGTH
    assert length.channel_id == selected_channel
    assert length.value == 1440

    trim = parse_gui_command("trim 4-1/64", selected_channel_id=selected_channel)
    assert trim.kind is GuiIntentKind.TRIM_TAPE
    assert trim.channel_id == selected_channel
    assert trim.value == TapeExtentCommand(
        "trim", 3900, False, "end", "duration"
    )
    assert parse_gui_command(
        "tri 1/8", selected_channel_id=selected_channel
    ).value == TapeExtentCommand("trim", 480, False, "end", "duration")
    extend = parse_gui_command("extend 1/8 start", selected_channel_id=selected_channel)
    assert extend.kind is GuiIntentKind.EXTEND_TAPE
    assert extend.value == TapeExtentCommand(
        "extend", 480, False, "start", "duration"
    )

    copy = parse_gui_command("copy 3", selected_channel_id=selected_channel)
    assert copy.kind is GuiIntentKind.COPY_LOOP
    assert copy.channel_id == selected_channel
    assert copy.value == 2

    phase = parse_gui_command("rewind 1+1/16", selected_channel_id=selected_channel)
    assert phase.kind is GuiIntentKind.PHASE_NAVIGATE
    assert phase.channel_id == selected_channel
    assert phase.value == PhaseNavigationCommand("rewind", 1200, "duration")
    assert parse_gui_command("rewind 1n imm", selected_channel_id=selected_channel).value == PhaseNavigationCommand("rewind", 1, "note", True)
    with pytest.raises(ValueError, match="1 to 4"):
        parse_gui_command("copy 5", selected_channel_id=selected_channel)

    midi_output = parse_gui_command("clock auto", selected_channel_id=selected_channel)
    assert midi_output.kind is GuiIntentKind.MIDI_OUTPUT
    assert midi_output.value == MidiOutputCommand("clock", "auto")

    midi_config = parse_gui_command(
        "midi out 3 Other Device", selected_channel_id=selected_channel
    )
    assert midi_config.kind is GuiIntentKind.MIDI_CONFIG
    assert midi_config.channel_id == selected_channel
    assert midi_config.value == MidiConfigCommand("out", 3, "Other Device")

    with pytest.raises(ValueError, match="Ambiguous"):
        parse_gui_command("st beat", selected_channel_id=selected_channel)


def test_plugin_commands_and_removed_profile_syntax():
    status = parse_gui_command("plugin status", selected_channel_id="channel-1")
    assert status.kind is GuiIntentKind.PLUGIN_STATUS
    assert parse_gui_command(
        "plu sta", selected_channel_id="channel-1"
    ).kind is GuiIntentKind.PLUGIN_STATUS
    with pytest.raises(GuiCommandError, match="Invalid plugin command"):
        parse_gui_command("plugin profile load", selected_channel_id="channel-1")


@pytest.mark.parametrize("command", ["p042", "P007:042"])
def test_gui_command_rejects_removed_program_commands(command):
    with pytest.raises(ValueError, match="Unknown keyword"):
        parse_gui_command(command, selected_channel_id="channel-1")


def test_position_command_accepts_p_prefix():
    command = parse_gui_command("p 1", selected_channel_id="channel-2")
    assert command.kind is GuiIntentKind.PHASE_NAVIGATE
    assert command.channel_id == "channel-2"
    assert command.value == PhaseNavigationCommand("position", 960, "duration")


@pytest.mark.parametrize("command", ["quit", " QUIT ", "Quit", "q", " Q "])
def test_quit_command_requires_the_exact_command(command):
    assert _is_quit_command(command)


@pytest.mark.parametrize("command", ["qu", "q now", "quit now", "quitter"])
def test_quit_command_does_not_match_shortcuts_or_extra_arguments(command):
    assert not _is_quit_command(command)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", None),
        ("   ", None),
        ("mi", "midi"),
        ("q", "quit"),
        ("midi ", "midi in"),
        ("mi l", "mi label"),
        ("midi label cl", "midi label clear"),
        ("midi label Soft cl", None),
        ("start g", "start gesture"),
        ("stop gesture ", "stop gesture cycle"),
        ("sto ges 3 c", "sto ges 3 cycle"),
        ("stop gesture 0 c", None),
        ("reset ", "reset off"),
        ("clock o", "clock off"),
        ("mute ", "mute all"),
        ("skip n", "skip none"),
        ("sc ", "sc vertical"),
        ("sc v ", "sc v fixed"),
        ("scale vertical a", "scale vertical auto"),
        ("display ", "display beats"),
        ("tune", "tune C0"),
        ("tune ", "tune C0"),
        ("tune C4", "tune C0"),
        ("tu c", "tu C0"),
        ("bpm ", None),
        ("unknown ", None),
    ],
)
def test_command_completion_uses_command_context(text, expected):
    preview, error = CommandCompletion().complete(text)
    assert preview == expected
    assert error is None


def test_vertical_scale_command_parsing_and_completion():
    fixed = parse_gui_command("sc v f", selected_channel_id="channel-1")
    assert fixed.kind is LocalGuiIntentKind.VERTICAL_SCALE
    assert fixed.value == "fixed"
    auto = parse_gui_command("SCALE VERTICAL AUTO", selected_channel_id="channel-1")
    assert auto.kind is LocalGuiIntentKind.VERTICAL_SCALE
    assert auto.value == "auto"
    assert _is_complete_command("scale vertical auto", "channel-1")
    for text in ("scale", "scale vertical", "scale horizontal auto",
                 "scale vertical other", "scale vertical auto extra"):
        with pytest.raises(ValueError):
            parse_gui_command(text, selected_channel_id="channel-1")
        assert not _is_complete_command(text, "channel-1")


def test_beats_seconds_display_is_available_as_a_text_command():
    assert parse_gui_command(
        "display seconds", selected_channel_id="channel-1"
    ) == parse_gui_command(
        "display seconds", selected_channel_id="channel-4"
    )
    assert parse_gui_command(
        "display beats", selected_channel_id="channel-1"
    ).value == "beats"
    with pytest.raises(ValueError):
        parse_gui_command("display bars", selected_channel_id="channel-1")


def test_vertical_scale_commands_apply_in_gui_and_enter_history(monkeypatch):
    pygame = pytest.importorskip("pygame")
    import py_seq.pygame_gui as gui

    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    routes = tuple(MidiRoute(str(i), i, CollectingMidiSink()) for i in range(4))
    session = FourChannelSession(
        (0, 0, 0, 0), 120, (routes[0], routes[1], routes[2], routes[3])
    )
    snapshot = FourChannelGuiRuntime(session).get_snapshot()

    class Runtime:
        lifecycle = "running"
        shutdown_timeout = 1

        def start(self):
            pass

        def close(self, **kwargs):
            session.close()

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            return ()

        def submit(self, kind, **kwargs):
            assert kind is GuiIntentKind.SHUTDOWN
            self.lifecycle = "stopped"

    def key(keycode, text=""):
        return pygame.event.Event(pygame.KEYDOWN, key=keycode, unicode=text)

    def command(text):
        return [key(pygame.K_ESCAPE)] + [
            key(0, char) for char in text
        ] + [key(pygame.K_RETURN)]

    events = iter([
        [],
        command("scale vertical fixed"),
        [key(0, char) for char in "scale vertical auto"] + [key(pygame.K_RETURN)],
        [key(pygame.K_UP)],
        [key(pygame.K_ESCAPE)] + [key(0, char) for char in "scale vertical bad"]
        + [key(pygame.K_RETURN)],
        [pygame.event.Event(pygame.QUIT)],
    ])
    monkeypatch.setattr(pygame.event, "get", lambda: next(events))
    frames = []
    monkeypatch.setattr(gui, "_draw_ui", lambda *args: frames.append(args))

    gui.run_gui(cast(FourChannelGuiRuntime, Runtime()), fps=1000)

    assert [frame[11] for frame in frames] == [
        "auto", "fixed", "auto", "auto", "auto", "auto"
    ]
    assert frames[3][7] == "scale vertical auto"
    assert "Unknown keyword 'bad'" in frames[4][8]


def test_gui_renders_directly_to_initial_and_resized_windows(monkeypatch):
    pygame = pytest.importorskip("pygame")
    import py_seq.pygame_gui as gui

    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    routes = tuple(MidiRoute(str(i), i, CollectingMidiSink()) for i in range(4))
    session = FourChannelSession(
        (0, 0, 0, 0), 120, (routes[0], routes[1], routes[2], routes[3])
    )
    snapshot = FourChannelGuiRuntime(session).get_snapshot()

    class Runtime:
        lifecycle = "running"
        shutdown_timeout = 1

        def start(self):
            pass

        def close(self, **kwargs):
            session.close()

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            return ()

        def submit(self, kind, **kwargs):
            assert kind is GuiIntentKind.SHUTDOWN
            self.lifecycle = "stopped"

    events = iter([
        [],
        [pygame.event.Event(pygame.VIDEORESIZE, size=(1920, 1080))],
        [pygame.event.Event(pygame.VIDEORESIZE, size=(800, 600))],
        [pygame.event.Event(pygame.QUIT)],
    ])
    monkeypatch.setattr(pygame.event, "get", lambda: next(events))
    frames = []
    monkeypatch.setattr(
        gui,
        "_draw_ui",
        lambda pygame, surface, *args: frames.append(
            (surface.get_size(), surface is pygame.display.get_surface())
        ),
    )

    gui.run_gui(cast(FourChannelGuiRuntime, Runtime()), fps=1000)

    assert frames == [
        ((1366, 768), True),
        ((1920, 1080), True),
        ((800, 600), True),
        ((800, 600), True),
    ]


def test_undo_and_clear_triggers_hotkeys_only_outside_command_entry(monkeypatch):
    pygame = pytest.importorskip("pygame")
    import py_seq.pygame_gui as gui

    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    routes = tuple(MidiRoute(str(i), i, CollectingMidiSink()) for i in range(4))
    session = FourChannelSession(
        (0, 0, 0, 0), 120, (routes[0], routes[1], routes[2], routes[3])
    )
    session.select_channel(2)
    snapshot = FourChannelGuiRuntime(session).get_snapshot()
    submitted = []
    frames = []

    class Runtime:
        lifecycle = "running"
        shutdown_timeout = 1

        def start(self):
            pass

        def close(self, **kwargs):
            session.close()

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            return ()

        def submit(self, kind, **kwargs):
            submitted.append((kind, kwargs))
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"

    def key(keycode, text=""):
        return pygame.event.Event(pygame.KEYDOWN, key=keycode, unicode=text)

    events = iter([
        [key(pygame.K_k, "k")],
        [key(pygame.K_ESCAPE), key(pygame.K_k, "k"), key(pygame.K_c, "c")],
        [key(pygame.K_ESCAPE), key(pygame.K_ESCAPE)],
        [key(pygame.K_k, "k"), key(pygame.K_c, "c")],
        [pygame.event.Event(pygame.QUIT)],
    ])
    monkeypatch.setattr(pygame.event, "get", lambda: next(events))
    monkeypatch.setattr(gui, "_draw_ui", lambda *args: frames.append(args))
    gui.run_gui(cast(FourChannelGuiRuntime, Runtime()), fps=1000)

    assert frames[1][7] == "kc"
    assert submitted == [
        (GuiIntentKind.UNDO, {"channel_id": "channel-3"}),
        (GuiIntentKind.UNDO, {"channel_id": "channel-3"}),
        (GuiIntentKind.CLEAR_TRIGGERS, {}),
        (GuiIntentKind.SHUTDOWN, {}),
    ]


def test_composed_mutes_repeat_suppression_and_contextual_enter(monkeypatch):
    pygame = pytest.importorskip("pygame")
    import py_seq.pygame_gui as gui

    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    routes = tuple(MidiRoute(str(i), i, CollectingMidiSink()) for i in range(4))
    session = FourChannelSession(
        (0, 0, 0, 0), 120, (routes[0], routes[1], routes[2], routes[3])
    )
    snapshot = replace(
        FourChannelGuiRuntime(session).get_snapshot(),
        selected_channel_id="channel-2",
        recording_state="RECORDING",
        recording_armed=True,
    )
    submitted = []

    class Runtime:
        lifecycle = "running"
        shutdown_timeout = 1

        def start(self):
            pass

        def close(self, **kwargs):
            session.close()

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            return ()

        def submit(self, kind, **kwargs):
            submitted.append((kind, kwargs))
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"
            return len(submitted)

    def key(keycode, text="", *, mod=0, repeat=False):
        return pygame.event.Event(
            pygame.KEYDOWN,
            key=keycode,
            unicode=text,
            mod=mod,
            repeat=repeat,
        )

    events = iter([
        [
            key(pygame.K_m, "m"),
            key(pygame.K_m, "m", repeat=True),
            key(pygame.K_q, "q"),
            key(pygame.K_m, "m"),
            key(pygame.K_m, "M", mod=pygame.KMOD_SHIFT),
            key(pygame.K_t, "t"),
            key(pygame.K_4, "4"),
            key(pygame.K_RETURN),
        ],
        [
            key(pygame.K_t, "t"),
            key(pygame.K_4, "4"),
            key(pygame.K_ESCAPE),
            key(pygame.K_RETURN),
        ],
        [pygame.event.Event(pygame.QUIT)],
    ])
    monkeypatch.setattr(pygame.event, "get", lambda: next(events))
    monkeypatch.setattr(gui, "_draw_ui", lambda *args: None)
    gui.run_gui(cast(FourChannelGuiRuntime, Runtime()), fps=1000)

    assert submitted == [
        (GuiIntentKind.MUTE_TOGGLE, {"channel_id": "channel-2"}),
        (GuiIntentKind.MUTE, {"value": True}),
        (GuiIntentKind.MUTE, {"value": False}),
        (GuiIntentKind.RECORDING_TOGGLE, {}),
        (GuiIntentKind.SHUTDOWN, {}),
    ]


def test_standalone_enter_arms_when_recording_is_inactive(monkeypatch):
    pygame = pytest.importorskip("pygame")
    import py_seq.pygame_gui as gui

    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    routes = tuple(MidiRoute(str(i), i, CollectingMidiSink()) for i in range(4))
    session = FourChannelSession(
        (0, 0, 0, 0), 120, (routes[0], routes[1], routes[2], routes[3])
    )
    snapshot = FourChannelGuiRuntime(session).get_snapshot()
    submitted = []

    class Runtime:
        lifecycle = "running"
        shutdown_timeout = 1

        def start(self):
            pass

        def close(self, **kwargs):
            session.close()

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            return ()

        def submit(self, kind, **kwargs):
            submitted.append((kind, kwargs))
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"

    events = iter([
        [pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN)],
        [pygame.event.Event(pygame.QUIT)],
    ])
    monkeypatch.setattr(pygame.event, "get", lambda: next(events))
    monkeypatch.setattr(gui, "_draw_ui", lambda *args: None)
    gui.run_gui(cast(FourChannelGuiRuntime, Runtime()), fps=1000)

    assert submitted == [
        (GuiIntentKind.RECORDING_TOGGLE, {}),
        (GuiIntentKind.SHUTDOWN, {}),
    ]


def test_command_completion_cycles_and_resets():
    completion = CommandCompletion()
    assert completion.complete("midi ") == ("midi in", None)
    assert completion.complete("midi ") == ("midi out", None)
    assert completion.complete("midi ") == ("midi label", None)
    assert completion.complete("midi ") == ("midi in", None)
    completion.cancel()
    assert completion.preview is None
    assert completion.complete("midi ") == ("midi in", None)
    assert completion.complete("midi l") == ("midi label", None)


def test_command_completion_accepts_and_clears_preview():
    completion = CommandCompletion()
    assert completion.complete("mi") == ("midi", None)

    assert completion.accept() == "midi"
    assert completion.preview is None
    assert completion.accept() is None


def test_tuning_completion_wraps_in_octave_order():
    completion = CommandCompletion()
    assert [completion.complete("tune ")[0] for _ in range(6)] == [
        "tune C0", "tune C1", "tune C2", "tune C3", "tune C4", "tune C0"
    ]


def test_command_history_tracks_only_applied_commands_and_suppresses_adjacent_duplicates():
    history = CommandHistory()
    history.add("   ")
    assert history.commands == ()
    history.submitted(1, "start gesture")
    assert history.commands == ()
    history.rejected(1)
    assert history.commands == ()

    history.submitted(2, " start gesture ")
    history.applied(2)
    history.submitted(3, " start gesture ")
    history.applied(3)
    history.submitted(4, "stop gesture")
    history.applied(4)
    history.submitted(5, " start gesture ")
    history.applied(5)

    assert history.commands == (
        " start gesture ",
        "stop gesture",
        " start gesture ",
    )


def test_command_history_navigation_preserves_draft_and_edits_recalled_text():
    history = CommandHistory()
    history.add("first")
    history.add("second")

    assert history.previous("") == "second"
    assert history.previous("edited second") == "first"
    assert history.previous("edited first") == "first"
    assert history.next("edited first") == "second"
    assert history.next("edited second") == ""
    assert history.next("draft") == "draft"
    assert history.commands == ("first", "second")

    assert history.previous("new draft") == "second"
    history.reset_navigation()
    assert history.previous("fresh draft") == "second"
    assert history.next("edited second") == "fresh draft"


def test_command_history_empty_boundaries_capacity_and_session_reset():
    empty = CommandHistory()
    assert empty.previous("draft") == "draft"
    assert empty.next("draft") == "draft"

    history = CommandHistory()
    for index in range(51):
        history.add(f"command {index}")
    assert len(history.commands) == 50
    assert history.commands[0] == "command 1"
    assert history.commands[-1] == "command 50"

    restarted_application = CommandHistory()
    assert restarted_application.commands == ()


def test_command_keyword_resolution_is_exact_first_and_contextual():
    keywords = ("start", "stop")
    assert resolve_keyword("start", keywords) == "start"
    assert resolve_keyword("sta", keywords) == "start"
    assert resolve_keyword("cy", ("cycle",)) == "cycle"
    with pytest.raises(ValueError, match="Ambiguous keyword 'st'.*start, stop"):
        resolve_keyword("st", keywords)
    with pytest.raises(ValueError, match="Unknown keyword 'xyz'.*start, stop"):
        resolve_keyword("xyz", keywords)

    assert parse_reset_command("reset b").mode is ResetMode.BEAT
    assert parse_length_command("len 1+1/8") == parse_length_command("length 1+1/8")
    assert (
        parse_recording_sync_command("sta ges 6")
        == parse_recording_sync_command("start gesture 6")
    )
    assert (
        parse_recording_sync_command("sto ges 5 cyc")
        == parse_recording_sync_command("stop gesture 5 cyc")
    )
    assert (
        parse_recording_sync_command("sto a 4")
        == parse_recording_sync_command("stop after 4")
    )
    with pytest.raises(ValueError, match="Ambiguous keyword 'st'"):
        parse_recording_sync_command("st beat")
    with pytest.raises(ValueError, match="expected one of: immediate, beat, gesture"):
        parse_recording_sync_command("start xyz")
    with pytest.raises(ValueError, match="positive whole number"):
        parse_recording_sync_command("start gesture 0")
    with pytest.raises(ValueError, match="positive whole number"):
        parse_recording_sync_command("stop gesture 1.5")


def test_midi_output_command_parser_resolves_target_and_mode_prefixes():
    assert parse_midi_output_command("trans aut") == ("transport", "auto")
    assert parse_midi_output_command("cloc on") == ("clock", "on")
    assert parse_midi_output_command("clock off") == ("clock", "off")
    with pytest.raises(ValueError, match="Ambiguous keyword 'o'.*off, on"):
        parse_midi_output_command("clock o")
    with pytest.raises(ValueError, match="Unknown keyword 'missing'"):
        parse_midi_output_command("transport missing")
    with pytest.raises(ValueError, match="use 'transport off"):
        parse_midi_output_command("clock")


def test_bpm_command_parser_accepts_aliases_and_rejects_invalid_values():
    assert parse_bpm_command(" BPM 120.5 ") == 120.5
    assert parse_bpm_command("te 1") == 1
    assert parse_bpm_command("b 300") == 300
    transition = parse_bpm_command("tempo 140 2.5")
    assert isinstance(transition, BpmTransitionCommand)
    assert transition.target == 140
    assert transition.seconds == 2.5
    for command in (
        "bpm", "bpm 0", "bpm -1", "bpm 300.001", "bpm 999.9",
        "bpm nan", "bpm inf", "bpm 1e2", "bpm 120 0", "bpm 120 -1",
        "bpm 120 nan", "bpm 120 0.0000000001", "bpm 120 1 2", "clock 120",
    ):
        with pytest.raises(ValueError):
            parse_bpm_command(command)


def test_recording_sync_command_parser_supports_modes_and_reference_channel():
    assert parse_recording_sync_command(" start beat ") == parse_recording_sync_command(
        "START BEAT"
    )
    with pytest.raises(ValueError, match="Unknown keyword 'note'"):
        parse_recording_sync_command("start note")
    assert (
        parse_recording_sync_command("stop loop").stop_mode
        is RecordingStopMode.NEXT_REFERENCE_LOOP_START
    )
    assert (
        parse_recording_sync_command("start transport").start_mode
        is RecordingStartMode.MIDI_TRANSPORT
    )
    assert (
        parse_recording_sync_command("stop transport").stop_mode
        is RecordingStopMode.MIDI_TRANSPORT
    )
    for command in ("start transport 2", "stop transport 2"):
        with pytest.raises(ValueError):
            parse_recording_sync_command(command)
    assert parse_recording_sync_command("start beat 2").start_beat_count == 2
    with pytest.raises(ValueError, match="stop beat"):
        parse_recording_sync_command("stop beat 4")
    assert (
        parse_recording_sync_command("stop beat").stop_mode
        is RecordingStopMode.NEXT_BEAT
    )
    assert (
        parse_recording_sync_command("stop after 4").stop_after_ticks == 3840
    )
    assert (
        parse_recording_sync_command("stop after 4+1/8").stop_after_ticks
        == 4320
    )
    assert (
        parse_recording_sync_command("stop after 4+1/16").stop_after_ticks
        == 4080
    )
    assert (
        parse_recording_sync_command("stop after 4-1/64").stop_after_ticks
        == 3900
    )
    assert (
        parse_recording_sync_command("stop after 4+1/120").stop_after_ticks
        == 3872
    )
    assert (
        parse_recording_sync_command("stop after 4-1/120").stop_after_ticks
        == 3872
    )
    assert (
        parse_recording_sync_command("stop after 1/8").stop_after_ticks
        == 480
    )
    assert (
        parse_recording_sync_command("start gesture").start_gesture_count == 1
    )
    assert (
        parse_recording_sync_command("stop gesture 3").stop_gesture_count == 3
    )
    assert parse_recording_sync_command(
        "stop gesture cycle"
    ).stop_gesture_count == 1
    assert parse_recording_sync_command(
        "stop gesture cycle"
    ).stop_gesture_cycle
    assert parse_recording_sync_command(
        "stop gesture cyc"
    ).stop_gesture_cycle
    assert parse_recording_sync_command(
        "stop gesture cy"
    ).stop_gesture_cycle
    assert (
        parse_recording_sync_command("stop gesture 5 cy")
        == parse_recording_sync_command("stop gesture 5 cyc")
        == parse_recording_sync_command("stop gesture 5 cycle")
    )
    assert parse_recording_sync_command(
        "stop gesture 3 cyc"
    ).stop_gesture_count == 3
    assert parse_recording_sync_command(
        "stop gesture 3 cycle"
    ).stop_gesture_cycle
    assert parse_recording_sync_command("start beat").start_beat_count is None
    assert parse_recording_sync_command("reference 4").reference_channel == 3

    with pytest.raises(ValueError, match="between 1 and 4"):
        parse_recording_sync_command("reference 5")
    with pytest.raises(ValueError, match="Unknown keyword 'note'"):
        parse_recording_sync_command("stop note")
    with pytest.raises(ValueError, match="Unknown keyword 'bar'"):
        parse_recording_sync_command("start bar")
    with pytest.raises(ValueError, match="Unknown keyword 'bar'"):
        parse_recording_sync_command("stop bar")
    for command in (
        "start beat 0",
        "stop beat -1",
        "start beat 1.5",
        "stop loop 2",
        "stop after 0",
        "stop after 4+1",
        "stop after 0+1/8",
        "stop after 0+1/3",
        "stop after 4+16/16",
        "stop after 4-32/128",
        "stop after 0+1/4",  # Invalid: numerator 1 >= 4/4
        "stop after",
        "start gesture 0",
        "stop gesture 1.5",
        "start gesture cycle",
        "start gesture 2 cyc",
        "stop beat 2 cyc",
        "stop immediate cycle",
        "stop after 1 cyc",
    ):
        with pytest.raises(ValueError):
            parse_recording_sync_command(command)


def test_reset_command_parser_accepts_only_supported_modes_and_positive_beats():
    assert parse_reset_command("reset off").mode is ResetMode.OFF
    assert parse_reset_command("reset loop").mode is ResetMode.LOOP
    assert parse_reset_command("reset transport").mode is ResetMode.TRANSPORT
    assert parse_reset_command("reset tr").mode is ResetMode.TRANSPORT
    assert parse_reset_command("reset beat").interval_ticks == 960
    beat_reset = parse_reset_command("reset beat 8")
    assert beat_reset.mode is ResetMode.BEAT
    assert beat_reset.interval_beats == 8
    fractional_reset = parse_reset_command("reset beat 1+1/16")
    assert fractional_reset.interval_ticks == 1200
    assert fractional_reset.interval_beats == pytest.approx(1.25)
    fractional_compound_reset = parse_reset_command("reset beat 4-1/120")
    assert fractional_compound_reset.interval_ticks == 3872
    assert parse_reset_command("reset beat 1/120").interval_ticks == 32
    exactly_representable_reset = parse_reset_command("reset beat 1/320")
    assert exactly_representable_reset.interval_ticks == 12
    assert parse_reset_command("reset beat 1/8").interval_ticks == 480

    for command in (
        "reset",
        "reset beat 0",
        "reset beat 0+0",
        "reset beat 1+1",
        "reset beat 0+1/8",
        "reset beat -1",
        "reset beat 1.5",
        "reset beat 1+1/512",
        "reset beat nope",
        "reset unknown",
        "reset loop extra",
        "reset transport extra",
    ):
        with pytest.raises(ValueError):
            parse_reset_command(command)


@pytest.mark.parametrize(
    ("expression", "ticks"),
    [
        ("4", 3840),
        ("0", 0),
        ("1+1/8", 1440),
        ("1+3/16", 1680),
        ("3+3/16", 3600),
        ("4-1/64", 3900),
        ("2-1/8", 2400),
        ("1+1/120", 992),
        ("1/8", 480),
        ("1/120", 32),
        ("31/120", 992),
        ("3/16", 720),
        ("1/64", 60),
        ("7/32", 840),
        ("15/64", 900),
        ("3+3/8", 4320),
        ("2+4/8", 3840),
        ("1/3", 1280),
    ],
)
def test_musical_length_parser_converts_supported_fractions_exactly(expression, ticks):
    assert parse_musical_length(expression) == ticks


@pytest.mark.parametrize(
    "expression",
    (
        "", "-1", "1.5", "4+", "4+0", "4+1", "1/8+1/16", "0+1/8",
        "4+1/7", "4+8/8", "4-0/8", "0-1/8", "4+16/16", "4+0/0",
        "4+0/16", "0/16", "0/8", "1/128", "1/0",
    ),
)
def test_musical_length_parser_rejects_malformed_or_unsupported_expressions(expression):
    with pytest.raises(ValueError):
        parse_musical_length(expression)


def test_phase_navigation_parser():
    assert parse_phase_navigation_command("forward 1") == PhaseNavigationCommand("forward", 960, "duration")
    assert parse_phase_navigation_command(" REW 1/8 ") == PhaseNavigationCommand("rewind", 480, "duration")
    assert parse_phase_navigation_command("position 0") == PhaseNavigationCommand("position", 0, "duration")
    assert parse_phase_navigation_command("forward 4-1/64") == PhaseNavigationCommand("forward", 3900, "duration")
    assert parse_phase_navigation_command("position 3n") == PhaseNavigationCommand("position", 3, "note")
    assert parse_phase_navigation_command("rewind 2g") == PhaseNavigationCommand("rewind", 2, "gesture")
    assert parse_phase_navigation_command("forward 1r") == PhaseNavigationCommand("forward", 1, "rest")
    for command in (
        "phase +1", "forward", "forward 0", "rewind 0", "position 0n",
        "forward +1", "rewind -1", "position 1 2", "forward 1+1",
    ):
        with pytest.raises(ValueError):
            parse_phase_navigation_command(command)

def test_phase_offset_display_uses_duration_notation():
    assert _format_phase_offset(0) == "0"
    assert _format_phase_offset(480) == "1/8"
    assert _format_phase_offset(1200) == "1+1/16"
    assert _format_phase_offset(1) == "1/3840"


def test_phase_and_hard_reset_keyword_completion():
    assert CommandCompletion().complete("forward 1 im") == ("forward 1 immediate", None)
    assert CommandCompletion().complete("reset h") == ("reset hard", None)


def test_length_command_requires_a_positive_length_and_exact_syntax():
    assert parse_length_command(" LENGTH 1+1/8 ") == 1440
    assert parse_length_command("length 1/8") == 480
    assert parse_length_command("length 4-1/64") == 3900

    for command in (
        "length 0", "length 0/16", "length 0+1/8", "length 1+1",
        "length 2 3", "length -1", "length 0+1/8", "length 1/7",
    ):
        with pytest.raises(ValueError):
            parse_length_command(command)


def test_trim_command_parses_duration_and_material_count_forms():
    assert parse_trim_command("trim start") == ContentTrimCommand("start")
    assert parse_trim_command("trim end") == ContentTrimCommand("end")
    assert parse_trim_command("trim both") == ContentTrimCommand("both")
    assert parse_trim_command("TRIM 1/8") == TapeExtentCommand(
        "trim", 480, False, "end", "duration"
    )
    assert parse_trim_command("trim 4-1/64") == TapeExtentCommand(
        "trim", 3900, False, "end", "duration"
    )
    assert parse_trim_command("trim =4n") == TapeExtentCommand(
        "trim", 4, True, "end", "note"
    )
    assert parse_trim_command("trim 1g start discard") == TapeExtentCommand(
        "trim", 1, False, "start", "gesture", "discard"
    )

    for command in (
        "trim",
        "trim 0",
        "trim 0+1/8",
        "trim 1/7",
        "trim 1 2",
        "trim 1n side",
        "trim =",
    ):
        with pytest.raises(ValueError):
            parse_trim_command(command)


def test_extend_command_parses_relative_and_absolute_edges():
    assert parse_extend_command("extend 2") == TapeExtentCommand(
        "extend", 1920, False, "end", "duration"
    )
    assert parse_extend_command("extend =8") == TapeExtentCommand(
        "extend", 7680, True, "end", "duration"
    )
    assert parse_extend_command("extend 1/8 start") == TapeExtentCommand(
        "extend", 480, False, "start", "duration"
    )
    with pytest.raises(ValueError):
        parse_extend_command("extend 1n")


@pytest.mark.parametrize("command", ["length", "stop after", "reset beat 1+1"])
def test_musical_length_syntax_errors_show_complete_fraction(command):
    parser = (
        parse_length_command if command == "length"
        else parse_reset_command if command.startswith("reset")
        else parse_recording_sync_command
    )
    with pytest.raises(ValueError, match="m/n"):
        parser(command)


def test_transport_interpolation_is_visual_and_freezes_when_paused():
    channel = GuiChannelSnapshot(
        channel_id="channel-1",
        name="OUT",
        midi_channel=0,
        bank_msb=0,
        program=0,
        loop_length_ticks=3840,
        phase_origin_tick=0,
        tape_revision=0,
        intervals=(),
    )
    snapshot = GuiSnapshot(
        revision=1,
        transport=GuiTransportSnapshot(
            position_ticks=960,
            tempo_bpm=120,
            playing=True,
            sampled_at_ns=1_000_000_000,
            epoch=0,
        ),
        selected_channel_id="channel-1",
        recording_armed=False,
        recording_state="IDLE",
        recording_start_mode="IMMEDIATE",
        recording_stop_mode="IMMEDIATE",
        recording_reference_channel_id=None,
        overwrite_channel_id=None,
        channels=(channel,),
        input_connected=False,
        lifecycle="running",
        notification_overflow_count=0,
        midi_input_overflow_count=0,
    )
    assert interpolated_position_beats(snapshot, 1_500_000_000) == pytest.approx(2)
    paused = GuiSnapshot(
        revision=snapshot.revision,
        transport=GuiTransportSnapshot(
            position_ticks=960,
            tempo_bpm=120,
            playing=False,
            sampled_at_ns=1_000_000_000,
            epoch=1,
        ),
        selected_channel_id=snapshot.selected_channel_id,
        recording_armed=False,
        recording_state="IDLE",
        recording_start_mode="IMMEDIATE",
        recording_stop_mode="IMMEDIATE",
        recording_reference_channel_id=None,
        overwrite_channel_id=None,
        channels=snapshot.channels,
        input_connected=False,
        lifecycle="running",
        notification_overflow_count=0,
        midi_input_overflow_count=0,
    )
    assert interpolated_position_beats(paused, 1_500_000_000) == 1


def test_gui_footer_keeps_recording_configuration_separate_from_status():
    channel = GuiChannelSnapshot(
        channel_id="channel-1",
        name="OUT",
        midi_channel=0,
        bank_msb=0,
        program=0,
        loop_length_ticks=3840,
        phase_origin_tick=0,
        tape_revision=0,
        intervals=(),
    )
    snapshot = GuiSnapshot(
        revision=1,
        transport=GuiTransportSnapshot(
            position_ticks=960,
            tempo_bpm=120,
            playing=True,
            sampled_at_ns=1_000_000_000,
            epoch=0,
        ),
        selected_channel_id="channel-1",
        recording_armed=True,
        recording_state="WAITING_STOP",
        recording_start_mode="NEXT_BEAT",
        recording_stop_mode="NEXT_REFERENCE_LOOP_START",
        recording_reference_channel_id="channel-1",
        overwrite_channel_id=None,
        channels=(channel,),
        input_connected=False,
        lifecycle="running",
        notification_overflow_count=0,
        midi_input_overflow_count=0,
    )

    configuration, status = _footer_lines(
        snapshot, 1.0, False, "", "Channel cleared"
    )

    assert configuration == (
        "BEAT 1:00 | REC WAITING_STOP | START BEAT | STOP LOOP | "
        "REF channel-1 | RESET OFF | MIDI TRN OFF/OFF | CLK OFF/OFF"
    )
    assert status == "Channel cleared"
    assert not any(
        hint in configuration or hint in status
        for hint in ("SPACE", "ENTER", "BACKSPACE", "DELETE")
    )
    assert _footer_lines(snapshot, 1.0, True, "start bar", "ignored")[1] == (
        "CHAN 1> start bar"
    )

    counted, _ = _footer_lines(
        replace(
            snapshot,
            recording_start_beat_count=2,
            reset_mode="BEAT",
            reset_interval_beats=3.375,
        ),
        1.0,
        False,
        "",
        "",
    )
    assert "START BEAT 2" in counted
    assert "STOP LOOP" in counted
    assert "RESET BEAT 3.375" in counted
    gestures, _ = _footer_lines(
        replace(
            snapshot,
            recording_start_mode="NEXT_GESTURE",
            recording_stop_mode="NEXT_GESTURE",
            recording_start_gesture_count=2,
            recording_stop_gesture_count=3,
        ),
        1.0,
        False,
        "",
        "",
    )
    assert "START GESTURE 2" in gestures
    cycle, _ = _footer_lines(
        replace(
            snapshot,
            recording_stop_mode="NEXT_GESTURE",
            recording_stop_gesture_count=3,
            recording_stop_gesture_cycle=True,
        ),
        1.0,
        False,
        "",
        "",
    )
    assert "STOP GESTURE 3 CYCLE" in cycle
    assert "STOP GESTURE 3" in gestures
    after_duration, _ = _footer_lines(
        replace(
            snapshot,
            recording_stop_mode="AFTER_DURATION",
            recording_stop_after_ticks=4 * 960 + 3 * 960 // 8,
        ),
        1.0,
        False,
        "",
        "",
    )
    assert "STOP AFTER 4.375" in after_duration
    transport, _ = _footer_lines(
        replace(
            snapshot,
            recording_start_mode="MIDI_TRANSPORT",
            recording_stop_mode="MIDI_TRANSPORT",
        ),
        1.0,
        False,
        "",
        "",
    )
    assert "START TRANSPORT" in transport
    assert "STOP TRANSPORT" in transport


def test_recording_mode_labels_are_explicit_and_concise():
    snapshot = GuiSnapshot(
        revision=1,
        transport=GuiTransportSnapshot(
            position_ticks=0,
            tempo_bpm=120,
            playing=False,
            sampled_at_ns=0,
            epoch=0,
        ),
        selected_channel_id="channel-1",
        recording_armed=False,
        recording_state="IDLE",
        recording_start_mode="IMMEDIATE",
        recording_stop_mode="NEXT_REFERENCE_LOOP_START",
        recording_reference_channel_id=None,
        overwrite_channel_id=None,
        channels=(),
        input_connected=False,
        lifecycle="running",
        notification_overflow_count=0,
        midi_input_overflow_count=0,
    )

    configuration, _ = _footer_lines(snapshot, 0, False, "", "")

    assert "START NOW" in configuration
    assert "STOP LOOP" in configuration
    note_start, _ = _footer_lines(
        replace(snapshot, recording_start_mode="NEXT_GESTURE"),
        0,
        False,
        "",
        "",
    )
    assert "START GESTURE" in note_start


def test_beat_position_format_rounds_to_nearest_64th_and_carries():
    assert _format_beat_position(127 + 32 / 64) == "127:32"
    assert _format_beat_position(127 + 63.5 / 64) == "128:00"


def test_pitch_and_beat_coordinates_use_fixed_scale_centered_on_c2():
    class Timeline:
        x = 10
        width = 160
        height = 100
        bottom = 120

    timeline = Timeline()

    assert _pitch_to_y(6, timeline) == 112
    assert _pitch_to_y(36, timeline) == 70
    assert _pitch_to_y(66, timeline) == 28
    assert _pitch_to_y(0, timeline) == 112
    assert _pitch_to_y(127, timeline) == 28
    assert _beat_to_x(8.25, 4.25, timeline) == 50


def test_auto_lane_scaling_uses_all_notes_per_channel_and_tracks_edits():
    pygame = pytest.importorskip("pygame")

    class Draw:
        def __init__(self):
            self.notes = []

        def line(self, *args):
            pass

        def rect(self, surface, color, rect, **kwargs):
            self.notes.append((color, rect.copy(), kwargs))

    class Surface:
        def get_clip(self):
            return None

        def set_clip(self, clip):
            pass

    class Font:
        def size(self, text):
            return (100, 10)

    class Pygame:
        Rect = pygame.Rect

        def __init__(self):
            self.draw = Draw()

    def interval(id, start, pitch):
        return VoiceInterval(id, start, 960, pitch, 100, id)

    channel = GuiChannelSnapshot(
        "channel-1", "OUT", 0, 0, 0, 32 * 960, 0, 0,
        (interval(1, 0, 36), interval(2, 24 * 960, 84)),
        live_pitch=36, live_start_tick=0,
    )
    timeline = pygame.Rect(0, 0, 160, 100)

    def positions(channel, beat, mode: Literal["fixed", "auto"] = "auto"):
        renderer = Pygame()
        _draw_note_lane(renderer, Surface(), channel, (1, 2, 3), timeline,
                        beat, set(), Font(), mode)
        return [(rect.x, rect.centery, kwargs) for color, rect, kwargs in renderer.draw.notes
                if color == (1, 2, 3) or color == (230, 238, 244)]

    # The high note is outside the first view, but still determines the scale.
    first = positions(channel, 0)
    assert any(y == 90 for _, y, kwargs in first if kwargs.get("border_radius"))
    assert any(y == 90 for _, y, kwargs in first if kwargs.get("width") == 1)
    later = positions(channel, 24)
    assert any(y == 10 for _, y, kwargs in later if kwargs.get("border_radius"))
    other = replace(channel, channel_id="channel-2", intervals=(interval(3, 0, 36),),
                    live_pitch=None)
    assert positions(other, 0)[0][1] == 50
    assert positions(replace(channel, intervals=(interval(1, 0, 36),)), 0)[0][1] == 50
    assert positions(channel, 0, "fixed")[0][1] == 50
    assert positions(replace(channel, intervals=(interval(1, 0, 0), interval(2, 24 * 960, 127))),
                     0)[0][1] == 90
    empty = replace(channel, intervals=())
    assert positions(empty, 0)[0][1] == 50
    single = replace(channel, intervals=(interval(1, 0, 36),), live_pitch=127)
    assert any(y == 10 for _, y, kwargs in positions(single, 0)
               if kwargs.get("width") == 1)


def test_footer_configuration_spreads_fields_and_truncates_when_narrow():
    class Font:
        def size(self, text):
            return (len(text) * 5, 10)

        def render(self, text, antialias, color):
            return text

    class Screen:
        def __init__(self):
            self.items = []

        def blit(self, text, position):
            self.items.append((text, position))

    font = Font()
    screen = Screen()
    _draw_footer_configuration(screen, "BEAT 0 | REC IDLE | START NOW", font, 200, 30)

    assert screen.items[0] == ("BEAT 0", (20, 30))
    assert screen.items[-1] == ("START NOW", (175, 30))
    assert [text for text, _ in screen.items] == [
        "BEAT 0", " | ", "REC IDLE", " | ", "START NOW"
    ]
    for (text, (x, _)), (_, (next_x, _)) in zip(screen.items, screen.items[1:]):
        assert x + font.size(text)[0] <= next_x

    narrow_screen = Screen()
    _draw_footer_configuration(narrow_screen, "BEAT 0 | REC IDLE | START NOW", font, 60, 30)
    assert len(narrow_screen.items) == 1
    text, (x, _) = narrow_screen.items[0]
    assert text.endswith("...")
    assert x + font.size(text)[0] <= 20 + 60


def test_footer_text_truncation_uses_pixel_width_and_handles_narrow_width():
    class Font:
        def size(self, text):
            return (len(text) * 5, 10)

    font = Font()

    assert _truncate_text("short", font, 30) == "short"
    truncated = _truncate_text("a long footer line", font, 30)
    assert truncated.endswith("...")
    assert font.size(truncated)[0] <= 30
    assert _truncate_text("text", font, 15) == "..."
    assert _truncate_text("text", font, 10) == ""
    assert _truncate_text("text", font, 0) == ""


@pytest.mark.parametrize("save_succeeds", [True, False])
def test_session_switch_offers_save_and_waits_for_success(monkeypatch, save_succeeds):
    pygame = pytest.importorskip("pygame")
    from py_seq import pygame_gui as gui

    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    routes = tuple(MidiRoute(str(i), i, CollectingMidiSink()) for i in range(4))
    session = FourChannelSession((0, 0, 0, 0), 120, routes)
    snapshot = FourChannelGuiRuntime(session).get_snapshot()

    class Runtime:
        lifecycle = "running"
        shutdown_timeout = 1
        requests = []
        notifications = []

        def start(self):
            pass

        def close(self, **kwargs):
            session.close()

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            notifications, self.notifications = self.notifications, []
            return notifications

        def submit(self, kind, **kwargs):
            self.requests.append((kind, kwargs))
            request_id = len(self.requests)
            if kind is GuiIntentKind.SESSION_SAVE:
                self.notifications.append(GuiNotification(
                    request_id,
                    "session_saved" if save_succeeds else "session_save_failed",
                    "Saved" if save_succeeds else "Save failed",
                    "info" if save_succeeds else "error",
                ))
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"
            return request_id

    def key(code, text=""):
        return pygame.event.Event(pygame.KEYDOWN, key=code, unicode=text)

    def enter(text):
        return [key(0, char) for char in text] + [key(pygame.K_RETURN)]

    events = iter([
        [key(pygame.K_ESCAPE)] + enter("channels 2"),
        enter("session save keep"),
        [] if save_succeeds else enter("cancel"),
        [pygame.event.Event(pygame.QUIT)],
    ])
    monkeypatch.setattr(pygame.event, "get", lambda: next(events))
    frames = []
    monkeypatch.setattr(gui, "_draw_ui", lambda *args: frames.append(args))
    runtime = Runtime()
    gui.run_gui(cast(FourChannelGuiRuntime, runtime), fps=1000)
    assert "Save current session" in frames[0][-1]
    expected = [GuiIntentKind.SESSION_SAVE]
    if save_succeeds:
        expected.append(GuiIntentKind.CHANNEL_MODE)
    expected.append(GuiIntentKind.SHUTDOWN)
    assert [kind for kind, _ in runtime.requests] == expected


@pytest.mark.parametrize("size", [(800, 600), (1024, 600), (1920, 1080)])
def test_compact_layout_keeps_buttons_and_feedback_inside_screen(size, monkeypatch):
    pygame = pytest.importorskip("pygame")
    from py_seq import pygame_gui as gui
    from py_seq.ui import renderer

    pygame.font.init()
    font = pygame.font.SysFont("dejavusansmono", 12, bold=True)
    title = pygame.font.SysFont("dejavusansmono", 22, bold=True)
    fonts = {"title": title, "small": font, "small_bold": font, "note": font}
    screen = pygame.Surface(size)
    channel = GuiChannelSnapshot(
        channel_id="channel-1", name="OUT", midi_channel=0, bank_msb=0, program=0,
        loop_length_ticks=0, phase_origin_tick=0, tape_revision=0, intervals=(),
    )
    controls = tuple(
        PluginControlState(
            f"F{index}", "plugin", "action", "LONG ACTION LABEL", "100",
            index != 3, index == 2, "action", faulted=index == 4,
        )
        for index in range(1, 9)
    )
    snapshot = GuiSnapshot(
        revision=1,
        transport=GuiTransportSnapshot(
            position_ticks=0, tempo_bpm=120, playing=False, sampled_at_ns=0, epoch=0,
        ),
        selected_channel_id="channel-1", recording_armed=False, recording_state="IDLE",
        recording_start_mode="IMMEDIATE", recording_stop_mode="IMMEDIATE",
        recording_reference_channel_id=None, overwrite_channel_id=None,
        channels=tuple(replace(channel, channel_id=f"channel-{i}") for i in range(1, 5)),
        input_connected=False, lifecycle="running", notification_overflow_count=0,
        midi_input_overflow_count=0,
        plugin_ui=PluginUIState("PROFILE", "ACTIVE", controls),
    )
    feedback = CompositionFeedback(
        "CH 1", (Keycap("Y", "FWD", (76, 166, 160)),),
        "Awaiting quantity or unit", "pending",
    )
    rectangles = []
    texts = []
    draw_text = renderer._draw_text

    def capture_text(surface, text, text_font, color, position):
        texts.append((text, text_font, position))
        draw_text(surface, text, text_font, color, position)

    def capture_rect(surface, color, rect, *args, **kwargs):
        rectangles.append((color, pygame.Rect(rect), args))
        return pygame.draw.rect(surface, color, rect, *args, **kwargs)

    fake_pygame = SimpleNamespace(
        Rect=pygame.Rect,
        draw=SimpleNamespace(rect=capture_rect, line=pygame.draw.line),
    )
    monkeypatch.setattr(renderer, "_draw_text", capture_text)
    monkeypatch.setattr(renderer, "_draw_note_lane", lambda *args: None)
    gui._draw_ui(
        fake_pygame, screen, fonts, snapshot, 0, False, False, "", "Ready", set(),
        composition_feedback=feedback,
    )

    button_y = size[1] - 78
    buttons = [(color, rect) for color, rect, args in rectangles if rect.y == button_y and not args]
    assert len(buttons) == 8
    assert [color for color, _ in buttons[:4]] == [
        gui.PLUGIN_AVAILABLE, gui.PLUGIN_ACTIVE, gui.PLUGIN_DISABLED, gui.PLUGIN_DISABLED,
    ]
    assert all(rect.right <= size[0] - 10 for _, rect in buttons)
    borders = [color for color, rect, args in rectangles if rect.y == button_y and args]
    assert borders[3] == gui.LOOP_BOUNDARY
    button_texts = [text for text, _, (_, y) in texts if y == button_y + 4]
    assert [text.split()[0] for text in button_texts] == [f"F{i}" for i in range(1, 9)]
    assert any(text == "Ready" for text, _, _ in texts)
    assert any(text == "FWD" for text, _, _ in texts)
    assert all(
        x >= 0 and y >= 0 and x + text_font.size(text)[0] <= size[0]
        and y + text_font.get_height() <= size[1]
        for text, text_font, (x, y) in texts
    )
    lanes = [
        rect for color, rect, args in rectangles
        if color == gui.PANEL and not args and rect.x == 10 and rect.width == size[0] - 20
    ]
    assert len(lanes) == 4 and lanes[-1].bottom <= button_y - 5

    rectangles.clear()
    texts.clear()
    gui._draw_ui(
        fake_pygame, screen, fonts,
        replace(snapshot, mute_all=True, midi_in_no_clock=True, record_mode="ERASE_GESTURE",
                coalesce=True),
        0, False, True, "", "", set(),
    )
    buttons = [(color, rect) for color, rect, args in rectangles if rect.y == button_y and not args]
    assert buttons[0][0] == gui.PLUGIN_DISABLED
    header = sorted(
        (x, x + text_font.size(text)[0])
        for text, text_font, (x, y) in texts if y == 21 and text
    )
    assert all(end <= next_start for (_, end), (next_start, _) in zip(header, header[1:]))
    assert any(text.startswith("MIDI IN --") for text, _, _ in texts)

    rectangles.clear()
    texts.clear()
    gui._draw_ui(
        fake_pygame, screen, fonts,
        replace(snapshot, channels=snapshot.channels[:2]),
        0, False, False, "", "Ready", set(),
    )
    assert any(text == "PLUGIN FEEDBACK" for text, _, _ in texts)
    lanes_and_panel = [
        rect for color, rect, args in rectangles
        if color == gui.PANEL and not args and rect.x == 10 and rect.width == size[0] - 20
    ]
    assert len(lanes_and_panel) == 3
    assert lanes_and_panel[1].bottom < lanes_and_panel[2].top
    assert lanes_and_panel[2].bottom <= button_y


def test_uninitialized_loop_has_safe_display_label():
    assert _loop_label(1, 0) == "--:-- ( --%)"
    assert _loop_label(0, 4).endswith("(  0%)")
    assert _loop_label(3.99, 4).endswith("( 99%)")


def test_removed_intervals_clear_all_matching_recent_occurrences_safely():
    recent = {
        ("channel-1", 10, 0),
        ("channel-1", 10, 1),
        ("channel-1", 11, 0),
        ("channel-2", 10, 0),
    }

    _handle_notification(
        GuiNotification(
            request_id=1,
            kind="tape_changed",
            message="Channel 1 tape changed",
            channel_id="channel-1",
            tick=960,
            removed_interval_ids=(10, 11),
        ),
        recent,
    )

    assert recent == {("channel-2", 10, 0)}


def test_changed_occurrences_are_recorded_from_host_cycle_indices():
    recent: set[tuple[str, int, int]] = set()

    _handle_notification(
        GuiNotification(
            request_id=1,
            kind="tape_changed",
            message="Channel 1 tape changed",
            channel_id="channel-1",
            tick=960,
            changed_occurrences=((7, 2), (7, 3)),
        ),
        recent,
    )

    assert recent == {("channel-1", 7, 2), ("channel-1", 7, 3)}


def test_uninitialized_pygame_lane_draws_grid_without_loop_arithmetic():
    real_pygame = pytest.importorskip("pygame")

    class Draw:
        def __init__(self):
            self.lines = []

        def line(self, *args):
            self.lines.append(args)

    class FakePygame:
        Rect = real_pygame.Rect

        def __init__(self):
            self.draw = Draw()

    class Surface:
        def __init__(self):
            self.clips = []
            self.clip = real_pygame.Rect(10, 0, 50, 20)

        def get_clip(self):
            return self.clip

        def set_clip(self, clip):
            self.clips.append(clip)
            self.clip = clip

    class Timeline:
        x = left = y = 0
        width = 100
        right = 100
        top = 0
        bottom = 20

    pygame = FakePygame()
    channel = GuiChannelSnapshot(
        channel_id="channel-1",
        name="OUT",
        midi_channel=0,
        bank_msb=0,
        program=0,
        loop_length_ticks=0,
        phase_origin_tick=0,
        tape_revision=0,
        intervals=(),
    )
    surface = Surface()
    timeline = Timeline()

    _draw_note_lane(
        pygame,
        surface,
        channel,
        (100, 120, 140),
        timeline,
        0,
        set(),
        None,
    )

    assert surface.clips == [real_pygame.Rect(10, 0, 50, 20)] * 2
    assert surface.get_clip() == real_pygame.Rect(10, 0, 50, 20)
    assert any(line[1] == PLAYHEAD and line[4] == 2 for line in pygame.draw.lines)
    assert not any(line[1] == LOOP_BOUNDARY for line in pygame.draw.lines)

    _draw_note_lane(
        pygame,
        surface,
        replace(channel, loop_definition_active=True),
        (100, 120, 140),
        timeline,
        0,
        set(),
        None,
    )

    assert sum(line[1] == LOOP_BOUNDARY for line in pygame.draw.lines) == 1


@pytest.mark.parametrize("immediate", [False, True])
@pytest.mark.parametrize("offset", [960, 2880])
def test_phase_origin_markers_follow_stored_offset_and_resets(immediate, offset):
    from py_seq.pygame_gui import PHASE_ORIGIN

    class Draw:
        def __init__(self):
            self.lines = []

        def line(self, *args):
            self.lines.append(args)

    class FakePygame:
        def __init__(self):
            self.draw = Draw()

    class Surface:
        def get_clip(self):
            return None

        def set_clip(self, clip):
            pass

    class Timeline:
        x = left = y = top = 0
        width = right = 15360
        bottom = 20

    routes = tuple(
        MidiRoute(str(index), index, CollectingMidiSink()) for index in range(4)
    )
    session = FourChannelSession(
        (3840, 0, 0, 0), 120, (routes[0], routes[1], routes[2], routes[3])
    )
    runtime = FourChannelGuiRuntime(session)
    timeline = Timeline()

    def draw():
        channel = runtime._channel_snapshot(0)
        pygame = FakePygame()
        _draw_note_lane(
            pygame, Surface(), channel, (100, 120, 140), timeline, 0, set(), None
        )
        return channel, pygame.draw.lines

    try:
        _, lines = draw()
        assert not any(line[1] == PHASE_ORIGIN for line in lines)

        session.set_phase_offset(0, offset, immediate=immediate)
        channel, lines = draw()
        assert channel.phase_origin_tick == (-offset if immediate else 0)
        view_start = -16 * 0.35
        source_x = _beat_to_x(channel.phase_origin_tick / 960, view_start, timeline)
        offset_x = _beat_to_x(
            (channel.phase_origin_tick + offset) / 960, view_start, timeline
        )
        assert any(line[1] == LOOP_BOUNDARY and line[2][0] == source_x for line in lines)
        assert any(line[1] == PHASE_ORIGIN and line[2][0] == offset_x for line in lines)
        assert any(
            line[1] == PHASE_ORIGIN and line[2][0] == offset_x + 3840
            for line in lines
        )

        session.reset(0)
        channel, lines = draw()
        assert channel.phase_origin_tick == -offset
        playhead_index = next(i for i, line in enumerate(lines) if line[1] == PLAYHEAD)
        assert any(
            line[1] == PHASE_ORIGIN and line[2][0] == round(timeline.width * 0.35)
            for line in lines[playhead_index + 1 :]
        )

        session.reset(0, hard=True)
        _, lines = draw()
        assert not any(line[1] == PHASE_ORIGIN for line in lines)
    finally:
        runtime.close()


@pytest.mark.parametrize(
    "start_mode", [RecordingStartMode.IMMEDIATE, RecordingStartMode.NEXT_BEAT]
)
def test_recorded_stop_boundary_matches_reset_aligned_grid(start_mode):
    class Draw:
        def __init__(self):
            self.lines = []

        def line(self, *args):
            self.lines.append(args)

    class FakePygame:
        def __init__(self):
            self.draw = Draw()

    class Surface:
        def get_clip(self):
            return None

        def set_clip(self, clip):
            pass

    class Timeline:
        x = left = y = top = 0
        width = right = 15360
        bottom = 20

    routes = tuple(
        MidiRoute(str(index), index, CollectingMidiSink()) for index in range(4)
    )
    session = FourChannelSession(
        (0, 0, 0, 0), 120, (routes[0], routes[1], routes[2], routes[3])
    )
    session.toggle_transport()
    session.advance(200)
    session.reset(200)
    session.advance(300)
    session.configure_recording_sync(
        start_mode=start_mode, stop_mode=RecordingStopMode.NEXT_BEAT
    )
    session.set_recording_armed(True)
    session.advance(1300)
    session.request_recording_stop()
    session.advance(2120)

    snapshot = FourChannelGuiRuntime(session).get_snapshot()
    channel = snapshot.channels[0]
    assert snapshot.transport.position_ticks == 1920
    assert channel.phase_origin_tick + channel.loop_length_ticks == 1920
    assert channel.loop_length_ticks == (
        1820 if start_mode is RecordingStartMode.IMMEDIATE else 960
    )

    pygame = FakePygame()
    timeline = Timeline()
    display_beats = snapshot.transport.position_ticks / 960
    _draw_note_lane(
        pygame,
        Surface(),
        channel,
        (100, 120, 140),
        timeline,
        display_beats,
        set(),
        None,
    )
    view_start = display_beats - 16 * 0.35
    stop_x = _beat_to_x(2, view_start, timeline)
    assert any(line[1] == GRID and line[2][0] == stop_x for line in pygame.draw.lines)
    assert any(
        line[1] == LOOP_BOUNDARY and line[2][0] == stop_x
        for line in pygame.draw.lines
    )
    if start_mode is RecordingStartMode.NEXT_BEAT:
        start_x = _beat_to_x(1, view_start, timeline)
        assert any(
            line[1] == GRID and line[2][0] == start_x
            for line in pygame.draw.lines
        )
    session.close()


def test_reset_draws_free_recorded_loop_origin_on_beat_zero_grid():
    class Draw:
        def __init__(self):
            self.lines = []

        def line(self, *args):
            self.lines.append(args)

    class FakePygame:
        def __init__(self):
            self.draw = Draw()

    class Surface:
        def get_clip(self):
            return None

        def set_clip(self, clip):
            pass

    class Timeline:
        x = left = y = top = 0
        width = right = 15360
        bottom = 20

    routes = tuple(
        MidiRoute(str(index), index, CollectingMidiSink()) for index in range(4)
    )
    session = FourChannelSession(
        (0, 960, 600, 800), 120, (routes[0], routes[1], routes[2], routes[3])
    )
    session.toggle_transport()
    session.advance(480)
    session.set_recording_armed(True)
    session.process_midi_message(
        mido.Message("note_on", channel=0, note=60, velocity=90), 500
    )
    session.process_midi_message(
        mido.Message("note_off", channel=0, note=60, velocity=0), 550
    )
    session.advance(1680)
    session.set_recording_armed(False)
    session.reset(2000)

    snapshot = FourChannelGuiRuntime(session).get_snapshot()
    channel = snapshot.channels[0]
    assert snapshot.transport.position_ticks == 0
    assert channel.phase_origin_tick == 0
    assert channel.loop_length_ticks == 1200
    assert tuple(
        (interval.start, interval.duration, interval.pitch)
        for interval in channel.intervals
    ) == ((20, 50, 60),)

    pygame = FakePygame()
    timeline = Timeline()
    _draw_note_lane(
        pygame,
        Surface(),
        replace(channel, intervals=()),
        (100, 120, 140),
        timeline,
        snapshot.transport.position_ticks / 960,
        set(),
        None,
    )
    playhead_x = round(timeline.width * 0.35)
    assert any(
        line[1] == GRID and line[2][0] == playhead_x
        for line in pygame.draw.lines
    )
    assert any(
        line[1] == LOOP_BOUNDARY and line[2][0] == playhead_x
        for line in pygame.draw.lines
    )
    session.close()


def test_valid_loop_stored_note_keeps_its_existing_screen_geometry():
    class Rect:
        def __init__(self, x, y, width, height):
            self.x = x
            self.y = y
            self.width = width
            self.height = height

        @property
        def left(self):
            return self.x

        @property
        def right(self):
            return self.x + self.width

        @property
        def top(self):
            return self.y

        @property
        def bottom(self):
            return self.y + self.height

    class Draw:
        def __init__(self):
            self.rectangles = []
            self.lines = []

        def line(self, *args):
            self.lines.append(args)

        def rect(self, surface, color, rect, **kwargs):
            self.rectangles.append((surface, color, rect, kwargs))

    class FakePygame:
        def __init__(self):
            self.Rect = Rect
            self.draw = Draw()

    class Surface:
        def __init__(self):
            self.clips = []
            self.clip = None

        def get_clip(self):
            return self.clip

        def set_clip(self, clip):
            self.clips.append(clip)
            self.clip = clip

    class NoteFont:
        def size(self, text):
            assert text
            return (100, 10)

    pygame = FakePygame()
    timeline = Rect(10, 10, 160, 100)
    channel = GuiChannelSnapshot(
        channel_id="channel-1",
        name="OUT",
        midi_channel=0,
        bank_msb=0,
        program=0,
        loop_length_ticks=3840,
        phase_origin_tick=0,
        tape_revision=0,
        intervals=(
            VoiceInterval(
                id=1,
                start=480,
                duration=960,
                pitch=54,
                velocity=100,
                gesture_id=1,
            ),
        ),
    )
    surface = Surface()

    _draw_note_lane(
        pygame,
        surface,
        channel,
        (100, 120, 140),
        timeline,
        1,
        {("channel-1", 1, 0)},
        NoteFont(),
    )

    assert any(
        drawn_surface is surface
        and color == (100, 120, 140)
        and (rect.x, rect.y, rect.width, rect.height) == (61, 51, 10, 18)
        and kwargs.get("border_radius") == 3
        for drawn_surface, color, rect, kwargs in pygame.draw.rectangles
    )
    assert surface.get_clip() is None
    assert len(surface.clips) == 4
    assert surface.clips[0] is timeline
    assert surface.clips[2] is timeline
    assert surface.clips[3] is None


@pytest.mark.parametrize(
    ("input_bpm", "no_clock", "expected_text"),
    [
        (None, False, "MIDI IN BPM ---"),
        (120, False, "MIDI IN BPM 120"),
        (889, True, "MIDI IN BPM 889 (no clock)"),
    ],
)
def test_zero_tempo_uses_beats_and_title_bar_displays_input_bpm(
    input_bpm, no_clock, expected_text
):
    class Rect:
        def __init__(self, x, y, width, height):
            self.x = x
            self.y = y
            self.width = width
            self.height = height

        @property
        def left(self):
            return self.x

        @property
        def right(self):
            return self.x + self.width

        @property
        def top(self):
            return self.y

        @property
        def bottom(self):
            return self.y + self.height

    class Draw:
        def __init__(self):
            self.lines = []
            self.rectangles = []

        def line(self, *args):
            self.lines.append(args)

        def rect(self, *args, **kwargs):
            self.rectangles.append((args, kwargs))

    class FakePygame:
        def __init__(self):
            self.Rect = Rect
            self.draw = Draw()

    class Font:
        def __init__(self):
            self.colors = {}

        def render(self, text, *args):
            assert args
            self.colors[text] = args[-1]
            return text

        def size(self, text):
            return (len(text) * 6, 12)

    class Screen:
        def __init__(self):
            self.texts = []
            self.placements = {}
            self.blits = []
            self.clip = None

        def get_size(self):
            return (800, 600)

        def fill(self, color):
            self.fill_color = color

        def blit(self, text, position):
            assert position
            self.texts.append(text)
            self.placements[text] = position
            self.blits.append((text, position))

        def get_clip(self):
            return self.clip

        def set_clip(self, clip):
            self.clip = clip

    channel = GuiChannelSnapshot(
        channel_id="channel-1",
        name="OUT",
        midi_channel=0,
        bank_msb=0,
        program=0,
        loop_length_ticks=3840,
        phase_origin_tick=0,
        tape_revision=0,
        intervals=(),
    )
    snapshot = GuiSnapshot(
        revision=1,
        transport=GuiTransportSnapshot(
            position_ticks=0,
            tempo_bpm=0,
            playing=False,
            sampled_at_ns=0,
            epoch=0,
        ),
        selected_channel_id="channel-1",
        recording_armed=False,
        recording_state="RECORDING",
        recording_start_mode="IMMEDIATE",
        recording_stop_mode="IMMEDIATE",
        recording_reference_channel_id=None,
        overwrite_channel_id=None,
        channels=(
            replace(channel, loop_definition_active=True),
            replace(channel, channel_id="channel-2", loop_length_ticks=0),
            replace(channel, channel_id="channel-3", loop_length_ticks=0),
            replace(channel, channel_id="channel-4", loop_length_ticks=0),
        ),
        input_connected=False,
        lifecycle="running",
        notification_overflow_count=0,
        midi_input_overflow_count=0,
        midi_in_bpm=input_bpm,
        midi_in_no_clock=no_clock,
    )
    font = Font()
    screen = Screen()
    pygame = FakePygame()

    _draw_ui(
        pygame,
        screen,
        {"title": font, "small": font, "small_bold": font, "note": font},
        snapshot,
        0,
        True,
        False,
        "",
        "",
        set(),
    )

    assert any("LOOP 4 BEATS   PHASE 0" in text for text in screen.texts)
    assert expected_text in screen.texts
    assert "0 BPM" in screen.texts
    status_text = "MIDI IN --  OUT 0/4"
    assert status_text in screen.texts
    assert (
        screen.placements[expected_text][0] + font.size(expected_text)[0]
        < screen.placements[status_text][0]
    )
    assert sum(line[1] == LOOP_BOUNDARY for line in pygame.draw.lines) == 1
    assert any(
        len(rectangle_call[0]) > 2
        and rectangle_call[0][0] is screen
        and rectangle_call[0][2].width == 0
        and rectangle_call[0][2].height == 3
        for rectangle_call in pygame.draw.rectangles
    )
    assert sum(
        len(line) > 4 and line[1] == PLAYHEAD and line[4] == 2
        for line in pygame.draw.lines
    ) == 4

    _draw_ui(
        pygame,
        screen,
        {"title": font, "small": font, "small_bold": font, "note": font},
        snapshot,
        0,
        True,
        True,
        "mi",
        "",
        set(),
        "midi",
    )
    assert "CHAN 1> mi" in screen.texts
    assert "  [Tab: midi]" in screen.texts

    screen.texts.clear()
    screen.placements.clear()
    screen.blits.clear()
    _draw_ui(
        pygame,
        screen,
        {"title": font, "small": font, "small_bold": font, "note": font},
        replace(
            snapshot,
            skipped_channel_ids=("channel-1", "channel-2"),
            muted_channel_ids=("channel-1", "channel-3"),
        ),
        0,
        False,
        False,
        "",
        "",
        set(),
    )
    assert "SKIPPED / MUTED / RECORDING" in screen.texts
    assert "SKIPPED" in screen.texts
    assert "MUTED" in screen.texts
    assert font.colors["SKIPPED / MUTED / RECORDING"] == LOOP_BOUNDARY
    assert font.colors["SKIPPED"] == LOOP_BOUNDARY
    assert screen.placements["SKIPPED / MUTED / RECORDING"][0] + font.size(
        "SKIPPED / MUTED / RECORDING"
    )[0] == 800 - 10 - 12
    metadata = next(text for text in screen.texts if text.startswith("A OUT"))
    assert screen.placements[metadata][0] + font.size(metadata)[0] < (
        screen.placements["SKIPPED / MUTED / RECORDING"][0]
    )

    screen.blits.clear()
    _draw_ui(
        pygame, screen,
        {"title": font, "small": font, "small_bold": font, "note": font},
        replace(
            snapshot,
            channels=tuple(
                replace(item, can_undo=index in (0, 2))
                for index, item in enumerate(snapshot.channels)
            ),
        ),
        0, False, False, "", "", set(),
    )
    indicators = [position for text, position in screen.blits if text == "UNDO"]
    assert len(indicators) == 2
    assert indicators[0][0] == indicators[1][0]
    assert indicators[0][1] != indicators[1][1]

    for mode, label, lane_label in (
        ("OVERWRITE", "OVERWRITE", "OVERWRITE"),
        ("REPLACE_PITCH", "REPLACE", "PITCH REPLACE"),
        ("OVERDUB", None, "RECORDING"),
    ):
        screen.texts.clear()
        screen.placements.clear()
        _draw_ui(
            pygame,
            screen,
            {"title": font, "small": font, "small_bold": font, "note": font},
            replace(
                snapshot,
                record_mode=mode,
                overwrite_channel_id="channel-1" if mode == "OVERWRITE" else None,
                pitch_replace_channel_id="channel-1" if mode == "REPLACE_PITCH" else None,
            ),
            0, False, False, "", "", set(),
        )
        assert lane_label in screen.texts
        if label is not None:
            position = next(position for text, position in screen.blits if text == label and position[1] == 21)
            assert screen.placements[expected_text][0] + font.size(expected_text)[0] < position[0]
            assert position[0] + font.size(label)[0] < screen.placements[status_text][0]
        else:
            assert "REPLACE" not in screen.texts and "OVERWRITE" not in screen.texts
