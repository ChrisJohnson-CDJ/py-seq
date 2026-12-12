"""Generate the documentation asset proof of concept without MIDI hardware."""

from pathlib import Path
import os

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("MPLBACKEND", "Agg")

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
import pygame

from py_seq import pygame_gui
from py_seq.four_channel_session import TICKS_PER_BEAT
from py_seq.gui_runtime import GuiSnapshot
from tape import TapeSnapshot
from tools.doc_scenarios import phase_scenario, punch_scenario


ASSETS = Path(__file__).resolve().parents[1] / "docs" / "assets"


def _draw_tape(
    ax, snapshot: TapeSnapshot, title: str, gesture_colors: dict[int, str]
) -> None:
    beat = TICKS_PER_BEAT
    length = snapshot.length_ticks / beat
    ax.add_patch(Rectangle((0, 0), length, 1, facecolor="#f2f4f8", edgecolor="#46536b"))
    for note in snapshot.intervals:
        start = note.start / beat
        duration = note.duration / beat
        color = gesture_colors[note.gesture_id]
        ax.add_patch(Rectangle((start, 0.1), duration, 0.8, facecolor=color, edgecolor="white"))
        ax.text(start + duration / 2, 0.5, f"{pygame_gui._note_name(note.pitch)}\nG{note.gesture_id}",
                ha="center", va="center", color="white", fontsize=9, clip_on=True)
    ax.set_xlim(0, length)
    ax.set_ylim(-0.15, 1.15)
    ax.set_yticks([])
    ax.set_xticks(range(int(length) + 1))
    ax.set_title(title, loc="left", fontsize=11, fontweight="bold")
    for spine in ax.spines.values():
        spine.set_visible(False)


def _punch_illustration(path: Path) -> None:
    scenario = punch_scenario()
    colors = ("#4d6fa9", "#d27b48", "#699b75", "#a46fa5")
    gestures = dict.fromkeys(
        note.gesture_id
        for snapshot in (scenario.before, scenario.after)
        for note in snapshot.intervals
    )
    gesture_colors = {
        gesture: colors[index % len(colors)]
        for index, gesture in enumerate(gestures)
    }
    matplotlib.rcdefaults()
    matplotlib.rcParams["svg.hashsalt"] = "py-seq-doc-assets"
    matplotlib.rcParams["font.family"] = "DejaVu Sans"
    fig, axes = plt.subplots(2, 1, figsize=(9, 3.5), sharex=True)
    for ax, snapshot, title in (
        (axes[0], scenario.before, "Before: one gesture"),
        (axes[1], scenario.after, "After: a punched rest and two gesture fragments"),
    ):
        _draw_tape(ax, snapshot, title, gesture_colors)
        for tick in (scenario.punch_start, scenario.punch_end):
            ax.axvline(tick / TICKS_PER_BEAT, color="#a33931", linestyle="--", linewidth=1)
    axes[0].annotate(
        "Punch input held",
        xy=((scenario.punch_start + scenario.punch_end) / (2 * TICKS_PER_BEAT), 1.08),
        ha="center", va="bottom", color="#a33931", fontsize=9,
    )
    axes[1].text(
        (scenario.punch_start + scenario.punch_end) / (2 * TICKS_PER_BEAT),
        0.5, "Rest", ha="center", va="center", color="#46536b", fontsize=9,
    )
    axes[1].set_xlabel("Tape position (beats); ends are tape boundaries")
    fig.tight_layout()
    fig.savefig(path, format="svg", metadata={"Date": None})
    plt.close(fig)


def _screenshot(path: Path, snapshot: GuiSnapshot, fonts: dict) -> None:
    surface = pygame.Surface(pygame_gui.WINDOW_SIZE)
    pygame_gui._draw_ui(
        pygame, surface, fonts, snapshot,
        snapshot.transport.position_ticks / snapshot.transport.ticks_per_beat,
        False, False, "", "Ready", set(),
    )
    pygame.image.save(surface, str(path))


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    _punch_illustration(ASSETS / "punch-before-after.svg")
    pygame.font.init()
    try:
        fonts = {
            "title": pygame.font.SysFont("dejavusansmono", 22, bold=True),
            "small": pygame.font.SysFont("dejavusansmono", 12),
            "small_bold": pygame.font.SysFont("dejavusansmono", 12, bold=True),
            "note": pygame.font.SysFont("dejavusansmono", 12, bold=True),
        }
        scenario = phase_scenario()
        for name, snapshot in (
            ("phase-01-before.png", scenario.before),
            ("phase-02-deferred.png", scenario.deferred),
            ("phase-03-reset.png", scenario.reset),
        ):
            _screenshot(ASSETS / name, snapshot, fonts)
    finally:
        pygame.font.quit()
    print(f"Generated four assets in {ASSETS}")


if __name__ == "__main__":
    main()
