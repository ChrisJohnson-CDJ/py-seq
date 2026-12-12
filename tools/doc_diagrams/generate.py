"""Generate SVG documentation diagrams and rasterize those SVGs to PNG."""

import argparse
from pathlib import Path

from . import style
from .examples import DIAGRAMS


ASSETS = Path(__file__).resolve().parents[2] / "docs" / "assets" / "diagrams"


def rasterize(svg: Path, png: Path) -> None:
    import cairosvg

    cairosvg.svg2png(bytestring=svg.read_bytes(), write_to=str(png), scale=style.PNG_SCALE)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("diagram", nargs="?", choices=("all", *DIAGRAMS), default="all")
    parser.add_argument("--output-dir", type=Path, help="directory for generated assets")
    parser.add_argument("--png-from", type=Path, metavar="SVG",
                        help="rasterize an existing SVG instead of generating diagrams")
    args = parser.parse_args()
    if args.png_from:
        if args.diagram != "all":
            parser.error("--png-from cannot be combined with a diagram name")
        output = args.output_dir or args.png_from.parent
        output.mkdir(parents=True, exist_ok=True)
        png = output / f"{args.png_from.stem}.png"
        rasterize(args.png_from, png)
        print(png)
        return
    output = args.output_dir or ASSETS
    output.mkdir(parents=True, exist_ok=True)
    names = DIAGRAMS if args.diagram == "all" else (args.diagram,)
    for name in names:
        svg, png = output / f"{name}.svg", output / f"{name}.png"
        svg.write_bytes(DIAGRAMS[name]().svg())
        rasterize(svg, png)
        print(f"{svg}\n{png}")


if __name__ == "__main__":
    main()
