"""Tests for the cat-gallery demonstration tools (demo/cat_kit.py, demo/refscan.py).

The photos here are random pictures made by the test, not cats: the tests show that the kit is built
as described and that refscan finds what was put into a stream and nothing that was not.
"""

from __future__ import annotations

import hashlib
import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"


@pytest.fixture(scope="module")
def kit(tmp_path_factory):
    pytest.importorskip("numpy")
    image = pytest.importorskip("PIL.Image")
    t = tmp_path_factory.mktemp("demo")
    src = t / "photos"
    src.mkdir()
    rnd = random.Random(5)
    sources = []
    for n in range(1, 6):
        im = image.frombytes("RGB", (64, 48), rnd.randbytes(64 * 48 * 3))
        p = src / f"src-{n:02d}.jpg"
        im.save(p, "JPEG", quality=90)
        sources.append({"n": n, "title": f"File:Test {n}.jpg", "license": "CC0", "source": "https://example.invalid",
                        "sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
    (src / "sources.json").write_text(json.dumps(sources))
    out = t / "kit"
    subprocess.run([sys.executable, str(DEMO / "cat_kit.py"), "--src", str(src), "--out", str(out), "--token", "TESTTOKEN",
                    "--served-jpeg", "2", "--served-png", "2"], check=True, capture_output=True)
    return out, json.loads((out / "manifest.json").read_text())


def test_kit_roles_and_gallery(kit):
    out, m = kit
    roles = [f["role"] for f in m["files"]]
    assert roles == ["served-jpeg", "served-jpeg", "served-png", "served-png", "decoy"]
    page = (out / "kit" / "gallery.html").read_text()
    assert "cat-01.jpg" in page and "cat-04.png" in page and "decoy" not in page
    assert not list((out / "kit").glob("decoy*"))  # the control is never in the served folder
    for f in m["files"]:
        stem = f["file"].replace(".", "-")
        assert (out / "refs" / f"{stem}.bgra").stat().st_size == f["width"] * f["height"] * 4


def test_refscan_finds_what_was_planted_and_no_decoy(kit, tmp_path):
    out, m = kit
    rnd = random.Random(11)
    stream = bytearray(rnd.randbytes(4 << 20))
    jpg = (out / "kit" / "cat-01.jpg").read_bytes()
    stream[100_003:100_003 + len(jpg)] = jpg  # a served file at an odd offset
    bgra = (out / "refs" / "cat-03-png.bgra").read_bytes()
    stream[2_000_001:2_000_001 + len(bgra)] = bgra  # decoded pixels of a served PNG
    canary = m["files"][1]["canary"].encode("utf-16-le")
    stream[3_000_000:3_000_000 + len(canary)] = canary
    s = tmp_path / "stream.bin"
    s.write_bytes(stream)
    res = tmp_path / "res.json"
    subprocess.run([sys.executable, str(DEMO / "refscan.py"), "--manifest", str(out / "manifest.json"), "--kitdir", str(out / "kit"),
                    "--refs", str(out / "refs"), "--out", str(res), str(s)], check=True, capture_output=True)
    r = json.loads(res.read_text())
    got = {(x["file"], x["kind"]): (x["found"], x["fragments"]) for x in r["rows"]}
    assert got[("cat-01.jpg", "file")][0] == got[("cat-01.jpg", "file")][1] > 0
    assert got[("cat-03.png", "bgra")][0] == got[("cat-03.png", "bgra")][1] > 0
    ex = next(x for x in r["rows"] if x["file"] == "cat-01.jpg" and x["kind"] == "file")["examples"][0]
    assert ex["stream_offsets"][0] == 100_003 + ex["fragment_offset"]
    row = next(x for x in r["rows"] if x["file"] == "cat-01.jpg" and x["kind"] == "file")
    assert row["placements"] == 1 and row["max_copies"] == 1  # one contiguous copy
    assert all(x["found"] == 0 for x in r["rows"] if x["role"] == "decoy")
    hit = {(c["text"], c["encoding"]): c["count"] for c in r["canaries"]}
    assert hit[(m["files"][1]["canary"], "utf-16-le")] == 1
    assert sum(hit.values()) == 1
