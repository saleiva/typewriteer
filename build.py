"""Builds fonts/Typewriteer.{ttf,woff2} and fonts/Typewriteer-Ink.woff2 from Courier Prime.

Every character gets six "strikes" (versions). OpenType rules choose one from
the previous character's strike and the current letter, so the variation runs
along the line without any JavaScript. Two axes scale the effects:
  WEAR 0-100  chipped edges, worn spots and uneven ink
  LEVL 0-100  letters sitting too high, too low or tilted

The Ink file also fades the ink (COLRv1). Safari can't draw that, so pages load
it with tech(color-COLRv1) and fall back to the plain file.
"""
import math
import random
import statistics
from array import array
from multiprocessing import Pool
from pathlib import Path

from fontTools.colorLib.builder import buildCOLR
from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.pens.basePen import BasePen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables as ot
from fontTools.ttLib.tables._f_v_a_r import Axis
from fontTools.ttLib.tables._g_l_y_f import GlyphCoordinates
from fontTools.ttLib.tables.TupleVariation import TupleVariation
from fontTools.ttLib.tables.C_P_A_L_ import Color
from fontTools.varLib import builder as varbuilder
from shapely.geometry import Point, Polygon
from shapely.ops import unary_union
from shapely.prepared import prep

ROOT = Path(__file__).parent
FAMILY = "Typewriteer"
VERSION = "0.100"

# ---- Look -------------------------------------------------------------------
STRENGTH = 0.8          # overall strength of both axes at 100
INK_WEAR = 0.55         # Ink file: how much of the chipping and thinning to keep
INK_FADE = 0.75         # Ink file: how much of FADE to apply
DEFAULT = {"WEAR": 75, "LEVL": 10}  # where the axes start when a page sets nothing
SEED = 7
EXTRA = "áéíóúüñçÁÉÍÓÚÜÑÇ¿¡ªº«»‘’“”–—…€"

# One entry per strike, in thousandths of an em unless noted.
WEAR = [.12, .3, .45, .6, .7, 1]       # how battered (0-1)
INK = [0, -7, 9, 14, -10, -8]            # + heavy ink, - starved ribbon
FADE = [(1, .9), (.8, .4), (1, .75), (1, .85), (.7, .3), (.75, .35)]  # opacity: strong, weak side
STRIKE = [-1, -.5, 0, 0, .5, 1]        # height, shuffled below
N = len(WEAR)

KEY_HEIGHT, STRIKE_HEIGHT = 36, 62              # permanent per key / per strike
KEY_TILT, STRIKE_TILT = 1.8, 2.4                # degrees
GRID = 4                                        # movements snap to this many units; keeps the file small
POINT_SPACING = 30                              # outline detail; lower = bigger file


def undo(moves):
    return [(-a, -b) for a, b in moves]


def snap(moves, k):
    return [(round(a * k / GRID) * GRID, round(b * k / GRID) * GRID) for a, b in moves]


class Flattener(BasePen):
    """Turns curves into short straight segments."""

    def __init__(self, glyphs, step):
        super().__init__(glyphs)
        self.step, self.contours = step, []

    def _moveTo(self, p):
        self.contours.append([p])

    def _lineTo(self, p):
        self.contours[-1].append(p)

    def _qCurveToOne(self, b, c):
        a = self.contours[-1][-1]
        k = max(2, round((math.dist(a, b) + math.dist(b, c)) / self.step))
        for i in range(1, k + 1):
            t = i / k
            self.contours[-1].append(tuple(
                (1 - t) ** 2 * a[j] + 2 * t * (1 - t) * b[j] + t * t * c[j] for j in (0, 1)))


