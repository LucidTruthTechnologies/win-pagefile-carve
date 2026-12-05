# How the chosen-text analysis was done

`pfcarve` rests on a description of how Windows 11 lays out compressed pages in `pagefile.sys`. No published description of that layout was found, so it had to be measured. This document explains how: the question, the design of the experiment, how the format was read off the results, how the carver was scored without grading it on its own training data, what was found, and what the results do not support.

Everything here was measured on one build, Windows 11 25H2 (26200.6584). Where this document says "Windows 11", read "that build".

For building and running the tool, see the [user guide](guide.md). The charts are drawn from the tables in this document by `img/make_figures.py`, which needs only the Python standard library.

## The question

What does a compressed page look like in `pagefile.sys` on Windows 11, and can pages be recovered from a pagefile alone, with no memory image and no store metadata?

## Why chosen text

A pagefile from an ordinary machine cannot answer that question, because nobody knows what is supposed to be in it. Any block that decodes might be a real page or might be noise, and there is no way to check.

A *chosen-text* study turns that around. You decide what goes into memory, push it out to the pagefile, and then look for it. Every planted page has a known SHA-256, so a recovered page is either right or wrong, and the bytes around a planted page show how the store wrote it. The name comes from the chosen-plaintext attack in cryptanalysis, where the analyst picks the input and studies the output.

## Design

One run, end to end:

```mermaid
flowchart TD
    A["ct_pages.py build<br/>blob.bin + manifest.json<br/>(seed = run tag)"] --> B["ct_server.py<br/>serves the blob to the guest"]
    B --> C["ct.ps1 plant<br/>blob streamed into one private<br/>memory region, working set emptied"]
    C --> D["ct.ps1 hog<br/>fill memory down to a 150 MB floor"]
    D --> E["Disk acquired at pre,<br/>pressure and post-shutdown"]
    E --> F["pf_extract.sh<br/>pagefile.sys copied out read-only"]
    F --> G["ct_locate.py<br/>known-plaintext side:<br/>where did each marker land?"]
    F --> H["pfcarve<br/>blind side: no planted knowledge"]
    G --> I["ct_score.py<br/>carver index vs manifest"]
    H --> I
    A --> I
```

### What was planted

`ct_pages.py build --seed SEED --out DIR` builds one blob of 4 KiB pages on the host, shuffled, with a manifest that records every page's class, parameters and SHA-256. Four sets:

| Set | Pages | What |
|---|---|---|
| train | 16,384 | synthetic patterns, each with one unique 16-byte random marker at the start, the middle or the end of the page: one-byte fill, short periods, one long match at a known distance, literal runs and match lengths on both sides of the LZ4 length-extension values, word text, mixed, fully random, random with a zero tail |
| const | 256 | one repeated byte, no marker (zero pages included) |
| markedreal | 8,192 | a 4 KiB page cut from a real file, with 16 bytes overwritten by a marker at a random offset |
| test | 8,192 | a 4 KiB page cut from a real file, unmodified and unmarked: held out, never read while the format is inferred |

The real pages come from ordinary Linux files (programs, libraries, Python sources, documentation). They are distinct, and none is one repeated byte.

The choices behind the sets:

- **Markers.** A 16-byte random marker is unique in the whole pagefile with overwhelming probability, so finding it places a planted page exactly, whether the page was stored compressed or plain. Putting the marker at the start, the middle or the end tests whether position inside the page changes anything.
- **Synthetic classes.** LZ4 encodes literal and match lengths in a 4-bit field that is extended by extra bytes once it reaches 15. The literal-run and match-length classes sit on both sides of those values, so a decoder that gets the extension wrong fails on them. Fully random pages do not compress; random pages with a zero tail of varying length find where Windows decides a page is not worth compressing.
- **Real-file pages.** Synthetic pages can be unrealistically easy or hard. The marked real-file pages show what happens to ordinary data.
- **A held-out set.** The unmarked real-file pages are never used to work out the format. They can only be found by hash, which makes them a check on the carver that nothing in the format inference has seen.

### Getting the pages into the pagefile

