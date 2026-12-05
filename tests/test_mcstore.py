"""mcstore: chosen-text pagefile study tools (planted pages, strict LZ4 decode, locator, carver, scorer).

The synthetic pagefile here is packed by lz4raw.compress_simple, an encoder written for these tests.
It exercises the tools; it says nothing about what Windows writes.
"""

import hashlib
import json
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MC = ROOT
sys.path.insert(0, str(MC))
# Real-file pages for the kit: the Python standard library this test runs under (present on any host
# that can run the test).
SRC = [str(Path(json.__file__).resolve().parent.parent)]
import ct_pages  # noqa: E402
import ct_score  # noqa: E402
import lz4raw  # noqa: E402

PAGE = 4096


@pytest.fixture(scope="module")
def kit(tmp_path_factory):
    d = tmp_path_factory.mktemp("kit")
    m = ct_pages.build("UNIT01", d, 270, 40, 40, 8, SRC)
    return d, m, (d / "blob.bin").read_bytes()


def _page(blob, i):
    return blob[i * PAGE:(i + 1) * PAGE]


def test_blob_is_a_function_of_the_seed(kit, tmp_path):
    d, m, blob = kit
    m2 = ct_pages.build("UNIT01", tmp_path / "again", 270, 40, 40, 8, SRC)
    assert m2["blob_sha256"] == m["blob_sha256"]
    m3 = ct_pages.build("UNIT02", tmp_path / "other", 270, 40, 40, 8, SRC)
    assert m3["blob_sha256"] != m["blob_sha256"]


def test_manifest_hash_matches_every_page(kit):
    d, m, blob = kit
    assert len(blob) == m["pages"] * PAGE
    for e in m["entries"]:
        assert hashlib.sha256(_page(blob, e["i"])).hexdigest() == e["sha256"]
    assert ct_pages.check(d) == 0


def test_markers_are_unique_and_where_the_manifest_says(kit):
    _, m, blob = kit
    marked = [e for e in m["entries"] if "marker" in e]
    assert len({e["marker"] for e in marked}) == len(marked) == 270 + 40
    for e in marked:
        assert _page(blob, e["i"])[e["moff"]:e["moff"] + 16].hex() == e["marker"]
    assert {e["mpos"] for e in marked if e["set"] == "train"} == {"start", "mid", "end"}


def test_train_classes_and_length_extension_values_are_all_present(kit):
    _, m, _ = kit
    train = [e for e in m["entries"] if e["set"] == "train"]
    assert {e["cls"] for e in train} == {name for name, _ in ct_pages.TRAIN_CLASSES}
    # both sides of the points where an LZ4 length needs one more byte
    assert {14, 15, 16, 269, 270, 271} <= set(ct_pages.LIT_RUNS)
    assert {18, 19, 20, 273, 274, 275} <= set(ct_pages.MATCH_LENS)


def test_test_pages_are_distinct_unmarked_and_not_one_byte(kit):
    _, m, blob = kit
    tests = [e for e in m["entries"] if e["set"] == "test"]
    assert len(tests) == 40 and all("marker" not in e for e in tests)
    assert len({e["sha256"] for e in tests}) == 40
    for e in tests:
        page = _page(blob, e["i"])
        assert len(set(page)) >= 8
        with open(e["src"], "rb") as f:
            f.seek(e["src_off"])
            assert f.read(PAGE) == page  # unmodified


def test_decoder_round_trips_every_planted_page(kit):
    _, m, blob = kit
    for e in m["entries"]:
        page = _page(blob, e["i"])
        c = lz4raw.compress_simple(page)
        r = lz4raw.decode(c, 0)
        assert r.ok and r.out == page and r.consumed == len(c)


def test_decoder_refuses_a_match_reaching_before_the_block_start():
    # token 0x10: one literal, then a match of 4 at offset 2, but only 1 byte of output exists
    r = lz4raw.decode(b"\x10A\x02\x00" + bytes(64), 0)
    assert not r.ok and r.reason == "match offset before the block start"
    r = lz4raw.decode(b"\x10A\x00\x00" + bytes(64), 0)
    assert not r.ok and r.reason == "match offset zero"


