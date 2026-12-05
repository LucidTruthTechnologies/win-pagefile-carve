"""How much of each known file, and of its decoded pixels, is in a pagefile or a pfcarve stream?

    python3 demo/refscan.py --manifest M --kitdir DIR --refs DIR [--map FILE] [--out JSON] STREAM

STREAM is a pagefile, or the output of `pfcarve --expand`. For every picture in cat_kit.py's manifest,
three references are cut into 32-byte fragments: the file as served (`file`), and its decoded pixels
in BGRA and in RGBA byte order (`bgra`, `rgba`). A fragment is kept only when it holds at least 12
distinct byte values and occurs in no other reference, so a flat patch of sky or a run of zeros
cannot score. Fragments start every 512 bytes of a file and every 2048 bytes of a pixel array.

A fragment counts as found when its 32 bytes occur anywhere in STREAM (at any byte offset). With
--map (pfcarve's map of the stream), every hit is also placed in a `page` stretch (a decoded block)
or a `plain` stretch (bytes passed through), so the result says where in the pagefile it came from.

The canary strings in the manifest (the gallery's title and page text, one line per picture) are
counted in ASCII and in UTF-16LE. The JSON output (--out) also gives, for each reference, up to three
found fragments with their offset in the reference and their first offsets in STREAM, and two measures
of how scattered the reference is: `placements`, the number of distinct values of (offset in STREAM
minus offset in the reference) over every hit (a reference stored in one contiguous run has 1; each
further piece, or each further copy, adds one), and `max_copies`, the most times any one fragment
occurs (at most 16 occurrences are recorded per fragment).

This measures presence of known content only. A found fragment proves those 32 bytes are in the
stream; it says nothing about which process held them or when. The decoys (never served) are the
control: any fragment of theirs found is a false hit of the method.
"""

from __future__ import annotations

import argparse
import json
import mmap
import sys
from pathlib import Path

import numpy as np

VERSION = "0.2.0"
FRAG = 32
STRIDE = {"file": 512, "bgra": 2048, "rgba": 2048}
CHUNK = 128 << 20


def fragments(data: bytes, stride: int) -> list[tuple[int, bytes]]:
    out = []
    for off in range(0, len(data) - FRAG + 1, stride):
        f = data[off:off + FRAG]
        if len(set(f)) >= 12:
            out.append((off, f))
    return out


def load_refs(manifest: dict, kitdir: Path, refs: Path) -> list[dict]:
    items = []
    for f in manifest["files"]:
        stem = f["file"].replace(".", "-")
        where = refs if f["role"] == "decoy" else kitdir
        for kind, path in (("file", where / f["file"]), ("bgra", refs / f"{stem}.bgra"), ("rgba", refs / f"{stem}.rgba")):
            items.append({"n": f["n"], "role": f["role"], "file": f["file"], "kind": kind, "frags": fragments(path.read_bytes(), STRIDE[kind])})
    # drop any fragment that two references share: it cannot be attributed to one picture
    seen: dict[bytes, int] = {}
    for it in items:
        for _, fr in it["frags"]:
            seen[fr] = seen.get(fr, 0) + 1
    for it in items:
        it["frags"] = [(o, fr) for o, fr in it["frags"] if seen[fr] == 1]
    return items