def glyph_shape(glyphs, name, U):
    pen = Flattener(glyphs, 14 * U)
    glyphs[name].draw(pen)
    contours = [c[:-1] if c[0] == c[-1] else c for c in pen.contours if len(c) > 3]
    if not contours:
        return None

    def area(c):
        return sum(c[i - 1][0] * c[i][1] - c[i][0] * c[i - 1][1] for i in range(len(c)))

    outer = area(max(contours, key=lambda c: abs(area(c)))) > 0
    solid = unary_union([Polygon(c).buffer(0) for c in contours if (area(c) > 0) == outer])
    holes = [Polygon(c).buffer(0) for c in contours if (area(c) > 0) != outer]
    return solid.difference(unary_union(holes)) if holes else solid


def resample(shape, U):
    """Outline points close enough together for the edge to crumble."""
    result = []
    for poly in ([shape] if shape.geom_type == "Polygon" else shape.geoms):
        for index, ring in enumerate([poly.exterior, *poly.interiors]):
            k = max(8, round(ring.length / (POINT_SPACING * U)))
            points = [ring.interpolate(i / k, normalized=True).coords[0] for i in range(k)]
            coords = ring.coords[:-1]
            for i, c in enumerate(coords):      # keep sharp corners
                a, b = coords[i - 1], coords[(i + 1) % len(coords)]
                turn = math.atan2(b[1] - c[1], b[0] - c[0]) - math.atan2(c[1] - a[1], c[0] - a[0])
                if abs(math.remainder(turn, 2 * math.pi)) > .35:
                    points.append(c)
            out = []
            for _, p in sorted((ring.project(Point(p)), p) for p in points):
                p = (round(p[0]), round(p[1]))
                if not out or p != out[-1]:
                    out.append(p)
            # TrueType fill: outer rings clockwise, holes counter-clockwise
            if (index == 0) == Polygon(out).exterior.is_ccw:
                out.reverse()
            result.append(out)
    return result


def strike(shape, rings, s, rnd, U):
    """Returns points, contour ends, each point's movement at full wear and the fade direction."""
    x0, y0, x1, y1 = shape.bounds
    cx, cy, half = (x0 + x1) / 2, (y0 + y1) / 2, max(x1 - x0, y1 - y0) / 2
    inside = prep(shape.buffer(.5))
    wear, ink = WEAR[s], INK[s] * U
    angle = rnd.uniform(0, 2 * math.pi)

    def weak_side(x, y):                        # one side of the letter prints weaker
        d = (x - cx) * math.cos(angle) + (y - cy) * math.sin(angle)
        return max(0, min(1, .5 + d / (2 * half)))

    bites = []
    for _ in range(round(1 + wear * 7)):
        p = shape.boundary.interpolate(rnd.random(), normalized=True)
        if rnd.random() < .25 + .75 * weak_side(p.x, p.y):
            bites.append((p.x, p.y, rnd.uniform(28, 75) * U, rnd.uniform(25, 75) * wear * U))

    points, moves, ends = [], [], []
    for ring in rings:
        for i, (x, y) in enumerate(ring):
            a, b = ring[i - 1], ring[(i + 1) % len(ring)]
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = math.hypot(dx, dy) or 1
            nx, ny = -dy / length, dx / length
            move = ink - rnd.uniform(0, 9) * wear * U
            for bx, by, radius, depth in bites:
                q = math.hypot(x - bx, y - by) / radius
                if q < 1:
                    move -= depth * (1 - q * q)
            if move < 0:                        # don't cut through the far side
                t, step = 0, 4 * U
                while t < 60 * U and inside.contains(Point(x - nx * (t + step), y - ny * (t + step))):
                    t += step
                move = max(move, -(.72 if wear > .8 else .5) * t)
            points.append((x, y))
            moves.append((nx * move, ny * move))
        ends.append(len(points) - 1)

    worn, start = None, 0
    for end in ends:
        ring = Polygon([(p[0] + m[0], p[1] + m[1]) for p, m in
                        zip(points[start:end + 1], moves[start:end + 1])]).buffer(0)
        worn = ring if worn is None else worn.symmetric_difference(ring)
        start = end + 1
    area, spots, tries = worn.intersection(shape), [], 0
    while len(spots) < round(wear * wear * 40) and tries < 700:
        tries += 1
        p = Point(rnd.uniform(x0, x1), rnd.uniform(y0, y1))
        if not area.contains(p) or rnd.random() > weak_side(p.x, p.y) ** 1.5:
            continue
        r = min(area.boundary.distance(p) * .9, rnd.uniform(12, 42) * U)
        if r < 5 * U or any(math.hypot(p.x - a, p.y - b) < r + q for a, b, q in spots):
            continue
        spots.append((p.x, p.y, r))
    for x, y, r in spots:                       # worn spots start as invisible dots
        for i in range(6):
            t, q = 2 * math.pi * i / 6, r * rnd.uniform(.6, 1)
            points.append((round(x), round(y)))
            moves.append((q * math.cos(t), q * math.sin(t)))
        ends.append(len(points) - 1)
    reach = (math.cos(angle) * half, math.sin(angle) * half)
    strong, weak = ((round(cx + k * reach[0]), round(cy + k * reach[1])) for k in (-1, 1))
    return points, ends, moves, (s, strong, weak)


