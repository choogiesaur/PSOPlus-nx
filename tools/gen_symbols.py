#!/usr/bin/env python3
"""Derive the recompiler's dtk-format symbol map from a decomp build's ELF.

gcrecomp seeds its function-entry set from config/<game>/symbols.txt. For the vanilla DOL that map
is produced by dtk analysis; for a rebuilt (modded) DOL the addresses shift, and re-running dtk means
chasing per-DOL analysis hints. The matching decomp already emits a psov3.elf whose .symtab names
every function and object at its built address -- the authoritative, consistent source we also use
for hle.txt and game_addrs. This converts that .symtab to the `name = .section:0xADDR; // type:T
size:0xN` lines gcrecomp's gcbin.read_symbols parses.

gcrecomp needs per symbol only: name, section, type and address (function entries are type:function
in .init/.text; jump tables are objects in .data/.rodata that gcrecomp re-validates itself; a few
CW/TRK helper names must match exactly -- all present in the ELF). Section comes from st_shndx, so a
symbol on a section boundary (e.g. _ctors at the .text/.ctors edge, which trips dtk) is placed right.
"""
import argparse, struct, sys


def read_elf_symbols(path):
    data = open(path, "rb").read()
    if data[:4] != b"\x7fELF":
        raise SystemExit("%s: not an ELF" % path)
    if data[4] != 1:
        raise SystemExit("%s: not ELF32" % path)
    en = ">" if data[5] == 2 else "<"
    e_shoff = struct.unpack_from(en + "I", data, 0x20)[0]
    e_shentsize = struct.unpack_from(en + "H", data, 0x2E)[0]
    e_shnum = struct.unpack_from(en + "H", data, 0x30)[0]
    e_shstrndx = struct.unpack_from(en + "H", data, 0x32)[0]
    secs = []
    for i in range(e_shnum):
        o = e_shoff + i * e_shentsize
        sh_name, sh_type, sh_flags, sh_addr, sh_off, sh_size, sh_link, sh_info, sh_align, sh_entsz = \
            struct.unpack_from(en + "IIIIIIIIII", data, o)
        secs.append(dict(name=sh_name, type=sh_type, off=sh_off, size=sh_size, link=sh_link,
                         entsz=sh_entsz))
    shstr = secs[e_shstrndx]["off"]

    def cstr(base, off):
        end = data.index(b"\x00", base + off)
        return data[base + off:end].decode("latin-1")

    secnames = [cstr(shstr, s["name"]) for s in secs]

    out = []
    for s in secs:
        if s["type"] != 2 or s["entsz"] == 0:  # SHT_SYMTAB
            continue
        stroff = secs[s["link"]]["off"]
        for o in range(s["off"], s["off"] + s["size"], s["entsz"]):
            st_name, st_value, st_size, st_info, st_other, st_shndx = \
                struct.unpack_from(en + "IIIBBH", data, o)
            if st_name == 0:
                continue
            typ = st_info & 0xF  # 1 OBJECT, 2 FUNC
            if st_shndx == 0 or st_shndx >= 0xFF00:  # UNDEF / ABS / COMMON
                continue
            name = cstr(stroff, st_name)
            out.append((name, secnames[st_shndx], st_value, st_size, typ))
    return out


# ELF section name -> dtk section token (gcbin strips the leading dot; keep dtk's own spelling)
def section_token(elf_section):
    return elf_section[1:] if elf_section.startswith(".") else elf_section


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("elf")
    ap.add_argument("-o", "--out")
    a = ap.parse_args()

    syms = read_elf_symbols(a.elf)
    lines, seen = [], set()
    nfunc = 0
    for name, sec, addr, size, typ in syms:
        tok = section_token(sec)
        if typ == 2:
            tdesc = "function"
            if tok in ("init", "text"):
                nfunc += 1
        elif typ == 1:
            tdesc = "object"
        else:
            tdesc = "label"
        key = (addr, name)
        if key in seen:
            continue
        seen.add(key)
        lines.append("%s = .%s:0x%08X; // type:%s size:0x%X" % (name, tok, addr, tdesc, size))

    # gcbin.read_symbols is line-oriented and order-independent; sort for a stable, readable file.
    lines.sort(key=lambda s: (int(s.split("0x", 1)[1][:8], 16), s))
    text = "\n".join(lines) + "\n"
    if a.out:
        open(a.out, "w").write(text)
    else:
        sys.stdout.write(text)
    sys.stderr.write("gen_symbols: %d symbols, %d function entries in .init/.text\n"
                     % (len(lines), nfunc))


if __name__ == "__main__":
    main()
