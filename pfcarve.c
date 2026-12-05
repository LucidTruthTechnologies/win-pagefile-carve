/* pfcarve - carve memory-compression-store pages out of a Windows 11 pagefile.
 * Copyright (c) 2026 Lucid Truth Technologies. MIT License (see LICENSE).
 * Build: gcc -O2 -Wall -Wextra -o pfcarve pfcarve.c
 *
 * The store keeps each compressed 4 KiB page as one raw LZ4 block with no header, no length and no
 * end marker (measured on planted pages; see README.md). This program knows nothing
 * about any planted content. At every candidate offset it tries a strict decode that must produce
 * exactly 4096 bytes, and prints one line per block that decodes:
 *
 *   offset  compressed_length  sequences  last_literals  overlap  chained  sha256_of_page
 *           pad_zero  succ  strict
 *
 *   overlap   1 when another decode was given these bytes (see below); 0 for the claimant
 *   chained   1 when some decode ends, with zero padding, exactly where this one starts
 *   pad_zero  1 when the bytes from the block's end to the next granule start are all zero
 *   succ      1 when some decode starts exactly where this one's zero padding ends
 *   strict    1 when the block has the three properties every planted block had: a final literal
 *             run of 5 or more, a compressed length below 4096, and zero padding
 *
 * Overlapping decodes are settled by support, not by position: strict beats not strict, then more
 * links (chained + succ) beat fewer, then the earlier start. 0.1.0 gave bytes to the first decode
 * that reached them, so a stray decode in front of real blocks could mark them as overlaps.
 *
 * A decode that succeeds is a structural fact, not proof the page was ever real. Data that is not a
 * store block can decode: an array of the 4-byte value 10 41 01 00 does, and so does the head of
 * one block followed by the tail of another where a store page's successor in the file is a
 * different store page. The strict flag removes the first kind and not the second. A block whose
 * next store page is elsewhere in the pagefile (cut at a 4 KiB boundary) usually fails and is not
 * reported. The bytes examined are always printed.
 *
 * 0.2.0 (2026-12-04): support-based overlap rule, pad_zero/succ/strict columns, chained no longer
 * depends on output order, the next-start arithmetic is right for a nonzero phase, --end bounds
 * the bytes read.
 * 0.2.1 (2026-12-05): help text only; carving is unchanged from 0.2.0.
 * 0.3.0 (2026-12-05): pass-through output. --expand writes the examined bytes in order with each
 * non-overlapping decoded block replaced, in place, by its 4096 decoded bytes, so that one stream
 * holds the plain bytes and the decompressed pages together for tools that read a whole pagefile.
 * --map records where every stretch of that stream came from; --index moves the index off standard
 * output. Carving and the index are unchanged from 0.2.0.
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

#define VERSION "0.3.0"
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

struct rec {
    uint64_t off, next; /* next: where a block packed right after this one would start */
    uint32_t clen;
    int seqs, lastlit;
    uint8_t pad_zero, strict, pred, succ, taken;
    char hex[65];
};
static struct rec *g_recs;

/* First candidate start at or after `end_of_block`: phase + the distance rounded up to the granule. */
static uint64_t next_start(uint64_t end_of_block, uint64_t granule, uint64_t phase) {
    uint64_t rel = end_of_block >= phase ? end_of_block - phase : 0;
    return phase + (rel + granule - 1) / granule * granule;
}

