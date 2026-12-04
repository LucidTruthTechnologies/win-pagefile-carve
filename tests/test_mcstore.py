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
MC = ROOT / "lab" / "mcstore"
sys.path.insert(0, str(MC))
import ct_pages  # noqa: E402
import ct_score  # noqa: E402
import lz4raw  # noqa: E402

PAGE = 4096


@pytest.fixture(scope="module")
def kit(tmp_path_factory):
    d = tmp_path_factory.mktemp("kit")
    m = ct_pages.build("UNIT01", d, 270, 40, 40, 8, [str(ROOT / "src"), str(ROOT / "lab")])
    return d, m, (d / "blob.bin").read_bytes()


def _page(blob, i):
    return blob[i * PAGE:(i + 1) * PAGE]


def test_blob_is_a_function_of_the_seed(kit, tmp_path):
    d, m, blob = kit
    m2 = ct_pages.build("UNIT01", tmp_path / "again", 270, 40, 40, 8, [str(ROOT / "src"), str(ROOT / "lab")])
    assert m2["blob_sha256"] == m["blob_sha256"]
    m3 = ct_pages.build("UNIT02", tmp_path / "other", 270, 40, 40, 8, [str(ROOT / "src"), str(ROOT / "lab")])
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
    for off, clen, seqs, lastlit, _overlap, _chained, sha in rows:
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
    assert subprocess.run([str(exe), "--version"], capture_output=True, text=True).stdout.strip() == "0.1.0"
    h = subprocess.run([str(exe), "-h"], capture_output=True, text=True)
    assert h.returncode == 0 and "USAGE:" in h.stdout and "not proof of a real page" in h.stdout
    assert subprocess.run([str(exe)], capture_output=True).returncode == 2
    assert subprocess.run([str(exe), "--granule", "0", str(pf)], capture_output=True).returncode == 2
    assert subprocess.run([str(exe), "/nonexistent/pf"], capture_output=True).returncode == 4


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
    assert res["stray_decodes_inside_located_blocks"] == 0
    # the headline divides by pages planted, so it is below the recall on located blocks
    planted = sum(v["of"] for v in res["headline_by_class"].values())
    assert planted == len({e["sha256"] for e in m["entries"]})


def test_scorer_drops_held_out_pages_already_in_the_pre_pagefile(kit):
    _, m, _ = kit
    tests = [e for e in m["entries"] if e["set"] == "test"]
    row = {"start": 0, "clen": 100, "seqs": 1, "lastlit": 5, "overlap": False, "chained": False}
    rows = [{**row, "sha": tests[0]["sha256"]}, {**row, "start": 4096, "sha": tests[1]["sha256"]}]
    pre = [{**row, "sha": tests[0]["sha256"]}]
    res = ct_score.score(m, rows, 1 << 20, None, pre, {})
    assert res["held_out"] == {"n": 1, "of": 39, "pct": 2.56, "excluded_as_seen_in_pre_pagefile": 1,
                               "pre_pagefile_given": True, "reading": "lower bound"}


def test_guest_script_parses():
    if not shutil.which("pwsh"):
        pytest.skip("no pwsh")
    cmd = ("$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile('%s',[ref]$null,[ref]$e);"
           "if($e.Count){$e|%%{$_.ToString()};exit 1}" % (MC / "ct.ps1"))
    r = subprocess.run(["pwsh", "-NoProfile", "-Command", cmd], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
