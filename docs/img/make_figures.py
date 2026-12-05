#!/usr/bin/env python3
"""Draw the SVG figures used in docs/ from the published counts.

Standard library only. Every number below is copied from the tables in
docs/chosen-text-analysis.md; the figures are drawings of those tables, not new measurements.

    python3 docs/img/make_figures.py        # writes the .svg files beside this script
"""

from __future__ import annotations

from pathlib import Path

OUT = Path(__file__).resolve().parent

# Categorical slots, fixed order (validated: light surface, adjacent CVD dE >= 12.6).
BLUE, ORANGE, AQUA = "#257de0", "#f47230", "#00b894"
INK, INK2, SURFACE = "#1f1f1f", "#5c5c5c", "#ffffff"
FONT = "font-family='-apple-system, Segoe UI, Helvetica, Arial, sans-serif'"


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def svg(w: int, h: int, body: list[str], title: str) -> str:
    return (f"<svg xmlns='http://www.w3.org/2000/svg' width='{w}' height='{h}' viewBox='0 0 {w} {h}' "
            f"role='img' aria-label='{esc(title)}' {FONT}>\n<title>{esc(title)}</title>\n"
            f"<rect width='{w}' height='{h}' fill='{SURFACE}'/>\n" + "\n".join(body) + "\n</svg>\n")


def text(x, y, s, size=13, fill=INK, anchor="start", weight="normal") -> str:
    return (f"<text x='{x}' y='{y}' font-size='{size}' fill='{fill}' text-anchor='{anchor}' "
            f"font-weight='{weight}'>{esc(s)}</text>")


def legend(x, y, items) -> list[str]:
    out = []
    for label, color in items:
        out.append(f"<rect x='{x}' y='{y - 10}' width='12' height='12' rx='2' fill='{color}'/>")
        out.append(text(x + 18, y, label, 12, INK2))
        x += 30 + 7 * len(label)
    return out


def stacked_rows(title, subtitle, rows, series, note, fname, label_w=230, w=860):
    """Horizontal 100 percent stacked bars. rows: [(label, [v1, v2, ...])]."""
    top, bar_h, gap = 92, 24, 16
    x0, x1 = label_w, w - 30
    h = top + len(rows) * (bar_h + gap) + 60
    b = [text(20, 30, title, 16, weight="bold"), text(20, 52, subtitle, 12, INK2)]
    b += legend(20, 76, series)
    for i, (label, vals) in enumerate(rows):
        y = top + i * (bar_h + gap)
        total = sum(vals)
        b.append(text(x0 - 10, y + bar_h / 2 + 4, label, 12, INK, "end"))
        x = x0
        for (name, color), v in zip(series, vals):
            if v == 0:
                continue
            wseg = (x1 - x0) * v / total
            b.append(f"<rect x='{x:.1f}' y='{y}' width='{max(wseg - 2, 1):.1f}' height='{bar_h}' rx='2' "
                     f"fill='{color}'><title>{esc(label)}: {esc(name)} {v:,} of {total:,}</title></rect>")
            if wseg > 70:
                b.append(text(x + 6, y + bar_h / 2 + 4, f"{v:,}", 11, SURFACE, weight="bold"))
            x += wseg
    for frac in (0, 0.25, 0.5, 0.75, 1.0):
        gx = x0 + (x1 - x0) * frac
        b.append(text(gx, h - 34, f"{int(frac * 100)}%", 11, INK2, "middle"))
    b.append(text(20, h - 12, note, 11, INK2))
    (OUT / fname).write_text(svg(w, h, b, title))


def placement():
    series = [("Compressed, decodes whole", BLUE), ("Stored plain", ORANGE),
              ("Cut or split at a 4 KiB boundary", AQUA)]
    rows = [
        ("CTA001 (format inferred)", [19336, 5201, 18 + 20]),
        ("CTB002 (test of 0.1.0)", [19380, 5196, 0]),
        ("CTD004 (test of 0.2.0)", [19383, 5181, 5 + 7]),
        ("CTE005 (compression off)", [0, 24576, 0]),
        ("CTF006 (compression off)", [0, 24576, 0]),
    ]
    stacked_rows("Where the planted marker pages ended up in pagefile.sys",
                 "24,576 marker pages planted per run; CTA001 found 24,575. Counts from the Runs table.",
                 rows, series, "Labels show counts; segments under about 70 px wide are unlabeled (cut or split: 38, 0, 12).",
                 "placement.svg")


