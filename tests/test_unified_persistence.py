import json
from typing import cast

import mido
import pytest

from midi_output import CollectingMidiSink
from py_seq.four_channel_session import FourChannelSession, MidiRoute
from py_seq.midi_realtime import MidiOutputMode
from py_seq.plugin_api import PluginConfiguration, PluginHost, PluginRegistry
from py_seq.gui_runtime import FourChannelGuiRuntime, GuiIntent, GuiIntentKind, SaveRequest
from py_seq.session_persistence import (
    load_profile,
    load_session_save,
    save_profile,
    save_session_save,
    suggest_numbered_base,
)
from plugins.diagnostic import DIAGNOSTIC_DEFINITION
from plugins.entropy_echo import PLUGIN_DEFINITION as ECHO_DEFINITION
from tape import IntervalInsert, TapeOverlapError


def test_echo_session_round_trip_restores_tape_and_config_but_not_decay(tmp_path):
    sink = CollectingMidiSink()
    session = FourChannelSession(
        (100, 100), 120, (MidiRoute("A", 0, sink), MidiRoute("B", 1, sink))
    )
    interval = session.tape(1).insert(IntervalInsert(0, 10, 60, 100, 1))
    registry = PluginRegistry()
    registry.register(ECHO_DEFINITION)
    host = PluginHost(registry, channel_count=lambda: session.channel_count)
    host.configure((PluginConfiguration("entropy_echo", True, {"retention": 0.5}),))
    host.observe_recurrence(1, interval, 0)
    host.observe_recurrence(1, interval, 100)
    assert host.transform_velocity(100, 1, interval) == 50
    path = tmp_path / "echo.session.json"
    save_session_save(session, path, plugin_host=host)

    load_session_save(session, path, host)

    restored = session.tape(1).intervals()[0]
    assert restored.velocity == 100
    assert host.configurations()[0].config["retention"] == 0.5
    assert host.transform_velocity(100, 1, restored) == 100
    host.shutdown()
    session.close()


@pytest.mark.parametrize("save", [save_profile, save_session_save])
@pytest.mark.parametrize("kind", [GuiIntentKind.PROFILE_LOAD, GuiIntentKind.SESSION_LOAD])
@pytest.mark.parametrize("count", [2, 4])
@pytest.mark.parametrize("clock", list(MidiOutputMode))
@pytest.mark.parametrize("transport", list(MidiOutputMode))
def test_runtime_load_restores_saved_midi_modes(
    tmp_path, monkeypatch, save, kind, count, clock, transport
):
    monkeypatch.chdir(tmp_path)
    sink = CollectingMidiSink()
    target = FourChannelSession(
        (960, 960), 120, (MidiRoute("A", 0, sink, 0), MidiRoute("B", 1, sink, 0))
    )
    source = FourChannelSession(
        (960,) * count, 180,
        tuple(MidiRoute(str(i), i, CollectingMidiSink(), 0) for i in range(count)),
    )
    suffix = "profile" if save is save_profile else "session"
    path = tmp_path / "saves" / f"test.{suffix}.json"
    save(source, path, midi_clock_mode=clock.value, midi_transport_mode=transport.value)
    runtime = FourChannelGuiRuntime(target, clock_ns=lambda: 0)
    runtime._apply_intent(GuiIntent(1, 0, kind, value="test"), 0)

    snapshot = runtime._make_snapshot(0)
    assert snapshot.midi_clock_mode == clock.name
    assert snapshot.midi_transport_mode == transport.name
    assert snapshot.midi_clock_active is (clock is MidiOutputMode.ON)
    assert snapshot.midi_transport_active is (transport is MidiOutputMode.ON)
    assert sink.messages == [mido.Message("start" if transport is MidiOutputMode.ON else "stop")]
    source.close()
    runtime.close()


@pytest.mark.parametrize("kind", [GuiIntentKind.PROFILE_LOAD, GuiIntentKind.SESSION_LOAD])
@pytest.mark.parametrize("failure", ["plugin", "midi"])
def test_failed_load_does_not_change_midi_modes_or_send_messages(tmp_path, monkeypatch, kind, failure):
    monkeypatch.chdir(tmp_path)
    sink = CollectingMidiSink()
    target = FourChannelSession(
        (960, 960), 120, (MidiRoute("A", 0, sink, 0), MidiRoute("B", 1, sink, 0))
    )
    runtime = FourChannelGuiRuntime(target, clock_ns=lambda: 0)
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.MIDI_OUTPUT, value="transport on"), 0)
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.MIDI_OUTPUT, value="clock on"), 0)
    sink.messages.clear()
    path = tmp_path / "saves" / "bad.profile.json"
    save_profile(target, path, midi_clock_mode="off", midi_transport_mode="off")
    data = json.loads(path.read_text())
    if failure == "plugin":
        data["plugins"] = [{"id": "missing", "enabled": True, "config": {}}]
    else:
        data["midi"]["transport"] = "invalid"
    path.write_text(json.dumps(data))

    with pytest.raises(ValueError):
        runtime._apply_intent(GuiIntent(3, 0, kind, value="bad"), 0)
    assert runtime._midi_realtime.clock_mode is MidiOutputMode.ON
    assert runtime._midi_realtime.transport_mode is MidiOutputMode.ON
    assert sink.messages == []
    runtime.close()


