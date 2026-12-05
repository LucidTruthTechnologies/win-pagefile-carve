# pfcarve on public disk images

The study measured one build on one virtual machine. These are the first runs of `pfcarve` on images other people made and published, so that anyone can repeat them. Each image was downloaded, checked against its published MD5, and its `pagefile.sys` and `SOFTWARE` hive copied out; the Windows build below is read from that hive.

| Image | Windows build | pagefile.sys | Result |
|---|---|---|---|
| [The TechHive Scenario](#the-techhive-scenario-arsenal-recon-2026), Arsenal Recon, 2026 | 11 25H2, 26200.7623, ARM64 | 2,029,838,336 bytes | Works: 1,105,988 blocks decoded on the 16-byte grid, 666 off it |
| [Magnet Virtual Summit 2023 CTF](#magnet-virtual-summit-2023-ctf), Windows 11 | 11 22H2, 22621.963, x64 | 25,703,333,888 bytes | Nothing to carve: 43 decodes on the grid, 40 off it |
| Magnet Virtual Summit 2025 CTF, Windows 11 (`userbss.ad1`) | 26100, as listed by the catalog | not examined | The download host refused an automated download |

The Windows registry on these machines names the product "Windows 10" (as it did in the study's own virtual machine); the build number is what identifies Windows 11.

## The TechHive Scenario (Arsenal Recon, 2026)

A forensic scenario built on a Windows-on-ARM laptop, published by Arsenal Recon as one zip (`TheTechHiveScenario.zip`, 88,662,599,713 bytes, MD5 `4d1c51022ef3bcce0ed771f450d07a99`, which matched) on Google Drive: <https://drive.google.com/file/d/195cj9Rlct60Pa60t6fVzjdqFyBVWSMM5/view>. Inside are an E01 of the laptop's disk (`Chad_LT.E01`) and the BitLocker recovery key for its Windows volume.

The volume was opened with the provided key using libbde's Python bindings (`pybde`), with `pyewf` reading the E01 and `pytsk3` the NTFS file system inside, so no root access or mounting was needed. `pagefile.sys` came out at 2,029,838,336 bytes, SHA-256 `3a198945a2f045cf3dc51d3095b46c7ebb1579cc3874212c8248cb4889e8ae53`.

| | Result |
|---|---|
| Blocks decoded with overlap 0 (16-byte grid) | 1,105,988 |
| of which chained to the block before | 729,859 |
| of which with all three store properties (strict) | 746,639 |
| Decodes off the grid (`--phase 8`), the control | 666 |
| Strict rows that `liblz4` 1.9.4 decodes to the same SHA-256 | 746,675 of 746,675 (all strict rows, overlap losers included) |
| Rows `liblz4` refused | 303, none of them strict |
| `--expand` stream | 4,975,680,990 bytes: 445,554,142 bytes passed through plus 1,105,988 decoded pages |

The control is the point of the table: on the 16-byte grid the decoder finds about 1,660 times as many blocks as half a grid step away, and two thirds of them are chained to the block before. That is what a pagefile full of packed store blocks looks like, here on ARM64 and a later build than the study's. It is structural evidence only. Nothing was planted on this machine, so how many of these blocks are real store pages, and how many are false decodes, is not measured.

What the expansion makes readable, counted with a plain byte search of each file:

| String | In the pagefile, ASCII / UTF-16LE | In the expanded stream, ASCII / UTF-16LE |
|---|---:|---:|
| `https://` | 15,064 / 4,023 | 74,596 / 24,745 |
| `Microsoft` | 18,826 / 19,094 | 116,312 / 245,688 |
| `.exe` | 33,484 / 11,396 | 128,136 / 83,085 |

## Magnet Virtual Summit 2023 CTF

The Windows 11 image from Magnet Forensics' 2023 Virtual Summit CTF, `PC-MUS-001.E01` (52,629,766,482 bytes, MD5 `8cf0c007391f4a72ddc12a570a115b46`, which matched), from <https://storage.googleapis.com/mvs-2023/PC-MUS-001.E01>. Its `pagefile.sys` is 25,703,333,888 bytes, SHA-256 `979cb29e80fe9b6f10d9a038a4d1242bd48ab53f64f409224351666920d883ed`.

`pfcarve` decoded 43 blocks on the 16-byte grid and 40 off it, with none chained and none strict on the grid. As many decodes off the grid as on it means there is no layer of packed LZ4 blocks here. The build is 22621 (Windows 11 22H2), older than 26100, and this result is consistent with earlier builds not writing the store as LZ4, as the user guide warns. It is a useful negative example: a pagefile `pfcarve` has nothing to say about, and the control shows it.

## Repeating these

```bash
# E01 with an unencrypted Windows volume
mmls image.E01                                      # Windows partition start sector
fls -o START image.E01 | grep -i pagefile.sys
icat -o START image.E01 INODE > pagefile.sys
./pfcarve --expand expanded.bin --map expanded.map --index carved.tsv pagefile.sys
./pfcarve --phase 8 pagefile.sys > control-8.tsv    # the off-grid control
```

For the BitLocker volume, `pyewf`, `pybde` and `pytsk3` (`pip install libewf-python libbde-python pytsk3`) open the E01, unlock the partition whose boot sector reads `-FVE-FS-` with `pybde.volume.set_recovery_password()`, and read `/pagefile.sys` from the file system inside. Tools that mount BitLocker volumes (`dislocker`, `bdemount`) do the same with root access.
