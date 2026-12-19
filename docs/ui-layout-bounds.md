# Pygame UI bounding-box reference

This is a map of the **current implementation**, not a proposed layout or an
input to the application. It describes both session sizes and their nested
rendered elements. See [layout.py](../py_seq/ui/layout.py),
[renderer.py](../py_seq/ui/renderer.py), and
[theme.py](../py_seq/ui/theme.py) for the source of truth.

## Conventions and assumptions

- Boxes are `(x, y, width, height)` in pixels, relative to the top-left of
  the Pygame surface. Right and bottom edges are exclusive, as in
  `pygame.Rect`. A box `(10, 50, 1004, 114)` spans x=10..1013 and y=50..163.
- The main example is **1024 x 600**, the default initial window size, with
  plugin controls present. Tables also cover no controls and a 1920 x 1080
  display. The documented minimum size is 800 x 600; smaller windows are a
  clipped fallback.
- Region rectangles are fixed for the stated size and control count. Text,
  notes, meters and controls have content-dependent bounds. A text box is the
  top-left blit position plus `font.size(rendered_text)`; it is not necessarily
  filled with ink. Text and shapes are clipped to their component and the
  surface's prior clip. A text blit may start outside a timeline.
- Runtime fonts are `SysFont("dejavusansmono", 22, bold=True)` for the title
  and 12-point DejaVu Sans Mono for other text (bold for labels, keycaps and
  notes). The numeric text examples below were measured with those fonts on
  this machine; glyph metrics can vary by platform and text. The specimen PNG
  exporter uses Pygame's bundled font instead, so its text boxes differ.
- Rows described as **allocated** are clip/placement regions, not necessarily
  painted panels. `W` and `H` mean the current surface width and height.

## 1. Surface and top-level hierarchy

The surface is `(0, 0, W, H)`. The background fill covers the surface, subject
to the existing surface clip. In either session size the layout is:

```text
Surface
├── Transport / header
│   ├── Title, playback, tempo, MIDI clock, mode and plugin summary
│   └── MIDI connection / host status
├── Header separator
├── Channel A
│   ├── Selection border and label row
│   ├── Loop phase gauge
│   └── Note timeline: grid, notes, boundaries, playhead and phase origins
├── Channel B
├── Channel C and D                         [four-channel session only]
├── Plugin feedback panel                   [two-channel session only]
├── Plugin control row                      [only when controls are bound]
└── Command feedback / footer
    ├── Configuration or confirmation prompt
    └── Status, command entry, or composition feedback
```

Changing between two and four channels currently replaces the session; these
are not two visibility modes of the same four-channel session.

### 1.1 Two channels, 1024 x 600

| Element | With controls | Without controls |
|---|---:|---:|
| Transport / header | `(0, 0, 1024, 50)` | `(0, 0, 1024, 50)` |
| Channel A | `(10, 50, 1004, 114)` | `(10, 50, 1004, 121)` |
| Channel B | `(10, 169, 1004, 114)` | `(10, 176, 1004, 121)` |
| Plugin feedback panel | `(10, 288, 1004, 229)` | `(10, 302, 1004, 242)` |
| Plugin control row | `(10, 522, 1004, 27)` | absent |
| Command feedback / footer | `(0, 549, 1024, 51)` | `(0, 549, 1024, 51)` |

### 1.2 Four channels, 1024 x 600

| Element | With controls | Without controls |
|---|---:|---:|
| Transport / header | `(0, 0, 1024, 50)` | `(0, 0, 1024, 50)` |
| Channel A | `(10, 50, 1004, 113)` | `(10, 50, 1004, 120)` |
| Channel B | `(10, 168, 1004, 113)` | `(10, 175, 1004, 120)` |
| Channel C | `(10, 286, 1004, 113)` | `(10, 300, 1004, 120)` |
| Channel D | `(10, 404, 1004, 113)` | `(10, 425, 1004, 119)` |
| Plugin feedback panel | absent | absent |
| Plugin control row | `(10, 522, 1004, 27)` | absent |
| Command feedback / footer | `(0, 549, 1024, 51)` | `(0, 549, 1024, 51)` |

The separator is a one-pixel horizontal line drawn from `(10, 45)` through
`(1014, 45)`, inclusive. The channel and plugin-panel borders are drawn inside
their boxes. Channel selection changes the border from one to two pixels.

### 1.3 Maximized-size example: 1920 x 1080, with controls