def test_load_reports_midi_send_failure_without_claiming_load_failed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    class BrokenSink:
        def send(self, message):
            raise OSError("disconnected")

    sink = BrokenSink()
    target = FourChannelSession(
        (960, 960), 120, (MidiRoute("A", 0, sink, 0), MidiRoute("B", 1, sink, 0))
    )
    runtime = FourChannelGuiRuntime(target, clock_ns=lambda: 0)
    save_profile(target, tmp_path / "saves" / "new.profile.json",
                 midi_clock_mode="on", midi_transport_mode="on")
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.PROFILE_LOAD, value="new"), 0)
    assert runtime._midi_realtime.clock_mode is MidiOutputMode.ON
    assert runtime._midi_realtime.transport_mode is MidiOutputMode.ON
    assert any("failed to send MIDI start" in item.message and item.severity == "warning"
               for item in runtime.drain_notifications())
    assert runtime._make_snapshot(0).profile_base_name == "new"
    runtime.close()


def test_runtime_save_and_load_restores_auto_clock_and_transport_behavior(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sink = CollectingMidiSink()
    session = FourChannelSession(
        (960, 960), 120, (MidiRoute("A", 0, sink, 0), MidiRoute("B", 1, sink, 0))
    )
    runtime = FourChannelGuiRuntime(session, clock_ns=lambda: 0)
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.MIDI_OUTPUT, value="clock auto"), 0)
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.MIDI_OUTPUT, value="transport auto"), 0)
    runtime._apply_intent(GuiIntent(3, 0, GuiIntentKind.SESSION_SAVE, value=SaveRequest("live")), 0)
    runtime._apply_intent(GuiIntent(4, 0, GuiIntentKind.MIDI_OUTPUT, value="clock off"), 0)
    runtime._apply_intent(GuiIntent(5, 0, GuiIntentKind.MIDI_OUTPUT, value="transport off"), 0)
    sink.messages.clear()

    runtime._apply_intent(GuiIntent(6, 0, GuiIntentKind.PROFILE_LOAD, value="live"), 0)
    assert sink.messages == [mido.Message("stop")]
    assert not runtime._midi_realtime.clock_active
    runtime._apply_intent(GuiIntent(7, 0, GuiIntentKind.TRANSPORT, value=True), 0)
    assert runtime._midi_realtime.clock_active
    runtime._midi_realtime.process_due(
        now_ns=20_833_333, through_ns=20_833_333, advance_before=lambda _: None
    )
    assert sink.messages == [mido.Message("stop"), mido.Message("start"), mido.Message("clock")]
    runtime._apply_intent(GuiIntent(8, 20_833_333, GuiIntentKind.TRANSPORT, value=False), 40)
    assert not runtime._midi_realtime.clock_active
    assert sink.messages[-1] == mido.Message("stop")
    runtime.close()


def make_performance(bpm=120):
    sink = CollectingMidiSink()
    session = FourChannelSession(
        (960, 960), bpm, (MidiRoute("A", 0, sink), MidiRoute("B", 1, sink))
    )
    registry = PluginRegistry()
    registry.register(DIAGNOSTIC_DEFINITION)
    return session, PluginHost(registry)


@pytest.mark.parametrize(
    ("load", "failure"),
    [
        (load_profile, "plugin"),
        (load_profile, "note"),
        (load_session_save, "plugin"),
        (load_session_save, "note"),
        (load_session_save, "overlap"),
    ],
)
def test_failed_unified_load_preserves_session_and_plugin(tmp_path, load, failure):
    source, source_host = make_performance(200)
    target, target_host = make_performance()
    target.tape(0).insert(IntervalInsert(10, 10, 60, 90, 1))
    target_host.configure((PluginConfiguration("DIAGNOSTIC", True),))
    path = tmp_path / "source.session.json"
    save_session_save(source, path, plugin_host=source_host)
    data = json.loads(path.read_text())
    if failure == "plugin":
        data["plugins"] = [{"id": "missing", "enabled": True, "config": {}}]
    elif failure == "note":
        data["channels"][1]["length_ticks"] = -1
    else:
        data["channels"][0]["notes"] = [
            {"start": 10, "duration": 30, "pitch": 60, "velocity": 90, "gesture_id": 1},
            {"start": 20, "duration": 30, "pitch": 62, "velocity": 90, "gesture_id": 2},
        ]
    path.write_text(json.dumps(data))
    before = target.tape(0).snapshot()
    with pytest.raises((ValueError, KeyError, TapeOverlapError)):
        load(target, path, target_host)
    assert target.bpm == 120
    assert target.tape(0).snapshot() == before
    assert target_host.order == ("DIAGNOSTIC",)
    source.close()
    target.close()
    source_host.shutdown()
    target_host.shutdown()


