"""Locate planted marker pages in an extracted pagefile and read the stored format off them.

2026-12-04.

    python3 lab/mcstore/ct_locate.py PAGEFILE --manifest manifest.json --blob blob.bin --out located.json

Uses the planted content (this is the known-plaintext side of the study; the carver, pfcarve,
uses none of it). Held-out pages (manifest set "test") are never read here.

Method. The middle 12 bytes of every marker are looked up at EVERY byte offset of the pagefile
(numpy; the first eight as the key, then all 12 compared). For each hit the page is classed:

    raw      the whole 4 KiB page is there in plain form around the marker
    exact    some block start S before the marker decodes (lz4raw, end rule off) to the planted
             page byte for byte; S, the compressed length and the shape of the last sequence are kept
    partial  the best S reproduces at least MIN_PARTIAL bytes and then differs; whether a 4 KiB
             boundary of the pagefile lies where it stops is recorded (a block whose next store
             page is elsewhere in the file)
    plain_cut  no start decodes, and the bytes around the marker equal the page in plain form up
             to a 4 KiB boundary of the file: a plain-stored page whose other part is elsewhere
    nostart  the marker is there, no start reproduces MIN_PARTIAL bytes and it is not plain_cut
             (consistent with a block that began on a store page not in front of this one in the
             file; that reading is an inference, not a measurement)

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
# The search uses the middle 12 bytes of each marker. Where a marker's first or last byte equals
# its neighbor in the page, the compressor folds that byte into a match and the 16 bytes are no
# longer contiguous in the block (CTA001: 291 such pages were carved by hash yet not located).
CORE_OFF = 2
CORE_LEN = 12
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
                    if bytes(pf[at:at + CORE_LEN]) == e["_core"]:
                        hits.append((at, e))
        pos += CHUNK
    return hits


def _plain_extent(pf, at: int, page: bytes, poff: int) -> tuple[int, int]:
    """File range [lo, hi) around the marker core at `at` (page offset `poff`) whose bytes equal
    the page in plain form."""
    base = at - poff
    lo_p, hi_p = poff, poff + CORE_LEN
    left = bytes(pf[max(0, base):at])
    k = len(left)
    while lo_p > 0 and k > 0 and left[k - 1] == page[lo_p - 1]:
        lo_p -= 1
        k -= 1
    right = bytes(pf[at + CORE_LEN:base + PAGE])
    k = 0
    while hi_p < PAGE and k < len(right) and right[k] == page[hi_p]:
        hi_p += 1
        k += 1
    return base + lo_p, base + hi_p


def classify(pf, at: int, e: dict, page: bytes, granule: int | None) -> dict:
    # `at` is where the marker's 12-byte core was found; the core sits CORE_OFF into the marker
    moff = e["moff"] + CORE_OFF
    rec = {"i": e["i"], "set": e["set"], "cls": e["cls"], "mpos": e["mpos"], "marker_at": at - CORE_OFF,
           "marker_whole": at >= CORE_OFF and bytes(pf[at - CORE_OFF:at - CORE_OFF + MARK]) == e["_marker"]}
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
        return rec
    # No block start reproduces the page. Before calling it a compressed block whose start is on
    # another file page, test the other explanation: a PLAIN-stored page split where the store's
    # next page is elsewhere in the file. Then the bytes around the marker equal the page in plain
    # form up to a 4 KiB boundary of the file on at least one side.
    lo, hi = _plain_extent(pf, at, page, moff)
    full_lo, full_hi = at - moff, at - moff + PAGE
    if hi - lo >= MIN_PARTIAL and (lo == full_lo or lo % PAGE == 0) and (hi == full_hi or hi % PAGE == 0):
        rec.update(form="plain_cut", start=lo, plain_bytes=hi - lo)
    else:
        rec.update(form="nostart", boundary_before_marker=(at // PAGE) * PAGE,
                   bytes_from_boundary_to_marker=at % PAGE, plain_bytes_around_marker=hi - lo)
    return rec


def summarize(recs: list[dict], pf, examined: int, manifest: dict) -> dict:
    planted = collections.Counter((e["set"], e["cls"]) for e in manifest["entries"] if "marker" in e)
    out: dict = {"bytes_examined": examined, "marker_hits": len(recs)}
    best: dict[int, dict] = {}
    rank = {"exact": 0, "raw": 1, "partial": 2, "plain_cut": 3, "nostart": 4}
    out["hits_where_the_whole_16_byte_marker_is_not_contiguous"] = sum(1 for r in recs if not r["marker_whole"])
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
    # Every pair of exact blocks that are neighbors in the file, in one table, so that no count is
    # selected by the property it is quoted for. A gap of 16 or more holds something between the
    # two located blocks (a block this locator did not find, or a hole).
    pairs = collections.Counter()
    samples = []
    for a, b in zip(exact, exact[1:]):
        end = a["start"] + a["clen"]
        g = b["start"] - end
        if g < 0:
            pairs["overlapping"] += 1
        elif g == 0:
            pairs["gap_0_adjoining"] += 1
        elif g >= 4 * PAGE:
            pairs["gap_16k_or_more"] += 1
        else:
            fill = bytes(pf[end:b["start"]])
            zero = not any(fill)
            size = "1_to_15" if g < 16 else "16_to_255" if g < 256 else "256_or_more"
            pairs[f"gap_{size}_{'all_zero' if zero else 'not_all_zero'}"] += 1
            if g < 16:
                pairs["gap_1_to_15_next_is_end_rounded_up_to_16"] += b["start"] == -(-end // 16) * 16
            if not zero and g < 256 and len(samples) < 12:
                samples.append({"gap": g, "bytes": fill.hex(), "end_mod16": end % 16})
    out["neighbor_pairs_total"] = max(0, len(exact) - 1)
    out["neighbor_pairs"] = dict(sorted(pairs.items()))
    out["nonzero_gap_samples"] = samples
    raw = [r for r in recs if r["form"] == "raw"]
    out["raw_total"] = len(raw)
    out["raw_start_mod_16"] = dict(sorted(collections.Counter(r["start"] % 16 for r in raw).items()))
    out["raw_at_4k_file_offset"] = sum(1 for r in raw if r["start_mod_page"] == 0)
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
        e["_core"] = e["_marker"][CORE_OFF:CORE_OFF + CORE_LEN]
        keys[int.from_bytes(e["_core"][:KEY], "little")].append(e)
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