def make_rules(classes, cmap):
    """Six-state machine: (previous strike, letter class) -> next strike.

    A strike never follows itself, so doubled letters always differ. Two merges
    per class make the effect of a mid-line edit die out after a while.
    """
    sample = (ROOT / "OFL.txt").read_text().replace("\n", " ")[300:3300]
    text = [classes[cmap[ord(c)]] for c in sample if cmap.get(ord(c)) in classes]

    def run(rules, seq, state=0):
        out = []
        for c in seq:
            state = rules[c][state]
            out.append(state)
        return out

    lines = [[classes[cmap[ord(c)]] for c in line] for line in (
        "The quick brown fox jumps over the lazy dog. ", "El pingüino comió kiwi y habló con el señor. ")]
    best = None
    for seed in range(300):
        rnd, rules = random.Random(seed), []
        for _ in range(N):
            p = list(range(N))
            rnd.shuffle(p)
            step = {p[i]: p[(i + 1) % N] for i in range(N)}
            for x in rnd.sample(range(N), 2):
                step[x] = rnd.choice([y for y in range(N) if y != x])
            rules.append(step)
        used = run(rules, text)
        rarest = min(used.count(k) for k in range(N)) / len(used)
        the = run(rules, [classes[cmap[ord(c)]] for c in "the "] * 8)[-16:]
        looks = len({tuple(the[i:i + 4]) for i in range(0, 16, 4)})
        ripple = []
        for i in range(0, 2400, 120):
            base = run(rules, text[i:i + 200])
            for z in range(1, N):
                other = run(rules, text[i:i + 200], z)
                ripple.append(max((k + 1 for k in range(len(base)) if base[k] != other[k]), default=0))
        # even in repeating text, an edit must settle whatever strike it starts from
        if any(len({run(rules, line * 4, z)[-1] for z in range(N)}) > 1 for line in lines):
            continue
        score = (rarest * 100 + min(looks, 3) * 2 - abs(statistics.median(ripple) - 12) * .5
                 - statistics.quantiles(ripple, n=10)[-1] * .05)
        if best is None or score > best[0]:
            best = (score, rules, rarest, looks, statistics.median(ripple), max(ripple))
    print("rarest strike {:.0%}, looks of \"the\" {}, edit settles after {:.0f} letters (longest {})".format(*best[2:]))
    return best[1]


