"""Locate planted marker pages in an extracted pagefile and read the stored format off them.

2026-12-04.

    python3 lab/mcstore/ct_locate.py PAGEFILE --manifest manifest.json --blob blob.bin --out located.json

Uses the planted content (this is the known-plaintext side of the study; the carver, pfcarve,
uses none of it). Held-out pages (manifest set "test") are never read here.

Method. Every marker's first eight bytes are looked up at EVERY byte offset of the pagefile
(numpy), then the full 16 bytes are compared. For each hit the page is classed:

    raw      the whole 4 KiB page is there in plain form around the marker
    exact    some block start S before the marker decodes (lz4raw, end rule off) to the planted
             page byte for byte; S, the compressed length and the shape of the last sequence are kept
    partial  the best S reproduces at least MIN_PARTIAL bytes and then differs; whether a 4 KiB
             boundary of the pagefile lies where it stops is recorded (a block whose next store
             page is elsewhere in the file)
    nostart  the marker is there but no start reproduces MIN_PARTIAL bytes (the block began on a
             store page that is not in front of this one in the file)

The summary reports, over exact blocks: start offset modulo 2..64, bytes between one block's
end and the next block's start (and whether they are zero), compressed length by class, final
literal run lengths, and how many exact blocks cross a 4 KiB file boundary. The bytes examined
are always printed.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lz4raw  # noqa: E402

VERSION = "0.1.0"
PAGE = 4096
MARK = 16
KEY = 8
CHUNK = 32 * 1024 * 1024
MIN_PARTIAL = 64


def find_markers(pf: np.memmap, keys: dict[int, list[dict]]) -> list[tuple[int, dict]]:
    """(file offset, entry) for every full 16-byte marker match, at any byte offset."""
    karr = np.fromiter(keys.keys(), dtype="<u8", count=len(keys))
    karr.sort()
    hits = []
    n = len(pf)
    pos = 0
    while pos < n:
        chunk = np.asarray(pf[pos:min(n, pos + CHUNK + MARK)])
        for shift in range(8):
            usable = (len(chunk) - shift) // 8
            if usable <= 0:
                continue
            words = np.frombuffer(chunk, dtype="<u8", count=usable, offset=shift)
            idx = np.searchsorted(karr, words)
            idx[idx == len(karr)] = 0
            for w in np.nonzero(karr[idx] == words)[0]:
                at = pos + shift + int(w) * 8
                if at >= pos + CHUNK:
                    continue  # belongs to the next chunk (overlap)
                for e in keys[int(words[w])]:
                    if bytes(pf[at:at + MARK]) == e["_marker"]:
                        hits.append((at, e))
        pos += CHUNK
    return hits


def classify(pf, at: int, e: dict, page: bytes, granule: int | None) -> dict:
    moff = e["moff"]
    rec = {"i": e["i"], "set": e["set"], "cls": e["cls"], "mpos": e["mpos"], "marker_at": at}
    plain_at = at - moff
    if plain_at >= 0 and bytes(pf[plain_at:plain_at + PAGE]) == page:
        rec.update(form="raw", start=plain_at, start_mod_page=plain_at % PAGE)
        return rec
    lo = max(0, at - moff - moff // 255 - 40)
    best = None
    win = bytes(pf[lo:at + PAGE + 128])  # plain bytes: numpy scalars would wrap in the length sums
    for s in range(at - 1, lo - 1, -1):
        if granule and s % granule:
            continue
        r = lz4raw.decode(win, s - lo, limit=s - lo + PAGE + 64, expect=page, strict_end=False)
        if r.ok:
            end = s + r.consumed
            rec.update(form="exact", start=s, clen=r.consumed, sequences=r.sequences, last_literals=r.last_literals,
                       crosses_4k=(s // PAGE) != ((end - 1) // PAGE))
            return rec
        # any stop counts: past a cut the bytes are foreign, so the decode may stop on a structural
        # rule (a bad offset) before it ever produces a wrong byte; r.out matched the page up to there
        if len(r.out) >= MIN_PARTIAL and (best is None or len(r.out) > best[1]):
            best = (s, len(r.out), s + r.in_at_fail, s + r.consumed)
    if best:
        s, got, seq_at, stop = best
        rec.update(form="partial", start=s, matched_bytes=got, stops_at=stop,
                   boundary_in_failing_sequence=(seq_at // PAGE) != (stop // PAGE) or stop % PAGE == 0)
    else:
        rec.update(form="nostart", boundary_before_marker=(at // PAGE) * PAGE,
                   bytes_from_boundary_to_marker=at % PAGE)
    return rec


def summarize(recs: list[dict], pf, examined: int, manifest: dict) -> dict:
    planted = collections.Counter((e["set"], e["cls"]) for e in manifest["entries"] if "marker" in e)
    out: dict = {"bytes_examined": examined, "marker_hits": len(recs)}
    best: dict[int, dict] = {}
    rank = {"exact": 0, "raw": 1, "partial": 2, "nostart": 3}
    copies = collections.Counter()
    for r in recs:
        copies[r["i"]] += 1
        if r["i"] not in best or rank[r["form"]] < rank[best[r["i"]]["form"]]:
            best[r["i"]] = r
    out["distinct_pages_found"] = len(best)
    out["pages_with_more_than_one_copy"] = sum(1 for c in copies.values() if c > 1)
    table = collections.defaultdict(collections.Counter)
    for r in best.values():
        table[f"{r['set']}/{r['cls']}"][r["form"]] += 1
    out["by_class"] = {k: {"planted": planted[tuple(k.split("/"))], **dict(v)} for k, v in sorted(table.items())}
    pos = collections.defaultdict(collections.Counter)
    for r in best.values():
        pos[r["mpos"]][r["form"]] += 1
    out["by_marker_position"] = {k: dict(v) for k, v in pos.items()}
    exact = sorted((r for r in recs if r["form"] == "exact"), key=lambda r: r["start"])
    out["exact_blocks"] = len(exact)
    out["start_mod"] = {str(m): dict(sorted(collections.Counter(r["start"] % m for r in exact).items())) for m in (2, 4, 8, 16, 32, 64)}
    out["exact_crossing_4k"] = sum(1 for r in exact if r["crosses_4k"])
    out["last_literals_min"] = min((r["last_literals"] for r in exact), default=None)
    out["last_literals_hist_low"] = dict(sorted(collections.Counter(r["last_literals"] for r in exact if r["last_literals"] < 16).items()))
    clen = collections.defaultdict(list)
    for r in exact:
        clen[r["cls"]].append(r["clen"])
    out["clen_by_class"] = {k: {"n": len(v), "min": min(v), "median": sorted(v)[len(v) // 2], "max": max(v)} for k, v in sorted(clen.items())}
    gaps = collections.Counter()
    nonzero_gap = 0
    samples = []
    for a, b in zip(exact, exact[1:]):
        g = b["start"] - (a["start"] + a["clen"])
        if 0 <= g < 256:
            gaps[g] += 1
            fill = bytes(pf[a["start"] + a["clen"]:b["start"]])
            if any(fill):
                nonzero_gap += 1
                if len(samples) < 12:
                    samples.append({"gap": g, "bytes": fill.hex(), "end_mod16": (a["start"] + a["clen"]) % 16})
        elif g < 0:
            gaps["overlap"] += 1
    out["gap_to_next_block"] = {str(k): v for k, v in sorted(gaps.items(), key=lambda kv: str(kv[0]).zfill(6))}
    out["gaps_with_nonzero_bytes"] = nonzero_gap
    out["nonzero_gap_samples"] = samples
    out["raw_start_mod_page"] = dict(collections.Counter(r["start_mod_page"] for r in recs if r["form"] == "raw").most_common(5))
    part = [r for r in recs if r["form"] == "partial"]
    out["partial_total"] = len(part)
    out["partial_stopping_at_4k_boundary"] = sum(1 for r in part if r["boundary_in_failing_sequence"])
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ct_locate.py", description=(__doc__ or "").split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("-v", "--version", action="version", version=VERSION)
    p.add_argument("pagefile", type=Path)
    p.add_argument("--manifest", required=True, type=Path)
    p.add_argument("--blob", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--granule", type=int, default=0,
                   help="only try block starts that are a multiple of N (use after the alignment is measured; 0 tries every byte)")
    a = p.parse_args(argv)
    for f in (a.pagefile, a.manifest, a.blob):
        if not f.is_file():
            print(f"ct_locate: file not found: {f}", file=sys.stderr)
            return 4
    if a.granule < 0:
        print("ct_locate: --granule must not be negative", file=sys.stderr)
        return 2
    manifest = json.loads(a.manifest.read_text())
    keys: dict[int, list[dict]] = collections.defaultdict(list)
    for e in manifest["entries"]:
        if e["set"] == "test" or "marker" not in e:
            continue  # held-out pages are never read here
        e["_marker"] = bytes.fromhex(e["marker"])
        keys[int.from_bytes(e["_marker"][:KEY], "little")].append(e)
    pf = np.memmap(a.pagefile, dtype=np.uint8, mode="r")
    hits = find_markers(pf, keys)
    recs = []
    with open(a.blob, "rb") as blob:
        for at, e in sorted(hits, key=lambda h: h[0]):
            blob.seek(e["i"] * PAGE)
            recs.append(classify(pf, at, e, blob.read(PAGE), a.granule or None))
    summary = summarize(recs, pf, len(pf), manifest)
    summary["pagefile"] = str(a.pagefile)
    summary["granule_filter"] = a.granule
    a.out.write_text(json.dumps({"summary": summary, "blocks": recs}))
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