`run_ct.sh RUNTAG` drives one run. The run tag is also the seed. A Windows 11 guest is reverted to a baseline, and the kit server (`ct_server.py`) is started on the host. In the guest, `ct.ps1 plant` streams the blob from the host straight into one committed private memory region, so there is no file in the guest that could put the pages on disk some other way, and only one small buffer is reused. It reads back every 64th page from that region and reports its SHA-256, empties its own working set, and stays alive so the pages stay valid. `ct.ps1 hog` then fills memory with incompressible data down to a 150 MB floor and holds it, which pushes the store out to the pagefile.

The guest's disk is acquired at `pre` (before planting), `pressure` (while the hog holds memory), `post` and `post-shutdown` (after a clean shutdown); the pagefiles used here come from `pre`, `pressure` and `post-shutdown`. `pf_extract.sh RUN_ID RUNTAG` copies `pagefile.sys` out of each frozen disk read-only with The Sleuth Kit and records its size and SHA-256.

Two control runs used `--mcoff`, which turns memory compression off before planting. With `--mcoff` the guest restarts and the lab user signs in, and the run then proceeds as usual. `--mcoff=task` is the same control with nobody signed in: a startup task plants and applies pressure.

The lab drivers (`run_ct.sh`, `pf_extract.sh`, `guest_signin.py`) are written for `winlab`, a KVM controller that reverts a Windows 11 guest to a baseline and acquires its disk and memory out of band. It is not part of this repository. To repeat the study on other infrastructure, replace those three scripts; `ct_pages.py`, `ct.ps1`, `ct_server.py`, `ct_locate.py`, `ct_score.py`, `lz4raw.py` and `pfcarve.c` do not depend on it.

### Reading the format off the planted pages

`ct_locate.py PAGEFILE --manifest ... --blob ...` is the known-plaintext side. It searches the pagefile at every byte offset for the middle 12 bytes of every marker, and classes each planted page:

- stored plain;
- decoded exactly from some block start in front of the marker;
- partial: a block decodes but stops matching the planted page (and whether it stops at a 4 KiB boundary of the file);
- plain and split at a 4 KiB boundary;
- no start: the marker is there, and no block start in front of it decodes.

It searches the middle 12 bytes rather than all 16 because, when a marker's first or last byte happens to equal the byte beside it in the page, the compressor folds that byte into a match and the 16-byte marker is no longer contiguous in the block. That happened in 291, 261 and 298 pages in the three seeded runs.

Over the blocks that decode exactly, the locator reports start alignment, what lies between every pair of neighbors, compressed length by class, and the shape of the last sequence. `lz4raw.py` is the reference decoder it uses: slow and plain on purpose, so the C carver can be checked against it.

### The carver knows nothing about the plant

`pfcarve` uses none of the planted content. It applies only the format rules: try a strict LZ4 decode at each 16-byte offset, accept a block that produces exactly 4096 bytes and ends on a literal run. When decodes overlap, it settles them by support (strict, then links to neighbors, then the earlier start), not by which came first.

### Scoring

`ct_score.py` compares the carver's index with the manifest. Its help text states what each number divides by and what it leaves out. The main figures:

- **Headline:** planted pages whose SHA-256 is in a non-overlapping carver row, divided by pages planted. Pages that never reached the pagefile, pages stored plain and blocks cut at a 4 KiB boundary all count against it.
- **Recall on located blocks:** marker-located compressed blocks the carver prints at the same offset with the same page hash, divided by the blocks located by marker in compressed form. Here "absent from the pagefile" and "missed by the carver" are separable. Cut blocks stay in the denominator.
- **Held-out pages:** unmarked real-file pages recovered, as a lower bound, after dropping any page whose hash is also carved from that run's `pre` pagefile.

## How the numbers are kept honest

The order of events matters more than any single number. Each version of the carver was frozen before the run it is scored on:

