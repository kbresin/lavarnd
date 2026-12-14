#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-only
"""Draw the tally statistics demo as static PNGs (and optionally GIF movies).

Reads the saved frames in data/tally-frames.json, another saved copy of
/api/frames, or /api/frames from a running demos app, and draws the same three charts as /tally: the 4-bit tally, the 8-bit tally
and the count of 1 bits, magnified around the expected value with ±1σ and
±2σ bands, and unmagnified from zero. Needs only Pillow.

    python3 tally_png.py -o tally-out
    python3 tally_png.py http://10.0.11.27/demos/api/frames --movie -o tally-out

It writes, for the newest frame (or --frame N):

    tally16.png  tally256.png  ones.png  tally.png      (magnified)
    tally16-unmag.png ... tally-unmag.png               (unmagnified)

tally.png is the three charts on one sheet. --movie also writes
tally16.gif, tally256.gif, ones.gif and tally.gif over all the frames, like
the original site's animated GIFs. When reading from a URL, the reply is
saved as frames.json beside the images, in the same form as
data/tally-frames.json.
"""

import argparse
import json
import math
import os
import sys
import urllib.request

from PIL import Image, ImageDraw, ImageFont

SCALE = 2                       # pixels per CSS px, for sharp text
WIDTH, HEIGHT = 760, 260        # chart size in CSS px
STEP_MS, HOLD_MS = 160, 1500    # movie timing, as on the page

# The light theme from static/style.css.
COL = {
    "bg": "#ffffff", "fg": "#1d1b19", "muted": "#6b645c", "line": "#e7e0d8",
    "bar": "#ea580c", "bar_neg": "#b45309", "expect": "#1d1b19",
    "band1": (234, 88, 12, 26), "band2": (234, 88, 12, 13),
    "frame": (29, 27, 25, 26), "accent": "#c2410c",
}

FONT_DIRS = ["/usr/share/fonts/dejavu-sans-fonts", "/usr/share/fonts/truetype/dejavu",
             "/usr/share/fonts/TTF", "/usr/local/share/fonts"]


def font(size, bold=False):
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    for d in FONT_DIRS:
        path = os.path.join(d, name)
        if os.path.exists(path):
            return ImageFont.truetype(path, size * SCALE)
    try:
        return ImageFont.truetype(name, size * SCALE)
    except OSError:
        return ImageFont.load_default()


# ---- statistics -----------------------------------------------------------

def gammaq(a, x):
    """Q(a, x), the regularized upper incomplete gamma function."""
    if x <= 0:
        return 1.0
    lnpre = -x + a * math.log(x) - math.lgamma(a)
    if x < a + 1:                       # series for P, then Q = 1 - P
        ap, total = a, 1 / a
        delta = total
        for _ in range(1000):
            ap += 1
            delta *= x / ap
            total += delta
            if abs(delta) < abs(total) * 1e-15:
                break
        return max(0.0, 1 - total * math.exp(lnpre))
    tiny = 1e-300                       # continued fraction (modified Lentz)
    b = x + 1 - a
    c, d = 1 / tiny, 1 / b
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = d if abs(d) >= tiny else tiny
        c = b + an / c
        c = c if abs(c) >= tiny else tiny
        d = 1 / d
        h *= d * c
        if abs(d * c - 1) < 1e-15:
            break
    return math.exp(lnpre) * h


def tally_stats(counts, n):
    """Expected count, σ, χ² and p for `n` draws over len(counts) values."""
    p = 1 / len(counts)
    expected = n * p
    sigma = math.sqrt(n * p * (1 - p))
    chi2 = sum((o - expected) ** 2 / expected for o in counts)
    df = len(counts) - 1
    return {"expected": expected, "sigma": sigma, "chi2": chi2, "df": df,
            "p": gammaq(df / 2, chi2 / 2)}


def fmt(x):
    return f"{round(x):,}"


