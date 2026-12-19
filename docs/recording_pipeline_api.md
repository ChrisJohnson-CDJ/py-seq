# Recording pipeline

The recording path is:

```text
Mido message
  -> adapt_mido_message()
  -> MidiVoicePreprocessor
  -> Recorder (transport ticks)
  -> IntervalResolver (edit plan)
  -> Tape (atomic storage)
```

Each module has one part of the job and can be tested independently:

1. The preprocessor chooses the input voice.
2. The Recorder converts voice activity into timed segments.
3. The resolver plans edits on the circular tape.
4. Tape validates and stores the resulting intervals.

This page describes the implemented behavior.

## MIDI voice preprocessing

[`pre_processor/core.py`](../pre_processor/core.py) defines immutable
`MidiInputEvent` and `VoiceEvent` values. `adapt_mido_message()` in
[`pre_processor/mido_adapter.py`](../pre_processor/mido_adapter.py) maps
positive-velocity `note_on` to `NOTE_ON`, `note_off` and zero-velocity
`note_on` to `NOTE_OFF`, and other message types to `OTHER`.

`MidiVoicePreprocessor(input_channel=0)` processes one configured MIDI channel
in arrival order. It selects the most recently pressed distinct held pitch:

- The first held pitch emits `VOICE_START`.
- Pressing another pitch, or releasing the selected pitch and restoring a
  held pitch, emits `VOICE_CHANGE`.
- Releasing the last held pitch emits `VOICE_END`.
- Duplicate presses for an already-held pitch, unmatched releases, non-selected
  pitch releases, other MIDI messages, and messages from other channels emit
  no voice event.

Events within one continuous held-note gesture share a monotonically
increasing `gesture_id`, starting at 1. `reset()` clears held-note state
without emitting an event and does not reuse IDs. An optional `timestamp_ns`
is caller-supplied metadata; it is not used to order events or derive transport
ticks.

## Tape and intervals

[`tape/core.py`](../tape/core.py) stores immutable `VoiceInterval` values on a
circular, monophonic timeline. An interval occupies the half-open range
`[start, start + duration)` modulo the tape length. Wrapped and full-length
intervals remain single stored values. Stored intervals cannot overlap;
adjacent intervals are allowed.

Tape provides three groups of operations:

- `intervals()` and `snapshot()` return deterministic immutable views.
- `at()`, `overlaps()`, and `by_gesture()` query occupancy and provenance.
- `insert()`, `remove()`, `replace()`, and `clear()` change storage.

A `TapeEdit` is atomic. Tape validates the resulting contents before committing,
assigns IDs to new intervals, and can preserve removed IDs for surviving
fragments. Failed edits do not partially change the tape.

A tape may start at length zero while its first loop is being defined by
`FourChannelSession`. During that pass the session grows the provisional
length; it finalizes the length when the recording window ends. Clearing an
empty loop can return it to zero length. A zero-length tape has no queryable
range and cannot accept intervals.

## Recording and circular edits

[`recorder/core.py`](../recorder/core.py) accepts `VoiceEvent` values with
nondecreasing, unwrapped transport ticks. It tracks selected voice separately
from recording state. A segment is captured only when recording is armed, the
transport is running, and a voice is selected. Segment duration is capped to
one tape loop; natural loop wrap is not a segment boundary. `seek()` handles
transport discontinuities explicitly.

### Recording modes and the resolver

The implemented `RecordMode` values are `OVERDUB`, `OVERWRITE`,
`REPLACE_PITCH`, `ERASE_NOTE`, `ERASE_GESTURE`, and `PUNCH`.

- Overwrite erases elapsed silence, then replaces covered regions with
  completed voice segments.
- Pitch replace changes intersected pitches without creating intervals. The
  Recorder handles it without the resolver.
- For overdub and overwrite, the Recorder sends edits through
  [`interval_resolver/core.py`](../interval_resolver/core.py).

The resolver returns a `TapeEdit`; it does not mutate Tape. It preserves
surviving fragments, omits old fragments at or below the configured threshold,
and does not suppress incoming intervals. An `EraseRegion` represents overwrite
silence.

### Subtractive modes

Subtractive modes consume raw note events as silent controls. Note and gesture
erase remove the occupied note or contiguous gesture at each note-on; punch
subtracts traversed tape time while the aggregate input gate is held. The
recorder reuses `EraseRegion` with a zero fragment threshold and assigns fresh
gesture IDs to trailing disconnected fragments. The session owns input gate
and recording-window boundaries, while the coordinator silences and resumes
the affected playback articulation.

### Gesture coalescing

`IntervalResolver.resolve(..., coalesce=False)` optionally coalesces overdub
insertions; overwrite never coalesces. It counts distinct overlapped intervals
with at least one surviving fragment after threshold filtering, even if those
intervals share a gesture ID:

- With none, the incoming ID is kept.
- With one, the incoming material adopts that interval's ID, except when the
  incoming gesture starts in empty space and crosses the interval's beginning
  while leaving a trailing fragment. In that case, the incoming material and
  trailing fragment use the incoming ID.
- With two, the incoming material and both intervals' surviving fragments adopt
  the leading interval's ID, where leading means immediately before the incoming
  region in circular order.

Only fragments of the affected intervals are reassigned; other intervals retain
their IDs. `Recorder.set_coalesce()` sets the option for subsequent segments.

### Application recording window

`FourChannelSession` owns the recording window. A start can be immediate or
triggered by a beat, reference loop, gesture, or incoming MIDI transport.
A stop supports those triggers and an additional duration option.

Waiting for a synchronized start does not capture notes. MIDI transport
messages only trigger recording; they do not control playback or timing.
The [Pygame guide](pygame_gui.md) describes the controls and reference-channel
rules.

See [`tests/test_pre_processor.py`](../tests/test_pre_processor.py),
[`tests/test_recorder.py`](../tests/test_recorder.py),
[`tests/test_interval_resolver.py`](../tests/test_interval_resolver.py),
[`tests/test_tape.py`](../tests/test_tape.py), and
[`tests/test_recording_pipeline_integration.py`](../tests/test_recording_pipeline_integration.py).