def features(base, classes, rules):
    fea = ""
    for s in range(N):
        fea += f"@S{s}=[{' '.join(f'{g}.s{s}' for g in base)}];\n"
    for c in range(N):
        fea += f"@C{c}=[{' '.join(g for g in base if classes[g] == c)}];\n"
    for s in range(N):
        fea += f"lookup TO{s} {{\n" + "".join(f" sub {g} by {g}.s{s};\n" for g in base) + f"}} TO{s};\n"
    fea += "lookup STRIKE {\n"
    for c in range(N):
        for s in range(N):
            fea += f" sub @S{s} @C{c}' lookup TO{rules[c][s]};\n"
    for c in range(N):                          # first letter of a line
        fea += f" sub @C{c}' lookup TO{c};\n"
    # rclt keeps working when a page turns ligatures off; calt covers other apps
    return fea + "} STRIKE;\nfeature calt {lookup STRIKE;} calt;\nfeature rclt {lookup STRIKE;} rclt;\n"


def add_fading(font, gradients):
    """Paints every strike in the text colour, fading towards its weak side as WEAR rises."""
    start = DEFAULT["WEAR"] / 100
    regions = varbuilder.buildVarRegionList(
        [{"WEAR": (-1, -1, 0)}, {"WEAR": (0, 1, 1)}], ["WEAR", "LEVL"])
    rows = []                                   # two rows per colour stop: position, opacity
    for ends in FADE:
        for alpha in ends:
            lost = (1 - alpha) * INK_FADE * 16384
            rows += [[0, 0], [round(lost * start), round(-lost * (1 - start))]]
    store = varbuilder.buildVarStore(regions, [varbuilder.buildVarData([0, 1], rows)])

    TEXT_COLOUR, FIXED = 0xFFFF, 0xFFFFFFFF
    paints = {}
    for name, (s, (x0, y0), (x1, y1)) in gradients.items():
        # the third point makes the gradient run straight from the first to the second
        paints[name] = {
            "Format": ot.PaintFormat.PaintGlyph, "Glyph": name,
            "Paint": {
                "Format": ot.PaintFormat.PaintVarLinearGradient, "VarIndexBase": FIXED,
                "x0": x0, "y0": y0, "x1": x1, "y1": y1, "x2": x0 - (y1 - y0), "y2": y0 + (x1 - x0),
                "ColorLine": {"Extend": "pad", "ColorStop": [
                    {"StopOffset": i, "PaletteIndex": TEXT_COLOUR,
                     "Alpha": 1 - (1 - FADE[s][i]) * INK_FADE * start, "VarIndexBase": s * 4 + i * 2}
                    for i in (0, 1)]}}}
    font["COLR"] = buildCOLR(paints, version=1, glyphMap=font.getReverseGlyphMap(), varStore=store)
    cpal = font["CPAL"] = newTable("CPAL")      # required, though only the text colour is used
    cpal.version, cpal.numPaletteEntries = 0, 1
    cpal.palettes = [[Color(0, 0, 0, 255)]]


