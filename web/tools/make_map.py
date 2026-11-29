"""Makes web/static/world-110m.json, the map data for the ping map (S04-01), from Natural Earth.

Source: Natural Earth 1:110m physical "land" and cultural "admin 0 boundary lines (land)",
https://www.naturalearthdata.com/ (GeoJSON copies from github.com/nvkelso/natural-earth-vector).
Natural Earth is in the public domain: "No permission is needed to use Natural Earth. Crediting
the authors is unnecessary." (naturalearthdata.com/about/terms-of-use). The output keeps that note.

Runs on the PC, not on the Pi, and needs nothing beyond Python itself. From the pi-monitor folder:
    python web/tools/make_map.py                       # downloads the two GeoJSON files
    python web/tools/make_map.py LAND.geojson BORDERS.geojson   # or uses copies you already have
Then commit web/static/world-110m.json and deploy as usual (the site's shell version picks up the
new file by itself).

The output is already projected (Natural Earth projection, d3's naturalEarth1 formula), scaled by
SCALE and rounded to whole numbers, and written as two compact SVG path strings (relative moves,
y pointing down). app.js uses the same formula to place the cities and arcs on top, so the two
always line up. Keep SCALE in step with MAP_SCALE in app.js.
"""

import json
import math
import sys
import tempfile
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "static" / "world-110m.json"
BASE = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/"
LAND_URL = BASE + "ne_110m_land.geojson"
BORDERS_URL = BASE + "ne_110m_admin_0_boundary_lines_land.geojson"
SCALE = 1000
NOTE = ("Made from Natural Earth 1:110m land and admin-0 boundary lines (naturalearthdata.com, v5.1.2), "
        "which is in the public domain. Projected with the Natural Earth projection by web/tools/make_map.py.")


def project(lon, lat):
    """Natural Earth projection (Savric et al.), the same constants as d3-geo's naturalEarth1Raw.
    Returns SVG units: x to the right, y down."""
    lam, phi = math.radians(lon), math.radians(lat)
    p2 = phi * phi
    p4 = p2 * p2
    x = lam * (0.8707 - 0.131979 * p2 + p4 * (-0.013791 + p4 * (0.003971 * p2 - 0.001529 * p4)))
    y = phi * (1.007226 + p2 * (0.015085 + p4 * (-0.044475 + 0.028874 * p2 - 0.005916 * p4)))
    return round(x * SCALE), round(-y * SCALE)


def lines_of(geojson, closed):
    """Every ring (polygons) or line (line strings) as a list of [lon, lat]."""
    for f in geojson["features"]:
        g = f["geometry"]
        if g is None:
            continue
        t, c = g["type"], g["coordinates"]
        if t == "Polygon":
            yield from c
        elif t == "MultiPolygon":
            for poly in c:
                yield from poly
        elif t == "LineString":
            yield c
        elif t == "MultiLineString":
            yield from c


def path(rings, closed):
    """One SVG path: 'm' to each ring's start (relative to the previous pen position), then the
    implicit relative line-tos, dropping points that round to the same spot."""
    out, pen = [], (0, 0)
    for ring in rings:
        pts = []
        for lon, lat, *_ in ring:
            p = project(lon, lat)
            if not pts or p != pts[-1]:
                pts.append(p)
        if closed and len(pts) > 1 and pts[0] == pts[-1]:
            pts.pop()
        if len(pts) < (3 if closed else 2):
            continue
        nums = [pts[0][0] - pen[0], pts[0][1] - pen[1]]
        for a, b in zip(pts, pts[1:]):
            nums += [b[0] - a[0], b[1] - a[1]]
        # Numbers are kept apart by a space, or by the minus sign alone where the next one is negative.
        seg = "m" + str(nums[0]) + "".join(("" if n < 0 else " ") + str(n) for n in nums[1:])
        out.append(seg + ("z" if closed else ""))
        # After 'z' the pen goes back to the ring's start; for open lines it stays at the end.
        pen = pts[0] if closed else pts[-1]
    return "".join(out)


def load(arg, url, tmp):
    if arg:
        return json.loads(Path(arg).read_text(encoding="utf-8"))
    dest = Path(tmp) / url.rsplit("/", 1)[1]
    with urllib.request.urlopen(url, timeout=60) as r:
        dest.write_bytes(r.read())
    return json.loads(dest.read_text(encoding="utf-8"))


def main(argv):
    with tempfile.TemporaryDirectory() as tmp:
        land = load(argv[1] if len(argv) > 1 else None, LAND_URL, tmp)
        borders = load(argv[2] if len(argv) > 2 else None, BORDERS_URL, tmp)
    data = {
        "note": NOTE,
        "source": "https://www.naturalearthdata.com/",
        "licence": "public domain",
        "projection": "naturalEarth1",
        "scale": SCALE,
        "land": path(lines_of(land, True), True),
        "borders": path(lines_of(borders, False), False),
    }
    OUT.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    print(f"{OUT.name}: {OUT.stat().st_size / 1024:.1f} KB "
          f"(land {len(data['land']) / 1024:.1f} KB, borders {len(data['borders']) / 1024:.1f} KB)")


if __name__ == "__main__":
    main(sys.argv)
