"""Build the planted blob for the chosen-text study of the Windows memory compression store.

2026-12-04.

    python3 lab/mcstore/ct_pages.py build --seed SEED --out DIR [--train N] [--real N] [--test N]
                                          [--src DIR ...]
    python3 lab/mcstore/ct_pages.py check DIR

`build` writes DIR/blob.bin (4 KiB pages, shuffled) and DIR/manifest.json. Every byte comes
from SEED (SHAKE-256) or from files under --src, so the host knows each planted page before the
guest sees it. `check` re-reads blob.bin and compares every page with the manifest hash.

Page sets (manifest field "set"):

    train       synthetic pattern pages, each with one unique 16-byte random marker
    const       marker-free pages of one repeated byte (zero included)
    markedreal  a 4 KiB page cut from a real file, with 16 bytes overwritten by a marker
    test        a 4 KiB page cut from a real file, unmodified, no marker (held out)

A marker sits at the start, the middle (a random offset) or the end of its page ("mpos"),
so a block start is never learned only from pages that begin with random bytes.
Real pages are distinct, never one repeated byte, and come from Linux host files so that a
copy already present in the Windows guest is unlikely; the scorer also drops any page whose
hash is carved from the run's `pre` pagefile.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

VERSION = "0.1.0"
PAGE = 4096
MARK = 16
DEFAULT_SRC = ("/usr/bin", "/usr/lib/python3", "/usr/share/doc", "/usr/share/mime", "/usr/lib/x86_64-linux-gnu")
# values on both sides of the LZ4 length-extension points (literal run 15, match 19, then +255)
LIT_RUNS = (1, 2, 3, 7, 13, 14, 15, 16, 17, 31, 64, 268, 269, 270, 271, 272, 524, 525, 526)
MATCH_LENS = (4, 5, 6, 8, 12, 17, 18, 19, 20, 21, 33, 64, 272, 273, 274, 275, 276, 528, 529, 530, 1000)
PERIODS = (1, 2, 3, 4, 5, 7, 8, 16, 32, 64, 255, 256, 1024)
SYLL = ("ka", "lo", "mi", "ten", "ra", "sol", "ve", "dun", "pri", "ax", "ome", "thi", "gar", "ul", "cen", "bo")


class Rng:
    """Deterministic byte and integer source: SHAKE-256 over (seed, label), read in order."""

    def __init__(self, seed: str, label: str) -> None:
        self._h = hashlib.shake_256(f"{seed}|{label}".encode())
        self._buf = b""
        self._pos = 0

    def take(self, n: int) -> bytes:
        while len(self._buf) - self._pos < n:
            want = max(4 * PAGE, 2 * (len(self._buf) + n))
            self._buf = self._h.digest(want)  # a longer digest extends the same stream
        out = self._buf[self._pos:self._pos + n]
        self._pos += n
        return out

    def below(self, n: int) -> int:
        return int.from_bytes(self.take(4), "little") % n

    def pick(self, seq):
        return seq[self.below(len(seq))]


def _fill(r: Rng) -> tuple[bytearray, dict]:
    b = r.take(1)[0]
    return bytearray([b]) * PAGE, {"byte": b}


def _period(r: Rng) -> tuple[bytearray, dict]:
    p = r.pick(PERIODS)
    unit = r.take(p)
    return bytearray((unit * (PAGE // p + 1))[:PAGE]), {"period": p}


def _longmatch(r: Rng) -> tuple[bytearray, dict]:
    """Random page with one segment repeated at a known distance."""
    length = r.pick(MATCH_LENS)
    page = bytearray(r.take(PAGE))
    src = 32 + r.below(PAGE - 64 - 2 * length)
    dst = src + length + r.below(PAGE - 32 - src - 2 * length + 1)
    page[dst:dst + length] = page[src:src + length]
    return page, {"match_len": length, "distance": dst - src, "src": src}


def _litrun(r: Rng) -> tuple[bytearray, dict]:
    """Zero runs (matches) separated by random runs (literals) of one chosen length."""
    n = r.pick(LIT_RUNS)
    gap = r.pick((8, 24, 64, 200))
    page = bytearray(PAGE)
    pos = 48
    while pos + n + gap <= PAGE:
        page[pos:pos + n] = r.take(n)
        pos += n + gap
    return page, {"lit_run": n, "zero_run": gap}


def _matchlen(r: Rng) -> tuple[bytearray, dict]:
    """A 64-byte random unit, then copies of chosen length separated by fresh random bytes."""
    length = r.pick(MATCH_LENS)
    unit = r.take(min(length, 1024))
    page = bytearray()
    page += r.take(32) + unit
    while len(page) + length + 9 <= PAGE:
        page += r.take(9)
        page += (unit * (length // len(unit) + 1))[:length]
    page += r.take(PAGE - len(page))
    return page, {"match_len": length}


def _text(r: Rng) -> tuple[bytearray, dict]:
    out = bytearray()
    while len(out) < PAGE:
        word = "".join(r.pick(SYLL) for _ in range(1 + r.below(4)))
        out += word.encode() + (b"\r\n" if r.below(12) == 0 else b" ")
    return out[:PAGE], {}


def _mixed(r: Rng) -> tuple[bytearray, dict]:
    page = bytearray()
    while len(page) < PAGE:
        kind = r.below(4)
        n = 1 + r.below(300)
        if kind == 0:
            page += bytes(n)
        elif kind == 1:
            page += r.take(n)
        elif kind == 2 and len(page) > 8:
            start = r.below(len(page) - 4)
            page += page[start:start + n]
        else:
            page += r.take(1) * n
    return page[:PAGE], {}


def _random(r: Rng) -> tuple[bytearray, dict]:
    return bytearray(r.take(PAGE)), {}


def _nearrandom(r: Rng) -> tuple[bytearray, dict]:
    """Random except a zero tail: how little saving still gets a page stored compressed."""
    k = r.pick((4, 8, 16, 24, 32, 48, 64, 128, 256))
    return bytearray(r.take(PAGE - k) + bytes(k)), {"zero_tail": k}


TRAIN_CLASSES = (("fill", _fill), ("period", _period), ("longmatch", _longmatch), ("litrun", _litrun),
                 ("matchlen", _matchlen), ("text", _text), ("mixed", _mixed), ("random", _random),
                 ("nearrandom", _nearrandom))
MPOS = ("start", "mid", "end")


def _mark(page: bytearray, r: Rng, mpos: str, keep_tail: int = 0) -> tuple[int, bytes]:
    marker = r.take(MARK)
    if mpos == "start":
        off = 0
    elif mpos == "end":
        off = PAGE - MARK - keep_tail
    else:
        off = MARK + r.below(PAGE - 3 * MARK - keep_tail)
    page[off:off + MARK] = marker
    return off, marker


def real_pages(src_dirs, want: int, r: Rng, max_file: int = 8 << 20) -> list[tuple[bytes, dict]]:
    """Distinct, non-constant 4 KiB pages from regular files under src_dirs, chosen by the seed."""
    files = []
    for d in src_dirs:
        for root, dirs, names in os.walk(d):
            dirs.sort()
            for name in sorted(names):
                p = os.path.join(root, name)
                try:
                    if os.path.islink(p) or not os.path.isfile(p):
                        continue
                    size = os.path.getsize(p)
                except OSError:
                    continue
                if PAGE <= size <= max_file:
                    files.append((p, size))
    if not files:
        raise SystemExit(f"ct_pages: no usable files under {list(src_dirs)}")
    out, seen, tries = [], set(), 0
    while len(out) < want and tries < want * 50:
        tries += 1
        path, size = files[r.below(len(files))]
        off = r.below(size // PAGE) * PAGE
        try:
            with open(path, "rb") as f:
                f.seek(off)
                page = f.read(PAGE)
        except OSError:
            continue
        if len(page) != PAGE or len(set(page)) < 8:
            continue
        digest = hashlib.sha256(page).digest()
        if digest in seen:
            continue
        seen.add(digest)
        out.append((page, {"src": path, "src_off": off}))
    if len(out) < want:
        raise SystemExit(f"ct_pages: only {len(out)} distinct real pages found, {want} wanted")
    return out


def build(seed: str, out: Path, n_train: int, n_real: int, n_test: int, n_const: int, src_dirs) -> dict:
    pages: list[tuple[bytes, dict]] = []
    for i in range(n_train):
        r = Rng(seed, f"train{i}")
        name, fn = TRAIN_CLASSES[i % len(TRAIN_CLASSES)]
        mpos = MPOS[(i // len(TRAIN_CLASSES)) % len(MPOS)]
        page, params = fn(r)
        # nearrandom keeps its zero tail whole: the marker never lands in it
        off, marker = _mark(page, r, mpos, keep_tail=params.get("zero_tail", 0))
        pages.append((bytes(page), {"set": "train", "cls": name, "mpos": mpos, "moff": off,
                                    "marker": marker.hex(), "params": params}))
    for i in range(n_const):
        b = 0 if i % 4 == 0 else Rng(seed, f"const{i}").take(1)[0]
        pages.append((bytes([b]) * PAGE, {"set": "const", "cls": "const", "params": {"byte": b}}))
    reals = real_pages(src_dirs, n_real + n_test, Rng(seed, "realpick"))
    for i, (page, meta) in enumerate(reals[:n_real]):
        r = Rng(seed, f"real{i}")
        buf = bytearray(page)
        off, marker = _mark(buf, r, "mid")
        pages.append((bytes(buf), {"set": "markedreal", "cls": "markedreal", "mpos": "mid", "moff": off,
                                   "marker": marker.hex(), **meta}))
    for page, meta in reals[n_real:]:
        pages.append((page, {"set": "test", "cls": "test", **meta}))
    # deterministic shuffle so classes are mixed through the planted region
    order = sorted(range(len(pages)), key=lambda k: hashlib.sha256(f"{seed}|order|{k}".encode()).digest())
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    with open(out / "blob.bin", "wb") as f:
        for idx, k in enumerate(order):
            page, meta = pages[k]
            f.write(page)
            entries.append({"i": idx, "sha256": hashlib.sha256(page).hexdigest(), **meta})
    markers = [e["marker"] for e in entries if "marker" in e]
    if len(set(markers)) != len(markers):
        raise SystemExit("ct_pages: marker collision; choose another seed")
    blob_sha = hashlib.sha256((out / "blob.bin").read_bytes()).hexdigest()
    manifest = {"version": VERSION, "seed": seed, "page": PAGE, "pages": len(entries), "blob_sha256": blob_sha,
                "counts": {s: sum(1 for e in entries if e["set"] == s) for s in ("train", "const", "markedreal", "test")},
                "entries": entries}
    (out / "manifest.json").write_text(json.dumps(manifest))
    return manifest


def check(d: Path) -> int:
    m = json.loads((d / "manifest.json").read_text())
    bad = 0
    with open(d / "blob.bin", "rb") as f:
        for e in m["entries"]:
            if hashlib.sha256(f.read(PAGE)).hexdigest() != e["sha256"]:
                bad += 1
    print(f"check: {m['pages']} pages examined in {d / 'blob.bin'}, {bad} differ from the manifest")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ct_pages.py", description=(__doc__ or "").split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("-v", "--version", action="version", version=VERSION)
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="write blob.bin and manifest.json")
    b.add_argument("--seed", required=True)
    b.add_argument("--out", required=True, type=Path)
    b.add_argument("--train", type=int, default=16384, help="synthetic marker pages (default 16384)")
    b.add_argument("--real", type=int, default=8192, help="marked real-file pages (default 8192)")
    b.add_argument("--test", type=int, default=8192, help="held-out unmarked real-file pages (default 8192)")
    b.add_argument("--const", type=int, default=256, help="marker-free one-byte pages (default 256)")
    b.add_argument("--src", action="append", help="directory of real files (repeatable)")
    c = sub.add_parser("check", help="compare blob.bin with manifest.json")
    c.add_argument("dir", type=Path)
    a = p.parse_args(argv)
    if a.cmd == "check":
        return check(a.dir)
    for name in ("train", "real", "test", "const"):
        if getattr(a, name) < 0:
            print(f"ct_pages: --{name} must not be negative", file=sys.stderr)
            return 2
    if not a.seed or len(a.seed) > 64 or not a.seed.replace("-", "").isalnum():
        print("ct_pages: --seed is 1 to 64 letters, digits or hyphens", file=sys.stderr)
        return 2
    m = build(a.seed, a.out, a.train, a.real, a.test, a.const, a.src or DEFAULT_SRC)
    print(f"built {m['pages']} pages ({m['pages'] * PAGE >> 20} MiB) {m['counts']} blob sha256 {m['blob_sha256'][:16]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