```mermaid
flowchart LR
    R1["Run CTA001<br/>format inferred"] --> V1["pfcarve 0.1.0<br/>frozen"]
    V1 --> R2["Run CTB002<br/>new seed: scored 0.1.0"]
    V1 --> REV["Adversarial review<br/>of 0.1.0"]
    REV --> V2["pfcarve 0.2.0<br/>frozen"]
    V2 --> R3["Run CTD004<br/>new seed: scored 0.2.0"]
    R3 --> C["Controls CTE005, CTF006<br/>compression off"]
```

- The format was inferred from the first run. The carver was then frozen and scored on a later run with a different seed, so the headline is not accuracy on the pages the rules came from. When an adversarial review changed the carver, the new version was frozen and scored on a further seed.
- The headline divides by pages planted, not by pages found.
- Marker-located blocks give a second denominator, in which absent and missed are separable; cut blocks stay in it.
- Unmarked held-out pages are reported only as a lower bound, beside the marked real-file pages.
- Controls for false decodes: the same pagefile at offsets off the measured 16-byte unit (each decode placed inside a marker-located block, inside another carved block, or elsewhere); carver blocks that start inside a located block away from its true start; the baseline pagefile; and the pagefiles of the compression-off runs.
- A block that decodes is a structural fact. For pages that were not planted there is no ground truth, so precision on them is not measured, and no figure here claims it.

## Results (2026-12-04)

Scope of every statement below: one KVM guest, Windows 11 25H2 build 26200.6584, 8 GiB of memory, memory compression on unless stated, a 1.92 GiB pagefile, a store grown fresh in each run by one 129 MiB region emptied at once. Three seeded runs and two control runs. Nothing here was tested on another build, another machine, or a store that has been in use for hours.

### Runs

| Run | Seed and purpose | Marker pages found in the pagefile | Compressed | Stored plain | Plain, split at 4 KiB | Compressed, cut |
|---|---|---|---|---|---|---|
| CTA001 | format inferred from this run | 24,575 of 24,576 | 19,336 | 5,201 | 18 | 20 (7 partial, 13 no start) |
| CTB002 | new seed; test of the frozen carver 0.1.0 | 24,576 of 24,576 | 19,380 | 5,196 | 0 | 0 |
| CTD004 | new seed; test of the frozen carver 0.2.0 | 24,576 of 24,576 | 19,383 | 5,181 | 5 | 7 (1 partial, 6 no start) |
| CTE005 | control, memory compression off, nobody signed in (startup task) | 24,576 of 24,576 | 0 | 24,576 | 0 | 0 |
| CTF006 | control, memory compression off, lab user signed in as in the other runs | 24,576 of 24,576 | 0 | 24,576 | 0 | 0 |

![Stacked bars per run: in the three seeded runs about 79 percent of marker pages were compressed and the rest stored plain; in both compression-off runs every marker page was stored plain](img/placement.svg)

