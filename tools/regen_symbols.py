#!/usr/bin/env python3
"""Regenerate the recompiler's dtk symbol map for whatever DOL baserom holds.

config/<game>/symbols.txt is ~98% decomp-toolkit auto-named (fn_/lbl_/jumptable_) from a one-line
seed; gcrecomp seeds its function-entry set from it, so it must match the DOL. A rebuilt (modded)
DOL shifts every entry. This reruns dtk from the seed on the given DOL, writing a fresh symbols.txt
to --out without touching the committed (vanilla) one. The recompiler is then pointed at --out with
gcrecomp --symbols.

dtk verifies config.yml's hash, so we write a build-local config.yml with the DOL's actual SHA-1.
The seed's own address shifts too; a seed line tagged "@heal=NAME" has its address re-resolved from
NAME in --decomp-elf (the matching decomp build's ELF). With no --decomp-elf the seed is used as
written -- correct for the vanilla DOL, which reproduces the committed map byte for byte.
"""
import argparse, hashlib, os, re, shutil, struct, subprocess, sys, tempfile

SYM_RE = re.compile(r"^(\s*[A-Za-z_$@][\w$@]*\s*=\s*\.[\w.$]+:0x)([0-9A-Fa-f]+)(;.*)$")


def clamp_overlaps(data):
    """Trim DOL section sizes so no section overlaps the next (by address).

    elf2dol rounds each section's *size* up to an alignment; when the last content in a section is
    not already on that boundary the rounded size overshoots the next section's start, so the DOL
    has overlapping sections. dtk rejects that ("Invalid virtual data range ... (section: ...)").
    On hardware the loader copies the later section over the overshoot, so the overshoot bytes are
    dead -- trimming each size down to the next section's start drops only bytes that are
    overwritten anyway, and never a real function (the last one ends at the next section's start).
    The DOL header holds 18 sections: file offsets at 0x00, addresses at 0x48, sizes at 0x90.
    Returns (patched_bytes, n_clamped).
    """
    b = bytearray(data)
    adr = struct.unpack_from(">18I", b, 0x48)
    siz = struct.unpack_from(">18I", b, 0x90)
    order = sorted((adr[i], i) for i in range(18) if siz[i])
    n = 0
    for k in range(len(order) - 1):
        i = order[k][1]
        nxt = order[k + 1][0]
        if adr[i] + siz[i] > nxt:
            struct.pack_into(">I", b, 0x90 + 4 * i, nxt - adr[i])
            n += 1
    return bytes(b), n


def elf_syms(path):
    data = open(path, "rb").read()
    if data[:4] != b"\x7fELF":
        raise SystemExit("%s: not an ELF" % path)
    en = ">" if data[5] == 2 else "<"
    shoff = struct.unpack_from(en + "I", data, 0x20)[0]
    shent = struct.unpack_from(en + "H", data, 0x2E)[0]
    shnum = struct.unpack_from(en + "H", data, 0x30)[0]
    secs = [struct.unpack_from(en + "IIIIIIIIII", data, shoff + i * shent) for i in range(shnum)]
    m = {}
    for s in secs:
        s_type, s_off, s_size, s_link, s_entsz = s[1], s[4], s[5], s[6], s[9]
        if s_type != 2 or s_entsz == 0:
            continue
        stroff = secs[s_link][4]
        for o in range(s_off, s_off + s_size, s_entsz):
            st_name, st_value = struct.unpack_from(en + "II", data, o)[:2]
            if st_name == 0:
                continue
            end = data.index(b"\x00", stroff + st_name)
            nm = data[stroff + st_name:end].decode("latin-1")
            m.setdefault(nm, st_value)
    return m