def build(ink):
    rnd = random.Random(SEED)                   # same seed, so both files match letter for letter
    wear_strength = STRENGTH * (INK_WEAR if ink else 1)
    font = TTFont(ROOT / "sources/CourierPrime-Regular.woff2")
    font.flavor = None
    U = font["head"].unitsPerEm / 1000
    cmap, glyphs = font.getBestCmap(), font.getGlyphSet()
    for tag in ("GSUB", "GPOS", "GDEF", "DSIG", "fpgm", "prep", "cvt ", "gasp", "hdmx", "VDMX", "LTSH"):
        if tag in font:
            del font[tag]

    wanted = [*range(32, 127), *map(ord, EXTRA)]
    missing = [chr(c) for c in wanted if c not in cmap]
    if missing:
        print("not in the source font:", " ".join(missing))
    base = list(dict.fromkeys(cmap[c] for c in wanted if c in cmap))
    classes = {g: i % N for i, g in enumerate(rnd.sample(base, len(base)))}
    key_height = {g: rnd.uniform(-1, 1) for g in base}
    key_tilt = {g: rnd.uniform(-1, 1) for g in base}
    heights = STRIKE[:]
    rnd.shuffle(heights)

    glyf, hmtx = font["glyf"], font["hmtx"].metrics
    order, gvar, gradients = font.getGlyphOrder()[:], {}, {}
    start = {axis: value / 100 for axis, value in DEFAULT.items()}
    for g in base:
        shape = glyph_shape(glyphs, g, U)
        rings = resample(shape, U) if shape else []
        for s in range(N):
            name = f"{g}.s{s}"
            order.append(name)
            pen = TTGlyphPen(None)
            if not shape:
                glyf[name], hmtx[name] = pen.glyph(), hmtx[g]
                continue
            points, ends, moves, gradients[name] = strike(shape, rings, s, rnd, U)
            x0, y0, x1, y1 = shape.bounds
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            lift = (key_height[g] * KEY_HEIGHT + heights[s] * STRIKE_HEIGHT) * U
            tilt = math.radians(key_tilt[g] * KEY_TILT + rnd.uniform(-1, 1) * STRIKE_TILT)
            wear = [(a * wear_strength, b * wear_strength) for a, b in moves]
            level = [(-(y - cy) * tilt * STRENGTH, (lift + (x - cx) * tilt) * STRENGTH) for x, y in points]

            pen.moveTo((0, 0)); pen.lineTo((0, 9)); pen.lineTo((9, 9)); pen.closePath()
            glyph = pen.glyph()
            glyph.coordinates = GlyphCoordinates([
                (p[0] + w[0] + l[0], p[1] + w[1] + l[1])
                for p, w, l in zip(points, snap(wear, start["WEAR"]), snap(level, start["LEVL"]))])
            glyph.endPtsOfContours, glyph.numberOfContours = ends, len(ends)
            glyph.flags = array("B", [1] * len(points))
            glyph.recalcBounds(glyf)
            glyf[name], hmtx[name] = glyph, (hmtx[g][0], glyph.xMin)

            still = [(0, 0)] * 4                # widths never change
            gvar[name] = [
                TupleVariation({axis: region}, undo(snap(delta, start[axis])) + still if region[0] else snap(delta, 1 - start[axis]) + still)
                for axis, delta in (("WEAR", wear), ("LEVL", level))
                for region in ((-1, -1, 0), (0, 1, 1))]

    font.setGlyphOrder(order)
    font["maxp"].numGlyphs = len(order)
    fvar = font["fvar"] = newTable("fvar")
    for tag, label in (("WEAR", "Wear"), ("LEVL", "Level")):
        axis = Axis()
        axis.axisTag, axis.axisNameID = tag, font["name"].addName(label)
        axis.minValue, axis.defaultValue, axis.maxValue = 0, DEFAULT[tag], 100
        fvar.axes.append(axis)
    table = font["gvar"] = newTable("gvar")
    table.version, table.reserved = 1, 0
    table.variations = {g: gvar.get(g, []) for g in order}

    addOpenTypeFeaturesFromString(font, features(base, classes, make_rules(classes, cmap)))
    names = {1: FAMILY, 3: f"{FAMILY} {VERSION}", 4: f"{FAMILY} Regular", 5: f"Version {VERSION}",
             6: f"{FAMILY}-Regular", 16: FAMILY}
    for record in font["name"].names:
        if record.nameID in names:
            record.string = names[record.nameID]
    # the licence has to travel with every copy of the font
    font["name"].setName((ROOT / "OFL.txt").read_text().strip(), 13, 3, 1, 0x409)
    font["name"].setName("https://openfontlicense.org", 14, 3, 1, 0x409)
    font["head"].fontRevision = float(VERSION)
    font["post"].formatType = 3.0

    (ROOT / "fonts").mkdir(exist_ok=True)
    if ink:
        add_fading(font, gradients)
    else:
        font.save(ROOT / f"fonts/{FAMILY}.ttf")
    font.flavor = "woff2"
    font.save(ROOT / f"fonts/{FAMILY}{'-Ink' if ink else ''}.woff2")


if __name__ == "__main__":
    with Pool(2) as pool:
        pool.map(build, [False, True])