CTC003, the first attempt at the control, is void: the guest stopped at a sign-in screen after the restart and planted nothing (the cause is under [Traps](#traps-met-during-the-study)). "No start" means the marker is there and no block start in front of it decodes; reading that as a block cut at a 4 KiB boundary is an inference. The 7 partial blocks all stop at a 4 KiB boundary of the file.

In each of the three seeded runs, and in CTF006, the pagefile extracted after a clean shutdown has the same SHA-256 as the one extracted under pressure (CTE005 has no post-shutdown point). The baseline pagefile is all zero bytes (2,013,265,920 of them) and has the same SHA-256 in every run.

### The format

Read off 58,099 planted blocks (19,336, 19,380 and 19,383) that each decode byte for byte to the page that was planted:

- A compressed page is one raw LZ4 block. There is no header, no length field and no end marker.
- 58,099 of 58,099 blocks start at a file offset that is a multiple of 16. Start offsets modulo 32 split evenly, so the unit is 16, not 32.
- The final literal run is 5 bytes or more in all 58,099 (the usual LZ4 end rule). A decoder that stops when exactly 4096 bytes have come out at the end of a literal run therefore finds the block's length without any metadata.
- The compressed length ran from 37 to 3,983 bytes.
- A page that does not compress enough is stored plain, 4096 bytes, at a multiple of 16: 15,578 of 15,578 plain pages (5,201, 5,196 and 5,181). Only 655 of them sit at a multiple of 4096. Every fully random page was plain. A random page with a zero tail of 128 bytes or less was plain in every case (1,597, 1,632 and 1,619 pages); with a zero tail of 256 bytes it was compressed in every case (216, 188 and 200 pages). The cutoff is somewhere between; it was not pinned.
- 42 percent of the blocks (8,103, 8,107 and 8,009) cross a 4 KiB boundary of the file and still decode, so the store's pages were mostly in order in the pagefile.
- With memory compression off, all 24,576 marker pages were in the pagefile in plain form at multiples of 4096, and none in compressed form, in both control runs.

What sits between two located blocks that are neighbors in the file, every pair counted:

| Pair | CTA001 | CTB002 | CTD004 |
|---|---|---|---|
| Pairs | 19,335 | 19,379 | 19,382 |
| No gap: the next block starts at the previous end | 551 | 508 | 538 |
| Gap of 1 to 15 bytes, all zero, next start is the end rounded up to 16 | 10,659 | 10,682 | 10,639 |
| Gap of 1 to 15 bytes, anything else | 0 | 0 | 0 |
| Gap of 16 to 255 bytes, all zero | 22 | 15 | 20 |
| Gap of 16 to 255 bytes, not all zero | 75 | 79 | 83 |
| Gap of 256 bytes to 16 KiB, all zero | 127 | 127 | 116 |
| Gap of 256 bytes to 16 KiB, not all zero | 7,751 | 7,785 | 7,771 |
| Gap of 16 KiB or more | 150 | 183 | 215 |

![Bar chart of gaps between neighboring planted blocks in CTD004: 10,639 pairs separated by 1 to 15 zero bytes, 7,771 by 256 bytes to 16 KiB of non-zero data, 538 with no gap, and small counts elsewhere](img/gaps.svg)

A gap of 16 bytes or more that is not all zero holds something the locator did not look for (an unmarked page, a one-byte page, a page of Windows' own). The all-zero gaps of 16 bytes or more are unexplained holes.

### The carver

`pfcarve` was frozen before the run it is scored on, twice. Version 0.2.1 in this repository differs from 0.2.0 in its help text only.

| | 0.1.0 on CTB002 | 0.2.0 on CTD004 |
|---|---|---|
| Marker blocks located in compressed form (the denominator; cut blocks included) | 19,380 | 19,390 |
| Of those, printed by the carver at the right offset with the right page, not as an overlap | 19,377 (99.98 percent) | 19,383 (99.96 percent) |
| Not recovered | 3 printed as overlaps | 7 cut (1 partial, 6 no start) |
| Marker pages recovered over marker pages planted | 19,377 of 24,576 (78.85 percent) | 19,383 of 24,576 (78.87 percent) |
| Unmarked held-out pages recovered over planted (a lower bound) | 7,529 of 8,192 (91.91 percent) | 7,563 of 8,192 (92.32 percent) |
| Blocks decoded in all, not overlapping | 150,294 | 253,225 |
| Of those, a planted marker or held-out page | 26,906 (17.9 percent) | 26,946 (10.6 percent) |

The gap between 99.96 percent and 78.87 percent is the plain-stored pages: the carver decodes compressed blocks only, and a plain page inside the store is already readable to any plaintext search, though it is rarely at a 4 KiB offset. The held-out number has the same ceiling, since about 8 percent of real-file pages were stored plain (671 of the 8,192 marked ones in CTD004).

Per class, CTD004 with 0.2.0 (recovered over planted; then recovered over located in compressed form):

| Class | Over planted | Over located compressed | Stored plain |
|---|---|---|---|
| one-byte fill | 1,821 of 1,821 | 1,821 of 1,821 | 0 |
| short period | 1,821 of 1,821 | 1,821 of 1,821 | 0 |
| literal runs | 1,819 of 1,821 | 1,819 of 1,821 | 0 |
| match lengths | 1,820 of 1,820 | 1,820 of 1,820 | 0 |
| mixed | 1,820 of 1,820 | 1,820 of 1,820 | 0 |
| word text | 1,819 of 1,820 | 1,819 of 1,820 | 0 |
| one long match in random bytes | 745 of 1,821 | 745 of 746 | 1,074, and 1 split |
| random with a zero tail | 200 of 1,820 | 200 of 200 | 1,619, and 1 split |
| fully random | 0 of 1,820 | none compressed | 1,817, and 3 split |
| real file with a marker | 7,518 of 8,192 | 7,518 of 7,521 | 671 |
| real file, unmarked (held out) | 7,563 of 8,192 | not locatable | not measured |

![Stacked bars per page class in CTD004: compressible classes recovered almost completely; random classes mostly stored plain and so not carved; real-file pages 7,518 recovered and 671 stored plain](img/per-class.svg)

By marker position, over located compressed blocks: start 3,948 of 3,950, middle 11,490 of 11,494, end 3,945 of 3,946.

The other pairings, which are not tests because the rules came from or after those runs: 0.1.0 on CTA001 19,333 of 19,356; 0.2.0 on CTA001 19,335 of 19,356; 0.2.0 on CTB002 19,379 of 19,380; 0.1.0 on CTD004 19,383 of 19,390.

One located block in CTB002 is still lost by 0.2.0: a decode that starts 80 bytes earlier ends at the same byte and has the same support, so the earlier start wins.

### What a decoded block does and does not prove

- For a planted page, a matching SHA-256 of 4096 bytes is proof of recovery.
- For every other block, decoding is a structural fact and nothing more. In CTD004, 226,279 of the 253,225 blocks are not planted pages. They are Windows' own pages or false decodes, and nothing in this study can tell which. Precision on them is not measured.
- One-byte pages (zero pages included) were found by hash in every run (136 of 136 distinct ones in CTD004), but the guest holds such pages of its own, so those matches are not attributable to the plant.
- The strict flag (final literal run of 5 or more, length below 4096, zero padding to the next multiple of 16) was set on every row of a planted page: 26,892, 26,908 and 26,946 of the same. It is not safe as a filter: 9,536, 6,474 and 19,039 of the other rows have padding that is not zero, which is what a store that reuses freed space would leave behind a shorter block. Whether those rows are real pages is not known.
- Data that is not a store block can decode. An array of the 4-byte value `10 41 01 00` decodes at every 16-byte offset to a page of 4096 `A` bytes (strict refuses it: its final literal run is 1 byte). The head of one block followed by the tail of another, where a store page's successor in the file is a different store page, can decode to a page that never existed; strict does not catch that, and it was not measured.

### Controls

| Control | Bytes examined | Blocks decoded |
|---|---|---|
| Baseline (`pre`) pagefile, each run | 2,013,265,920 (all zero) | 0 |
| Pagefile of the compression-off run CTE005, offsets on the 16-byte unit | 6,607,466,496 | 0 |
| Pagefile of the compression-off run CTF006, offsets on the 16-byte unit | 2,013,265,920 | 1, and 1 more overlapping it; neither strict |
| CTD004 pagefile, offsets 1 modulo 16 | 2,013,265,920 | 352 |
| CTD004 pagefile, offsets 8 modulo 16 | 2,013,265,920 | 132 |

The one false decode in CTF006 is a real case of data that is not a store block: a page of Windows' own that holds seventeen `FF` bytes and then `01` at a 4 KiB offset. Read as LZ4 that is a single token saying "4096 literals follow", so the next 4096 bytes come out as a page (compressed length 4,114). The second row is the same pattern 96 bytes later. Both fail the strict flag on length; no non-overlapping row in the compression-on runs has a length of 4096 or more.

The off-unit decodes are almost all shadows of real blocks, not decodes of data that holds no block: the decoder enters a real LZ4 stream late, falls into step with it and runs to its end. Of the 352 at offset 1, 54 start inside a marker-located block (47 of them end exactly where that block ends), 296 start inside some other carved block (not verifiable) and 2 are elsewhere. Of the 132 at offset 8: 11, 115 and 6. None of them is a planted page. On the 16-byte unit the same effect exists and is why the carver marks overlaps: 5 rows in CTD004 start inside a located block away from its start, and all were printed as overlaps of the real block.

## Limits

- No process, no virtual address and no time for any recovered page.
- A block Windows could still retrieve and a stale one look the same.
- A block whose next store page is elsewhere in the file is not recovered. That was 0 to 0.1 percent of located blocks here. The rate depends on the workload and on how fragmented the store is, so it should not be carried to another pagefile.
- Plain-stored pages are not carved.
- Counts are from three runs of one configuration. "All" and "none" above mean all or none of the counted blocks in those runs.

Next steps that were not taken: another Windows build, a store with hours of use behind it, stitching cut blocks back together, and scoring on a second machine. Results from any of these are welcome.

## Prior work

Two earlier sources bear on this, and neither was re-checked for this document: Østerud's 2018 thesis, which decompressed pages from a Windows 10 pagefile alone (Xpress, brute force), and the MemProcFS source, which selects LZ4 on build 26100 and later and reads block positions from store metadata held in memory. Both are consistent with what was measured here. We found no published description of the on-disk layout on Windows 11; pointers to one are welcome.

## Repeating it

```bash
# on the lab host, from this checkout, with no other run active
gcc -O2 -Wall -Wextra -o pfcarve pfcarve.c
./run_ct.sh CTX001                 # about 12 minutes; RUNTAG is also the seed
./pf_extract.sh "$(cat /mnt/lab/winlab/mcstore/CTX001/run_id)" CTX001
R=/mnt/lab/winlab/mcstore/CTX001
python3 ct_locate.py $R/pf/pressure-pagefile.bin --manifest $R/manifest.json --blob $R/kit/blob.bin --out $R/located.json
./pfcarve $R/pf/pressure-pagefile.bin > $R/carved.tsv
./pfcarve $R/pf/pre-pagefile.bin > $R/carved-pre.tsv
./pfcarve --phase 1 $R/pf/pressure-pagefile.bin > $R/carved-p1.tsv
python3 ct_score.py --manifest $R/manifest.json --carved $R/carved.tsv --bytes "$(stat -c %s $R/pf/pressure-pagefile.bin)" \
  --located $R/located.json --pre-carved $R/carved-pre.tsv --control phase1=$R/carved-p1.tsv --out $R/score.json
```

On other infrastructure, the steps are the same in substance: build the blob with `ct_pages.py`, serve it with `ct_server.py`, acquire the guest's disk once before planting (the `pre` baseline, which the held-out figure needs), run `ct.ps1 plant` and then `ct.ps1 hog` in a Windows guest, acquire the disk again while the hog holds memory, copy `pagefile.sys` out of both disks, then run `ct_locate.py`, `pfcarve` and `ct_score.py` as above.

### Traps met during the study

- Do not extract or scan on the host while a run is active. A 2 GiB extraction during CTC003 filled the host page cache, the VM was swapped and the guest clock fell 26 s behind. `pf_extract.sh` starts qemu-nbd itself inside a memory-limited scope, but waiting is safer.
- A guest restart can end at a sign-in screen. The guest signs in by itself at boot, but not once the lab user's password has passed Windows' 42-day limit: the screen then reads "Your password has expired and must be changed". That is what voided CTC003. `run_ct.sh --mcoff` therefore runs `ct.ps1 noexpire` (sets the lab user's password to never expire, inside the run's overlay) before the restart, and the guest then restarts to the desktop. `guest_signin.py` is a fallback for a plain sign-in screen: it types the lab credential through winlab's VNC code without logging the text. It cannot get past the expired-password screen.
- `--mcoff=task` runs the control with nobody signed in (a startup task plants and applies pressure). `winlab` cannot type its clock correction then, so `acquire` and `run end` report a clock error; the pressure acquisition is still written, and the run is closed with `winlab run end --no-post` (CTE005).
- Even signed in, winlab's clock correction right after the pressure step failed once with compression off (CTF006: 27 s typed, guest still 26.6 s behind; the next correction, at `post`, worked). The run is marked incomplete for that reason. The cause was not established; this study uses no guest time stamps.
