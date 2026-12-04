/* pfcarve - carve memory-compression-store pages out of a Windows 11 pagefile.
 * 2026-12-04. Build: gcc -O2 -Wall -Wextra -o pfcarve lab/mcstore/pfcarve.c
 *
 * The store keeps each compressed 4 KiB page as one raw LZ4 block with no header, no length and no
 * end marker (measured on planted pages; see lab/mcstore/README.md). This program knows nothing
 * about any planted content. At every candidate offset it tries a strict decode that must produce
 * exactly 4096 bytes, and prints one line per block that decodes:
 *
 *   offset  compressed_length  sequences  last_literals  overlap  chained  sha256_of_page
 *
 *   overlap  1 when the block starts inside the previous non-overlapping block (a second decode
 *            of bytes already claimed); 0 for the first claimant of its bytes
 *   chained  1 when the block starts exactly where the previous non-overlapping block ended,
 *            rounded up to the granule (store blocks sit back to back)
 *
 * A decode that succeeds is a structural fact, not proof the page was ever real: see the false
 * decode controls in the README. A block whose next store page is elsewhere in the pagefile
 * (cut at a 4 KiB boundary) fails and is not reported. The bytes examined are always printed.
 */
#define _FILE_OFFSET_BITS 64
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#define VERSION "0.1.0"
#define PAGE 4096

/* ---- SHA-256 (FIPS 180-4), small and plain ---- */
static const uint32_t K[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be,
    0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa,
    0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85,
    0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3,
    0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f,
    0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};
