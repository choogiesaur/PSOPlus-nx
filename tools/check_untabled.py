#!/usr/bin/env python3
"""Fail a build when a recompile produced an untabled switch dispatch that is not known-benign.

gcrecomp turns a Metrowerks jump-table switch into a C `switch` by finding the table of case
addresses. A `bctr` it cannot table falls back to ppc_dispatch, which resolves only function
entries -- so a jump table it failed to recover crashes at runtime the moment that switch runs,
on a mid-function case address ("dispatch to <addr>: not a function entry").

The retail build has exactly one untabled `bctr`, and it is benign: a function-pointer dispatch
whose table holds real function entries (gcrecomp rightly does not treat it as a code-label jump
table), so ppc_dispatch resolves it. A correct modded build has the same intrinsic set and no more.

This is a differential guard against the known-good vanilla build. Each untabled switch is keyed by
(containing function size, offset of the switch within the function) -- both invariant across a DOL
rebuild (the function's own code does not change), so one committed baseline covers every mod. Any
untabled switch whose key is not in the baseline fails the build with the offending address and the
function it lands in. See docs/self-healing-addresses.md.
"""
import argparse
import bisect
import re
import sys

_FUNC = re.compile(
    r'^(\S+) = \.(\w[\w.$]*):0x([0-9A-Fa-f]+);\s*//\s*type:function(?:\s+size:0x([0-9A-Fa-f]+))?')


def load_funcs(path):
    fs = []
    for ln in open(path):
        m = _FUNC.match(ln.strip())
        if m and m.group(2) in ("init", "text"):
            fs.append((int(m.group(3), 16), int(m.group(4) or "0", 16), m.group(1)))
    fs.sort()
    return fs


def read_untabled(report):
    for ln in open(report):
        m = re.match(r'switch dispatches without a jump table:\s*(\d+)(.*)', ln.strip())
        if m:
            return [int(x, 16) for x in m.group(2).split()]
    return []


def read_baseline(path):
    keys = set()
    for ln in open(path):
        ln = ln.split("#")[0].strip()
        if ln:
            size, off = ln.split()[:2]
            keys.add((int(size, 16), int(off, 16)))
    return keys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", required=True, help="gcrecomp's report.txt for the build being checked")
    ap.add_argument("--symbols", required=True, help="the symbols.txt that build was recompiled with")
    ap.add_argument("--baseline", required=True, help="allowed untabled switches, as (size offset) keys")
    a = ap.parse_args()

    fs = load_funcs(a.symbols)
    starts = [f[0] for f in fs]
    allowed = read_baseline(a.baseline)
    untabled = read_untabled(a.report)

    bad = []
    for addr in untabled:
        i = bisect.bisect_right(starts, addr) - 1
        if i < 0:
            bad.append((addr, None, 0, 0, 0))
            continue
        base, size, name = fs[i]
        if (size, addr - base) not in allowed:
            bad.append((addr, name, base, addr - base, size))

    if bad:
        sys.stderr.write(
            "check_untabled: FAIL -- %d untabled switch dispatch(es) not on the known-benign list.\n"
            "A Metrowerks jump table was not recovered; it will crash at runtime on a mid-function\n"
            "target (\"dispatch to <addr>: not a function entry\").\n" % len(bad))
        for addr, name, base, off, size in bad:
            if name is None:
                sys.stderr.write("  0x%08X: no containing function in the symbol map\n" % addr)
            else:
                sys.stderr.write("  0x%08X  in %s (0x%08X, size 0x%X) at +0x%X  "
                                 "[baseline key: %#x %#x]\n" % (addr, name, base, size, off, size, off))
        size0, off0 = (bad[0][4], bad[0][3]) if bad[0][1] else (0, 0)
        sys.stderr.write(
            "If one is genuinely a benign function-pointer dispatch (its table holds real function\n"
            "entries, not case labels), add its '%#x %#x'-style (size offset) key to\n  %s\n"
            "Otherwise it is a recompiler bug: the jump table was lost.\n"
            % (size0, off0, a.baseline))
        sys.exit(1)

    print("check_untabled: OK (%d untabled switch(es), all known-benign)" % len(untabled))


if __name__ == "__main__":
    main()
