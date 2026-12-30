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
| `hle.txt` — HLE replacements | `gen_hle.py` (3rd `SYMBOL` column) | decomp ELF |
| `symbols.txt` — gcrecomp's function **and jump-table** map | `regen_symbols.py` (dtk) | dtk's analysis of the modded DOL; the seed's one name healed from the ELF |

The runtime hooks were folded file by file: `game_addrs.h`, `pso_wide.c/.h`, `cull.c`,
`cam_stick.c`, `chat_kbd.c`, `movie_xfb.c`, `hle_gx.c`, `frame_pacing.c`, and `net_native.c`
(its settings-load path runs at boot even offline, so its call-by-address targets and data
globals are healed too). The only hard-coded guest addresses left are in `movie_mpeg.c`, and they
point at `movie.rel` — a separate module at a fixed base that a DOL rebuild does not move.

`symbols.txt` comes from **dtk's analysis of the modded DOL** (`regen_symbols.py`), *not* the ELF.
Metrowerks compiles a large `switch` to a jump table (an array of case addresses in `.data`/
`.rodata`); gcrecomp must recover each table to translate the `bctr` into a local switch, or it
falls back to a runtime dispatch that only resolves function entries and crashes on a mid-function
case address. Those tables are **not symbols the compiler emits** — dtk *synthesizes* them during
analysis — so an ELF-derived map has zero jump tables and every table-driven switch breaks. dtk
produces them. (`tools/gen_symbols.py`, the ELF-derived map, is left in the tree but no longer wired
in; `regen_symbols.py` also reproduces the committed vanilla map byte for byte.)

Because dtk is now on the modded path, it must not choke on a modded DOL's layout. The decomp's
DOL writer rounds each section's *size* up to an alignment; when a section's last content is not
already on that boundary the rounded size overshoots the next section's start, so the DOL has
**overlapping sections** — and dtk rejects that (`Invalid virtual data range … (section: …)`). It is
layout-dependent: the Check Room DOL happened to land on clean boundaries, but the dummy-enemy DOL
overlapped `.text`/`.ctors` by 0x10 and aborted dtk. On hardware the loader copies the later section
over the overshoot, so those bytes are dead; `regen_symbols.clamp_overlaps` trims each section's
size down to the next section's start before dtk sees the DOL (a no-op on a clean DOL — vanilla
still reproduces byte for byte), dropping only overwritten bytes and never a real function. This is
what lets an *arbitrary* mod's DOL through dtk, not just one that happens to align.

One subtlety the switch to dtk exposed: gcrecomp's entry-discovery (`_fixpoint`) must **not** decode
`movie.rel`'s branches into the DOL by their raw offset. A REL→DOL branch is relocated, so the raw
offset is only the addend for the DOL `movie.rel` was linked against (retail); on a rebuilt DOL it
lands at a stale mid-function address, which would be added as a bogus entry, split the function,
and make its jump table get rejected. `_fixpoint` skips REL→DOL raw branches (`Image.in_rel`).

## Build-time guards

Two checks run during `configure.py` and fail the build with a precise message instead of letting
a mismatch reach the Switch. Both are cheap and cover the two classes that caused real crashes:

- **`tools/check_untabled.py`** — a differential guard against the known-good vanilla build. gcrecomp
  records every untabled switch dispatch in `report.txt`; the retail build has exactly one, and it is
  benign (a function-pointer dispatch whose targets are real entries). Any untabled switch not on the
  committed allowlist (`config/GPOE8P/untabled_switches.txt`, keyed by containing-function *size* and
  *offset* so one list matches every mod) fails the build — catching a lost jump table before it can
  crash.
- **`tools/check_literals.py`** — scans `runtime/src` for raw `0x80xxxxxx` guest-address literals in
  code (comments and strings ignored). Only the fixed low-memory OS/ABI area (`<= 0x80003100`),
  `third_party/`, and non-address magic constants (`config/GPOE8P/literal_allowlist.txt`) are
  allowed; anything else is an unhealed address and fails the build, naming the file and line. This
  enforces by construction the invariant that runtime code reaches game addresses only through the
  manifest.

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