def per_class():
    series = [("Recovered by pfcarve 0.2.0", BLUE), ("Stored plain (not carved)", ORANGE),
              ("Compressed but not recovered, or split", AQUA)]
    rows = [  # (recovered, plain, rest) per class in CTD004; rest = planted - recovered - plain
        ("one-byte fill", [1821, 0, 0]),
        ("short period", [1821, 0, 0]),
        ("literal runs", [1819, 0, 2]),
        ("match lengths", [1820, 0, 0]),
        ("mixed", [1820, 0, 0]),
        ("word text", [1819, 0, 1]),
        ("one long match in random", [745, 1074, 2]),
        ("random with a zero tail", [200, 1619, 1]),
        ("fully random", [0, 1817, 3]),
        ("real file with a marker", [7518, 671, 3]),
    ]
    stacked_rows("What pfcarve 0.2.0 recovered, by page class (run CTD004)",
                 "Each bar is the pages planted in that class. Incompressible pages are stored plain, which is why recovery over planted is about 79 percent.",
                 rows, series, "Counts from the per-class table. The unmarked held-out class cannot be split this way and is not drawn.",
                 "per-class.svg", label_w=210)


def gaps():
    title = "What lies between neighboring planted blocks (run CTD004)"
    rows = [
        ("No gap", 538),
        ("1-15 bytes, zero, to next 16", 10639),
        ("1-15 bytes, other", 0),
        ("16-255 bytes, zero", 20),
        ("16-255 bytes, not zero", 83),
        ("256 B-16 KiB, zero", 116),
        ("256 B-16 KiB, not zero", 7771),
        ("16 KiB or more", 215),
    ]
    w, label_w, top, bar_h, gap = 860, 230, 70, 22, 12
    x0, x1 = label_w, w - 90
    h = top + len(rows) * (bar_h + gap) + 34
    vmax = max(v for _, v in rows)
    b = [text(20, 30, title, 16, weight="bold"),
         text(20, 52, "19,382 neighbor pairs. Most blocks are packed: the next starts at the previous end rounded up to 16.", 12, INK2)]
    for i, (label, v) in enumerate(rows):
        y = top + i * (bar_h + gap)
        b.append(text(x0 - 10, y + bar_h / 2 + 4, label, 12, INK, "end"))
        bw = (x1 - x0) * v / vmax
        if v:
            b.append(f"<rect x='{x0}' y='{y}' width='{max(bw, 2):.1f}' height='{bar_h}' rx='2' fill='{BLUE}'>"
                     f"<title>{esc(label)}: {v:,}</title></rect>")
        b.append(text(x0 + max(bw, 2) + 6, y + bar_h / 2 + 4, f"{v:,}", 12, INK2))
    b.append(text(20, h - 10, "Counts from the neighbor table. A gap that is not all zero holds something the locator did not look for.", 11, INK2))
    (OUT / "gaps.svg").write_text(svg(w, h, b, title))


