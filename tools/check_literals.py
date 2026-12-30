#!/usr/bin/env python3
"""Fail a build when runtime C/H source holds a raw, unhealed guest-address literal.

Guest addresses in PsoV3.dol move when the DOL is rebuilt for a mod, so runtime code must reach
them through a name resolved at build time -- a #define from game_addrs_generated.h, listed in
config/GPOE8P/runtime_addrs.txt -- never a hard-coded 0x80xxxxxx literal. A literal is silently
wrong on a modded DOL and crashes at runtime (as net_native.c's network-settings-load path did,
dispatching call_guest3 to a stale mid-function address).

This scans runtime/src for DOL-range literals, ignoring comments and string/char literals, and
allows only values that never move with the DOL:
  - the fixed low-memory OS/ABI area and boot block (<= PSO_BOOT_BLOCK, 0x80003100),
  - vendored third-party code (runtime/src/third_party/),
  - an explicit allowlist of non-address magic constants (config/GPOE8P/literal_allowlist.txt).
Anything else is an unhealed address; heal it via the manifest. See docs/self-healing-addresses.md.
"""
import argparse
import glob
import os
import re
import sys

OS_AREA_TOP = 0x80003100  # PSO_BOOT_BLOCK; nothing at or below this moves with the DOL
_LIT = re.compile(r'0x80[0-9A-Fa-f]{6}')


def strip_comments_strings(src):
    """Blank out // and /* */ comments and string/char literals, preserving newlines so that
    line numbers in the result still match the source."""
    def blank(s):
        return re.sub(r'[^\n]', ' ', s)
    out = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == '/' and i + 1 < n and src[i + 1] == '/':
            j = src.find('\n', i)
            j = n if j < 0 else j
            out.append(blank(src[i:j]))
            i = j
        elif c == '/' and i + 1 < n and src[i + 1] == '*':
            j = src.find('*/', i + 2)
            j = n if j < 0 else j + 2
            out.append(blank(src[i:j]))
            i = j
        elif c in '"\'':
            q, start = c, i
            i += 1
            while i < n and src[i] != q:
                if src[i] == '\\':
                    i += 1
                i += 1
            i += 1
            out.append(blank(src[start:i]))
        else:
            out.append(c)
            i += 1
    return ''.join(out)


def read_allow(path):
    allow = set()
    if path and os.path.exists(path):
        for ln in open(path):
            ln = ln.split('#')[0].strip()
            if ln:
                allow.add(int(ln, 16))
    return allow


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="runtime/src")
    ap.add_argument("--allow", default="config/GPOE8P/literal_allowlist.txt")
    a = ap.parse_args()

    allow = read_allow(a.allow)
    files = sorted(glob.glob(os.path.join(a.root, "**", "*.c"), recursive=True) +
                   glob.glob(os.path.join(a.root, "**", "*.h"), recursive=True))
    hits = []
    for f in files:
        if (os.sep + "third_party" + os.sep) in f:
            continue
        code = strip_comments_strings(open(f, encoding="utf-8", errors="replace").read())
        for lineno, line in enumerate(code.splitlines(), 1):
            for m in _LIT.finditer(line):
                v = int(m.group(0), 16)
                if v <= OS_AREA_TOP or v in allow:
                    continue
                hits.append((os.path.relpath(f), lineno, m.group(0)))

    if hits:
        sys.stderr.write(
            "check_literals: FAIL -- %d raw guest-address literal(s) in runtime code (unhealed).\n"
            "A hard-coded DOL address is wrong on a rebuilt (modded) DOL and crashes at runtime.\n"
            "Replace each with a named macro from config/GPOE8P/runtime_addrs.txt\n"
            "(game_addrs_generated.h); if it is a non-address magic constant, add it to\n  %s\n"
            % (len(hits), a.allow))
        for f, ln, lit in hits:
            sys.stderr.write("  %s:%d: %s\n" % (f, ln, lit))
        sys.exit(1)

    print("check_literals: OK (no unhealed guest-address literals under %s)" % a.root)


if __name__ == "__main__":
    main()
