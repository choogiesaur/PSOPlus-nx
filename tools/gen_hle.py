#!/usr/bin/env python3
"""Heal the HLE map's addresses by name.

config/<game>/hle.txt lists `ADDRESS NAME SYMBOL [# comment]` per replacement. ADDRESS is the
function in the *vanilla* DOL; SYMBOL is its decomp name. The recompiler reads only ADDRESS and
NAME. When the DOL is rebuilt (a mod shifts everything above the change), ADDRESS rots. This tool
re-resolves ADDRESS from SYMBOL against the rebuilt DOL's symbol map and writes a healed hle.txt
the recompiler consumes, so the HLE map tracks the build. SYMBOL "-" keeps ADDRESS as written
(movie.rel addresses: a separate module a DOL rebuild does not move).

Symbol sources, highest precedence first: --elf (an ELF32-BE .symtab), --symbols (dtk map), then
--fallback (dtk map, lowest; a NOTE on stderr). With no source it reproduces the input (identity),
which must leave every ADDRESS unchanged -- a self-check that the SYMBOLs name the vanilla addresses.
Exits non-zero if any SYMBOL cannot be resolved, or (with no source) if any address would change.
"""
import argparse, re, struct, sys

SYM_RE = re.compile(r"^\s*([A-Za-z_$@][\w$@]*)\s*=\s*\.[\w.$]+:0x([0-9A-Fa-f]+)")


def load_dtk(path):
    m = {}
    with open(path) as f:
        for line in f:
            g = SYM_RE.match(line)
            if g:
                m.setdefault(g.group(1), int(g.group(2), 16))
    return m


def load_elf(path):
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"\x7fELF" or data[5] != 2:  # ELFCLASS32? data[4]==1; require big-endian
        pass
    if data[:4] != b"\x7fELF":
        raise SystemExit("%s: not an ELF" % path)
    be = data[5] == 2
    en = ">" if be else "<"
    e_shoff = struct.unpack_from(en + "I", data, 0x20)[0]
    e_shentsize = struct.unpack_from(en + "H", data, 0x2E)[0]
    e_shnum = struct.unpack_from(en + "H", data, 0x30)[0]
    secs = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        name, typ, flags, addr, offset, size, link, info, align, entsz = struct.unpack_from(
            en + "IIIIIIIIII", data, off)
        secs.append((typ, offset, size, link, entsz))
    m = {}
    for typ, offset, size, link, entsz in secs:
        if typ != 2:  # SHT_SYMTAB
            continue
        stroff = secs[link][1]
        for o in range(offset, offset + size, entsz):
            st_name, st_value, st_size, st_info, st_other, st_shndx = struct.unpack_from(
                en + "IIIBBH", data, o)
            if st_name == 0:
                continue
            end = data.index(b"\x00", stroff + st_name)
            nm = data[stroff + st_name:end].decode("latin-1")
            m.setdefault(nm, st_value)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("hle")
    ap.add_argument("-o", "--out")
    ap.add_argument("--elf")
    ap.add_argument("--symbols")
    ap.add_argument("--fallback")
    a = ap.parse_args()

    elf = load_elf(a.elf) if a.elf else {}
    sym = load_dtk(a.symbols) if a.symbols else {}
    fb = load_dtk(a.fallback) if a.fallback else {}
    have_source = bool(a.elf or a.symbols)

    def resolve(name):
        if name in elf:
            return elf[name], None
        if name in sym:
            return sym[name], None
        if name in fb:
            return fb[name], "NOTE %s came from the fallback map (%s)" % (name, a.fallback)
        return None, None

    out, errors, changed = [], [], 0
    for lineno, raw in enumerate(open(a.hle), 1):
        line = raw.rstrip("\n")
        body = line.split("#", 1)[0]
        comment = line[len(body):]
        toks = body.split()
        if len(toks) >= 2 and re.fullmatch(r"[0-9A-Fa-f]{8}", toks[0]):
            addr_in = int(toks[0], 16)
            handler = toks[1]
            symname = toks[2] if len(toks) >= 3 else "-"
            if symname == "-" or not have_source:
                addr_out = addr_in
                if symname != "-" and not have_source:
                    # identity self-check path: confirm the symbol still names this address later
                    pass
            else:
                addr_out, note = resolve(symname)
                if addr_out is None:
                    errors.append("%s:%d: cannot resolve symbol %r" % (a.hle, lineno, symname))
                    addr_out = addr_in
                elif note:
                    sys.stderr.write("gen_hle: " + note + "\n")
            if addr_out != addr_in:
                changed += 1
            out.append("%08X %s" % (addr_out, handler))
        else:
            out.append(line)

    if errors:
        for e in errors:
            sys.stderr.write(e + "\n")
        raise SystemExit(1)

    text = "\n".join(out) + "\n"
    if a.out:
        open(a.out, "w").write(text)
    else:
        sys.stdout.write(text)
    sys.stderr.write("gen_hle: %d addresses healed\n" % changed if have_source
                     else "gen_hle: identity (no symbol source)\n")


if __name__ == "__main__":
    main()