def scan(stream: Path, items: list[dict]) -> dict[bytes, list[int]]:
    """Every stream offset where a fragment's 32 bytes occur, at most 16 per fragment."""
    byfrag = {fr: [] for it in items for _, fr in it["frags"]}
    heads = {}
    for fr in byfrag:
        heads.setdefault(int.from_bytes(fr[:8], "little"), []).append(fr)
    keys = np.array(sorted(heads), dtype=np.uint64)
    with open(stream, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        size = len(mm)
        for base in range(0, size, CHUNK):
            stop = min(size, base + CHUNK + FRAG)
            buf = mm[base:stop]
            for phase in range(8):
                n = (len(buf) - phase) // 8
                if n <= 0:
                    continue
                v = np.frombuffer(buf, dtype="<u8", count=n, offset=phase)
                idx = np.searchsorted(keys, v)
                idx[idx == len(keys)] = 0
                for j in np.nonzero(keys[idx] == v)[0]:
                    off = phase + 8 * int(j)
                    if base + off >= min(size, base + CHUNK):
                        continue  # belongs to the next chunk
                    for fr in heads[int(v[j])]:
                        if buf[off:off + FRAG] == fr and len(byfrag[fr]) < 16:
                            byfrag[fr].append(base + off)
    return byfrag


def read_map(path: Path):
    so, kind = [], []
    for line in path.read_text().splitlines()[1:]:
        a, _b, _c, _d, k = line.split("\t")
        so.append(int(a))
        kind.append(k == "page")
    return np.array(so, dtype=np.int64), np.array(kind, dtype=bool)


def count_canaries(stream: Path, strings: list[str]) -> list[dict]:
    pats = [(s, enc, s.encode(enc)) for s in strings for enc in ("ascii", "utf-16-le")]
    counts = {(s, enc): 0 for s, enc, _ in pats}
    longest = max(len(p) for _, _, p in pats)
    with open(stream, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        for base in range(0, len(mm), CHUNK):
            buf = mm[base:base + CHUNK + longest - 1]
            for s, enc, p in pats:
                i = buf.find(p)
                while i != -1:
                    if i < CHUNK:
                        counts[(s, enc)] += 1
                    i = buf.find(p, i + 1)
    return [{"text": s, "encoding": enc, "count": c} for (s, enc), c in counts.items()]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="refscan.py", description=(__doc__ or "").split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("-v", "--version", action="version", version=VERSION)
    p.add_argument("--manifest", required=True, type=Path)
    p.add_argument("--kitdir", required=True, type=Path)
    p.add_argument("--refs", required=True, type=Path)
    p.add_argument("--map", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("stream", type=Path)
    a = p.parse_args(argv)
    if not a.stream.is_file():
        print(f"refscan: {a.stream} not found", file=sys.stderr)
        return 4
    m = json.loads(a.manifest.read_text())
    items = load_refs(m, a.kitdir, a.refs)
    hits = scan(a.stream, items)
    segs = read_map(a.map) if a.map else None
    rows = []
    for it in items:
        found = page = plain = 0
        examples = []
        placements: set[int] = set()
        for fo, fr in it["frags"]:
            offs = hits[fr]
            if not offs:
                continue
            found += 1
            placements.update(so - fo for so in offs)
            if len(examples) < 3:
                examples.append({"fragment_offset": fo, "stream_offsets": offs[:3], "fragment_hex": fr.hex()})
            if segs is not None:
                k = segs[1][np.searchsorted(segs[0], np.array(offs), side="right") - 1]
                page += bool(k.any())
                plain += bool((~k).any())
        row = {"n": it["n"], "role": it["role"], "file": it["file"], "kind": it["kind"], "fragments": len(it["frags"]), "found": found,
               "placements": len(placements), "max_copies": max((len(hits[fr]) for _, fr in it["frags"]), default=0),
               "examples": examples}
        if segs is not None:
            row.update({"found_in_decoded_pages": page, "found_in_plain_bytes": plain})
        rows.append(row)
    canaries = [c for f in m["files"] for c in [f["canary"]]] + m["page_canaries"]
    res = {"tool": f"refscan.py {VERSION}", "stream": str(a.stream), "stream_bytes": a.stream.stat().st_size,
           "map": str(a.map) if a.map else None, "fragment_bytes": FRAG, "stride": STRIDE, "rows": rows,
           "canaries": count_canaries(a.stream, canaries)}
    text = json.dumps(res, indent=1)
    if a.out:
        a.out.write_text(text)
    print(f"refscan {VERSION}: {a.stream} ({res['stream_bytes']} bytes examined)")
    for r in rows:
        extra = f"  pages {r['found_in_decoded_pages']} plain {r['found_in_plain_bytes']}" if segs is not None else ""
        print(f"  {r['file']:<12} {r['role']:<12} {r['kind']:<5} {r['found']:>5} of {r['fragments']:<5}{extra}")
    for c in res["canaries"]:
        if c["count"]:
            print(f"  canary {c['encoding']:<9} {c['count']:>4}  {c['text']}")
    print(f"  canaries with no hit: {sum(1 for c in res['canaries'] if not c['count'])} of {len(res['canaries'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
