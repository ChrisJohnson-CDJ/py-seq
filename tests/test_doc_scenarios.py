from py_seq.four_channel_session import TICKS_PER_BEAT
from tools.doc_scenarios import phase_scenario, punch_scenario


def test_punch_scenario_captures_real_fragments_and_silent_control():
    scenario = punch_scenario()
    beat = TICKS_PER_BEAT
    before, after = scenario.before, scenario.after
    assert before.length_ticks == after.length_ticks == 4 * beat
    assert [(n.start, n.duration, n.pitch) for n in after.intervals] == [
        (0, 5 * beat // 4, 60),
        (5 * beat // 4, beat // 4, 64),
        (5 * beat // 2, beat, 67),
    ]
    assert {n.gesture_id for n in before.intervals} == {7}
    assert [n.gesture_id for n in after.intervals[:2]] == [7, 7]
    assert after.intervals[2].gesture_id != 7
    assert not any(
        getattr(message, "type") == "note_on" and getattr(message, "note") == 99
        for message in scenario.output_messages
    )


def test_phase_scenario_defers_movement_until_reset():
    scenario = phase_scenario()
    before, deferred, reset = scenario.before, scenario.deferred, scenario.reset
    assert all(channel.intervals for channel in before.channels)
    assert deferred.channels[0].phase_offset_ticks == TICKS_PER_BEAT
    assert before.channels[0].phase_origin_tick == deferred.channels[0].phase_origin_tick
    assert before.transport.position_ticks == deferred.transport.position_ticks
    assert deferred.channels[0].intervals == reset.channels[0].intervals
    assert reset.transport.position_ticks == 0
    assert reset.channels[0].phase_origin_tick == -TICKS_PER_BEAT
    assert reset.channels[0].phase_offset_ticks == TICKS_PER_BEAT
