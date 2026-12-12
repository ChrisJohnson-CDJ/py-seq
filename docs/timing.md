# Timing, phase, and resets

The shared transport advances the four playheads in musical ticks. Loop
lengths determine repetition, while phase offsets let a performer choose
where each loop returns on reset. The global beat grid is independent of
individual loop origins; see [concepts](concepts.md#playheads-and-origins).

```mermaid
flowchart TD
    Source["Source origin: tape position zero"] --> Offset["Stored phase offset"]
    Offset --> Target["Phase origin: reset target"]
    Reset["Reset"] --> Beat["New global beat origin"]
    Reset --> Unlocked["Unlocked channels move to phase origins"]
    Reset --> Locked["Locked channels retain playhead and offset"]
    Hard["Hard reset"] --> Reset
    Hard --> Clear["Clear unlocked offsets to source zero"]
```

## Beat and loop-length notation

Beat intervals and lengths use the same notation:

| Form | Meaning | Example |
| --- | --- | --- |
| `N` | Whole beats | `4` is 4 beats |
| `m/n` | A nonzero whole-note fraction smaller than one whole note | `1/8` is 0.5 beats |
| `N+m/n` | Whole beats plus a fraction | `3+3/16` is 3.75 beats |
| `N-m/n` | Whole beats followed by a fractional duration; `-` is a delimiter | `2-1/8` is 2.5 beats |

The denominator is required. A fraction is of a whole note, which is 4 beats in
4/4, so `m/n` means `4m/n` beats. The numerator must satisfy `0 < m < n`, and
the denominator must be a positive divisor of 960. These fractions are exact at
the internal 960 PPQN resolution and need not be reduced.

Both `+` and `-` work as compound delimiters and add the fraction:
`1+1/8` and `1-1/8` are both 1.5 beats. A fraction always needs a denominator,
so `4+1` is invalid. Omit zero beats: write `1/8`, not `0+1/8`.

## Phase

`forward` and `rewind` move the selected channel's stored phase offset
relative to its current value; `position` sets it relative to the source
origin. For example, `forward 2`, `rewind 1/8` and `position 0` advance two
beats, retreat half a beat and restore the original phase. Rewind does not
reverse playback. Durations use the same notation as `length`, including
`forward 2-1/8` (2.5 beats).

Alternatively, append `n`, `g`, or `r` to a positive integer to navigate
note, contiguous gesture, or rest onsets: `forward 2n`, `rewind 1g`,
`position 1r`. Relative navigation counts strictly beyond the stored offset,
not the moving playhead; from inside material, rewind counts its onset.
Absolute material positions are one-based in source order. Notes and gestures
that span the seam have one onset, as does a seam-spanning rest. A defined
empty loop has one rest at zero; a fully occupied loop has none. Navigation
counts cyclically, even for counts larger than the number of onsets.

The resulting offset is normalized to the loop length and shown as `PHASE` in
the channel status. Crossing the loop boundary, including a complete rotation,
shows a brief wrap warning. Phase remains a duration even when it was selected
by material count, so later edits do not make it follow an onset. Source notes,
gesture IDs, loop length, other channels and global timing are unchanged.
By default, changes affect the stored origin only: playback and sounding notes
continue uninterrupted, and the next reset uses the new origin. Add `immediate`
to also move the playhead by the phase change and release sounding playback notes.
This works while running or stopped, including when muted.

Navigation is rejected for undefined loop lengths, unavailable material, or
active or pending recording involving the channel. Normal resets and copying
preserve the offset; `reset hard` clears unlocked offsets. The
[persistence API](session_persistence.md) also saves and restores offsets.

![Unchanged source notes with initial, deferred and reset playhead and phase positions](assets/diagrams/phase_navigation.png)

These actual interface captures show the same populated session before a phase
change, after setting channel A's phase to one beat without moving playback,
and immediately after a reset. The gold lines mark the stored phase origin;
red lines mark source boundaries.

![Four populated channels before phase navigation](assets/phase-01-before.png)
![Deferred phase change, with the playhead unchanged](assets/phase-02-deferred.png)
![Reset, placing the phase origin at the playhead](assets/phase-03-reset.png)

## Tempo

`bpm` and `tempo` accept 1 to 300 BPM, including fractional values, for example
`bpm 97.5`. The `--bpm` startup option accepts positive values up to 300 BPM.
Tempo can change while playback runs or while waiting for a recording trigger,
without restarting notes or moving the playhead. Tempo changes are rejected
during active recording, including a pending stop.

Add a positive duration in seconds to transition at a constant rate:
`bpm 140 4` moves from the current tempo to 140 BPM over four seconds.
Updates are stepped by the host, so timing is approximate. A new tempo command
replaces any ongoing transition. Transitions continue while transport is stopped,
pause during active recording, and resume when recording becomes idle; paused
time does not count toward their duration.

Recorded loop lengths, note offsets, and phases are unchanged. Outgoing MIDI
clock changes rate without restarting its phase, including with `clock on`
while stopped.

## Resets

The **R** key and `reset` perform one normal reset without changing the configured
automatic reset mode. `reset hard` additionally clears stored phase offsets for
unlocked channels. A reset commits active recording at the reset tick,
cancels a waiting start (except as noted below), and rephases unlocked lanes to
their stored phase origins, releasing their playback notes. Phase-locked channels
keep their offsets, loop-relative playhead and sounding playback notes, even on a
hard reset. The reset preserves live MIDI
input, tapes, tempo, and transport state. It also establishes the new global beat
origin: the beat grid and beat-synchronized recording align to the reset,
regardless of earlier loop or recording offsets.

Beat reset intervals use the same notation as `length`, for example
`reset beat 1/8` or `reset beat 1+1/16` (1.25 beats). `reset beat` and
`reset beat 1` both mean every beat. Reset also accepts other power-of-two
denominators when the result is exactly representable at 960 PPQN.
Reset events fall on positive multiples of the interval from the current beat
origin. Changing the interval selects the next future multiple and does not
reset immediately. A manual reset establishes a new beat origin and restarts
this schedule from that origin.

An automatic beat reset repeats after its configured interval from each reset.
A loop reset follows the next actual reference-loop wrap after each reset.
Loop reset requires a defined positive-length reference loop, which may contain
no notes. Changing the reference channel or its phase selects the next future
wrap; clearing the reference loop to an undefined length disables loop reset.
With `reset transport`, an incoming MIDI Start resets the lanes and beat origin
as described above, even when playback is paused. If recording is armed with
`start transport`, it begins at that same reset. Other waiting starts are
canceled, and active recordings are committed, as with a manual reset. MIDI
Continue, Stop, and Clock do not trigger this reset.
