# pfcarve user guide

This guide covers building `pfcarve`, getting a `pagefile.sys` to run it on, running it, and reading what it prints. For how the on-disk format was measured, and for the accuracy figures, see [How the chosen-text analysis was done](chosen-text-analysis.md).

Before you rely on anything `pfcarve` reports, read [What a decoded block does and does not prove](#what-a-decoded-block-does-and-does-not-prove) below. The tool has not been validated for forensic casework, and you must validate it, and your own results, on your own data.

## What pfcarve does

Windows 10 and 11 keep a *memory compression store*: memory pages are compressed and held in the store, and the store's own pages can be written to the pagefile. On the one build measured (Windows 11 25H2, build 26200.6584), the compressed pages that reached `pagefile.sys` were raw LZ4 blocks, one block per 4 KiB page, each starting on a 16-byte boundary, with no header, no length field and no end marker. Earlier Windows 11 builds were not tested and may not use LZ4 at all: MemProcFS, for one, selects LZ4 only on build 26100 and later.

![Schematic of a stretch of pagefile.sys: compressed LZ4 blocks packed one after another on 16-byte boundaries with zero padding between them, and one page stored plain](img/layout.svg)

Normally you need the store's metadata, which lives in memory, to find those blocks. `pfcarve` needs only the pagefile. At every 16-byte offset it tries a strict LZ4 decode that must produce exactly 4096 bytes, and it prints one row for each block that does. It uses no store metadata and no knowledge of what the pages should contain.

What it does not do:

- It does not carve pages the store kept uncompressed. Pages that do not compress well are stored plain, and they are already readable to any plaintext search of the pagefile.
- It does not tell you which process a page belonged to, its virtual address, or when it was written.
- It cannot tell a block Windows could still retrieve from a stale one.

## Building

`pfcarve` is one C file with no dependencies beyond the C library. It uses POSIX calls (`open`, `mmap`), so it needs a POSIX system.

On Linux, with `gcc`:

```bash
git clone https://github.com/LucidTruthTechnologies/win-pagefile-carve.git
cd win-pagefile-carve
gcc -O2 -Wall -Wextra -o pfcarve pfcarve.c
./pfcarve --version
```

The build has been tested with `gcc` on Linux only. It should build on macOS with `cc` and on Windows under WSL, but neither has been tried; if you build it elsewhere, a report of what happened is welcome.

### What the Ubuntu build was tested with

Version 0.3.0 was built and tested as a compiled tool on Ubuntu 24.04.5 LTS with `gcc` 13.3.0, on two machines:

- `gcc -O2 -Wall -Wextra -Werror` builds with no warnings.
- A build with AddressSanitizer and UndefinedBehaviorSanitizer (`gcc -O1 -g -fsanitize=address,undefined`) ran over two real Windows 11 pagefiles, in the default mode and with `--expand`, with no sanitizer report.
- Every block the carver decoded in those pagefiles was decoded again by the LZ4 project's own library (`liblz4`, through the Python `lz4` package). Every row with the strict flag set decoded to the same page hash. The few rows liblz4 refused end in a way the LZ4 format forbids and `pfcarve` does not check (a final literal run shorter than 5 bytes, for example); none has the strict flag. The test suite runs the same comparison on its synthetic pagefile when the `lz4` package is installed.

The figures are in [The cat-gallery demonstration](cat-demo.md#the-compiled-tool-on-ubuntu).

The Python files need Python 3.10 or later. `ct_locate.py` and `demo/refscan.py` also need `numpy`, and `demo/cat_kit.py` needs Pillow; the rest use the standard library only. The test suite needs `pytest` (the locator tests are skipped when `numpy` is missing):

```bash
python3 -m pytest -q tests/
```

The tests run the tools on a synthetic pagefile packed by an encoder written for the tests. They show that the tools do what they say on that file; they are not evidence about Windows.

## Getting a pagefile to examine

`pfcarve` reads an ordinary file. Work on a copy of `pagefile.sys`, never on the only copy, and hash the copy before you start.

### From a disk image, with The Sleuth Kit

Find the Windows partition, then the pagefile's MFT entry in the root of that partition, then copy it out:

```bash
mmls image.raw                                  # note the start sector of the Windows (NTFS) partition
fls -o START image.raw | grep -i pagefile.sys   # e.g.  r/r 12345-128-1:   pagefile.sys
icat -o START image.raw 12345-128-1 > pagefile.bin
sha256sum pagefile.bin
```

Replace `START` with the partition's start sector and `12345-128-1` with the address `fls` prints. The Sleuth Kit reads E01 images directly when it was built with `libewf`; otherwise mount or convert the image first. Any forensic tool that can export a file from an NTFS image does the same job.

### From a running system

On a running system `pagefile.sys` is locked and an ordinary copy fails. Tools that read the volume underneath the file system can export it, but the copy is of a file that is changing while you read it. A copy from a disk image of a powered-off machine is the cleaner source.

Two settings decide whether there is anything to find:

- Memory compression has to have been on. With it off, pages go to the pagefile plain, at 4 KiB offsets, and `pfcarve` finds no compressed blocks (that was measured; see the controls in the analysis document).
- Windows can be configured to clear the pagefile at shutdown (`ClearPageFileAtShutdown`). A pagefile cleared that way should not hold the store after a clean shutdown, but this setting was not tested in this study.

In the study, the pagefile extracted after a clean shutdown had the same SHA-256 as the one extracted while memory was under pressure, in every run that had both points (the three seeded runs and one control).

## Running it

The whole workflow, from image to findings:

```mermaid
flowchart LR
    A["Disk image<br/>(E01 or raw)"] -->|"mmls, fls, icat"| B["pagefile.bin<br/>(hashed copy)"]
    B -->|"pfcarve"| C["carved.tsv<br/>one row per decoded block"]
    B -->|"pfcarve --pages"| D["pages.bin<br/>4096 bytes per row"]
    B -->|"pfcarve --phase 8"| E["control-8.tsv<br/>off-unit control"]
    B -->|"pfcarve --expand"| X["expanded stream<br/>plain bytes plus decoded pages<br/>(with --map)"]
    X --> Y["File carvers, strings,<br/>bulk_extractor"]
    C --> F["Hash lookups"]
    D --> G["String and keyword search"]
    B --> H["Plaintext search of the pagefile<br/>(pages stored plain)"]
```

```bash
./pfcarve pagefile.bin > carved.tsv
```

The index of decoded blocks goes to standard output. A one-line summary goes to standard error, always, including when nothing is found, so you can tell "examined and found nothing" from "did not examine". For the small test file built in the next section it reads:

```text
pfcarve 0.3.0: /tmp/demo.bin bytes 0 to 65536 examined (65536 bytes), granule 16 phase 0, strict end rule; 4096 offsets tried, 2 blocks decoded (1 chained to the block before, 2 with all three store properties), 0 more overlapping decodes
```

To also keep the decoded pages:

```bash
./pfcarve --pages pages.bin pagefile.bin > carved.tsv
```

`pages.bin` then holds 4096 bytes for every row of `carved.tsv`, in the same order.

### Options

| Option | Default | What it does |
|---|---|---|
| `-g`, `--granule N` | 16 | Try block starts at multiples of N bytes. 16 is the unit measured on Windows 11; 1 tries every byte. |
| `-p`, `--phase P` | 0 | Try offsets that are P modulo the granule. Any value other than 0 is a control: no store block starts there, so anything decoded there is a false or shadow decode (see below). |
| `-s`, `--start BYTES` | 0 | First offset examined. |
| `-e`, `--end BYTES` | end of file | Stop before this offset. |
| `-o`, `--pages FILE` | none | Also write every decoded page, 4096 bytes each, in index order. |
| `-x`, `--expand FILE` | none | Pass-through: write the bytes examined, in order, with every block whose overlap is 0 replaced in place by its 4096 decoded bytes. Everything else passes through unchanged. `-` writes to standard output. See [Pass-through](#pass-through-one-stream-for-tools-that-read-a-whole-pagefile). |
| `--map FILE` | none | With `--expand`: where every stretch of the stream came from in the pagefile. |
| `-i`, `--index FILE` | standard output | Write the index to FILE. With `--expand -` and no `--index`, the index is not written. |
| `-m`, `--min-clen N` | 1 | Ignore blocks shorter than N compressed bytes. |
| `--loose-end` | off | Accept a block that ends with a match. Every planted block in the study ended with a literal run, so the default refuses a block that does not. |
| `-h`, `--help` | | Show the help text. |
| `-v`, `--version` | | Show the version. |

Exit codes: 0 done, 1 read or write error, 2 usage error, 4 file not found.

### Trying it on a file you build yourself

To see the tool work before you point it at real evidence, pack two pages into an empty file with the reference encoder used by the tests, and carve them back:

```bash
python3 -c "
import lz4raw
buf = bytearray(65536)
a = lz4raw.compress_simple((b'The quick brown fox jumps over the lazy dog. ' * 100)[:4096])
b = lz4raw.compress_simple(bytes(range(256)) * 16)
buf[4096:4096 + len(a)] = a
o = (4096 + len(a) + 15) // 16 * 16
buf[o:o + len(b)] = b
open('/tmp/demo.bin', 'wb').write(buf)
"
./pfcarve /tmp/demo.bin
```

That prints two rows, the first at offset 4096 with a compressed length of 71 and the second at the next 16-byte boundary after it, 4176 (the tabs are shown here as spaces):

```text
4096  71   2  5  0  0  ec5472468ce7895a8ed98c8637b2ccc0686e269aae0dcdd0eab05ed2421f4125  1  1  1
4176  281  2  5  0  1  c8f5d0341d54d951a71b136e6e2afcb14d11ed8489a7ae126a8fee0df6ecf193  1  0  1
```

The same file through the pass-through mode:

```bash
./pfcarve --expand /tmp/demo.x --map /tmp/demo.map --index /tmp/demo.tsv /tmp/demo.bin
cat /tmp/demo.map
```

The summary gains a second line, `expanded stream 73376 bytes: 65184 bytes passed through, 2 blocks replaced by their decoded pages`, and the map shows each block's few compressed bytes become 4096 in the stream, with the 9 bytes of zero padding between them passed through:

```text
stream_offset  pagefile_offset  pagefile_length  stream_length  kind
0              0                4096             4096           plain
4096           4096             71               4096           page
8192           4167             9                9              plain
8201           4176             281              4096           page
12297          4457             61079            61079          plain
```

### Pass-through: one stream for tools that read a whole pagefile

File carvers, `strings`, `bulk_extractor`, YARA and the like read a pagefile from end to end. Run on the pagefile itself, they see the pages Windows stored plain and miss most of what is inside a compressed block (only bytes the compressor kept as literals are readable). Run on `pages.bin`, they see the decoded pages and miss everything stored plain. `--expand` gives them both in one stream:

```bash
./pfcarve --expand expanded.bin --map expanded.map --index carved.tsv pagefile.bin
```

`expanded.bin` holds the bytes examined, in pagefile order. Each block with overlap 0 in the index is swapped, in place, for the 4096 bytes it decodes to; every other byte, including the zero padding after a block, is copied through unchanged. Overlap losers are never expanded. The stream's length is the number of bytes examined (all of the file unless `--start` or `--end` is given) plus, for each expanded block, 4096 minus its compressed length.

![Pass-through: plain stretches of the pagefile are copied unchanged, and each compressed block is replaced in place by its 4096 decoded bytes](img/passthrough.svg)

To pipe it instead of writing it:

```bash
./pfcarve --expand - --index carved.tsv --map expanded.map pagefile.bin | strings -n 8 | grep -i cat
./pfcarve --expand - --index carved.tsv --map expanded.map pagefile.bin | foremost -t jpg,png -o carved-files
```

Because offsets in the stream are not offsets in the pagefile, keep the map. It is a tab-separated file with a header row and one row per stretch:

| Column | Meaning |
|---|---|
| stream_offset | Where the stretch starts in the stream. |
| pagefile_offset | Where it came from in the pagefile. |
| pagefile_length | Bytes it occupies in the pagefile: the copied length for `plain`, the compressed length for `page`. |
| stream_length | Bytes it occupies in the stream: the same as pagefile_length for `plain`, 4096 for `page`. |
| kind | `plain` (copied) or `page` (a decoded block). |

To trace a hit at stream offset `S` back to the pagefile, find the last row whose stream_offset is at or below `S`. In a `plain` row the pagefile offset is `pagefile_offset + (S - stream_offset)`; in a `page` row the hit is inside the page decoded from the block at `pagefile_offset`, and that block's row in the index gives its hash:

```bash
awk -F'\t' -v s=S 'NR > 1 && $1 <= s { r = $0 } END { print r }' expanded.map
```

Two cautions. A false decode that happens to claim plain data replaces those plain bytes in the stream, so search the pagefile itself as well, as you would without `--expand`. And a decoded page next to another decoded page in the stream was next to it in the pagefile, not necessarily in memory: a file a carver rebuilds across page boundaries is a candidate, to be checked against the pages it spans.

## Reading the output

Each row is one block that decoded to exactly 4096 bytes. The ten tab-separated columns are:

| # | Column | Meaning |
|---|---|---|
| 1 | offset | Byte offset of the block in the file. |
| 2 | compressed length | Bytes the block occupies. Planted blocks ran from 37 to 3,983. |
| 3 | sequences | LZ4 sequences in the block. |
| 4 | final literal run | Length of the block's last literal run. Every planted block's was 5 or more. |
| 5 | overlap | 1 when another decode was given these bytes; 0 for the block that claimed them. |
| 6 | chained | 1 when some other decode ends, with zero padding, exactly where this one starts. |
| 7 | SHA-256 | Hash of the 4096-byte decoded page. |
| 8 | pad_zero | 1 when the bytes from the block's end to the next candidate start (the next 16-byte boundary, with the default granule and phase) are all zero. |
| 9 | succ | 1 when some decode starts exactly where this one's zero padding ends. |
| 10 | strict | 1 when the block has all three properties every planted block had: a final literal run of 5 or more, a compressed length below 4096, and zero padding. |

**Overlaps.** A decoder that enters a real LZ4 stream a few bytes late can fall into step with it and run to its end, so one real block can produce more than one decode. `pfcarve` settles each overlap by support, not by which came first: a strict decode beats one that is not, then more links (chained plus succ) beat fewer, then the earlier start wins. The losers are still printed, with overlap set to 1. For most purposes, work with the rows where overlap is 0.

**Chained and succ.** Store blocks in the study were mostly packed one after another: the next block started where the last one ended, rounded up to 16. A block that is chained to its neighbor on one side or both is more likely to be part of a run of real store blocks than an isolated decode, but this is a support signal, not a test.

**Strict is not a filter.** Every planted page came out with strict set to 1, but thousands of rows that were not planted pages had padding that is not zero, which is what a store that reuses freed space would leave behind a shorter block. Dropping every row with strict 0 may throw away real pages. Whether those rows are real is not known.

### Common tasks

Find a page whose hash you already know:

```bash
awk -F'\t' -v h=SHA256_OF_THE_PAGE '$7 == h' carved.tsv
```

Pull out the page for a given row (row N, counting from 1, of `carved.tsv`):

```bash
dd if=pages.bin of=page.bin bs=4096 skip=$((N - 1)) count=1
```

Search every decoded page for text, in ASCII and in UTF-16LE:

```bash
strings -n 8 pages.bin
strings -n 8 -e l pages.bin
```

Run a control on the same pagefile, off the 16-byte unit, to see how many decodes you get where no store block can start:

```bash
./pfcarve --phase 8 pagefile.bin > control-8.tsv
```

Remember to search the pagefile itself as well: pages the store kept plain are not in `carved.tsv`.

## What a decoded block does and does not prove

- For a page whose content you already know, a matching SHA-256 of the 4096 decoded bytes is proof that the page is in the pagefile.
- For every other row, a successful decode is a structural fact and nothing more. In the main test run, about nine of every ten non-overlapping rows were not pages the study had planted: they were Windows' own pages or false decodes, and nothing in the study can tell which. Precision on those rows is not measured.
- Data that is not a store block can decode. An array of the 4-byte value `10 41 01 00` decodes at every 16-byte offset to a page of 4096 `A` bytes (strict refuses it). A Windows page holding seventeen `FF` bytes and then `01` reads as one LZ4 token for 4096 literals, so the next 4096 bytes come out as a page (strict refuses that too, on length). The head of one block followed by the tail of another can decode to a page that never existed; strict does not catch that.
- One-byte pages (all zeros, for example) turned up in every run of the study, and Windows holds such pages of its own. Finding one proves nothing about where it came from.
- A block whose next store page is somewhere else in the pagefile, cut at a 4 KiB boundary, usually fails to decode and is not reported. In the study that was 0 to 0.1 percent of located blocks. The rate depends on the workload and on how fragmented the store is, and a store in long use was not tested, so do not carry that figure to another pagefile.
- Everything was measured on one Windows 11 build (25H2, 26200.6584) on one virtual machine. Other builds may differ.

To see the tool on someone else's data first, [pfcarve on public disk images](public-images.md) lists published images it was run on, with the results and how to repeat them.

If a result matters, test it: plant content you know on a machine like the one you are examining, and see whether `pfcarve` finds it there. The [analysis document](chosen-text-analysis.md) describes how the study did that.

## Files in this repository

| File | What it is |
|---|---|
| `pfcarve.c` | The carver. |
| `lz4raw.py` | A slow reference LZ4 block decoder with the same rules as the carver, plus the small encoder the tests use. A library, with no command line of its own. |
| `ct_pages.py` | Builds the planted pages and their manifest for a chosen-text run. |
| `ct.ps1` | The guest side of a run: plants the pages, empties its working set, applies memory pressure. |
| `ct_server.py` | Serves the planted pages to the guest. |
| `ct_locate.py` | Finds planted pages in an extracted pagefile and reads the format off them. |
| `ct_score.py` | Scores `pfcarve` output against the manifest. |
| `run_ct.sh`, `pf_extract.sh`, `guest_signin.py` | Lab drivers for the study's virtual machine controller; replace them to repeat the study elsewhere. |
| `demo/` | The [cat-gallery demonstration](cat-demo.md): `cat_kit.py` (gallery and references), `run_cat.sh` (lab driver), `refscan.py` (what of each picture is in a pagefile or stream), `cat-sources.json` (the photos). |
| `tests/` | The test suite. |
