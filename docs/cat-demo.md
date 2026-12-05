# The cat-gallery demonstration

The chosen-text study planted pages with a program built for the purpose. This demonstration asks a plainer question: if someone looks at pictures in a private browser window and the machine then runs short of memory, what of those pictures can be found in `pagefile.sys` afterward, and does `pfcarve --expand` change the answer?

It is a demonstration, not a measurement of how often anything happens. There were two runs, and they differed in more than one way, so they show what can happen, not why. Every number comes from one of them, and the limits at the end apply to all of it.

## What was done

**The pictures.** Twenty photographs of cats from Wikimedia Commons, all released under CC0, listed with their source pages and SHA-256 in [`demo/cat-sources.json`](../demo/cat-sources.json). `demo/cat_kit.py` turned them into:

- 8 served as the JPEG files downloaded (`cat-01.jpg` to `cat-08.jpg`),
- 8 served as PNG files, re-encoded losslessly from the decoded pixels (`cat-09.png` to `cat-16.png`),
- 4 never served at all (`decoy-17` to `decoy-20`): the control. Anything of theirs that turns up is a false hit of the method.

The gallery page shows the 16 served pictures at their natural size, with a caption under each that holds a unique token (`WHISKER7Q4-CAT-NN` and the photo's title), and is scripted to scroll slowly to the bottom and back so that every picture is drawn. With the page title and one line of page text, that makes 18 canary strings: 16 captions, the title and the page line.

**The machine.** A Windows 11 25H2 virtual machine (build 26200.6584, 8 GiB of memory, memory compression on, a 1,920 MiB pagefile), the same build as the chosen-text study, reverted to a clean snapshot before each run. `demo/run_cat.sh` then:

1. installed Chrome 158 from Google's enterprise MSI, inside the run's own disk overlay;
2. opened the gallery in a Chrome Incognito window (`chrome.exe --incognito`), served from the host over the lab network;
3. left it on screen for two minutes;
4. in the second run only, minimized every window (the Incognito window stayed open) and waited a minute;
5. ran a program that fills memory with incompressible data until less than 150 MB is available, holds it there, and then frees it (`ct.ps1 hog`);
6. once that program had freed its memory, captured memory and then the disk (the *pressure* point), shut Windows down cleanly and captured the disk again (*post-shutdown*).

The two runs differed in three ways, not one:

| | CATA01 | CATB02 |
|---|---|---|
| Incognito window | open on screen | minimized |
| Pressure held for | 3 minutes | 10 minutes |
| Pressure program filled | 93 blocks of 64 MiB in 3.4 s | 85 blocks of 64 MiB in 46.5 s |
| Lowest memory available | 105 MB | 139 MB |
| Most of the pagefile in use | 621 MB | 796 MB |

`pagefile.sys` was copied out of each disk capture with The Sleuth Kit (`pf_extract.sh`). In both runs the post-shutdown copy had the same SHA-256 as the pressure-point copy, as in the chosen-text study, so the pagefile results hold for both points.

![The gallery open in a Chrome Incognito window in the lab virtual machine, taken by the run driver two minutes after it opened](img/incognito-gallery.jpg)

*The gallery in the Incognito window, as the run driver's screenshot caught it. Photo: "A curious kitten (Pixabay)", Wikimedia Commons, CC0.*

**The search.** `demo/refscan.py` cuts each picture into 32-byte fragments, three ways: the file as served (a fragment every 512 bytes), and its decoded pixels in BGRA and in RGBA byte order (every 2048 bytes; Chrome on Windows normally keeps a decoded picture as BGRA). A fragment is used only if it holds at least 12 distinct byte values and occurs in no other picture. It counts as found if those 32 bytes occur anywhere in what is searched. The same search ran over the pagefile, over the stream `pfcarve --expand` made from it (where pfcarve's map places every hit either in a decoded page or in bytes passed through), and over the memory image. The canary strings were counted in ASCII and UTF-16LE. Finally `foremost` carved JPEG and PNG files out of the pagefile and out of the expanded stream, and the carved pictures were looked at.

## Results

### CATA01, window open: nothing in the pagefile

The pagefile held **no trace of the cats**. `pfcarve` decoded 84,162 blocks with overlap 0 in it, and `--expand` turned it into a 2,247,225,342-byte stream. Not one fragment of any served picture, in any form, and not one canary string was found, in the pagefile or in the stream. The decoys scored 0 too.

The memory image, taken shortly after the pressure program freed its memory, still held the pictures:

| Fragments of | Fragments | In the pagefile | In the memory image |
|---|---:|---:|---:|
| The 8 JPEG files as served | 4,113 | 0 | 4,113 |
| The 8 PNG files as served | 24,502 | 0 | 24,501 |
| Pixels of the JPEG pictures, BGRA | 14,512 | 0 | 6,049 (all of cats 1 to 3, most of cat 4) |
| Pixels of the JPEG pictures, RGBA | 14,512 | 0 | 0 |
| Pixels of the PNG pictures, BGRA | 13,260 | 0 | 1 |
| Pixels of the PNG pictures, RGBA | 13,260 | 0 | 0 |
| The 4 decoys (file, BGRA, RGBA) | 21,330 | 0 | 1 |
| Canary strings | 18 | 0 | 18 |

Fragments covering every served file, all but one fragment of them, were in memory, and so were the decoded pixels of four of the JPEG pictures, in BGRA order and never in RGBA. The one PNG pixel fragment, from `cat-15`, is alone among 13,260 and is probably a false hit. What happened to the browser's memory while the pressure was on was not observed; at capture, the pictures were in memory and not in the pagefile. A pagefile with nothing in it is not evidence that nothing was viewed.

### CATB02, window minimized: the cats in the pagefile

`pfcarve` decoded 141,206 blocks with overlap 0 and the expanded stream came to 2,424,412,115 bytes. This time **fragments covering every served picture file were in the pagefile**:

| Fragments of | Fragments | In the pagefile | In the expanded stream | of which in decoded pages | In the memory image |
|---|---:|---:|---:|---:|---:|
| The 8 JPEG files as served | 4,113 | 4,113 | 4,113 | 39 | 4,113 |
| The 8 PNG files as served | 24,502 | 24,501 | 24,502 | 70 | 24,502 |
| Pixels of the JPEG pictures, BGRA | 14,512 | 251 | 642 | 642 | 646 |
| Pixels of the JPEG pictures, RGBA | 14,512 | 0 | 0 | 0 | 0 |
| Pixels of the PNG pictures, BGRA | 13,260 | 0 | 0 | 0 | 0 |
| Pixels of the PNG pictures, RGBA | 13,260 | 0 | 0 | 0 | 0 |
| The 4 decoys (file, BGRA, RGBA) | 21,330 | 0 | 1 | 1 | 1 |
| Canary strings | 18 | 2 | 12 | | 18 |

What it shows:

- **The picture files were almost entirely in plain bytes.** All but one of their fragments were readable in the pagefile without `pfcarve`; 109 were also found inside decoded pages, and one (from `cat-10`) only there. That fits the store keeping already-compressed JPEG and PNG data uncompressed, but which pages went through the store was not measured. Each file was scattered: `refscan`'s placements count ran from 10 to 59 per picture, and some fragments occurred up to three times.
- **The decoded pixels were mostly inside compressed blocks.** All 642 pixel fragments found in the expanded stream lay in decoded pages. Without `--expand`, 251 of them were still readable in the raw pagefile, presumably where they survived as LZ4 literal runs. All 642 are from one picture, `cat-01`, as were the 646 in the memory image. Which process held those pixels is not known.
- **So were most of the canary hits.** The raw pagefile held 2 of the 18 canary strings; the expanded stream held 12 (the captions of cats 6 to 16 and the title, each once and in ASCII; the page line was not found). Since the expansion adds only decoded pages, the other 10 came out of compressed blocks.
- **`foremost` carved no cat** from either input. Every file was in many pieces, which defeats a carver that reads a file's bytes in order, but why it produced no partial carve from any cat's header was not examined.

The one decoy hit in this run is the 32 bytes at offset 512 of `decoy-20.jpg`, inside decoded pages. They are data of the standard sRGB color profile embedded in that file (an "XYZ" tag), which many files and programs carry. It is shared structure, not a cat. Across both runs the decoys scored 1 of 21,330 fragments in the pagefile or the stream, and 1 in each memory image.

### What `--expand` gave the other tools

| | CATA01 pagefile | CATA01 expanded | CATB02 pagefile | CATB02 expanded |
|---|---:|---:|---:|---:|
| `Google Chrome`, ASCII / UTF-16LE | 0 / 0 | 2 / 8 | not counted | not counted |
| `chrome.exe`, ASCII / UTF-16LE | 2 / 0 | 3 / 9 | not counted | not counted |
| Pictures carved by `foremost` | 2 | 7 | 2 | 5 |
| Canary strings found | 0 | 0 | 2 | 12 |

The strings in the first two rows were counted with a plain byte search of each file. None of the pictures `foremost` carved shows a cat; all were looked at. They are Windows' own: news photographs that appear to be thumbnails from the news feed on the taskbar, a wallpaper image, a news-site logo, application icons, the default account picture and an emoji. In CATB02 the same news photograph was carved from the same pagefile offset out of both inputs: from the pagefile it is corrupt partway down, and from the expanded stream it decodes without error.

## The compiled tool on Ubuntu

`pfcarve` 0.3.0 was built with `gcc` 13.3.0 on Ubuntu 24.04.5 LTS, with `-O2 -Wall -Wextra -Werror`, on two machines, and run on both pressure-point pagefiles:

- A full `--expand` run over each 2,013,265,920-byte pagefile, writing the 2.2 to 2.4 GB stream, took 14 and 53 seconds, at the lowest CPU priority on a shared host; the difference was not investigated. Peak resident size was about 2.0 GB, roughly the size of the mapped pagefile.
- A build with AddressSanitizer and UndefinedBehaviorSanitizer ran both pagefiles in the default mode and with `--expand`. Every run exited 0 with no sanitizer report and wrote an index and a stream byte for byte identical to the ordinary build's. An earlier sanitizer run, of a draft of 0.3.0 that reported the same version, found two allocations not freed at exit; the release frees them (and one more buffer). The first run's figures above were produced by that draft; its stream and index are byte for byte identical to the release's, which was rerun on the same pagefile.
- Every row was decoded again with the LZ4 project's own library (`liblz4` 1.9.4, through the Python `lz4` package), and the SHA-256 of what it produced was compared with `pfcarve`'s. It agreed on every row with the strict flag set: 80,837 rows in the first pagefile and 121,079 in the second, counting overlap losers. It did not produce a matching page for 24 rows in the first pagefile and 37 in the second. None of those 61 has the strict flag, all end with a literal run of 6 bytes or fewer, and 60 are overlap losers; the one with overlap 0 ends with a 2-byte literal run, which liblz4 rejects. The LZ4 format requires a block's last 5 bytes to be literals and its last match to start at least 12 bytes before the end, and `pfcarve` checks neither (it only refuses a block that ends with a match).
- In both expanded streams, the map has exactly as many `page` stretches as the index has rows with overlap 0.

## Limits

- One run of each kind, on one virtual machine, one Windows build and one Chrome version, and the two runs differed in window state, pressure time and how fast memory filled. Nothing here says which of those mattered, how often a picture reaches the pagefile, or how long it stays there.
- The pressure was artificial: a program that fills memory with incompressible data. A real machine runs short of memory in other ways.
- The memory images were taken after the pressure was released, not during it.
- A found fragment proves those 32 bytes are there. It does not say which process held them, when, or which copy is which. Coverage of a file's fragments is not the same as having the file: no file was reassembled from the pagefile here.
- The pixel references are the pixels as decoded by Pillow. For a PNG picture that is exact; for a JPEG picture a browser's decoder can differ, so a picture's pixels can be in memory and still score low. Apart from the one probable false hit, the PNG pixels were found nowhere, in memory either: Chrome may have dropped those decoded copies, or held them in a form this search does not look for.
- The decoys measure false hits of the fragment method on these files only.
- The gallery was served over plain HTTP from the lab host, not fetched from the internet.

## The pagefile

The pressure-point `pagefile.sys` of CATB02 is attached to the [v0.3.0 release](https://github.com/LucidTruthTechnologies/win-pagefile-carve/releases/tag/v0.3.0) as `CATB02-pagefile.zip` (782,218,137 bytes, SHA-256 `19605ab06bdaa0f1fbfca4b36e5987112bb1b29768368ead4f8acc9f49e0a413`). The file inside is 2,013,265,920 bytes, SHA-256 `e0f8119436eee6a28505d59d79a344ecd9c218913fd5b3abafa63485f163da49`, the same as both points of that run. Run `pfcarve` and `refscan.py` on it and the CATB02 numbers above should come back.

## Repeating it

The photos are the 1024-pixel renderings Wikimedia Commons served on 2026-12-05: the `thumb` URL of each entry in `demo/cat-sources.json`. Commons can re-render them, so check each against its SHA-256 (`cat_kit.py` refuses a file that does not match).

```bash
# fetch each entry's thumb URL as photos/src-NN.jpg, and copy demo/cat-sources.json to photos/sources.json
python3 demo/cat_kit.py --src photos --out catkit
cp googlechromestandaloneenterprise64.msi catkit/kit/chrome.msi
demo/run_cat.sh CATB02 catkit/kit --minimize --hold=600     # lab driver; replace it to repeat this elsewhere
./pfcarve --expand expanded.bin --map expanded.map --index carved.tsv pressure-pagefile.bin
python3 demo/refscan.py --manifest catkit/manifest.json --kitdir catkit/kit --refs catkit/refs pressure-pagefile.bin
python3 demo/refscan.py --manifest catkit/manifest.json --kitdir catkit/kit --refs catkit/refs --map expanded.map expanded.bin
```