def fmt_p(p):
    return f"{p:.1e}" if p < 0.001 else f"{p:.3f}"


# ---- drawing ----------------------------------------------------------------

def scale(values, expected, sigma, magnified, zero_max=None):
    """The y range and ticks, as in tally.js."""
    if not magnified:
        top = zero_max or max(max(values), expected) * 1.25
        ticks = [(v, fmt(v)) for v in (0, expected / 2, expected)]
        if zero_max:
            ticks.append((zero_max, fmt(zero_max)))
        return {"lo": 0, "hi": top, "base": 0, "ticks": ticks}
    dev = max(abs(v - expected) for v in values)
    half = max(4 * sigma, dev * 1.15)
    ticks = []
    for k in (-4, -2, 0, 2, 4):
        if abs(k * sigma) <= half:
            label = fmt(expected) if k == 0 else f"{'+' if k > 0 else '−'}{abs(k)}σ"
            ticks.append((expected + k * sigma, label))
    return {"lo": expected - half, "hi": expected + half, "base": expected, "ticks": ticks}


class Chart:
    """One chart panel: a title line, a stat line and the plot area."""

    HEAD = 44                           # CSS px above the plot for the titles

    def __init__(self, title, stat, sc, magnified, expected, sigma):
        self.img = Image.new("RGBA", (WIDTH * SCALE, (HEIGHT + self.HEAD) * SCALE), COL["bg"])
        self.d = ImageDraw.Draw(self.img)
        self.small = font(12)
        self.sc = sc
        self.d.text((10 * SCALE, 8 * SCALE), title, fill=COL["fg"], font=font(15, bold=True))
        self.d.text((10 * SCALE, 28 * SCALE), stat, fill=COL["muted"], font=self.small)
        widest = max(self.d.textlength(t[1], font=self.small) for t in sc["ticks"]) / SCALE
        self.l, self.r = math.ceil(widest) + 10, WIDTH - 8
        self.t, self.b = self.HEAD + 8, self.HEAD + HEIGHT - 22
        if magnified:
            self.band(expected, 2 * sigma, COL["band2"])
            self.band(expected, sigma, COL["band1"])
        for v, label in sc["ticks"]:
            yy = round(self.y(v))
            self.line(self.l, yy, self.r, yy, COL["line"], 1)
            self.text(self.l - 6, self.y(v), label, COL["muted"], "rm")

    def y(self, v):
        sc = self.sc
        return self.t + (sc["hi"] - v) / (sc["hi"] - sc["lo"]) * (self.b - self.t)

    def px(self, *xy):
        return [c * SCALE for c in xy]

    def line(self, x0, y0, x1, y1, fill, width):
        self.d.line(self.px(x0, y0, x1, y1), fill=fill, width=max(1, round(width * SCALE)))

    def rect(self, x0, y0, x1, y1, fill):
        self.d.rectangle(self.px(x0, y0, x1, y1), fill=fill)

    def text(self, x, y, s, fill, anchor, fnt=None):
        self.d.text(self.px(x, y), s, fill=fill, font=fnt or self.small, anchor=anchor)

    def band(self, mid, half, rgba):
        layer = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).rectangle(
            self.px(self.l, self.y(mid + half), self.r, self.y(mid - half)), fill=rgba)
        self.img.alpha_composite(layer)
        self.d = ImageDraw.Draw(self.img)

    def expected_line(self, v):
        yy, x = self.y(v), self.l
        while x < self.r:               # dashed, 5 on and 4 off
            self.line(x, yy, min(x + 5, self.r), yy, COL["expect"], 1.25)
            x += 9

    def big_number(self, n):
        """The frame number, large and faint in the corner, as on the original GIFs."""
        layer = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        ld.text(self.px(self.r - 6, self.t + 2), "FRAME", fill=COL["frame"],
                font=font(12, bold=True), anchor="ra")
        ld.text(self.px(self.r - 4, self.t + 14), str(n).rjust(2, "0"), fill=COL["frame"],
                font=font(44, bold=True), anchor="ra")
        self.img.alpha_composite(layer)
        self.d = ImageDraw.Draw(self.img)