@pytest.mark.parametrize("kind", [GuiIntentKind.PROFILE_LOAD, GuiIntentKind.SESSION_LOAD])
def test_runtime_failed_load_preserves_existing_channel_mode_and_association(tmp_path, monkeypatch, kind):
    monkeypatch.chdir(tmp_path)
    target, host = make_performance()
    runtime = FourChannelGuiRuntime(target, plugin_registry=host.registry, clock_ns=lambda: 0)
    runtime.plugin_host.configure((PluginConfiguration("DIAGNOSTIC", True),))
    target.tape(0).insert(IntervalInsert(10, 10, 60, 90, 1))
    before = target.tape(0).snapshot()
    source = FourChannelSession((960,) * 4, 180, tuple(
        MidiRoute(str(i), i, CollectingMidiSink()) for i in range(4)
    ))
    path = tmp_path / "saves" / "bad.session.json"
    save_session_save(source, path)
    data = json.loads(path.read_text())
    data["plugins"] = [{"id": "missing", "enabled": True, "config": {}}]
    path.write_text(json.dumps(data))

    with pytest.raises(ValueError):
        runtime._apply_intent(GuiIntent(1, 0, kind, value="bad"), 0)

    assert runtime.session is target
    assert target.tape(0).snapshot() == before
    assert target.bpm == 120
    assert runtime.plugin_host.order == ("DIAGNOSTIC",)
    assert runtime._make_snapshot(0).profile_base_name is None
    assert runtime._make_snapshot(0).session_base_name is None
    source.close()
    runtime.close()
    host.shutdown()


def test_session_load_reports_cleanup_failure_after_committing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target, host = make_performance()
    runtime = FourChannelGuiRuntime(target, plugin_registry=host.registry, clock_ns=lambda: 0)
    source, source_host = make_performance(180)
    save_session_save(source, tmp_path / "saves" / "new.session.json")

    def fail_close():
        raise RuntimeError("MIDI disconnected")

    monkeypatch.setattr(target, "close", fail_close)
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.SESSION_LOAD, value="new"), 0)

    assert runtime.session is not target
    assert runtime.session.bpm == 180
    assert any("Could not release previous session" in item.message
               for item in runtime.drain_notifications())
    source.close()
    source_host.shutdown()
    runtime.close()
    host.shutdown()