#define ROR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))
static void sha256_block(uint32_t h[8], const uint8_t *p) {
    uint32_t w[64], a, b, c, d, e, f, g, hh, t1, t2;
    for (int i = 0; i < 16; i++) w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = ROR(w[i - 15], 7) ^ ROR(w[i - 15], 18) ^ (w[i - 15] >> 3), s1 = ROR(w[i - 2], 17) ^ ROR(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    a = h[0]; b = h[1]; c = h[2]; d = h[3]; e = h[4]; f = h[5]; g = h[6]; hh = h[7];
    for (int i = 0; i < 64; i++) {
        t1 = hh + (ROR(e, 6) ^ ROR(e, 11) ^ ROR(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i];
        t2 = (ROR(a, 2) ^ ROR(a, 13) ^ ROR(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
        hh = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
    }
    h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
}
static void sha256_page(const uint8_t *page, char hex[65]) {
    uint32_t h[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    uint8_t last[64] = {0x80};
    for (int i = 0; i < PAGE; i += 64) sha256_block(h, page + i);
    uint64_t bits = (uint64_t)PAGE * 8; /* 4096 bytes is a whole number of blocks: padding is one more block */
    for (int i = 0; i < 8; i++) last[63 - i] = (uint8_t)(bits >> (8 * i));
    sha256_block(h, last);
    for (int i = 0; i < 8; i++) sprintf(hex + 8 * i, "%08x", h[i]);
}

/* ---- strict raw LZ4 block decode to exactly one page ----
 * Returns 1 and sets *consumed, *seqs, *lastlit on success, 0 otherwise. Refuses: a match offset of
 * zero or one that reaches before the block start, any run that passes the page, input running out,
 * and (strict_end) a block that ends with a match. Same rules as lz4raw.py. */
static int decode_page(const uint8_t *in, size_t avail, uint8_t *out, int strict_end, size_t *consumed, int *seqs, int *lastlit) {
    size_t p = 0, o = 0;
    int n = 0;
    for (;;) {
        if (p >= avail) return 0;
        unsigned token = in[p++];
        size_t lit = token >> 4;
        if (lit == 15) {
            unsigned b;
            do {
                if (p >= avail) return 0;
                b = in[p++];
                lit += b;
                if (lit > PAGE) return 0;
            } while (b == 255);
        }
        if (o + lit > PAGE || p + lit > avail) return 0;
        memcpy(out + o, in + p, lit);
        o += lit; p += lit; n++;
        if (o == PAGE) { *consumed = p; *seqs = n; *lastlit = (int)lit; return 1; }
        if (p + 2 > avail) return 0;
        size_t off = in[p] | (size_t)in[p + 1] << 8;
        p += 2;
        if (off == 0 || off > o) return 0;
        size_t mlen = token & 15;
        if (mlen == 15) {
            unsigned b;
            do {
                if (p >= avail) return 0;
                b = in[p++];
                mlen += b;
                if (mlen > PAGE) return 0;
            } while (b == 255);
        }
        mlen += 4;
        if (o + mlen > PAGE) return 0;
        if (o + mlen == PAGE && strict_end) return 0;
        for (size_t i = 0; i < mlen; i++) out[o + i] = out[o - off + i]; /* byte by byte: the copy may overlap itself */
        o += mlen;
        if (o == PAGE) { *consumed = p; *seqs = n; *lastlit = 0; return 1; }
    }
}

static void usage(void) {
    puts("pfcarve - carve memory-compression-store pages (raw LZ4 blocks) out of a Windows 11 pagefile\n"
         "\n"
         "USAGE:\n"
         "    pfcarve [OPTIONS] PAGEFILE > index.tsv\n"
         "\n"
         "OPTIONS:\n"
         "    -g, --granule N     try block starts at multiples of N bytes (default 16; 1 tries every byte)\n"
         "    -p, --phase P       try offsets that are P modulo the granule (default 0; other values are\n"
         "                        the off-granule control: no store block starts there)\n"
         "    -s, --start BYTES   first offset examined (default 0)\n"
         "    -e, --end BYTES     stop before this offset (default: end of file)\n"
         "    -o, --pages FILE    also write every decoded page (4096 bytes each, in index order)\n"
         "    -m, --min-clen N    ignore blocks shorter than N compressed bytes (default 1)\n"
         "        --loose-end     accept a block that ends with a match (default: refuse)\n"
         "    -h, --help          Show this help message\n"
         "    -v, --version       Show version number\n"
         "\n"
         "EXAMPLES:\n"
         "    pfcarve pagefile.bin > carved.tsv\n"
         "    pfcarve --phase 8 pagefile.bin > control.tsv\n"
         "\n"
         "DESCRIPTION:\n"
         "    Tries a strict LZ4 block decode at every candidate offset and prints, for each block that\n"
         "    yields exactly 4096 bytes: offset, compressed length, sequences, final literal run,\n"
         "    overlap flag, chained flag and the SHA-256 of the page. It uses no store metadata and no\n"
         "    knowledge of the content. A block that decodes is not proof of a real page.\n"
         "    A summary with the bytes examined goes to standard error, also when nothing is found.\n"
         "\n"
         "EXIT CODES: 0 done, 1 read or write error, 2 usage, 4 file not found");
}

static int parse_u64(const char *s, uint64_t *v) {
    char *end;
    errno = 0;
    if (!s || !*s || *s == '-') return 0;
    unsigned long long x = strtoull(s, &end, 0);
    if (errno || *end) return 0;
    *v = x;
    return 1;
}

int main(int argc, char **argv) {
    uint64_t granule = 16, phase = 0, start = 0, end = 0, min_clen = 1;
    int strict_end = 1, have_end = 0;
    const char *path = NULL, *pages_path = NULL;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        uint64_t *dst = NULL;
        if (!strcmp(a, "-h") || !strcmp(a, "--help")) { usage(); return 0; }
        if (!strcmp(a, "-v") || !strcmp(a, "--version")) { puts(VERSION); return 0; }
        if (!strcmp(a, "--loose-end")) { strict_end = 0; continue; }
        if (!strcmp(a, "-g") || !strcmp(a, "--granule")) dst = &granule;
        else if (!strcmp(a, "-p") || !strcmp(a, "--phase")) dst = &phase;
        else if (!strcmp(a, "-s") || !strcmp(a, "--start")) dst = &start;
        else if (!strcmp(a, "-e") || !strcmp(a, "--end")) { dst = &end; have_end = 1; }
        else if (!strcmp(a, "-m") || !strcmp(a, "--min-clen")) dst = &min_clen;
        else if (!strcmp(a, "-o") || !strcmp(a, "--pages")) {
            if (++i >= argc) { fprintf(stderr, "pfcarve: %s needs a file name\n", a); return 2; }
            pages_path = argv[i];
            continue;
        } else if (a[0] == '-' && a[1]) { fprintf(stderr, "pfcarve: unknown option %s (see --help)\n", a); return 2; }
        else if (path) { fprintf(stderr, "pfcarve: one pagefile at a time\n"); return 2; }
        else { path = a; continue; }
        if (++i >= argc || !parse_u64(argv[i], dst)) { fprintf(stderr, "pfcarve: %s needs a number\n", a); return 2; }
    }
    if (!path) { fprintf(stderr, "pfcarve: no pagefile given (see --help)\n"); return 2; }
    if (granule == 0 || granule > PAGE || phase >= granule) { fprintf(stderr, "pfcarve: granule is 1 to 4096 and phase is below it\n"); return 2; }
    int fd = open(path, O_RDONLY);
    if (fd < 0) { fprintf(stderr, "pfcarve: cannot open %s: %s\n", path, strerror(errno)); return errno == ENOENT ? 4 : 1; }
    struct stat st;
    if (fstat(fd, &st) || st.st_size <= 0) { fprintf(stderr, "pfcarve: %s is empty or unreadable\n", path); return 1; }
    uint64_t size = (uint64_t)st.st_size;
    if (!have_end || end > size) end = size;
    if (start >= end) { fprintf(stderr, "pfcarve: nothing between --start %llu and --end %llu\n", (unsigned long long)start, (unsigned long long)end); return 2; }
    const uint8_t *buf = mmap(NULL, size, PROT_READ, MAP_PRIVATE, fd, 0);
    if (buf == MAP_FAILED) { fprintf(stderr, "pfcarve: mmap failed: %s\n", strerror(errno)); return 1; }
    madvise((void *)buf, size, MADV_SEQUENTIAL);
    FILE *pages = NULL;
    if (pages_path && !(pages = fopen(pages_path, "wb"))) { fprintf(stderr, "pfcarve: cannot write %s: %s\n", pages_path, strerror(errno)); return 1; }

    uint8_t out[PAGE];
    char hex[65];
    uint64_t tried = 0, primary = 0, overlapping = 0, chained_n = 0, cover_end = 0, expect_next = UINT64_MAX;
    uint64_t first = start + ((phase + granule - start % granule) % granule);
    for (uint64_t off = first; off < end; off += granule) {
        size_t consumed;
        int seqs, lastlit;
        tried++;
        size_t avail = (size - off) < (uint64_t)(PAGE + 64) ? (size_t)(size - off) : (size_t)(PAGE + 64);
        if (!decode_page(buf + off, avail, out, strict_end, &consumed, &seqs, &lastlit)) continue;
        if (consumed < min_clen) continue;
        int overlap = off < cover_end, chained = 0;
        if (!overlap) {
            chained = off == expect_next;
            cover_end = off + consumed;
            expect_next = (cover_end + granule - 1) / granule * granule + phase;
            primary++;
            chained_n += (uint64_t)chained;
        } else overlapping++;
        sha256_page(out, hex);
        printf("%llu\t%zu\t%d\t%d\t%d\t%d\t%s\n", (unsigned long long)off, consumed, seqs, lastlit, overlap, chained, hex);
        if (pages && fwrite(out, 1, PAGE, pages) != PAGE) { fprintf(stderr, "pfcarve: write failed on %s\n", pages_path); return 1; }
    }
    if (pages && fclose(pages)) { fprintf(stderr, "pfcarve: write failed on %s\n", pages_path); return 1; }
    if (fflush(stdout)) { fprintf(stderr, "pfcarve: write failed on standard output\n"); return 1; }
    fprintf(stderr,
            "pfcarve %s: %s bytes %llu to %llu examined (%llu bytes), granule %llu phase %llu, %s end rule; "
            "%llu offsets tried, %llu blocks decoded (%llu chained to the block before), %llu more overlapping decodes\n",
            VERSION, path, (unsigned long long)start, (unsigned long long)end, (unsigned long long)(end - start), (unsigned long long)granule,
            (unsigned long long)phase, strict_end ? "strict" : "loose", (unsigned long long)tried, (unsigned long long)primary,
            (unsigned long long)chained_n, (unsigned long long)overlapping);
    return 0;
}
