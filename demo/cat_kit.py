"""Build the cat-gallery kit for the browser demonstration, and the references it is scored against.

    python3 demo/cat_kit.py --src DIR --out DIR [--token TOKEN] [--served-jpeg 8] [--served-png 8]

--src holds the source photos as src-01.jpg, src-02.jpg, ... and sources.json (title, license, source
page and SHA-256 of each, as downloaded). In order, the photos become:

  cat-NN.jpg     served unchanged as JPEG files (the first --served-jpeg photos)
  cat-NN.png     served as PNG files, re-encoded from the decoded pixels (the next --served-png)
  decoy-NN.jpg   never served: the negative control (all the rest)
  decoy-NN.png

Written to --out:

  kit/gallery.html    the page the browser opens; every picture at its natural size, a canary line
                      per picture, and a slow scroll to the bottom and back so every picture is drawn
  kit/cat-*.jpg|png   the pictures it shows
  refs/               the decoys, and for every picture its decoded pixels as BGRA (the byte order a
                      Windows browser usually keeps a decoded picture in) and as RGBA, .bgra / .rgba
  manifest.json       every file with its role, size and SHA-256, the canary strings, the sources

Nothing in kit/ names the decoys, and refs/ is never served.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import shutil
import sys
from pathlib import Path

VERSION = "0.1.0"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pixels(path: Path, refs: Path, stem: str) -> dict:
    from PIL import Image  # only this step needs Pillow

    with Image.open(path) as im:
        rgba = im.convert("RGBA")
    raw = rgba.tobytes()
    bgra = bytearray(raw)
    bgra[0::4], bgra[2::4] = raw[2::4], raw[0::4]
    (refs / f"{stem}.rgba").write_bytes(raw)
    (refs / f"{stem}.bgra").write_bytes(bytes(bgra))
    return {"width": rgba.width, "height": rgba.height}


def build(src: Path, out: Path, token: str, n_jpeg: int, n_png: int) -> dict:
    from PIL import Image

    sources = json.loads((src / "sources.json").read_text())
    kit, refs = out / "kit", out / "refs"
    for d in (kit, refs):
        d.mkdir(parents=True, exist_ok=True)
    files, cards = [], []
    for s in sources:
        n = int(s["n"])
        photo = src / f"src-{n:02d}.jpg"
        if sha256(photo) != s["sha256"]:
            raise SystemExit(f"cat_kit: {photo} does not match the SHA-256 in sources.json")
        if n <= n_jpeg:
            role, name, where = "served-jpeg", f"cat-{n:02d}.jpg", kit
            shutil.copyfile(photo, where / name)
        elif n <= n_jpeg + n_png:
            role, name, where = "served-png", f"cat-{n:02d}.png", kit
            with Image.open(photo) as im:
                im.convert("RGB").save(where / name, "PNG")
        else:
            role, name, where = "decoy", f"decoy-{n:02d}.jpg", refs
            shutil.copyfile(photo, where / name)
            with Image.open(photo) as im:
                im.convert("RGB").save(refs / f"decoy-{n:02d}.png", "PNG")
        dims = pixels(where / name, refs, Path(name).stem + Path(name).suffix.replace(".", "-"))
        canary = f"{token}-CAT-{n:02d} {s['title'].removeprefix('File:').rsplit('.', 1)[0]}"
        files.append({"n": n, "role": role, "file": name, "bytes": (where / name).stat().st_size, "sha256": sha256(where / name),
                      "canary": canary, **dims, "source": s})
        if role != "decoy":
            cards.append(f'<figure><img src="{name}" width="{dims["width"]}" height="{dims["height"]}" alt="cat {n}">'
                         f"<figcaption>{html.escape(canary)}</figcaption></figure>")
    page = ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<title>{token} cat gallery</title>"
            "<style>body{font-family:sans-serif;margin:0 1em}figure{margin:1em 0}img{display:block}</style></head><body>\n"
            f"<h1>{token} cat gallery</h1>\n<p>{token}-PAGE-TEXT A gallery of public-domain cats, opened in a private window.</p>\n"
            + "\n".join(cards)
            + "\n<script>\n"
            "// scroll slowly to the bottom and back, so that every picture is decoded and drawn\n"
            "let dir = 1;\n"
            "setInterval(() => { window.scrollBy(0, dir * 300);\n"
            "  if (window.innerHeight + window.scrollY >= document.body.scrollHeight - 2) dir = -1;\n"
            "  if (dir < 0 && window.scrollY === 0) dir = 0; }, 400);\n"
            "</script>\n</body></html>\n")
    (kit / "gallery.html").write_text(page)
    manifest = {"tool": f"cat_kit.py {VERSION}", "token": token, "page_canaries": [f"{token} cat gallery", f"{token}-PAGE-TEXT"],
                "gallery_sha256": sha256(kit / "gallery.html"), "files": files}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return manifest


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="cat_kit.py", description=(__doc__ or "").split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("-v", "--version", action="version", version=VERSION)
    p.add_argument("--src", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--token", default="WHISKER7Q4", help="unique text for the canaries (default WHISKER7Q4)")
    p.add_argument("--served-jpeg", type=int, default=8)
    p.add_argument("--served-png", type=int, default=8)
    a = p.parse_args(argv)
    if not (a.src / "sources.json").is_file():
        print(f"cat_kit: no sources.json in {a.src}", file=sys.stderr)
        return 4
    m = build(a.src, a.out, a.token, a.served_jpeg, a.served_png)
    roles = {}
    for f in m["files"]:
        roles[f["role"]] = roles.get(f["role"], 0) + 1
    print(f"cat_kit {VERSION}: {a.out}: " + ", ".join(f"{v} {k}" for k, v in sorted(roles.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
