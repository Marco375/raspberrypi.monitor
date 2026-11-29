"""Regenerates the site's PNG and ICO icons from the SVG sources in web/static/icons/.

Runs on the PC, not on the Pi. One-time setup (from the pi-monitor folder, in Git Bash):
    python -m venv .venv-tools
    .venv-tools/Scripts/python -m pip install -r tools/requirements.txt
Then, whenever an SVG changes:
    .venv-tools/Scripts/python tools/make_icons.py
and deploy as usual. Remember to bump ?v= in index.html so browsers drop the old icon.
"""

import io
from pathlib import Path

import resvg_py
from PIL import Image

ICONS = Path(__file__).resolve().parent.parent / "static" / "icons"

# output file: (source svg, size in px, background or None for transparent)
PNGS = {
    "icon-192.png": ("icon-app.svg", 192, None),
    "icon-512.png": ("icon-app.svg", 512, None),
    "icon-maskable-512.png": ("icon-maskable.svg", 512, None),
    "apple-touch-icon.png": ("apple-touch-icon.svg", 180, "#0f172a"),  # iOS wants no transparency
}
ICO = ("favicon.ico", "favicon.svg", (16, 32, 48))


def render(svg, size, background=None):
    png = resvg_py.svg_to_bytes(svg_path=str(ICONS / svg), width=size, height=size, background=background)
    return Image.open(io.BytesIO(bytes(png))).convert("RGBA")


def main():
    for out, (svg, size, bg) in PNGS.items():
        img = render(svg, size, bg)
        if bg:
            img = img.convert("RGB")  # drop the alpha channel completely
        img.save(ICONS / out, optimize=True)
        print(f"{out}: {img.size[0]}x{img.size[1]} {img.mode}")
    name, svg, sizes = ICO
    # Each layer is drawn at its own size (sharper than scaling one big image down).
    layers = [render(svg, s) for s in sizes]
    layers[-1].save(ICONS / name, format="ICO", sizes=[(s, s) for s in sizes], append_images=layers[:-1])
    print(f"{name}: {', '.join(f'{s}x{s}' for s in sizes)}")


if __name__ == "__main__":
    main()