def layout():
    """Schematic of a stretch of pagefile: 16-byte grid, packed blocks, zero padding, a plain page."""
    title = "How compressed pages sit in pagefile.sys (schematic, not to scale)"
    w, h = 860, 250
    x0, y, bh = 30, 90, 46
    b = [text(20, 30, title, 16, weight="bold"),
         text(20, 52, "Each compressed page is one raw LZ4 block: no header, no length, no end marker. Every block starts on a multiple of 16.", 12, INK2)]
    unit = 8  # px per 16 bytes in this drawing
    segs = [  # (kind, units of 16 bytes, label)
        ("block", 14, "block A"), ("pad", 1, ""), ("block", 9, "block B"), ("pad", 1, ""),
        ("block", 22, "block C"), ("block", 11, "block D"), ("pad", 1, ""),
        ("plain", 256 // 4, "page stored plain: 4096 bytes"), ("block", 12, "block E"), ("pad", 1, ""),
    ]
    x = x0
    for kind, units, label in segs:
        sw = units * unit if kind != "plain" else 200
        if kind == "block":
            b.append(f"<rect x='{x}' y='{y}' width='{sw - 2}' height='{bh}' rx='2' fill='{BLUE}'/>")
            b.append(text(x + sw / 2, y + bh / 2 + 4, label, 11, SURFACE, "middle", "bold"))
        elif kind == "pad":
            b.append(f"<rect x='{x}' y='{y}' width='{sw - 2}' height='{bh}' rx='2' fill='#f4f4f4' stroke='#bdbdbd' stroke-dasharray='2 2'/>")
        else:
            b.append(f"<rect x='{x}' y='{y}' width='{sw - 2}' height='{bh}' rx='2' fill='{ORANGE}'/>")
            b.append(text(x + sw / 2, y + bh / 2 + 4, label, 11, SURFACE, "middle", "bold"))
        x += sw
    for gx in range(x0, x + 1, unit):
        b.append(f"<line x1='{gx}' y1='{y - 6}' x2='{gx}' y2='{y - 1}' stroke='#bdbdbd'/>")
    ny = y + bh + 30
    b.append(f"<rect x='30' y='{ny - 10}' width='12' height='12' rx='2' fill='{BLUE}'/>")
    b.append(text(48, ny, "LZ4 block, 37 to 3,983 bytes; decodes to exactly 4096 bytes and ends on a literal run of 5 or more", 12, INK2))
    b.append(f"<rect x='30' y='{ny + 12}' width='12' height='12' rx='2' fill='#f4f4f4' stroke='#bdbdbd' stroke-dasharray='2 2'/>")
    b.append(text(48, ny + 22, "zero padding up to the next multiple of 16 (blocks C and D show the no-gap case)", 12, INK2))
    b.append(f"<rect x='30' y='{ny + 34}' width='12' height='12' rx='2' fill='{ORANGE}'/>")
    b.append(text(48, ny + 44, "a page that did not compress enough, kept plain inside the store, also on a multiple of 16", 12, INK2))
    b.append(text(20, h - 8, "Tick marks: 16-byte boundaries. Blocks are mostly in order, so 42 percent of them cross a 4 KiB boundary of the file and still decode.", 11, INK2))
    (OUT / "layout.svg").write_text(svg(w, h, b, title))


def passthrough():
    """Schematic of pfcarve --expand: plain bytes copied, each claimed block swapped for its page."""
    title = "pfcarve --expand: one stream with the plain bytes and the decoded pages (schematic)"
    w, h = 860, 320
    TINT = {"plain": "#fde3d6", "block": "#d6e7fa", "pad": "#f4f4f4"}  # light versions, drawn without transparency
    b = [text(20, 30, title, 16, weight="bold"),
         text(20, 52, "Bytes are written in pagefile order. A block with overlap 0 is replaced in place by the 4096 bytes it decodes to.", 12, INK2)]
    y1, y2, bh = 96, 196, 40
    b.append(text(20, y1 - 10, "pagefile.sys", 12, INK, weight="bold"))
    b.append(text(20, y2 + bh + 16, "expanded stream", 12, INK, weight="bold"))
    # (kind, width in the pagefile, width in the stream, label)
    segs = [("plain", 120, 120, "plain"), ("block", 50, 150, "block A"), ("pad", 8, 8, ""),
            ("block", 70, 150, "block B"), ("plain", 150, 150, "page stored plain"), ("block", 58, 150, "block C")]
    xa = xb = 30
    for kind, wa, wb, label in segs:
        color = {"plain": ORANGE, "block": BLUE, "pad": "#f4f4f4"}[kind]
        stroke = " stroke='#bdbdbd' stroke-dasharray='2 2'" if kind == "pad" else ""
        b.append(f"<rect x='{xa}' y='{y1}' width='{wa - 2}' height='{bh}' rx='2' fill='{color}'{stroke}/>")
        out_color = AQUA if kind == "block" else color
        b.append(f"<rect x='{xb}' y='{y2}' width='{wb - 2}' height='{bh}' rx='2' fill='{out_color}'{stroke}/>")
        if label:
            b.append(text(xa + wa / 2, y1 + bh / 2 + 4, label if kind != "plain" or wa > 100 else "", 11, SURFACE, "middle", "bold"))
            out_label = f"page from {label}" if kind == "block" else label
            b.append(text(xb + wb / 2, y2 + bh / 2 + 4, out_label, 11, SURFACE, "middle", "bold"))
        b.append(f"<polygon points='{xa},{y1 + bh} {xa + wa - 2},{y1 + bh} {xb + wb - 2},{y2} {xb},{y2}' fill='{TINT[kind]}' stroke='none'/>")
        xa += wa
        xb += wb
    ly = y2 + bh + 40
    for i, (label, color) in enumerate([("compressed block (LZ4)", BLUE), ("its 4096 decoded bytes", AQUA),
                                        ("copied unchanged", ORANGE)]):
        b.append(f"<rect x='{30 + i * 250}' y='{ly - 10}' width='12' height='12' rx='2' fill='{color}'/>")
        b.append(text(48 + i * 250, ly, label, 12, INK2))
    b.append(text(20, h - 8, "--map records each stretch: stream offset, pagefile offset, the two lengths, plain or page.", 11, INK2))
    (OUT / "passthrough.svg").write_text(svg(w, h, b, title))


if __name__ == "__main__":
    passthrough()
    layout()
    placement()
    per_class()
    gaps()
    print("wrote", ", ".join(sorted(p.name for p in OUT.glob("*.svg"))))