def test_decoder_refuses_runs_that_pass_the_page_and_short_input():
    block = lz4raw.encode_literal_only(bytes(range(256)) * 16)
    assert lz4raw.decode(block, 0).ok
    assert lz4raw.decode(block[:-1], 0).reason == "input ended"
    too_long = lz4raw.encode_literal_only(bytes(PAGE + 1))
    assert lz4raw.decode(too_long, 0).reason == "literal run passes the page"


def test_block_ending_with_a_match_is_refused_only_under_the_end_rule():
    # 4 literals then a match of 4092 at offset 4: the output ends exactly at the page with a match
    block = bytes([0x4F]) + b"abcd" + b"\x04\x00" + lz4raw._length_bytes(4092 - 4 - 15)
    assert lz4raw.decode(block, 0).reason == "match ends the page"
    r = lz4raw.decode(block, 0, strict_end=False)
    assert r.ok and r.out == b"abcd" * 1024 and r.last_literals == 0


def test_expect_reports_where_a_cut_block_stops(kit):
    _, m, blob = kit
    e = next(e for e in m["entries"] if e["cls"] == "text")
    page = _page(blob, e["i"])
    c = bytearray(lz4raw.compress_simple(page))
    cut = len(c) // 2
    c[cut:] = random.Random(3).randbytes(len(c) - cut)
    r = lz4raw.decode(bytes(c), 0, expect=page)
    # past the cut the bytes are foreign: the decode stops on a wrong byte or on a structural rule,
    # and everything it produced before that is the page's own prefix
    assert not r.ok and r.reason != "input ended"
    assert len(r.out) >= 64 and page.startswith(r.out) and r.in_at_fail <= cut + 4


