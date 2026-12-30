#!/usr/bin/env python3
"""Build psoplus-nx from a modded PsoV3.dol + its decomp ELF.

psoplus-nx recompiles PsoV3.dol into native code at build time; the runtime then loads that same
DOL's data from the disc at boot, so the baked-in code and the disc's DOL must be the same build.
A mod shifts every address above the change, which would rot the recompiler's maps and the runtime's
hooks -- but all of those resolve by symbol name, from the matching decomp build's ELF (the DOL is
stripped). See docs/self-healing-addresses.md.

This stages the modded DOL in baserom/ (keeping a vanilla backup), then runs configure.py with
PSO_DECOMP_ELF set and builds. Everything after configure is ordinary: configure regenerates the
symbol map (tools/gen_symbols.py), HLE map (tools/gen_hle.py) and runtime addresses (gen_game_addrs)
from the ELF into build/gen and recompiles with them.

  python3 tools/build_mod.py --dol <modded PsoV3.dol> --elf <decomp psov3.elf> -- --target switch ...

Everything after `--` is passed straight to configure.py. The disc you run the result against MUST
contain the SAME modded DOL (repack it with your mod-suite / pso-utils), or the loader rejects the
entry-point mismatch and data lands at the wrong addresses.
"""
import argparse, hashlib, os, shutil, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VANILLA_SHA1 = "0d85744b51d7379efb025a943d0cd5aaae2191a3"


def sha1(path):
    return hashlib.sha1(open(path, "rb").read()).hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dol", help="modded PsoV3.dol to recompile (staged into baserom/)")
    ap.add_argument("--elf", help="the matching decomp build's psov3.elf (names at the modded addresses)")
    ap.add_argument("--movie", help="modded movie.rel, if the mod changed it (default: keep baserom's)")
    ap.add_argument("--restore-vanilla", action="store_true",
                    help="put the vanilla DOL back in baserom/ and exit (no build)")
    ap.add_argument("--no-build", action="store_true", help="stage + configure, but do not run ninja")
    ap.add_argument("configure_args", nargs=argparse.REMAINDER,
                    help="args after `--` go to configure.py, e.g. -- --target switch --devkitpro /opt/devkitpro")
    a = ap.parse_args()

    baserom = os.path.join(ROOT, "baserom", "PsoV3.dol")
    backup = os.path.join(ROOT, "baserom", "PsoV3.vanilla.dol")

    if a.restore_vanilla:
        if not os.path.exists(backup):
            sys.exit("build_mod: no vanilla backup at %s" % backup)
        shutil.copy(backup, baserom)
        print("build_mod: restored vanilla baserom/PsoV3.dol (%s)" % sha1(baserom))
        return

    if not a.dol or not a.elf:
        sys.exit("build_mod: --dol and --elf are required (or --restore-vanilla)")
    dol, elf = os.path.abspath(a.dol), os.path.abspath(a.elf)
    for p in (dol, elf):
        if not os.path.exists(p):
            sys.exit("build_mod: not found: %s" % p)

    # keep a vanilla backup once, so --restore-vanilla always works
    if not os.path.exists(backup):
        if os.path.exists(baserom) and sha1(baserom) == VANILLA_SHA1:
            shutil.copy(baserom, backup)
            print("build_mod: saved vanilla backup -> baserom/PsoV3.vanilla.dol")
        else:
            print("build_mod: WARNING no vanilla backup saved (baserom/PsoV3.dol is not the known "
                  "vanilla DOL); keep your own clean copy to restore later", file=sys.stderr)

    shutil.copy(dol, baserom)
    print("build_mod: staged modded DOL -> baserom/PsoV3.dol (%s, %d bytes)" % (sha1(baserom), os.path.getsize(baserom)))
    if a.movie:
        shutil.copy(os.path.abspath(a.movie), os.path.join(ROOT, "baserom", "movie.rel"))
        print("build_mod: staged modded movie.rel")

    cfg_args = a.configure_args
    if cfg_args and cfg_args[0] == "--":
        cfg_args = cfg_args[1:]
    env = dict(os.environ, PSO_DECOMP_ELF=elf)
    print("build_mod: PSO_DECOMP_ELF=%s" % elf)
    print("build_mod: configure.py %s" % " ".join(cfg_args))
    subprocess.check_call([sys.executable, "configure.py"] + cfg_args, cwd=ROOT, env=env)

    if a.no_build:
        print("build_mod: configured (--no-build); run `ninja` to build")
    else:
        subprocess.check_call(["ninja"], cwd=ROOT, env=env)
        print("build_mod: built.")
    print("\nbuild_mod: REMINDER - run this build against a disc image whose PsoV3.dol is the SAME "
          "modded DOL (sha1 %s). Repack the ISO with your mod-suite / pso-utils; the loader checks "
          "the entry point and loads the DOL's data at boot." % sha1(baserom))


if __name__ == "__main__":
    main()
