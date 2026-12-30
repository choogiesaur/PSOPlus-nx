# Self-healing guest addresses

## The problem

The runtime pins to a set of `PsoV3.dol` addresses (scheduler statics, context-switch
functions, a couple of PSO globals, the C-library originals kept for `hle.txt`). These
were hard-coded hex in `runtime/src/game_addrs.h`.

The port is a static recompilation, so the *code* comes from the DOL at build time. If
the DOL is rebuilt and its code moves — most importantly a **decomp mod**, which grows a
function and shifts every address above it — those hard-coded values silently point at
the wrong code. The recompiled game logic (the mod included) regenerates correctly from
the new DOL; only the hand-written address table goes stale, and it fails *quietly*
(`preflight.py`'s `addresses` gate only checks the values are *documented*, not that they
are *right*).

## The mechanism

Addresses are now resolved **by name** at build time:

```
config/GPOE8P/runtime_addrs.txt   manifest: NAME = symbol [± 0xNN]  (or: NAME = orig symbol)
        │
        │  tools/gen_game_addrs.py   resolves names against the DOL's symbol map
        ▼
build/<target>/gen/game_addrs_generated.h   #define NAME 0x…  (included by game_addrs.h)
```

`configure.py` emits a `genaddrs` build edge that runs the generator every build, with
`config/GPOE8P/symbols.txt` (which decomp-toolkit regenerates from `baserom/PsoV3.dol`
each build) as its input. **A rebuilt DOL heals itself**: the names do not change, so the
generator picks up the new addresses. The generator exits non-zero if any name is
unresolved, so a bad rebuild fails loudly at configure time instead of miscompiling.

### Manifest syntax

```
NAME = symbol            NAME = address of symbol
NAME = symbol + 0xNN     ... plus a byte offset (an interior point / return address)
NAME = symbol - 0xNN     ... minus a byte offset
NAME = orig symbol       NAME = f_<address>_orig  (the recompiler's copy of an
                         hle.txt-replaced function, used by hle_misc.c as the fallback)
NAME = func symbol       NAME = f_<address>  (a recompiled function the hook code calls
                         directly, e.g. the ginja draw calls in cull.c)
```

The offset forms matter for the rest of the runtime (see *Extending* below): a hard-coded
**return address** or an SDA/field offset is expressed as `anchor_symbol + 0xNN`, so it
moves with its anchor.

Fixed low-memory OS-ABI globals (`0x800000xx`, `PSO_BOOT_BLOCK`) are **not** in the
manifest — they never move with the DOL — so `game_addrs.h` keeps them as plain literals.

## Where the names come from

Three tiers, highest priority first:

1. **The decomp build's own symbol map** (`psov3.elf` or its `symbols.txt`), when supplied —
   see below. Complete and authoritative: it names *every* symbol at the exact addresses of
   the DOL being recompiled.
2. **`config/GPOE8P/symbols.txt`** — decomp-toolkit's analysis of `baserom/PsoV3.dol`,
   regenerated each build. Names every SDK/C-library function its signature database knows,
   so those heal automatically with no extra input.
3. **`config/GPOE8P/symbols_extra.txt`** — a committed fallback for the few names
   decomp-toolkit's signatures miss (currently `memmove`, `current_floor_index`,
   `current_floor_area_type`). This is the **one spot that is not self-healing**: its
   addresses are static. The generator prints a `NOTE` for every name it takes from here.

### Fully self-healing a modded DOL

When you recompile a modded DOL, point the generator at the decomp build's own symbol map,
which supersedes tiers 2–3 for every name (including the stragglers):

```
PSO_DECOMP_ELF=/path/to/pso-decomp/build/GPOE8P/psov3.elf  python configure.py --target switch
# or
PSO_DECOMP_SYMBOLS=/path/to/pso-decomp/config/GPOE8P/psov3/symbols.txt python configure.py …
```

The mod-suite (pso-mod-suite) already stages `psov3.elf` next to the built DOL, so a modded
build can set `PSO_DECOMP_ELF` to `dist/psov3.elf`.

## Validation

Run against the committed vanilla map — it reproduces the exact pre-existing
`game_addrs.h` values:

```
python tools/gen_game_addrs.py config/GPOE8P/runtime_addrs.txt \
    --symbols config/GPOE8P/symbols.txt --fallback config/GPOE8P/symbols_extra.txt
```