def draw_bars(title, counts, st, frame_no, label_every, magnified):
    sc = scale(counts, st["expected"], st["sigma"], magnified)
    stat = f"χ² = {st['chi2']:.1f} on {st['df']} df, p = {fmt_p(st['p'])}   " \
           f"(1σ = {fmt(st['sigma'])} counts)"
    ch = Chart(title, stat, sc, magnified, st["expected"], st["sigma"])
    ch.big_number(frame_no)
    n = len(counts)
    slot = (ch.r - ch.l) / n
    gap = min(4, slot * 0.2) if slot > 6 else 0
    yb = ch.y(sc["base"])
    for i, c in enumerate(counts):
        yv = ch.y(c)
        x0 = ch.l + i * slot + gap / 2
        top, h = min(yv, yb), max(1, abs(yb - yv))
        ch.rect(x0, top, x0 + max(1, slot - gap) - 1 / SCALE, top + h,
                COL["bar"] if c >= sc["base"] else COL["bar_neg"])
    ch.expected_line(st["expected"])
    for i in range(0, n, label_every):
        label = f"{i:X}" if n == 16 else f"0x{i:02x}"
        ch.text(ch.l + (i + 0.5) * slot, ch.b + 5, label, COL["muted"], "ma")
    return ch.img


def draw_ones(frames, index, nbits, magnified):
    expected, sigma = nbits / 2, math.sqrt(nbits) / 2
    values = [f["ones"] for f in frames]
    sc = scale(values, expected, sigma, magnified, nbits)
    z = (values[index] - expected) / sigma
    stat = f"{fmt(values[index])} of {fmt(nbits)} bits are 1 in frame " \
           f"{frames[index]['frame']}, z = {z:+.2f}   (1σ = {fmt(sigma)} bits)".replace("-", "−")
    ch = Chart("Bits that are 1, over the last frames", stat, sc, magnified, expected, sigma)
    n = len(frames)
    x = lambda i: ch.l + (i / (n - 1) if n > 1 else 0.5) * (ch.r - ch.l)  # noqa: E731
    ch.expected_line(expected)
    pts = [tuple(ch.px(x(i), ch.y(v))) for i, v in enumerate(values)]
    if len(pts) > 1:
        ch.d.line(pts, fill=COL["bar"], width=2 * SCALE, joint="curve")
    cx, cy = ch.px(x(index), ch.y(values[index]))
    rad = 4.5 * SCALE
    ch.d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=COL["accent"])
    ch.text(ch.l, ch.b + 5, f"frame {frames[0]['frame']}", COL["muted"], "la")
    ch.text(ch.r, ch.b + 5, f"frame {frames[-1]['frame']}", COL["muted"], "ra")
    return ch.img


def charts(data, index, magnified):
    """The three charts for frames[index]: tally16, tally256, ones."""
    frames, pool = data["frames"], data["pool_size"]
    f = frames[index]
    s16 = tally_stats(f["tally16"], pool * 2)
    s256 = tally_stats(f["tally256"], pool)
    return {
        "tally16": draw_bars("4-bit values (nibbles): how often each of 0–F occurs",
                             f["tally16"], s16, f["frame"], 1, magnified),
        "tally256": draw_bars("8-bit values (bytes): how often each of 0x00–0xff occurs",
                              f["tally256"], s256, f["frame"], 32, magnified),
        "ones": draw_ones(frames, index, pool * 8, magnified),
    }


