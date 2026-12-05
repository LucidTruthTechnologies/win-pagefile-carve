# pfcarve: carving the Windows 11 memory compression store out of `pagefile.sys`

`pfcarve` recovers compressed memory pages from a Windows 11 `pagefile.sys` alone, with no memory image and no store metadata. This repository also holds the chosen-text study that measured the on-disk format the carver relies on, so that the format claims and the accuracy figures can be checked and repeated.

![Schematic of a stretch of pagefile.sys: compressed LZ4 blocks packed one after another on 16-byte boundaries with zero padding between them, and one page stored plain](docs/img/layout.svg)

## Status, and what we ask of you

This is research code. It has not been validated for forensic casework. The measurements come from one Windows 11 build on one virtual machine. Anyone who uses `pfcarve` or relies on these findings must validate the tool and their own results for themselves, on their own data, before drawing any conclusion from them.

Feedback is welcome. If you find an error in the format description, a flaw in the scoring, a pagefile the carver gets wrong, or a result that does not reproduce, please open an issue. Reports from other Windows builds and other machines are especially useful.

## Documentation

- **[User guide](docs/guide.md):** building `pfcarve`, getting a pagefile out of a disk image, running the carver, reading its output, and what a decoded block does and does not prove.
- **[The cat-gallery demonstration](docs/cat-demo.md):** cat photos viewed in a Chrome Incognito window, memory pressure, and what of them was found in the pagefile, with and without `--expand`.
- **[pfcarve on public disk images](docs/public-images.md):** two published forensic images others can download: one where `pfcarve` finds over a million blocks (Windows 11 25H2 on ARM64), and one older build where it rightly finds nothing.
- **[How the chosen-text analysis was done](docs/chosen-text-analysis.md):** the experiment design, how the format was read off planted pages, how the carver was scored without grading it on its own training data, the full results and controls, the limits, and how to repeat the study.

## Quick start

```bash
gcc -O2 -Wall -Wextra -o pfcarve pfcarve.c
./pfcarve pagefile.bin > carved.tsv
./pfcarve --help
```

`pfcarve` is one C file with no dependencies beyond a POSIX C library. At every 16-byte offset it tries a strict LZ4 block decode that must produce exactly 4096 bytes, and prints one tab-separated row per block that decodes. A summary of the bytes examined goes to standard error, also when nothing is found. See the [user guide](docs/guide.md) for every option and column.

For tools that read a whole pagefile at once (file carvers, `strings`, `bulk_extractor`), `--expand` writes one stream in which every block `pfcarve` decodes (with overlap 0) is replaced in place by its decoded page and every other byte passes through, with a map back to pagefile offsets:

```bash
./pfcarve --expand - --index carved.tsv --map expanded.map pagefile.bin | foremost -t jpg,png -o carved-files
```

## What was found, in brief

On Windows 11 25H2 (build 26200.6584), in three seeded runs and two compression-off controls. No other build was tested, and earlier Windows 11 builds may not use LZ4 at all.

- A compressed page in `pagefile.sys` is one raw LZ4 block, with no header, no length field and no end marker. All 58,099 planted blocks started on a multiple of 16 and ended on a literal run of 5 bytes or more.
- Pages that do not compress well are stored plain inside the store, also on multiples of 16 and rarely at a 4 KiB offset. `pfcarve` does not carve those; a plaintext search finds them.
- Frozen before the run it was scored on, `pfcarve` 0.2.0 recovered 19,383 of the 19,390 planted blocks located in compressed form (the 7 misses are 1 partial block and 6 with no decodable start, probably cut at a 4 KiB boundary), and 7,563 of 8,192 held-out real-file pages it had never seen (a lower bound).
- With memory compression off, all 24,576 marker pages were in the pagefile plain, at 4 KiB offsets, and none compressed.
- In the 0.2.0 test run, about nine in ten blocks the carver decoded (226,279 of 253,225) were not planted pages. They are Windows' own pages or false decodes, and the study cannot tell which: precision on unplanted pages is not measured.

The full tables, controls and limits are in the [analysis document](docs/chosen-text-analysis.md).

In a separate [demonstration](docs/cat-demo.md), 16 cat pictures were viewed in a Chrome Incognito window before memory ran short. In one run (window on screen, 3 minutes of pressure) nothing of them was in the pagefile, though they were still in memory. In the other (window minimized, 10 minutes of pressure) fragments covering every picture file were in the pagefile, nearly all in plain bytes, while most of the decoded pixels and caption text found were inside compressed blocks: 642 pixel fragments and 12 of the gallery's 18 canary strings in the `--expand` stream, against 251 and 2 in the raw pagefile. Two runs that differ in more than one way; they show what can happen, not why or how often.

## Repository layout

| Path | What it is |
|---|---|
| `pfcarve.c` | The carver |
| `lz4raw.py` | Reference LZ4 block decoder with the same rules, and the encoder the tests use |
| `ct_pages.py`, `ct.ps1`, `ct_server.py` | Build, serve and plant the chosen-text pages |
| `ct_locate.py`, `ct_score.py` | Locate planted pages in a pagefile; score the carver against the manifest |
| `run_ct.sh`, `pf_extract.sh`, `guest_signin.py` | Lab drivers for the study's VM controller (replace them to repeat it elsewhere) |
| `demo/` | The cat-gallery demonstration: `cat_kit.py` builds the gallery and its references, `run_cat.sh` drives the run, `refscan.py` measures what of each picture is in a pagefile or an expanded stream |
| `tests/` | Test suite: `python3 -m pytest -q tests/` |
| `docs/` | User guide, analysis, and the figures (`docs/img/make_figures.py` redraws them) |

The tests run on a synthetic pagefile packed by an encoder written for the tests. They exercise the tools and are not evidence about Windows.

## License

MIT. See `LICENSE`.