def _synthetic_pagefile(m, blob, cut_every=7):
    """Blocks on a 16-byte granule after two junk pages; every cut_every-th block that crosses a
    4 KiB boundary gets a junk page inserted at the boundary (its next store page is elsewhere)."""
    rnd = random.Random(1)
    pf = bytearray(rnd.randbytes(2 * PAGE))
    n = 0
    for e in m["entries"]:
        page = _page(blob, e["i"])
        c = lz4raw.compress_simple(page)
        if len(c) >= PAGE:
            c = page  # stored plain
        while len(pf) % 16:
            pf.append(0)
        start = len(pf)
        pf += c
        n += 1
        if n % cut_every == 0 and start // PAGE != (len(pf) - 1) // PAGE:
            b = (start // PAGE + 1) * PAGE
            pf[b:b] = rnd.randbytes(PAGE)
    return bytes(pf)


@pytest.fixture(scope="module")
def carved(kit, tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    d, m, blob = kit
    t = tmp_path_factory.mktemp("carve")
    exe = t / "pfcarve"
    subprocess.run(["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-o", str(exe), str(MC / "pfcarve.c")], check=True)
    pf = t / "pf.bin"
    pf.write_bytes(_synthetic_pagefile(m, blob))
    return exe, pf, t


def _carve(exe, pf, *opts):
    r = subprocess.run([str(exe), *opts, str(pf)], capture_output=True, text=True, check=True)
    rows = [line.split("\t") for line in r.stdout.splitlines()]
    return rows, r.stderr


def test_carver_agrees_with_the_reference_decoder_on_every_block(kit, carved):
    exe, pf, _ = carved
    data = pf.read_bytes()
    rows, _ = _carve(exe, pf)
    assert rows
    for off, clen, seqs, lastlit, _overlap, _chained, sha, pad_zero, _succ, strict in rows:
        nxt = -(-(int(off) + int(clen)) // 16) * 16
        assert (pad_zero == "1") == (not any(data[int(off) + int(clen):nxt]))
        assert (strict == "1") == (int(lastlit) >= 5 and int(clen) < PAGE and pad_zero == "1")
        r = lz4raw.decode(data, int(off))
        assert r.ok and r.consumed == int(clen) and r.sequences == int(seqs) and r.last_literals == int(lastlit)
        assert hashlib.sha256(r.out).hexdigest() == sha
    # and the other way: every granule offset the reference decodes, the carver printed
    starts = {int(r[0]) for r in rows}
    for off in range(0, len(data), 16):
        if lz4raw.decode(data, off).ok:
            assert off in starts


def test_carver_needs_no_manifest_and_finds_held_out_pages(kit, carved):
    _, m, _ = kit
    exe, pf, _ = carved
    rows, err = _carve(exe, pf)
    shas = {r[6] for r in rows}
    tests = [e for e in m["entries"] if e["set"] == "test"]
    assert sum(e["sha256"] in shas for e in tests) >= len(tests) // 2
    assert f"({pf.stat().st_size} bytes)" in err


def test_carver_prints_bytes_examined_when_nothing_is_found(carved, tmp_path):
    exe, _, _ = carved
    junk = tmp_path / "junk.bin"
    junk.write_bytes(random.Random(9).randbytes(1 << 20))
    rows, err = _carve(exe, junk)
    assert rows == [] and "(1048576 bytes)" in err and "0 blocks decoded" in err


def test_off_granule_control_finds_no_planted_block(kit, carved):
    _, m, _ = kit
    exe, pf, _ = carved
    truth = {e["sha256"] for e in m["entries"]}
    rows, _ = _carve(exe, pf, "--phase", "8")
    assert not [r for r in rows if r[6] in truth]


def test_carver_help_version_and_usage_errors(carved):
    exe, pf, _ = carved
    assert subprocess.run([str(exe), "--version"], capture_output=True, text=True).stdout.strip() == "0.3.0"
    h = subprocess.run([str(exe), "-h"], capture_output=True, text=True)
    assert h.returncode == 0 and "USAGE:" in h.stdout and "not proof of a real page" in h.stdout
    assert subprocess.run([str(exe)], capture_output=True).returncode == 2
    assert subprocess.run([str(exe), "--granule", "0", str(pf)], capture_output=True).returncode == 2
    assert subprocess.run([str(exe), "/nonexistent/pf"], capture_output=True).returncode == 4


def _read_map(path):
    lines = path.read_text().splitlines()
    assert lines[0] == "stream_offset\tpagefile_offset\tpagefile_length\tstream_length\tkind"
    return [(int(a), int(b), int(c), int(d), k) for a, b, c, d, k in (line.split("\t") for line in lines[1:])]


def test_expand_replaces_claimed_blocks_and_passes_everything_else_through(carved, tmp_path):
    exe, pf, _ = carved
    data = pf.read_bytes()
    xs, mp, ix = tmp_path / "x.bin", tmp_path / "x.map", tmp_path / "x.tsv"
    r = subprocess.run([str(exe), "--expand", str(xs), "--map", str(mp), "--index", str(ix), str(pf)],
                       capture_output=True, text=True, check=True)
    assert r.stdout == ""  # the index went to --index
    rows = [line.split("\t") for line in ix.read_text().splitlines()]
    claimed = sorted((int(x[0]), int(x[1]), x[6]) for x in rows if x[4] == "0")
    assert claimed  # the page segments must be exactly these rows: overlap losers are never expanded
    stream = xs.read_bytes()
    # length: every claimed block grows from its compressed length to one page
    assert len(stream) == len(data) + sum(PAGE - c for _, c, _ in claimed)
    segs = _read_map(mp)
    assert [s for s in segs if s[4] == "page"] == [(s[0], o, c, PAGE, "page") for s, (o, c, _) in
                                                   zip([s for s in segs if s[4] == "page"], claimed)]
    pos, src = 0, 0
    pages = iter(claimed)
    for so, po, plen, slen, kind in segs:
        assert so == pos and po == src  # contiguous in both the stream and the pagefile
        chunk = stream[so:so + slen]
        if kind == "plain":
            assert chunk == data[po:po + plen]  # passed through byte for byte
        else:
            _, _, sha = next(pages)
            assert hashlib.sha256(chunk).hexdigest() == sha == hashlib.sha256(lz4raw.decode(data, po).out).hexdigest()
        pos, src = so + slen, po + plen
    assert pos == len(stream) and src == len(data)
    assert f"{len(claimed)} blocks replaced" in r.stderr


def test_expand_to_standard_output_matches_the_file_and_skips_the_index(carved, tmp_path):
    exe, pf, _ = carved
    xs = tmp_path / "x.bin"
    subprocess.run([str(exe), "-x", str(xs), "-i", str(tmp_path / "i.tsv"), str(pf)], check=True, capture_output=True)
    r = subprocess.run([str(exe), "--expand", "-", str(pf)], capture_output=True, check=True)
    assert r.stdout == xs.read_bytes() and b"index not written" in r.stderr
    # usage errors: a map without a stream, and anything but the stream on standard output
    assert subprocess.run([str(exe), "--map", str(tmp_path / "m"), str(pf)], capture_output=True).returncode == 2
    assert subprocess.run([str(exe), "-x", "-", "-i", "-", str(pf)], capture_output=True).returncode == 2


def test_expand_honors_start_and_end(carved, tmp_path):
    exe, pf, _ = carved
    data = pf.read_bytes()
    a, b = 8192, len(data) // 2
    xs, mp = tmp_path / "x.bin", tmp_path / "x.map"
    subprocess.run([str(exe), "-s", str(a), "-e", str(b), "-x", str(xs), "--map", str(mp), "-i", str(tmp_path / "i"), str(pf)],
                   check=True, capture_output=True)
    segs = _read_map(mp)
    assert segs[0][1] == a and segs[-1][1] + segs[-1][2] == b
    assert sum(s[3] for s in segs) == xs.stat().st_size


def test_carver_pages_match_liblz4(carved):
    lz4block = pytest.importorskip("lz4.block")  # an independent decoder: the LZ4 project's own library
    exe, pf, _ = carved
    data = pf.read_bytes()
    rows, _ = _carve(exe, pf)
    for r in rows:
        off, clen = int(r[0]), int(r[1])
        out = lz4block.decompress(data[off:off + clen], uncompressed_size=PAGE)
        assert hashlib.sha256(out).hexdigest() == r[6]


def test_locator_and_scorer_put_cut_blocks_in_the_denominator(kit, carved):
    pytest.importorskip("numpy")
    d, m, _ = kit
    exe, pf, t = carved
    out = t / "located.json"
    subprocess.run([sys.executable, str(MC / "ct_locate.py"), str(pf), "--manifest", str(d / "manifest.json"),
                    "--blob", str(d / "blob.bin"), "--out", str(out)], check=True, capture_output=True)
    located = json.loads(out.read_text())
    s = located["summary"]
    assert s["bytes_examined"] == pf.stat().st_size
    assert set(s["start_mod"]["16"]) == {"0"}
    forms = {b["form"] for b in located["blocks"]}
    assert "exact" in forms and forms & {"partial", "nostart"}
    tsv = t / "carved.tsv"
    tsv.write_text(subprocess.run([str(exe), str(pf)], capture_output=True, text=True, check=True).stdout)
    res = ct_score.score(m, ct_score.read_tsv(tsv), pf.stat().st_size, located, None, {})
    la = res["located_all"]
    assert la["recall_on_located"]["of"] == la["cut_share"]["of"]
    assert la["cut_share"]["n"] > 0
    assert la["recall_on_located"]["n"] + la["cut_share"]["n"] == la["recall_on_located"]["of"]
    assert la["partial"] + la["nostart"] == la["cut_share"]["n"]
    assert res["rows_starting_inside_a_located_block_away_from_its_start"] == 0
    assert res["located_blocks_the_carver_printed_as_overlap"] == 0
    # one-byte pages are reported, and marked as not attributable to the plant
    assert "not attributable" in res["headline_by_class"]["const/const"]["reading"]
    # a plain page split by an inserted junk page is plain_cut, never a cut compressed block
    assert not [b for b in located["blocks"] if b["cls"] == "random" and b["form"] in ("partial", "nostart")]
    # the headline divides by pages planted, so it is below the recall on located blocks
    planted = sum(v["of"] for v in res["headline_by_class"].values())
    assert planted == len({e["sha256"] for e in m["entries"]})


def test_scorer_drops_held_out_pages_already_in_the_pre_pagefile(kit):
    _, m, _ = kit
    tests = [e for e in m["entries"] if e["set"] == "test"]
    row = {"start": 0, "clen": 100, "seqs": 1, "lastlit": 5, "overlap": False, "chained": False,
           "pad_zero": None, "succ": None, "strict": None}
    rows = [{**row, "sha": tests[0]["sha256"]}, {**row, "start": 4096, "sha": tests[1]["sha256"]}]
    pre = [{**row, "sha": tests[0]["sha256"]}]
    res = ct_score.score(m, rows, 1 << 20, None, pre, {})
    assert res["held_out"] == {"n": 1, "of": 39, "pct": 2.56, "excluded_as_seen_in_pre_pagefile": 1,
                               "pre_pagefile_given": True, "reading": "lower bound"}


def test_structured_data_that_decodes_is_not_strict(carved, tmp_path):
    """An array of the 4-byte value 10 41 01 00 is a valid LZ4 stream at every 16-byte offset (one
    literal, a match of 4 at distance 1, over and over). It decodes; the strict flag refuses it,
    because its final literal run is 1 byte."""
    exe, _, _ = carved
    f = tmp_path / "array.bin"
    f.write_bytes(bytes.fromhex("10410100") * 16384)
    rows, _ = _carve(exe, f)
    assert rows and all(r[9] == "0" for r in rows)
    assert {r[6] for r in rows} == {hashlib.sha256(b"A" * PAGE).hexdigest()}


def test_a_literal_only_header_before_plain_bytes_is_not_strict(carved, tmp_path):
    exe, _, _ = carved
    rnd = random.Random(5)
    f = tmp_path / "hdr.bin"
    f.write_bytes(bytes(64) + lz4raw.encode_literal_only(rnd.randbytes(PAGE)) + bytes(64))
    rows, _ = _carve(exe, f)
    assert [(r[0], r[1], r[9]) for r in rows] == [("64", "4114", "0")]


def test_a_stray_decode_in_front_does_not_take_real_blocks_bytes(kit, carved, tmp_path):
    """0.1.0 gave bytes to the first decode that reached them. A literal-only header 32 bytes before
    three real blocks swallowed all three. Now the real blocks keep their bytes and the stray one
    is the overlap."""
    _, m, blob = kit
    exe, _, _ = carved
    pages = [_page(blob, e["i"]) for e in m["entries"] if e["cls"] == "text"][:3]
    real = bytearray()
    starts = []
    for pg in pages:
        while len(real) % 16:
            real.append(0)
        starts.append(len(real))
        real += lz4raw.compress_simple(pg)
    head = lz4raw.encode_literal_only(bytes(PAGE))[:18]  # token and length bytes: "4096 literals follow"
    f = tmp_path / "stray.bin"
    f.write_bytes(bytes(64) + head + bytes(14) + bytes(real) + random.Random(2).randbytes(8192))
    rows, _ = _carve(exe, f)
    by_off = {int(r[0]): r for r in rows}
    assert by_off[64][4] == "1" and by_off[64][9] == "0"          # the stray decode lost
    for s, pg in zip(starts, pages):
        r = by_off[64 + 32 + s]
        assert r[4] == "0" and r[6] == hashlib.sha256(pg).hexdigest()


def test_end_option_bounds_the_bytes_read(carved, kit, tmp_path):
    _, m, blob = kit
    exe, _, _ = carved
    pg = _page(blob, next(e["i"] for e in m["entries"] if e["cls"] == "text"))
    f = tmp_path / "one.bin"
    f.write_bytes(lz4raw.compress_simple(pg) + bytes(64))
    assert len(_carve(exe, f)[0]) == 1
    assert _carve(exe, f, "--end", "64")[0] == []


def test_chained_is_right_at_a_nonzero_phase(carved, kit, tmp_path):
    _, m, blob = kit
    exe, _, _ = carved
    pages = [_page(blob, e["i"]) for e in m["entries"] if e["cls"] == "text"][:2]
    a, b = (lz4raw.compress_simple(p) for p in pages)
    pad = (-(1 + len(a) - 1)) % 16  # second block at the next offset that is 1 modulo 16
    f = tmp_path / "phase.bin"
    f.write_bytes(b"\x00" + a + bytes(pad) + b + bytes(64))
    rows, _ = _carve(exe, f, "--phase", "1")
    assert [(r[0], r[5]) for r in rows if r[4] == "0"] == [("1", "0"), (str(1 + len(a) + pad), "1")]


def test_guest_script_parses():
    if not shutil.which("pwsh"):
        pytest.skip("no pwsh")
    cmd = ("$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile('%s',[ref]$null,[ref]$e);"
           "if($e.Count){$e|%%{$_.ToString()};exit 1}" % (MC / "ct.ps1"))
    r = subprocess.run(["pwsh", "-NoProfile", "-Command", cmd], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
