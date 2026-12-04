"""Strict decoder for one raw LZ4 block that must produce exactly one 4 KiB page.

2026-12-04. Reference implementation for the chosen-text study:
slow and plain on purpose, so the C carver (pfcarve.c) can be checked against it.

A raw LZ4 block is a run of sequences: a token byte (high nibble literal length, low nibble match
length minus 4; a nibble of 15 is extended by following bytes, each added, until one is below 255),
the literals, then a 2-byte little-endian match offset and the match copy. The block carries no
length and no end marker: here it ends when the output reaches PAGE at the end of a literal run.

decode() refuses, and says why, when
  - a match offset is zero or reaches before the start of the output (no history before the block),
  - a literal run or a match would pass PAGE,
  - a match ends exactly at PAGE (strict_end, the default: a block cannot end with a match;
    the locator turns this off so that the rule is measured on planted pages, not assumed),
  - the input runs out (limit) before the output is complete.
With `expect` (the known page) it also stops at the first output byte that differs and reports
where, which is how a block cut at a 4 KiB boundary of the pagefile is recognized.
"""

from __future__ import annotations

from dataclasses import dataclass

VERSION = "0.1.0"
PAGE = 4096


@dataclass
class Result:
    ok: bool
    reason: str          # "ok" or why the decode stopped
    out: bytes           # output produced so far (all of it when ok)
    consumed: int        # input bytes read (the compressed length when ok)
    sequences: int
    last_literals: int   # length of the final literal run when ok
    in_at_fail: int      # input offset (from the block start) of the sequence that failed


def decode(buf, pos: int, limit: int | None = None, expect: bytes | None = None, page: int = PAGE,
           strict_end: bool = True) -> Result:
    end = len(buf) if limit is None else min(len(buf), limit)
    out = bytearray()
    p = pos
    seqs = 0

    def fail(reason: str, at: int) -> Result:
        return Result(False, reason, bytes(out), p - pos, seqs, 0, at - pos)

    while True:
        seq_at = p
        if p >= end:
            return fail("input ended", seq_at)
        token = int(buf[p])
        p += 1
        lit = token >> 4
        if lit == 15:
            while True:
                if p >= end:
                    return fail("input ended", seq_at)
                b = int(buf[p])
                p += 1
                lit += b
                if b != 255:
                    break
                if lit > page:
                    return fail("literal run passes the page", seq_at)
        if len(out) + lit > page:
            return fail("literal run passes the page", seq_at)
        if p + lit > end:
            return fail("input ended", seq_at)
        chunk = bytes(buf[p:p + lit])
        if expect is not None and chunk != expect[len(out):len(out) + lit]:
            k = next(i for i in range(lit) if chunk[i] != expect[len(out) + i])
            out += chunk[:k]
            p += k
            return fail("differs from the known page", seq_at)
        out += chunk
        p += lit
        seqs += 1
        if len(out) == page:
            return Result(True, "ok", bytes(out), p - pos, seqs, lit, 0)
        if p + 2 > end:
            return fail("input ended", seq_at)
        off = int(buf[p]) | (int(buf[p + 1]) << 8)
        p += 2
        if off == 0:
            return fail("match offset zero", seq_at)
        if off > len(out):
            return fail("match offset before the block start", seq_at)
        mlen = token & 15
        if mlen == 15:
            while True:
                if p >= end:
                    return fail("input ended", seq_at)
                b = int(buf[p])
                p += 1
                mlen += b
                if b != 255:
                    break
                if mlen > page:
                    return fail("match passes the page", seq_at)
        mlen += 4
        if len(out) + mlen > page:
            return fail("match passes the page", seq_at)
        if len(out) + mlen == page and strict_end:
            return fail("match ends the page", seq_at)
        start = len(out) - off
        if off >= mlen:
            piece = out[start:start + mlen]
        else:
            piece = bytes((out[start:] * (mlen // off + 1))[:mlen])
        if expect is not None and piece != expect[len(out):len(out) + mlen]:
            k = next(i for i in range(mlen) if piece[i] != expect[len(out) + i])
            out += piece[:k]
            return fail("differs from the known page", seq_at)
        out += piece
        if len(out) == page:  # only reachable with strict_end off: the block ended with a match
            return Result(True, "ok", bytes(out), p - pos, seqs, 0, 0)


def _length_bytes(n: int) -> bytes:
    """Extension bytes for a nibble that was 15: n is what remains after the 15."""
    out = bytearray()
    while n >= 255:
        out.append(255)
        n -= 255
    out.append(n)
    return bytes(out)


def compress_simple(page: bytes) -> bytes:
    """A plain greedy LZ4 block encoder (4-byte hash chain, no tuning) for tests and synthetic
    pagefiles. It follows the block end rules: the last five bytes are literals and no match
    starts in the last twelve. It is NOT Windows' compressor and proves nothing about it."""
    n = len(page)
    out = bytearray()
    table: dict[bytes, int] = {}
    anchor = 0
    i = 0
    while i < n - 12:
        key = page[i:i + 4]
        cand = table.get(key)
        table[key] = i
        if cand is None or i - cand > 65535:
            i += 1
            continue
        m = 4
        while i + m < n - 5 and page[cand + m] == page[i + m]:
            m += 1
        lit = i - anchor
        token = (min(lit, 15) << 4) | min(m - 4, 15)
        out.append(token)
        if lit >= 15:
            out += _length_bytes(lit - 15)
        out += page[anchor:i]
        out += (i - cand).to_bytes(2, "little")
        if m - 4 >= 15:
            out += _length_bytes(m - 4 - 15)
        i += m
        anchor = i
    lit = n - anchor
    out.append(min(lit, 15) << 4)
    if lit >= 15:
        out += _length_bytes(lit - 15)
    out += page[anchor:]
    return bytes(out)


def encode_literal_only(pagebytes: bytes) -> bytes:
    """A valid block holding the page as one literal run (for tests and controls)."""
    n = len(pagebytes)
    head = bytearray([0xF0])
    rest = n - 15
    while rest >= 255:
        head.append(255)
        rest -= 255
    head.append(rest)
    return bytes(head) + pagebytes