Run against a modded decomp ELF and the addresses shift to the new layout — non-uniformly,
which is exactly why a fixed offset would not do and resolve-by-name is needed. For example,
the cross-character-bank mod moved `OS_RUNQUEUE` 0x80543BB8 → 0x805441B8, `FN_OSSaveContext`
0x80371844 → 0x80371DB4, and `ORIG_memmove` `f_8039A568_orig` → `f_8039AAD8_orig`, while
`memcpy`/`memset` (in `.init`, below the insertion point) stayed put.

## What heals, and how

Everything the recompiler and the runtime key to a guest address now resolves by name:

| Input | Generator | Modded addresses come from |
|---|---|---|
| `runtime/src/*.c` runtime hooks (via `game_addrs_generated.h`) | `gen_game_addrs.py` | decomp ELF (tier 1), else fallback |
| `hle.txt` — 80 HLE replacements | `gen_hle.py` (3rd `SYMBOL` column) | decomp ELF |
| `symbols.txt` — gcrecomp's function-entry map | `gen_symbols.py` | decomp ELF directly |

The runtime hooks were folded file by file: `game_addrs.h`, `pso_wide.c/.h`, `cull.c`,
`cam_stick.c`, `chat_kbd.c`, `movie_xfb.c`, `hle_gx.c`, `frame_pacing.c`. The only hard-coded
guest addresses left are in `net_native.c` (online, out of scope) and `movie_mpeg.c` (movie.rel —
a separate module a DOL rebuild does not move).

`symbols.txt` is **derived straight from the decomp ELF** (`gen_symbols.py`) rather than by
re-running dtk on the modded DOL. The ELF is the authoritative, consistent symbol source (same
link as the DOL), and using it avoids dtk's binary re-analysis, which trips on a modded layout
(e.g. `Invalid virtual data range` at the `.text`/`.ctors` boundary). gcrecomp names functions
`f_<addr>` by address, so only a few CW/TRK helper *names* must match (they do) and it re-validates
jump tables itself; the ELF-derived entry set matches dtk's (27,577 vs 27,573, the difference being
the mod's own functions). `tools/regen_symbols.py` keeps the dtk route available — it reproduces the
committed vanilla map byte for byte — but it is not the modded path.

## Building a modded DOL end to end

psoplus-nx recompiles `PsoV3.dol` into native code; the runtime loads that same DOL's *data* from
the disc at boot (`loader.c`). So the baked-in code and the disc's DOL must be the same build, and a
mod — which shifts every address above the change — is fed as the **(modded DOL, matching decomp
ELF)** pair. The DOL is stripped of names; the ELF supplies the decomp names at the shifted
addresses that every heal resolves against. (A bare modded DOL with no ELF cannot be built: there is
no way to know where a game function moved.)

One command:

```
python3 tools/build_mod.py \
    --dol /path/to/pso-decomp/build/GPOE8P/psov3.dol \
    --elf /path/to/pso-decomp/build/GPOE8P/psov3.elf \
    -- --target switch --devkitpro /opt/devkitpro
```

It stages the DOL in `baserom/` (keeping `PsoV3.vanilla.dol` to restore with `--restore-vanilla`),
sets `PSO_DECOMP_ELF`, and runs `configure.py` + `ninja`. configure regenerates the three maps above
into `build/gen` and recompiles with `gcrecomp --symbols build/gen/symbols.txt --hle
build/gen/hle.txt`; the committed `config/GPOE8P` maps stay vanilla for ordinary builds.

Then **run the result against a disc whose `PsoV3.dol` is the same modded DOL** (repack the ISO with
mod-suite / pso-utils). The loader checks the entry point and loads the DOL's data at the addresses
the recompiled code expects; a vanilla disc under a modded build — or vice versa — crashes at boot.

Any mod works regardless of size: resolve-by-name handles arbitrary, non-uniform shifts. The one
requirement is that the mod come from a decomp build, so its `psov3.elf` exists alongside the DOL.

### Limitation

Resolve-by-name needs a **stable** anchor name. SDK/C-library names are stable (signatures);
PSO names are stable only from the decomp map (decomp-toolkit otherwise calls them
`fn_<addr>`, which is itself address-based). So the fullest healing of PSO-specific anchors
needs the decomp symbol map (tier 1). Raw literals with no nearby named anchor must be given
one by hand (as a `symbol + 0xNN` once the anchor is named in the decomp).
