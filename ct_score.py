"""Score pfcarve output against the planted manifest of a chosen-text run.

2026-12-04.

    python3 lab/mcstore/ct_score.py --manifest manifest.json --carved carved.tsv --bytes N
                                    [--located located.json] [--pre-carved pre.tsv]
                                    [--control NAME=control.tsv ...] --out score.json

Reads pfcarve 0.1.0 (7 columns) and 0.2.0 (10 columns) indexes. What each number is, and what it
leaves out:

    headline (per class)     planted pages whose SHA-256 is in a NON-OVERLAPPING carver row /
                             pages PLANTED. Pages that never reached the pagefile, pages stored
                             plain and blocks cut at a 4 KiB boundary all count against it. Beside
                             it: the same count over any row, and over strict rows (0.2.0).
    recall on located        marker-located compressed blocks the carver prints, non-overlapping,
                             at the same offset with the same page hash / blocks located by marker
                             in compressed form (exact, partial and nostart). Needs --located.
    cut share                located compressed blocks that are partial or nostart / the same
                             denominator. "nostart" is read as cut by inference only.
    carved, not located      marker pages the carver recovered by hash that the locator did not
                             find as an exact block: pages missing from every "located" denominator.
    held-out (set "test")    unmarked real-file pages found / planted, after dropping pages whose
                             hash was already carved from the pre-run pagefile (--pre-carved). A
                             LOWER BOUND: a missing page may never have been in the pagefile or
                             may have been stored plain.
    const                    marker-free one-byte pages. The guest holds such pages of its own
                             (zero pages above all), so a match is NOT attributable to the plant.
    planted share            non-overlapping rows whose hash is a planted marker or test page,
                             counted once per page / all non-overlapping rows. NOT precision: the
                             rest are Windows' own pages or false decodes, and nothing here can
                             tell which.
    controls                 rows decoded where no store block should start (offsets off the
                             granule; or another pagefile, named "other:..."). Each is placed in
                             one of three bins: inside a marker-located block (a verified shadow of
                             a real block: the decoder entered its stream late and fell into step),
                             inside some other carved block (unverified), or elsewhere.

Distinct pages and total rows are reported apart. The carver cannot tell a live block from a
stale one, so neither can this.
"""

from __future__ import annotations

import argparse
import bisect
import collections
import json
import sys
from pathlib import Path

VERSION = "0.2.0"
GIB = 1 << 30


def read_tsv(path: Path) -> list[dict]:
    rows = []
    with open(path) as f:
        for line in f:
            c = line.rstrip("\n").split("\t")
            if len(c) not in (7, 10):
                continue
            row = {"start": int(c[0]), "clen": int(c[1]), "seqs": int(c[2]), "lastlit": int(c[3]),
                   "overlap": c[4] == "1", "chained": c[5] == "1", "sha": c[6],
                   "pad_zero": None, "succ": None, "strict": None}
            if len(c) == 10:
                row.update(pad_zero=c[7] == "1", succ=c[8] == "1", strict=c[9] == "1")
            rows.append(row)
    return rows


def rate(n: int, d: int) -> dict:
    return {"n": n, "of": d, "pct": round(100.0 * n / d, 2) if d else None}


def _inside(sorted_ranges: list[tuple[int, int]], keys: list[int], start: int) -> tuple[int, int] | None:
    k = bisect.bisect_right(keys, start) - 1
    if k >= 0 and start < sorted_ranges[k][1]:
        return sorted_ranges[k]
    return None