| Element | Two channels | Four channels |
|---|---:|---:|
| Transport / header | `(0, 0, 1920, 50)` | `(0, 0, 1920, 50)` |
| Channel A | `(10, 50, 1900, 234)` | `(10, 50, 1900, 233)` |
| Channel B | `(10, 289, 1900, 234)` | `(10, 288, 1900, 233)` |
| Channel C | absent | `(10, 526, 1900, 233)` |
| Channel D | absent | `(10, 764, 1900, 233)` |
| Plugin feedback panel | `(10, 528, 1900, 469)` | absent |
| Plugin control row | `(10, 1002, 1900, 27)` | `(10, 1002, 1900, 27)` |
| Command feedback / footer | `(0, 1029, 1920, 51)` | `(0, 1029, 1920, 51)` |

At 800 x 600 the y positions and heights match the 1024 x 600 tables;
channel and plugin-panel widths are 780 instead of 1004.

### 1.4 How the top-level boxes change

At supported sizes the header is 50 px high, the footer is 51 px high,
the optional control row is 27 px high, horizontal inset is 10 px, and the
usual vertical gap is 5 px. The footer starts at `H - 51`, and the control
row, when present, starts at `H - 78`. Channel and panel width is `W - 20`.
The space available to channels and the two-channel plugin panel ends 5 px
above the controls or footer. In four-channel sessions all of that space is
shared by the four channels; in two-channel sessions approximately half is
shared by the two channels and the rest is the plugin panel. The resolver
distributes remainder pixels to earlier channels.

At smaller-than-supported sizes the resolver shrinks the footer, header,
controls and gaps as necessary and may assign zero-height regions. It reserves
the header and footer first, then up to 32 px per channel plus gaps before
allocating controls; two-channel sessions may reduce the plugin panel to zero.
See `resolve_layout` for the exact arithmetic.

## 2. Transport / header children

The header clips to `(0, 0, W, header_height)`. Text bounds are intrinsic:
the following coordinates are text **origins**, followed by positioning rules.

| Child | Origin / bound rule |
|---|---|
| App title `PY-SEQ` | `(20, 12)`, title font |
| Playback and optional `MUTE ALL` | `(150, 21)`; truncated before MIDI status |
| Tempo | `(tempo_x, 21)`, where `tempo_x = max(245, 150 + playback_text_width + 12)` |
| MIDI input BPM and optional no-clock text | `(midi_in_x, 21)`, where `midi_in_x = max(340, tempo_x + tempo_text_width + 20)` |
| Recording-mode label, then `COALESCE`, if present | Start after the preceding rendered text plus 20 px; each is truncated before MIDI status |
| Plugin label, status and first feedback item, if present | Starts after the preceding rendered text plus 20 px; truncated before MIDI status |
| MIDI connection status or `HOST ERROR` | `(status_x, 21)`, where `status_x = max(20, W - untruncated_status_width - 25)` |

For the synthetic armed two-channel example at 1024 x 600, runtime-font
text surface boxes are: title `(20, 12, 78, 26)`, `PAUSED`
`(150, 21, 42, 14)`, `120 BPM` `(245, 21, 49, 14)`, `MIDI IN BPM ---`
`(340, 21, 105, 14)`, plugin summary
`(465, 21, 287, 15)`, and `MIDI IN OK  OUT 2/2` `(866, 21, 133, 14)`.
The four-channel example has `OUT 4/4` in the same-sized status box. These
are examples, not reservations for those widths.

## 3. Channel panel children

Every channel uses the same component. Let its allocated rectangle be
`C = (cx, cy, cw, ch)`, with `right = cx + cw`.

| Child | Bounds / position |
|---|---|
| Background and selected/unselected border | `C`, rounded corners |
| `UNDO`, when available | Text origin `(cx + 12, cy + 7)` |
| Channel metadata text | Origin `(cx + 12 + width("UNDO") + 8, cy + 7)`; truncated to leave 8 px before the state label |
| Channel state text | Right-aligned at `right - 12`, origin y=`cy + 7`; its width depends on the selected state |
| Phase-gauge track | `(cx + 12, cy + 28, cw - 24, 3)` |
| Phase-gauge fill | Same origin and height as track; width `round((cw - 24) * phase)`, where phase is in `[0, 1)` |
| Timeline background and clip | `(cx + 12, cy + 38, cw - 24, max(24, ch - 45))` |