def heal_seed(seed_text, elf_path):
    # Standalone comment directives "// @heal SEEDNAME = DECOMPSYMBOL" map a seed symbol to the
    # decomp name whose (rebuilt) address it should take. dtk ignores whole-line comments.
    heal = {}
    for line in seed_text.splitlines():
        m = re.match(r"\s*//\s*@heal\s+([\w$@]+)\s*=\s*([A-Za-z_$@][\w$@]*)\s*$", line)
        if m:
            heal[m.group(1)] = m.group(2)
    if not heal:
        return seed_text
    syms = elf_syms(elf_path)
    out, healed = [], 0
    for line in seed_text.splitlines():
        g = SYM_RE.match(line)
        name = line.split("=", 1)[0].strip() if g else None
        if g and name in heal:
            sym = heal[name]
            if sym not in syms:
                raise SystemExit("regen_symbols: seed @heal %s=%s not found in %s" % (name, sym, elf_path))
            line = "%s%08X%s" % (g.group(1), syms[sym], g.group(3))
            healed += 1
        out.append(line)
    sys.stderr.write("regen_symbols: healed %d seed address(es)\n" % healed)
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/GPOE8P/config.yml")
    ap.add_argument("--seed", default="config/GPOE8P/symbols_seed.txt")
    ap.add_argument("--splits", default="config/GPOE8P/splits.txt")
    ap.add_argument("--movie-symbols", default="config/GPOE8P/movie/symbols.txt")
    ap.add_argument("--movie-splits", default="config/GPOE8P/movie/splits.txt")
    ap.add_argument("--baserom", default="baserom/PsoV3.dol")
    ap.add_argument("--movie", default="baserom/movie.rel")
    ap.add_argument("--dtk", default="build/tools/dtk")
    ap.add_argument("--decomp-elf")
    ap.add_argument("--out", required=True, help="where to write the regenerated symbols.txt")
    a = ap.parse_args()

    dol_bytes, nclamp = clamp_overlaps(open(a.baserom, "rb").read())
    movie_sha1 = hashlib.sha1(open(a.movie, "rb").read()).hexdigest()

    work = tempfile.mkdtemp(prefix="regen_symbols_")
    try:
        os.makedirs(os.path.join(work, "movie"), exist_ok=True)
        if nclamp:
            dol_obj = os.path.join(work, "PsoV3.clamped.dol")
            open(dol_obj, "wb").write(dol_bytes)
            sys.stderr.write("regen_symbols: clamped %d overlapping DOL section(s) for analysis\n" % nclamp)
        else:
            dol_obj = os.path.abspath(a.baserom)
        sha1 = hashlib.sha1(dol_bytes).hexdigest()
        seed = open(a.seed).read()
        if a.decomp_elf:
            seed = heal_seed(seed, a.decomp_elf)
        open(os.path.join(work, "symbols.txt"), "w").write(seed)
        shutil.copy(a.splits, os.path.join(work, "splits.txt"))
        shutil.copy(a.movie_symbols, os.path.join(work, "movie", "symbols.txt"))
        shutil.copy(a.movie_splits, os.path.join(work, "movie", "splits.txt"))
        cfg = (
            "name: PsoV3\nobject: %s\nhash: %s\nsymbols: %s\nsplits: %s\n"
            "detect_objects: true\ndetect_strings: false\nwrite_asm: false\n"
            "modules:\n- object: %s\n  hash: %s\n  name: movie\n  symbols: %s\n  splits: %s\n" % (
                dol_obj, sha1,
                os.path.join(work, "symbols.txt"), os.path.join(work, "splits.txt"),
                os.path.abspath(a.movie), movie_sha1,
                os.path.join(work, "movie", "symbols.txt"), os.path.join(work, "movie", "splits.txt")))
        cfgpath = os.path.join(work, "config.yml")
        open(cfgpath, "w").write(cfg)
        subprocess.check_call([a.dtk, "dol", "split", cfgpath, os.path.join(work, "build")])
        shutil.copy(os.path.join(work, "symbols.txt"), a.out)
        sys.stderr.write("regen_symbols: wrote %s (DOL sha1 %s)\n" % (a.out, sha1))
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