def test_profile_load_reanchors_tempo_at_current_tick(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target, host = make_performance()
    target.advance(120)
    runtime = FourChannelGuiRuntime(target, plugin_registry=host.registry, clock_ns=lambda: 0)
    source, source_host = make_performance(180)
    save_profile(source, tmp_path / "saves" / "new.profile.json", skipped_channels=frozenset({1}))

    runtime._apply_intent(GuiIntent(1, 1_000_000_000, GuiIntentKind.PROFILE_LOAD, value="new"), 120)

    assert runtime._tempo_bpm == 180
    assert runtime._tick_origin == 120
    assert runtime._clock_origin_ns == 1_000_000_000
    assert runtime._skipped_channels == {1}
    source.close()
    source_host.shutdown()
    runtime.close()
    host.shutdown()


@pytest.mark.parametrize("save", [save_profile, save_session_save])
@pytest.mark.parametrize("load", [load_profile, load_session_save])
def test_cross_type_restore_and_profile_musical_preservation(tmp_path, save, load):
    source, source_host = make_performance(200)
    target, target_host = make_performance()
    source.tape(0).insert(IntervalInsert(100, 10, 64, 80, 3))
    target.tape(0).insert(IntervalInsert(10, 10, 60, 90, 1))
    target.set_transpose_offset(0, 5)
    target.set_mute(0, True)
    path = tmp_path / "source.json"
    save(source, path, plugin_host=source_host)
    load(target, path, target_host)
    assert target.bpm == 200
    expected_pitch = 60 if load is load_profile else (
        64 if save is save_session_save else None
    )
    pitches = [note.pitch for note in target.tape(0).intervals()]
    assert pitches == ([] if expected_pitch is None else [expected_pitch])
    assert target.transpose_offset(0) == (5 if load is load_profile else 0)
    assert target.is_muted(0) is (load is load_profile)
    source.close()
    target.close()
    source_host.shutdown()
    target_host.shutdown()


def test_runtime_save_requires_confirmation_and_keeps_associations(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    session, host = make_performance()
    runtime = FourChannelGuiRuntime(session, plugin_registry=host.registry, clock_ns=lambda: 0)
    runtime._apply_intent(GuiIntent(1, 0, GuiIntentKind.SESSION_SAVE, value=SaveRequest("live")), 0)
    runtime._apply_intent(GuiIntent(2, 0, GuiIntentKind.PROFILE_SAVE, value=SaveRequest("sound")), 0)
    session_file = tmp_path / "saves" / "live.session.json"
    original = session_file.read_bytes()
    session.set_bpm(140)
    with pytest.raises(FileExistsError):
        runtime._apply_intent(GuiIntent(3, 0, GuiIntentKind.SESSION_SAVE, value=SaveRequest("live")), 0)
    assert session_file.read_bytes() == original
    runtime._apply_intent(GuiIntent(4, 0, GuiIntentKind.SESSION_SAVE, value=SaveRequest("live", True)), 0)
    assert json.loads(session_file.read_text())["bpm"] == 140
    assert runtime._make_snapshot(0).session_base_name == "live"
    assert runtime._make_snapshot(0).profile_base_name == "sound"
    runtime.close()
    host.shutdown()


def test_no_overwrite_uses_atomic_exclusive_creation(tmp_path):
    session, host = make_performance()
    path = tmp_path / "existing.profile.json"
    path.write_text("original")
    with pytest.raises(FileExistsError):
        save_profile(session, path, plugin_host=host, overwrite=False)
    assert path.read_text() == "original"
    assert list(tmp_path.iterdir()) == [path]
    session.close()
    host.shutdown()


def test_numbered_suggestions_are_independent_and_do_not_fill_gaps(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    directory = tmp_path / "saves"
    directory.mkdir()
    for name in ("ambient-01.session.json", "ambient-03.session.json", "ambient-99.profile.json"):
        (directory / name).touch()
    assert suggest_numbered_base("ambient", "session") == "ambient-04"
    assert suggest_numbered_base("ambient-03", "session") == "ambient-04"
    assert suggest_numbered_base("ambient-99", "profile") == "ambient-100"


@pytest.mark.parametrize("choice", ["accept", "number", "cancel", "new-name"])
def test_gui_overwrite_confirmation_and_numbered_suggestion(tmp_path, monkeypatch, choice):
    pygame = pytest.importorskip("pygame")
    from py_seq import pygame_gui

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    directory = tmp_path / "saves"
    directory.mkdir()
    for name in ("ambient", "ambient-01", "ambient-03"):
        (directory / f"{name}.session.json").write_text("existing")
    session, host = make_performance()
    snapshot = FourChannelGuiRuntime(session, plugin_registry=host.registry).get_snapshot()

    class Runtime:
        lifecycle = "running"
        shutdown_timeout = 1
        requests = []

        def start(self):
            pass

        def close(self, **kwargs):
            session.close()

        def get_snapshot(self):
            return snapshot

        def drain_notifications(self):
            return ()

        def submit(self, kind, **kwargs):
            self.requests.append((kind, kwargs))
            if kind is GuiIntentKind.SHUTDOWN:
                self.lifecycle = "stopped"
            return len(self.requests)

    def key(code, text=""):
        return pygame.event.Event(pygame.KEYDOWN, key=code, unicode=text)

    def enter(text):
        return [key(0, char) for char in text] + [key(pygame.K_RETURN)]

    response = {
        "accept": enter("y"),
        "number": enter("n"),
        "cancel": [key(pygame.K_ESCAPE)],
        "new-name": enter("fresh"),
    }[choice]
    batches = [
        [key(pygame.K_ESCAPE)] + enter(
            "session save" if choice == "new-name" else "session save ambient"
        ),
        response,
    ]
    if choice == "number":
        batches.append([key(pygame.K_RETURN)])
    batches.append([pygame.event.Event(pygame.QUIT)])
    events = iter(batches)
    monkeypatch.setattr(pygame.event, "get", lambda: next(events))
    frames = []
    monkeypatch.setattr(pygame_gui, "_draw_ui", lambda *args: frames.append(args))
    runtime = Runtime()
    pygame_gui.run_gui(cast(FourChannelGuiRuntime, runtime), fps=1000)
    if choice != "new-name":
        assert "Overwrite ambient.session.json?" in frames[0][-1]
    if choice == "number":
        assert frames[1][7] == "ambient-04"
    saves = [kwargs["value"] for kind, kwargs in runtime.requests if kind is GuiIntentKind.SESSION_SAVE]
    assert saves == {
        "accept": [SaveRequest("ambient", True)],
        "number": [SaveRequest("ambient-04")],
        "cancel": [],
        "new-name": [SaveRequest("fresh")],
    }[choice]
    host.shutdown()