The metadata is **one text string**, not individually allocated boxes: channel
letter/name, transposition, MIDI channel, bank, program, loop length, phase
offset and loop position are laid out consecutively within that string. The
state label combines applicable `SKIPPED`, `MUTED`, `LOCKED`, recording and
arming states. `UNDO` has a reserved horizontal position even if hidden.

### 3.1 Numeric channel children at 1024 x 600, with controls

Each label row below has y=`channel top + 7`; the undo origin is x=22 and the
metadata origin is x=58 with the measured 28-pixel-wide `UNDO` font. State
text ends at x=1002. The gauge width is 980 and height is 3.

| Session / channel | Label y | Gauge | Timeline |
|---|---:|---:|---:|
| 2 / A | 57 | `(22, 78, 980, 3)` | `(22, 88, 980, 69)` |
| 2 / B | 176 | `(22, 197, 980, 3)` | `(22, 207, 980, 69)` |
| 4 / A | 57 | `(22, 78, 980, 3)` | `(22, 88, 980, 68)` |
| 4 / B | 175 | `(22, 196, 980, 3)` | `(22, 206, 980, 68)` |
| 4 / C | 293 | `(22, 314, 980, 3)` | `(22, 324, 980, 68)` |
| 4 / D | 411 | `(22, 432, 980, 3)` | `(22, 442, 980, 68)` |

For example, the synthetic selected channel A has `UNDO`
`(22, 57, 28, 14)`. Its `ARMED` state in the two-channel example is
`(967, 57, 35, 14)`; its `RECORDING` state in the four-channel example is
`(939, 57, 63, 14)`. Metadata is measured as `(58, 57, 609, 14)` in both.

### 3.2 Timeline children

Let the timeline be `T = (tx, ty, tw, th)`. All the following are clipped to
`T` and its parent. There are 16 visible beats, `pixels_per_beat = tw / 16`,
and `view_start = display_beats - 16 * 0.35`.

| Child | Bounds / placement |
|---|---|
| Beat grid line | x=`tx + round((beat - view_start) * tw / 16)` for each visible integer beat; one pixel wide over timeline height |
| Recorded note | `(note_x, center_y - 9, max(2, round(duration_beats * tw / 16)), 18)` |
| Recorded note label | `(note_x + 4, note_y + 2, text_width, text_height)` if note width is at least text width + 8 |
| Live note outline | `(note_x, center_y - 10, max(3, round(duration_beats * tw / 16)), 20)` |
| True/source loop boundary | One-pixel vertical line at the beat-to-x position of the source origin or each repeating loop boundary |
| Playhead | Two-pixel vertical line at x=`tx + round(tw * 0.35)`, spanning timeline height |
| Offset origin | One-pixel vertical line at the beat-to-x position of the stored offset origin, repeated per loop when applicable |

Note x depends on onset and loop repetition. Note y depends on pitch and the
channel's auto/fixed vertical scale. Fixed scaling uses an 8 px vertical
margin; auto scaling with recorded notes uses 10 px and fits the entire loop's
pitch range. Recent note occurrences can be darkened to the left of the
playhead. Source-boundary and offset-origin lines are distinct; they are not
interchangeable.

At 1024 px wide, `T` is 980 px wide, or 61.25 px per displayed beat, and the
playhead is at x=365. In the synthetic channel-A snapshot at displayed beat 2,
the visible C2 note beginning at beat 1 has x=304 and width=61. In the
four-channel A timeline its note rectangle is `(304, 137, 61, 18)` and its
label starts at `(308, 139)`; the equivalent two-channel rectangle starts
at y=138 because its timeline is one pixel taller.

## 4. Two-channel plugin feedback panel children

Let panel `P = (px, py, pw, ph)`. Its background and border occupy `P`;
the panel clip is also `P`. Text begins at x=`px + 12` and has at most
`pw - 24` pixels of width.

```text
Plugin feedback panel P
├── "PLUGIN FEEDBACK" title       at y = py + 8
├── Profile/status summary         at y = py + 28
├── For each plugin with feedback
│   ├── Plugin name                next row
│   └── For each feedback item
│       ├── Label, value, state     next row
│       └── Optional progress bar  right-aligned in the row
└── For each bound control
    └── Key, label, value, state   next row
```

