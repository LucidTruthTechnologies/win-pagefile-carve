# Chosen-text study of the Windows 11 memory compression store in `pagefile.sys`

Started 2026-12-04, after an earlier experiment found that data held in a process's memory reaches the pagefile in compressed form and that a plaintext scan cannot see it.

## Question

What does a compressed page look like in `pagefile.sys` on Windows 11, and can pages be recovered from a pagefile alone, with no memory image and no store metadata?

## Method

A chosen-text study: plant pages whose content is known, force them out, and compare what was planted with what is in the pagefile.

1. `ct_pages.py build --seed SEED --out DIR` builds the blob on the host, with a manifest of every page (class, parameters, SHA-256). Four sets:

    | Set | Pages | What |
    |---|---|---|
    | train | 16,384 | synthetic patterns, each with one unique 16-byte random marker at the start, the middle or the end of the page: one-byte fill, short periods, one long match at a known distance, literal runs and match lengths on both sides of the LZ4 length-extension values, word text, mixed, fully random, random with a zero tail |
    | const | 256 | one repeated byte, no marker (zero pages included) |
    | markedreal | 8,192 | a 4 KiB page cut from a real file, with 16 bytes overwritten by a marker at a random offset |
    | test | 8,192 | a 4 KiB page cut from a real file, unmodified and unmarked: held out, never read while the format is inferred |

    Real pages come from Linux host files (programs, libraries, Python sources, documentation), are distinct and are never one repeated byte.

2. `run_ct.sh RUNTAG` on the WinLab host: `winlab run begin`, the kit server (`ct_server.py`), then in the guest `ct.ps1 plant`, which streams the blob from the host straight into one committed private memory region (no file in the guest, one small reused buffer), reports SHA-256 of every 64th page read back from that region, empties its own working set and stays alive. A separate memory-hog script, `go.ps1 hog` (not in this repository), then fills memory to a 150 MB floor and holds. `winlab acquire pressure`, then `winlab run end` gives `post` and `post-shutdown`. `--mcoff` turns memory compression off first (the control run).

3. `pf_extract.sh RUN_ID RUNTAG` copies `pagefile.sys` out of each point's frozen disk (qemu-nbd read-only, Sleuth Kit) and records its size and SHA-256.

4. `ct_locate.py PAGEFILE --manifest ... --blob ...` (known-plaintext side) finds every marker at every byte offset and classes each planted page as stored plain, decoded exactly from some block start, partial (the block stops matching, with whether that is at a 4 KiB boundary of the file), or with no start in front of it. Over the exact blocks it reports start alignment, the bytes between blocks, compressed length by class and the shape of the last sequence.

5. `pfcarve PAGEFILE > index.tsv` (C, no dependencies; `gcc -O2 -o pfcarve lab/mcstore/pfcarve.c`) uses none of the planted content. It tries a strict LZ4 block decode at every candidate offset and prints offset, compressed length and the SHA-256 of each page that decodes to exactly 4096 bytes. `lz4raw.py` is the slow reference decoder with the same rules.

6. `ct_score.py` compares the carver's index with the manifest. Its help text states what each number divides by and what it leaves out.

## How the numbers are kept honest

- The format is inferred from run 1. The carver is then frozen (committed) and scored on a second run with a different seed, so the headline is not accuracy on the pages the rules came from.
- The headline divides by pages planted. Pages that never reached the pagefile and blocks cut at a 4 KiB boundary both count against it.
- Marker-located blocks give a second denominator in which "absent" and "missed" are separable; cut blocks stay in it.
- Unmarked held-out pages are reported as a lower bound only, beside the marked real-file pages, after dropping any page whose hash is carved from the run's `pre` pagefile.
- Controls for false decodes: the same pagefile at offsets off the measured granule, carver blocks that start inside a located block away from its true start, and the pagefile of a compression-off run.
- A block that decodes is a structural fact. For pages the lab did not plant there is no ground truth, so precision on them is not measured.
- The carver cannot tell a block Windows could still retrieve from a stale one, and it gives no process or address for a page.

## Tests

`tests/test_mcstore.py`. The synthetic pagefile there is packed by an encoder written for the tests (`lz4raw.compress_simple`); it exercises the tools and is not evidence about Windows.

## Results

See "Findings" below, added after the runs.
