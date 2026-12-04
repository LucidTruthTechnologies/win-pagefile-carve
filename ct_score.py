"""Score pfcarve output against the planted manifest of a chosen-text run.

2026-12-04.

    python3 lab/mcstore/ct_score.py --manifest manifest.json --carved carved.tsv --bytes N
                                    [--located located.json] [--pre-carved pre.tsv]
                                    [--control NAME=control.tsv ...] --out score.json

What each number is, and what it leaves out:

    headline (per class)     planted pages whose SHA-256 is in the carver output / pages PLANTED.
                             Pages that never reached the pagefile and blocks cut at a 4 KiB
                             boundary both count against it.
    recall on located        located uncut blocks the carver emits at the same offset with the same
                             page hash / blocks located by marker in compressed form (cut ones
                             included in the denominator). Needs --located (ct_locate.py).
    cut share                located compressed blocks that are partial or have no start / the same
                             denominator.
    held-out (set "test")    unmarked real-file pages found / planted, after dropping pages whose
                             hash was already carved from the pre-run pagefile (--pre-carved). A
                             LOWER BOUND: a missing page may never have been in the pagefile.
    truth-matched share      non-overlapping carver blocks whose hash is a planted page / all
                             non-overlapping blocks. NOT precision: the rest are Windows' own pages
                             or false decodes, and nothing here can tell which.
    chained share            non-overlapping blocks that start where the block before ended.
    controls                 blocks decoded where no store block should start, per GiB examined.
    stray decodes            carver blocks that start inside a located block, away from its start.

Distinct pages and total emits are reported apart. The carver cannot tell a live block from a
stale one, so neither can this.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

VERSION = "0.1.0"
GIB = 1 << 30


def read_tsv(path: Path) -> list[dict]:
    rows = []
    with open(path) as f:
        for line in f:
            c = line.rstrip("\n").split("\t")
            if len(c) != 7:
                continue
            rows.append({"start": int(c[0]), "clen": int(c[1]), "seqs": int(c[2]), "lastlit": int(c[3]),
                         "overlap": c[4] == "1", "chained": c[5] == "1", "sha": c[6]})
    return rows


def rate(n: int, d: int) -> dict:
    return {"n": n, "of": d, "pct": round(100.0 * n / d, 2) if d else None}


def score(manifest: dict, rows: list[dict], nbytes: int, located: dict | None, pre: list[dict] | None,
          controls: dict[str, list[dict]]) -> dict:
    entries = manifest["entries"]
    by_sha: dict[str, list[dict]] = collections.defaultdict(list)
    for e in entries:
        by_sha[e["sha256"]].append(e)
    carved_sha = {r["sha"] for r in rows}
    primary = [r for r in rows if not r["overlap"]]
    out: dict = {"bytes_examined": nbytes, "emits_total": len(rows), "emits_non_overlapping": len(primary),
                 "emits_overlapping": len(rows) - len(primary), "distinct_pages_emitted": len(carved_sha)}

    pre_sha = {r["sha"] for r in pre} if pre is not None else set()
    excluded_test = sum(1 for e in entries if e["set"] == "test" and e["sha256"] in pre_sha)
    planted = collections.Counter()
    found = collections.Counter()
    pos_planted = collections.Counter()
    pos_found = collections.Counter()
    seen_const: set[str] = set()
    for e in entries:
        if e["set"] == "test" and e["sha256"] in pre_sha:
            continue
        if e["set"] == "const":  # identical pages share one hash: count distinct ones
            if e["sha256"] in seen_const:
                continue
            seen_const.add(e["sha256"])
        k = f"{e['set']}/{e['cls']}"
        planted[k] += 1
        hit = e["sha256"] in carved_sha
        found[k] += hit
        if "mpos" in e:
            pos_planted[e["mpos"]] += 1
            pos_found[e["mpos"]] += hit
    out["headline_by_class"] = {k: rate(found[k], planted[k]) for k in sorted(planted)}
    out["headline_by_marker_position"] = {k: rate(pos_found[k], pos_planted[k]) for k in sorted(pos_planted)}
    out["held_out"] = {**rate(found["test/test"], planted["test/test"]), "excluded_as_seen_in_pre_pagefile": excluded_test,
                       "pre_pagefile_given": pre is not None, "reading": "lower bound"}
    truth_primary = sum(1 for r in primary if r["sha"] in by_sha)
    out["truth_matched_share"] = {**rate(truth_primary, len(primary)), "reading": "not precision; the remainder is unverified"}
    out["chained_share"] = rate(sum(1 for r in primary if r["chained"]), len(primary))
    emits_per_truth = collections.Counter(r["sha"] for r in rows if r["sha"] in by_sha)
    out["planted_pages_emitted_more_than_once"] = sum(1 for c in emits_per_truth.values() if c > 1)

    if located is not None:
        at = {r["start"]: r for r in rows}
        starts = sorted(at)
        import bisect
        loc = collections.defaultdict(collections.Counter)
        mloc = collections.defaultdict(collections.Counter)
        stray = 0
        clen_bucket = collections.defaultdict(collections.Counter)
        for b in located["blocks"]:
            k = f"{b['set']}/{b['cls']}"
            form = b["form"]
            if form == "raw":
                loc[k]["raw"] += 1
                continue
            loc[k]["located"] += 1
            mloc[b["mpos"]]["located"] += 1
            if form != "exact":
                loc[k]["cut"] += 1
                mloc[b["mpos"]]["cut"] += 1
                continue
            r = at.get(b["start"])
            ok = bool(r) and r["clen"] == b["clen"] and any(e["i"] == b["i"] for e in by_sha.get(r["sha"], []))
            loc[k]["carved"] += ok
            mloc[b["mpos"]]["carved"] += ok
            bucket = f"{(b['clen'] // 512) * 512:04d}-{(b['clen'] // 512) * 512 + 511:04d}"
            clen_bucket[bucket]["exact"] += 1
            clen_bucket[bucket]["crossing_4k"] += bool(b["crosses_4k"])
            lo = bisect.bisect_right(starts, b["start"])
            hi = bisect.bisect_left(starts, b["start"] + b["clen"])
            stray += hi - lo
        out["located_by_class"] = {k: {"recall_on_located": rate(v["carved"], v["located"]), "cut_share": rate(v["cut"], v["located"]),
                                       "stored_plain": v["raw"]} for k, v in sorted(loc.items())}
        out["located_by_marker_position"] = {k: {"recall_on_located": rate(v["carved"], v["located"]), "cut_share": rate(v["cut"], v["located"])}
                                             for k, v in sorted(mloc.items())}
        tot = collections.Counter()
        for v in loc.values():
            tot.update(v)
        out["located_all"] = {"recall_on_located": rate(tot["carved"], tot["located"]), "cut_share": rate(tot["cut"], tot["located"]),
                              "stored_plain": tot["raw"]}
        out["exact_blocks_by_compressed_length"] = {k: dict(v) for k, v in sorted(clen_bucket.items())}
        out["stray_decodes_inside_located_blocks"] = stray

    out["controls"] = {}
    for name, crow in controls.items():
        cprim = [r for r in crow if not r["overlap"]]
        out["controls"][name] = {"blocks_decoded": len(cprim), "per_gib": round(len(cprim) * GIB / nbytes, 2) if nbytes else None,
                                 "of_which_planted_pages": sum(1 for r in cprim if r["sha"] in by_sha), "bytes_examined": nbytes}
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ct_score.py", description=(__doc__ or "").split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("-v", "--version", action="version", version=VERSION)
    p.add_argument("--manifest", required=True, type=Path)
    p.add_argument("--carved", required=True, type=Path, help="pfcarve index of the pagefile (phase 0)")
    p.add_argument("--bytes", required=True, type=int, help="bytes of pagefile the carver examined")
    p.add_argument("--located", type=Path, help="ct_locate.py output for the same pagefile")
    p.add_argument("--pre-carved", type=Path, help="pfcarve index of the run's pre pagefile")
    p.add_argument("--control", action="append", default=[], metavar="NAME=FILE",
                   help="pfcarve index of a control (off-granule phase, compression-off pagefile); repeatable")
    p.add_argument("--out", required=True, type=Path)
    a = p.parse_args(argv)
    if a.bytes <= 0:
        print("ct_score: --bytes must be positive", file=sys.stderr)
        return 2
    controls = {}
    for spec in a.control:
        name, _, f = spec.partition("=")
        if not name or not f:
            print(f"ct_score: --control takes NAME=FILE, got {spec!r}", file=sys.stderr)
            return 2
        controls[name] = Path(f)
    for f in [a.manifest, a.carved, a.located, a.pre_carved, *controls.values()]:
        if f is not None and not f.is_file():
            print(f"ct_score: file not found: {f}", file=sys.stderr)
            return 4
    result = score(json.loads(a.manifest.read_text()), read_tsv(a.carved), a.bytes,
                   json.loads(a.located.read_text()) if a.located else None,
                   read_tsv(a.pre_carved) if a.pre_carved else None,
                   {k: read_tsv(v) for k, v in controls.items()})
    result["inputs"] = {"manifest": str(a.manifest), "carved": str(a.carved), "seed": json.loads(a.manifest.read_text())["seed"]}
    a.out.write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