After the title, each row advances 18 px. The summary and following rows are
only drawn if `row_y + 14 <= P.bottom`; excess rows are omitted. An item with
progress and at least 180 px of inner width uses a bar
`(px + pw - 92, row_y + 5, 80, 5)`; its filled width is
`round(80 * progress)`. Its text gets 90 fewer pixels of available width.
Long strings are ellipsized.

For the 1024 x 600 two-channel specimen with controls, `P` is
`(10, 288, 1004, 229)`. The title starts at `(22, 296)`, summary at
`(22, 316)`, plugin name at `(22, 334)`, and the first three feedback rows
at y=352, 370 and 388. Their two progress tracks are `(922, 357, 80, 5)`
and `(922, 375, 80, 5)`. The three control-description rows start at y=406,
424 and 442. Other plugin counts and item counts shift later rows.

There is no expanded plugin panel in the four-channel layout. The header can
still show the plugin summary and first feedback item, and the shared control
row can still appear.

## 5. Plugin control row children

When bindings exist, the allocated row is
`(10, H - 78, W - 20, 27)` at supported sizes. It clips its contents. This
row is informational; function keys invoke the actions.

For each bound control in binding order:

1. The first box starts at x=10, y=`H - 78`. Its height is 22 px.
2. Its requested width is `width(key + " " + label + optional value) + 12`.
   It is limited to an equal share of the remaining width, after 5 px gaps
   for remaining controls.
3. Text begins at `(box.x + 6, box.y + 4)` and is ellipsized to
   `box.width - 12`. The next box starts at `box.right + 5`.

With the three synthetic diagnostic controls at 1024 x 600 and the measured
runtime font, the boxes are `F1 (10, 522, 75, 22)`,
`F2 (90, 522, 96, 22)` and `F3 (191, 522, 96, 22)`. Their text origins are
`(16, 526)`, `(96, 526)` and `(197, 526)`. Disabled, active and faulted
states change colors/borders, not the box allocation.

## 6. Command feedback / footer children

At supported sizes the footer is `(0, H - 51, W, 51)` and clips its contents.
Let `fy = H - 51`; at 1024 x 600, `fy = 549`.

### 6.1 Configuration / confirmation line

- The line starts at `(20, fy)` and has `W - 40` px of available width.
- Its fields are beat position, recording status, start, stop, reference,
  reset, MIDI transport and clock. If they fit, extra space is distributed
  among the ` | ` separators; otherwise the whole line is ellipsized.
- A confirmation prompt replaces this line when active. Each field is a text
  blit, not a separately allocated rectangle.
- In the measured two-channel armed example, `BEAT 2:00` is
  `(20, 549, 63, 14)` and `REC WAITING_START` is `(140, 549, 119, 15)`.
  Their x positions differ when field lengths or the window width change.

### 6.2 Status / command line

These are mutually exclusive display cases:

| Case | Bounds / placement |
|---|---|
| Ordinary status or typed command | Text origin `(20, fy + 17)`, max width `W - 40` |
| Command entry with completion | Typed text at `(20, fy + 17)`, max half the available width; preview starts immediately after typed text and uses the remaining width |
| Keyboard composition | Scope, entered keycaps and context message start at y=`fy + 19`; the separate current status is right-aligned to `W - 20` at y=`fy + 25` |

For composition, the status is truncated to one third of `W - 40`.
Set `right = W - 20 - status_text_width - 8`; the scope starts at x=20,
y=`fy + 25` and is limited to 70 px. The first keycap starts at
`20 + scope_text_width + 10`, y=`fy + 19`.
Each keycap has height 29 and width
`max(32, width(physical_key) + 10, width(concept) + 10)`. Its key text is
horizontally centered at cap y+1; its concept text is centered at cap y+14.
Successive keycaps are 3 px apart; a cap that does not fit before `right` is
not drawn. The context message starts 5 px after the final drawn cap, at
y=`fy + 25`, and is truncated to the remaining space.

Measured example for `E` followed by `Awaiting trigger condition` at
1024 x 600:

```text
Footer                                  (0, 549, 1024, 51)
└── Composition / status line
    ├── Scope "CH 1"                    (20, 574, 28, 14)
    ├── Entered keycap "E / STP"        (58, 568, 32, 29)
    │   ├── Physical key "E"            (70, 569, 7, 14)
    │   └── Concept "STP"               (63, 582, 21, 14)
    ├── Context message                 (98, 574, 182, 15)
    └── Current status "Ready"          (969, 574, 35, 15)
```

The prompt and status text are distinct. There is no `NEXT` keycap cluster.