def score(manifest: dict, rows: list[dict], nbytes: int, located: dict | None, pre: list[dict] | None,
          controls: dict[str, list[dict]]) -> dict:
    entries = manifest["entries"]
    has_strict = bool(rows) and rows[0]["strict"] is not None
    by_sha: dict[str, list[dict]] = collections.defaultdict(list)
    for e in entries:
        by_sha[e["sha256"]].append(e)
    primary = [r for r in rows if not r["overlap"]]
    sha_any = {r["sha"] for r in rows}
    sha_primary = {r["sha"] for r in primary}
    sha_strict = {r["sha"] for r in primary if r["strict"]} if has_strict else set()
    out: dict = {"carver_columns": 10 if has_strict else 7, "bytes_examined": nbytes, "rows_total": len(rows),
                 "rows_non_overlapping": len(primary), "rows_overlapping": len(rows) - len(primary),
                 "distinct_pages_in_non_overlapping_rows": len(sha_primary)}

    pre_sha = {r["sha"] for r in pre} if pre is not None else set()
    excluded_test = sum(1 for e in entries if e["set"] == "test" and e["sha256"] in pre_sha)
    planted = collections.Counter()
    found = collections.Counter()
    found_any = collections.Counter()
    found_strict = collections.Counter()
    pos_planted = collections.Counter()
    pos_found = collections.Counter()
    seen_const: set[str] = set()
    attributable: set[str] = set()   # hashes of marker and test pages: each planted exactly once
    for e in entries:
        if e["set"] == "test" and e["sha256"] in pre_sha:
            continue
        if e["set"] == "const":  # identical pages share one hash: count distinct ones
            if e["sha256"] in seen_const:
                continue
            seen_const.add(e["sha256"])
        else:
            attributable.add(e["sha256"])
        k = f"{e['set']}/{e['cls']}"
        planted[k] += 1
        found[k] += e["sha256"] in sha_primary
        found_any[k] += e["sha256"] in sha_any
        found_strict[k] += e["sha256"] in sha_strict
        if "mpos" in e:
            pos_planted[e["mpos"]] += 1
            pos_found[e["mpos"]] += e["sha256"] in sha_primary
    out["headline_by_class"] = {}
    for k in sorted(planted):
        cell = {**rate(found[k], planted[k]), "in_any_row": found_any[k]}
        if has_strict:
            cell["in_strict_rows"] = found_strict[k]
        if k.startswith("const/"):
            cell["reading"] = "not attributable to the plant: the guest has such pages of its own"
        out["headline_by_class"][k] = cell
    marker_keys = [k for k in planted if not k.startswith(("const/", "test/"))]
    out["headline_marker_pages"] = rate(sum(found[k] for k in marker_keys), sum(planted[k] for k in marker_keys))
    out["headline_by_marker_position"] = {k: rate(pos_found[k], pos_planted[k]) for k in sorted(pos_planted)}
    out["held_out"] = {**rate(found["test/test"], planted["test/test"]), "excluded_as_seen_in_pre_pagefile": excluded_test,
                       "pre_pagefile_given": pre is not None, "reading": "lower bound"}

    rows_attr = [r for r in primary if r["sha"] in attributable]
    out["planted_share"] = {**rate(len({r["sha"] for r in rows_attr}), len(primary)),
                            "reading": "not precision; the remainder is unverified",
                            "extra_rows_repeating_a_planted_page": len(rows_attr) - len({r["sha"] for r in rows_attr}),
                            "rows_matching_a_const_hash_not_attributable": sum(1 for r in primary if r["sha"] in seen_const)}
    out["chained_share"] = rate(sum(1 for r in primary if r["chained"]), len(primary))
    if has_strict:
        other = [r for r in primary if r["sha"] not in attributable]
        out["strict"] = {"non_overlapping_rows": rate(sum(1 for r in primary if r["strict"]), len(primary)),
                         "rows_of_planted_pages": rate(sum(1 for r in rows_attr if r["strict"]), len(rows_attr)),
                         "other_rows": rate(sum(1 for r in other if r["strict"]), len(other)),
                         "other_rows_failing": {"last_literals_below_5": sum(1 for r in other if r["lastlit"] < 5),
                                                "length_4096_or_more": sum(1 for r in other if r["clen"] >= 4096),
                                                "padding_not_zero": sum(1 for r in other if not r["pad_zero"])}}
    out["last_literals_below_5"] = {"rows_of_planted_pages": sum(1 for r in rows_attr if r["lastlit"] < 5),
                                    "other_non_overlapping_rows": sum(1 for r in primary if r["sha"] not in attributable and r["lastlit"] < 5)}

    loc_ranges: list[tuple[int, int]] = []
    if located is not None:
        at = {r["start"]: r for r in rows}
        loc = collections.defaultdict(collections.Counter)
        mloc = collections.defaultdict(collections.Counter)
        clen_bucket = collections.defaultdict(collections.Counter)
        located_exact_pages = set()
        printed_as_overlap = 0
        for b in located["blocks"]:
            k = f"{b['set']}/{b['cls']}"
            form = b["form"]
            if form in ("raw", "plain_cut"):
                loc[k]["plain" if form == "raw" else "plain_cut"] += 1
                continue
            loc[k]["located"] += 1
            mloc[b["mpos"]]["located"] += 1
            if form != "exact":
                loc[k]["cut"] += 1
                loc[k][form] += 1
                mloc[b["mpos"]]["cut"] += 1
                continue
            located_exact_pages.add(b["i"])
            loc_ranges.append((b["start"], b["start"] + b["clen"]))
            r = at.get(b["start"])
            same = r is not None and r["clen"] == b["clen"] and any(e["i"] == b["i"] for e in by_sha.get(r["sha"], []))
            ok = same and r is not None and not r["overlap"]
            printed_as_overlap += same and r is not None and r["overlap"]
            loc[k]["carved"] += ok
            mloc[b["mpos"]]["carved"] += ok
            bucket = f"{(b['clen'] // 512) * 512:04d}-{(b['clen'] // 512) * 512 + 511:04d}"
            clen_bucket[bucket]["exact"] += 1
            clen_bucket[bucket]["crossing_4k"] += bool(b["crosses_4k"])
        loc_ranges.sort()
        lkeys = [s for s, _ in loc_ranges]
        stray = sum(1 for r in rows if (rng := _inside(loc_ranges, lkeys, r["start"])) and rng[0] != r["start"])

        def loc_cell(v: collections.Counter) -> dict:
            return {"recall_on_located": rate(v["carved"], v["located"]), "cut_share": rate(v["cut"], v["located"]),
                    "partial": v["partial"], "nostart": v["nostart"], "stored_plain": v["plain"], "stored_plain_and_split": v["plain_cut"]}
        out["located_by_class"] = {k: loc_cell(v) for k, v in sorted(loc.items())}
        out["located_by_marker_position"] = {k: {"recall_on_located": rate(v["carved"], v["located"]), "cut_share": rate(v["cut"], v["located"])}
                                             for k, v in sorted(mloc.items())}
        tot = collections.Counter()
        for v in loc.values():
            tot.update(v)
        out["located_all"] = loc_cell(tot)
        out["located_blocks_the_carver_printed_as_overlap"] = printed_as_overlap
        out["exact_blocks_by_compressed_length"] = {k: dict(v) for k, v in sorted(clen_bucket.items())}
        out["rows_starting_inside_a_located_block_away_from_its_start"] = stray
        marker_pages = {e["i"] for e in entries if "marker" in e}
        carved_marker = {e["i"] for e in entries if "marker" in e and e["sha256"] in sha_any}
        out["marker_pages_carved_but_not_located_exact"] = len(carved_marker - located_exact_pages)
        out["marker_pages_planted"] = len(marker_pages)

    lkeys = [s for s, _ in loc_ranges]
    pranges = sorted((r["start"], r["start"] + r["clen"]) for r in primary)
    pkeys = [s for s, _ in pranges]
    out["controls"] = {}
    for name, crow in controls.items():
        cprim = [r for r in crow if not r["overlap"]]
        bins = collections.Counter()
        same_end = 0
        for r in cprim:
            if name.startswith("other:"):
                bins["elsewhere"] += 1
            elif (rng := _inside(loc_ranges, lkeys, r["start"])):
                bins["inside_a_marker_located_block"] += 1
                same_end += r["start"] + r["clen"] == rng[1]
            elif _inside(pranges, pkeys, r["start"]):
                bins["inside_another_carved_block_unverified"] += 1
            else:
                bins["elsewhere"] += 1
        cell_c = {"rows": len(cprim), "inside_a_marker_located_block": bins["inside_a_marker_located_block"],
                  "of_those_ending_where_that_block_ends": same_end,
                  "inside_another_carved_block_unverified": bins["inside_another_carved_block_unverified"],
                  "elsewhere": bins["elsewhere"], "elsewhere_per_gib": round(bins["elsewhere"] * GIB / nbytes, 2),
                  "rows_matching_a_planted_marker_or_test_page": sum(1 for r in cprim if r["sha"] in attributable),
                  "bytes_examined": nbytes}
        if cprim and cprim[0]["strict"] is not None:
            cell_c["strict_rows"] = sum(1 for r in cprim if r["strict"])
        out["controls"][name] = cell_c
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
                   help="pfcarve index of a control: an off-granule phase of the same pagefile, or another "
                        "pagefile when NAME starts with other: (the per-GiB figure then assumes the same size); repeatable")
    p.add_argument("--out", required=True, type=Path)
    a = p.parse_args(argv)
    if a.bytes <= 0:
        print("ct_score: --bytes must be positive", file=sys.stderr)
        return 2
    controls = {}
    for spec in a.control:
        name, _, f = spec.rpartition("=")
        if not name or not f:
            print(f"ct_score: --control takes NAME=FILE, got {spec!r}", file=sys.stderr)
            return 2
        controls[name] = Path(f)
    for f in [a.manifest, a.carved, a.located, a.pre_carved, *controls.values()]:
        if f is not None and not f.is_file():
            print(f"ct_score: file not found: {f}", file=sys.stderr)
            return 4
    manifest = json.loads(a.manifest.read_text())
    result = score(manifest, read_tsv(a.carved), a.bytes,
                   json.loads(a.located.read_text()) if a.located else None,
                   read_tsv(a.pre_carved) if a.pre_carved else None,
                   {k: read_tsv(v) for k, v in controls.items()})
    result["inputs"] = {"manifest": str(a.manifest), "carved": str(a.carved), "seed": manifest["seed"], "scorer": VERSION}
    a.out.write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