def sheet(imgs, data, index, magnified):
    """The three charts stacked, under a heading."""
    f = data["frames"][index]
    head = 52 * SCALE
    w = imgs[0].width
    out = Image.new("RGBA", (w, head + sum(i.height for i in imgs)), COL["bg"])
    d = ImageDraw.Draw(out)
    d.text((10 * SCALE, 10 * SCALE), "LavaRnd tally statistics", fill=COL["fg"],
           font=font(20, bold=True))
    when = f"frame {f['frame']}, pool of {fmt(data['pool_size'])} bytes, " \
           f"{'magnified around the expected count, bands at ±1σ and ±2σ' if magnified else 'unmagnified, from zero'}"
    d.text((10 * SCALE, 34 * SCALE), when, fill=COL["muted"], font=font(12))
    y = head
    for im in imgs:
        out.paste(im, (0, y))
        y += im.height
    return out


# ---- output -----------------------------------------------------------------

def load(source):
    if source.startswith(("http://", "https://")):
        with urllib.request.urlopen(source, timeout=30) as resp:
            return json.load(resp), True
    with open(source) as fh:
        return json.load(fh), False


def flat(img):
    return img.convert("RGB")


def save_movie(path, frames_imgs):
    """An animated GIF; holds on the last frame like the page does."""
    pal = [im.convert("RGB").quantize(colors=64, method=Image.Quantize.MEDIANCUT)
           for im in frames_imgs]
    durations = [STEP_MS] * (len(pal) - 1) + [HOLD_MS]
    pal[0].save(path, save_all=True, append_images=pal[1:], duration=durations,
                loop=0, optimize=True, disposal=1)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("source", nargs="?",
                    default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                         "data", "tally-frames.json"),
                    help="a saved frames file, or the URL of /api/frames "
                         "(default: the saved tally frames)")
    ap.add_argument("-o", "--out", default="tally-png", help="output directory (default: %(default)s)")
    ap.add_argument("--frame", type=int, help="frame number to draw (default: the newest)")
    ap.add_argument("--movie", action="store_true", help="also write animated GIFs of every frame")
    args = ap.parse_args(argv)

    data, fetched = load(args.source)
    if data.get("error"):
        sys.exit(f"tally_png: the server reports an error: {data['error']}")
    frames = data.get("frames") or []
    if not frames:
        sys.exit(f"tally_png: no frames yet (pool {fmt(data.get('filled', 0))} of "
                 f"{fmt(data.get('pool_size', 0))} bytes filled)")
    if args.frame is None:
        index = len(frames) - 1
    else:
        nums = [f["frame"] for f in frames]
        if args.frame not in nums:
            sys.exit(f"tally_png: frame {args.frame} isn't there; have {nums[0]}–{nums[-1]}")
        index = nums.index(args.frame)

    os.makedirs(args.out, exist_ok=True)
    written = []
    if fetched:
        path = os.path.join(args.out, "frames.json")
        with open(path, "w") as fh:
            json.dump(data, fh)
        written.append(path)

    for magnified, suffix in ((True, ""), (False, "-unmag")):
        imgs = charts(data, index, magnified)
        for name, im in imgs.items():
            path = os.path.join(args.out, f"{name}{suffix}.png")
            flat(im).save(path, optimize=True)
            written.append(path)
        path = os.path.join(args.out, f"tally{suffix}.png")
        flat(sheet(list(imgs.values()), data, index, magnified)).save(path, optimize=True)
        written.append(path)

    if args.movie and len(frames) > 1:
        movie = {"tally16": [], "tally256": [], "ones": [], "tally": []}
        for i in range(len(frames)):
            imgs = charts(data, i, True)
            for name, im in imgs.items():
                movie[name].append(im)
            movie["tally"].append(sheet(list(imgs.values()), data, i, True))
        for name, seq in movie.items():
            path = os.path.join(args.out, f"{name}.gif")
            save_movie(path, seq)
            written.append(path)

    f = frames[index]
    print(f"frame {f['frame']} ({len(frames)} frames, {frames[0]['frame']}–{frames[-1]['frame']})")
    for path in written:
        print("  " + path)


if __name__ == "__main__":
    main()