static int by_support(const void *pa, const void *pb) {
    const struct rec *a = &g_recs[*(const size_t *)pa], *b = &g_recs[*(const size_t *)pb];
    if (a->strict != b->strict) return b->strict - a->strict;
    int la = a->pred + a->succ, lb = b->pred + b->succ;
    if (la != lb) return lb - la;
    return a->off < b->off ? -1 : a->off > b->off;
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
         "    -x, --expand FILE   pass-through: write the examined bytes in order, with every block whose\n"
         "                        overlap is 0 replaced in place by its 4096 decoded bytes; all other\n"
         "                        bytes pass through unchanged ('-' is standard output)\n"
         "        --map FILE      with --expand: one row per stretch of the stream: stream offset,\n"
         "                        pagefile offset, pagefile length, stream length, kind (plain or page)\n"
         "    -i, --index FILE    write the index to FILE instead of standard output (with --expand -\n"
         "                        and no --index, the index is not written)\n"
         "    -m, --min-clen N    ignore blocks shorter than N compressed bytes (default 1)\n"
         "        --loose-end     accept a block that ends with a match (default: refuse)\n"
         "    -h, --help          Show this help message\n"
         "    -v, --version       Show version number\n"
         "\n"
         "EXAMPLES:\n"
         "    pfcarve pagefile.bin > carved.tsv\n"
         "    pfcarve --phase 8 pagefile.bin > control.tsv\n"
         "    pfcarve --expand - --index carved.tsv --map stream.map pagefile.bin | strings -n 8\n"
         "\n"
         "DESCRIPTION:\n"
         "    Tries a strict LZ4 block decode at every candidate offset and prints, for each block that\n"
         "    yields exactly 4096 bytes, ten tab-separated columns: offset, compressed length, sequences,\n"
         "    final literal run, overlap, chained, SHA-256 of the page, pad_zero, succ, strict. A row\n"
         "    with strict 1 has the three properties every planted block had (final literal run of 5 or\n"
         "    more, compressed length below 4096, zero padding to the next granule). It uses no store\n"
         "    metadata and no knowledge of the content.\n"
         "    A block that decodes is not proof of a real page.\n"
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
    const char *path = NULL, *pages_path = NULL, *expand_path = NULL, *map_path = NULL, *index_path = NULL;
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
        else if (!strcmp(a, "-o") || !strcmp(a, "--pages") || !strcmp(a, "-x") || !strcmp(a, "--expand") || !strcmp(a, "--map") ||
                 !strcmp(a, "-i") || !strcmp(a, "--index")) {
            if (++i >= argc || !argv[i][0]) { fprintf(stderr, "pfcarve: %s needs a file name\n", a); return 2; }
            if (a[1] == 'o' || !strcmp(a, "--pages")) pages_path = argv[i];
            else if (a[1] == 'x' || !strcmp(a, "--expand")) expand_path = argv[i];
            else if (!strcmp(a, "--map")) map_path = argv[i];
            else index_path = argv[i];
            continue;
        } else if (a[0] == '-' && a[1]) { fprintf(stderr, "pfcarve: unknown option %s (see --help)\n", a); return 2; }
        else if (path) { fprintf(stderr, "pfcarve: one pagefile at a time\n"); return 2; }
        else { path = a; continue; }
        if (++i >= argc || !parse_u64(argv[i], dst)) { fprintf(stderr, "pfcarve: %s needs a number\n", a); return 2; }
    }
    if (!path) { fprintf(stderr, "pfcarve: no pagefile given (see --help)\n"); return 2; }
    if (granule == 0 || granule > PAGE || phase >= granule) { fprintf(stderr, "pfcarve: granule is 1 to 4096 and phase is below it\n"); return 2; }
    if (map_path && !expand_path) { fprintf(stderr, "pfcarve: --map goes with --expand\n"); return 2; }
    if ((index_path && !strcmp(index_path, "-")) || (pages_path && !strcmp(pages_path, "-")) || (map_path && !strcmp(map_path, "-"))) {
        fprintf(stderr, "pfcarve: only --expand can write to standard output ('-')\n");
        return 2;
    }
    int expand_stdout = expand_path && !strcmp(expand_path, "-");
    /* The index goes to --index, else to standard output unless the stream already uses it. */
    FILE *index = NULL;
    if (index_path) {
        if (!(index = fopen(index_path, "w"))) { fprintf(stderr, "pfcarve: cannot write %s: %s\n", index_path, strerror(errno)); return 1; }
    } else if (!expand_stdout) index = stdout;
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

    /* Pass 1: every candidate offset that decodes. */
    uint8_t out[PAGE];
    struct rec *recs = NULL;
    size_t nrec = 0, cap = 0;
    uint64_t tried = 0;
    uint64_t first = start + ((phase + granule - start % granule) % granule);
    for (uint64_t off = first; off < end; off += granule) {
        size_t consumed;
        int seqs, lastlit;
        tried++;
        uint64_t room = end - off; /* --end bounds the reads too, not only the starts */
        size_t avail = room < (uint64_t)(PAGE + 64) ? (size_t)room : (size_t)(PAGE + 64);
        if (!decode_page(buf + off, avail, out, strict_end, &consumed, &seqs, &lastlit)) continue;
        if (consumed < min_clen) continue;
        if (nrec == cap) {
            cap = cap ? cap * 2 : 1 << 16;
            recs = realloc(recs, cap * sizeof *recs);
            if (!recs) { fprintf(stderr, "pfcarve: out of memory after %zu blocks\n", nrec); return 1; }
        }
        struct rec *r = &recs[nrec++];
        r->off = off; r->clen = (uint32_t)consumed; r->seqs = seqs; r->lastlit = lastlit;
        r->next = next_start(off + consumed, granule, phase);
        /* padding: the bytes from the block's end to the next candidate start, all zero or not */
        r->pad_zero = 1;
        for (uint64_t i = off + consumed; i < r->next && i < size; i++) if (buf[i]) { r->pad_zero = 0; break; }
        r->strict = lastlit >= 5 && consumed < PAGE && r->pad_zero;
        r->pred = r->succ = r->taken = 0;
        sha256_page(out, r->hex);
        if (pages && fwrite(out, 1, PAGE, pages) != PAGE) { fprintf(stderr, "pfcarve: write failed on %s\n", pages_path); return 1; }
    }
    if (pages && fclose(pages)) { fprintf(stderr, "pfcarve: write failed on %s\n", pages_path); return 1; }

    /* Pass 2: links. succ: a decode starts exactly where this one's padding ends. pred: the reverse.
     * recs is in ascending offset order, so a start is found by binary search. */
    for (size_t i = 0; i < nrec; i++) {
        size_t lo = i + 1, hi = nrec;
        while (lo < hi) { size_t mid = lo + (hi - lo) / 2; if (recs[mid].off < recs[i].next) lo = mid + 1; else hi = mid; }
        if (lo < nrec && recs[lo].off == recs[i].next && recs[i].pad_zero) { recs[i].succ = 1; recs[lo].pred = 1; }
    }

    /* Pass 3: overlaps. Bytes go to the best-supported claimant, not the first: a decode that passes
     * the three store properties (final literal run of 5 or more, shorter than a page, zero padding)
     * beats one that does not, then more links beat fewer, then the earlier start. A stray decode in
     * front of real blocks therefore cannot take their bytes merely by starting first. */
    size_t *order = malloc((nrec ? nrec : 1) * sizeof *order);
    uint64_t slots = size / granule + 2;
    uint8_t *claimed = calloc(slots / 8 + 1, 1);
    if (!order || !claimed) { fprintf(stderr, "pfcarve: out of memory\n"); return 1; }
    for (size_t i = 0; i < nrec; i++) order[i] = i;
    g_recs = recs;
    qsort(order, nrec, sizeof *order, by_support);
    uint64_t primary = 0, chained_n = 0, strict_n = 0;
    for (size_t k = 0; k < nrec; k++) {
        struct rec *r = &recs[order[k]];
        uint64_t a = r->off / granule, b = (r->off + r->clen - 1) / granule;
        int free_ = 1;
        for (uint64_t s = a; s <= b; s++) if (claimed[s >> 3] & (1u << (s & 7))) { free_ = 0; break; }
        if (!free_) continue;
        for (uint64_t s = a; s <= b; s++) claimed[s >> 3] |= (uint8_t)(1u << (s & 7));
        r->taken = 1; primary++; chained_n += r->pred; strict_n += r->strict;
    }
    if (index) {
        for (size_t i = 0; i < nrec; i++) {
            struct rec *r = &recs[i];
            fprintf(index, "%llu\t%u\t%d\t%d\t%d\t%d\t%s\t%d\t%d\t%d\n", (unsigned long long)r->off, r->clen, r->seqs, r->lastlit, !r->taken, r->pred,
                    r->hex, r->pad_zero, r->succ, r->strict);
        }
        if (index == stdout ? fflush(stdout) : fclose(index)) { fprintf(stderr, "pfcarve: write failed on the index\n"); return 1; }
    }

    /* Pass 4 (--expand): the examined bytes in order, each claimed block's compressed bytes swapped
     * for its decoded page. Claimed blocks own disjoint granule slots, so their byte ranges are
     * disjoint and ascending in recs order. Overlap losers are never expanded. The padding after a
     * block passes through as plain bytes, so every byte of [start, end) is either copied or is part
     * of exactly one replaced block. */
    uint64_t stream_bytes = 0, expanded = 0;
    if (expand_path) {
        FILE *xs = expand_stdout ? stdout : fopen(expand_path, "wb");
        FILE *map = NULL;
        if (!xs) { fprintf(stderr, "pfcarve: cannot write %s: %s\n", expand_path, strerror(errno)); return 1; }
        if (map_path && !(map = fopen(map_path, "w"))) { fprintf(stderr, "pfcarve: cannot write %s: %s\n", map_path, strerror(errno)); return 1; }
        if (map) fputs("stream_offset\tpagefile_offset\tpagefile_length\tstream_length\tkind\n", map);
        uint64_t cur = start;
        int werr = 0;
#define EMIT_PLAIN(upto)                                                                                                                      \
    do {                                                                                                                                      \
        if ((upto) > cur) {                                                                                                                   \
            uint64_t n_ = (upto) - cur;                                                                                                       \
            if (fwrite(buf + cur, 1, (size_t)n_, xs) != n_) werr = 1;                                                                         \
            if (map) fprintf(map, "%llu\t%llu\t%llu\t%llu\tplain\n", (unsigned long long)stream_bytes, (unsigned long long)cur,              \
                             (unsigned long long)n_, (unsigned long long)n_);                                                                  \
            stream_bytes += n_;                                                                                                               \
            cur = (upto);                                                                                                                     \
        }                                                                                                                                     \
    } while (0)
        for (size_t i = 0; i < nrec && !werr; i++) {
            struct rec *r = &recs[i];
            if (!r->taken) continue;
            size_t consumed;
            int seqs, lastlit;
            uint64_t room = end - r->off;
            size_t avail = room < (uint64_t)(PAGE + 64) ? (size_t)room : (size_t)(PAGE + 64);
            if (r->off < cur || !decode_page(buf + r->off, avail, out, strict_end, &consumed, &seqs, &lastlit) || consumed != r->clen) {
                fprintf(stderr, "pfcarve: internal error re-decoding the block at %llu\n", (unsigned long long)r->off);
                return 1;
            }
            EMIT_PLAIN(r->off);
            if (fwrite(out, 1, PAGE, xs) != PAGE) werr = 1;
            if (map) fprintf(map, "%llu\t%llu\t%u\t%d\tpage\n", (unsigned long long)stream_bytes, (unsigned long long)r->off, r->clen, PAGE);
            stream_bytes += PAGE;
            cur = r->off + r->clen;
            expanded++;
        }
        EMIT_PLAIN(end);
#undef EMIT_PLAIN
        if (map && fclose(map)) werr = 1;
        if (expand_stdout ? fflush(stdout) : fclose(xs)) werr = 1;
        if (werr) { fprintf(stderr, "pfcarve: write failed on the expanded stream or its map\n"); return 1; }
    }
    fprintf(stderr,
            "pfcarve %s: %s bytes %llu to %llu examined (%llu bytes), granule %llu phase %llu, %s end rule; "
            "%llu offsets tried, %llu blocks decoded (%llu chained to the block before, %llu with all three store properties), "
            "%llu more overlapping decodes%s\n",
            VERSION, path, (unsigned long long)start, (unsigned long long)end, (unsigned long long)(end - start), (unsigned long long)granule,
            (unsigned long long)phase, strict_end ? "strict" : "loose", (unsigned long long)tried, (unsigned long long)primary,
            (unsigned long long)chained_n, (unsigned long long)strict_n, (unsigned long long)(nrec - primary),
            index ? "" : "; index not written (stream on standard output, no --index)");
    if (expand_path)
        fprintf(stderr, "pfcarve %s: expanded stream %llu bytes: %llu bytes passed through, %llu blocks replaced by their decoded pages\n", VERSION,
                (unsigned long long)stream_bytes, (unsigned long long)(stream_bytes - expanded * PAGE), (unsigned long long)expanded);
    free(order);
    free(claimed);
    free(recs);
    munmap((void *)buf, size);
    close(fd);
    return 0;
}
