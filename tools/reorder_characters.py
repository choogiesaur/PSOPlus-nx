#!/usr/bin/env python3
"""Rearrange the characters on PSO Ep1&2 (GPOE8P)'s character select screen.

usage:
  python tools/reorder_characters.py SAVE [--system SYSTEM.gci] --list
  python tools/reorder_characters.py SAVE [--system SYSTEM.gci] --order ORDER [--out NEW]

SAVE is either a memory card image (.raw: its PSO_CHARACTER and PSO_SYSTEM files are found within)
or a character save .gci (PSO_CHARACTER), which needs the system save of the same card with --system:
the character file is encrypted with that card's serial seed.

ORDER lists, for screen positions 1 to 4 in turn, the character to put there, by its current
position number or by name (case is ignored); "-" or "empty" for an empty slot. Examples, starting
from Dr. Navi, Zelda, ShadoW, falsehead:
  --order 2,1,3,4                    Zelda first, then Dr. Navi, ShadoW, falsehead
  --order "falsehead,Dr. Navi,Zelda,ShadoW"
Every character currently on the screen must appear once.

What moves: a slot of the character file is the whole character: its data (stats, inventory,
techniques, look) and its save record (flags, story and quest flags for every difficulty, bank items
and meseta, play time, its Guild Card, symbol chats, chat shortcuts, mail and info board text, battle
and challenge records, quest counters) and the stamp that pairs it with a copy on another card. The
game picks a slot by screen position (CharacterFile::get_selected_slot) and nothing in a slot names
its own position, so moving whole slots moves everything with the character. The parts of the file
that belong to the card rather than a character (the online serial, access key, password, unlocked
music, save count) stay as they are, and so do slots 5 to 7, a hidden second page the game uses when
copying characters between cards. The Guild Card file and the system file hold nothing per slot.

The file is re-encrypted exactly as the game saves it (TAdSinglePlyChrSelectGC::encrypt_save_data):
CRC-32 over the whole file, then the file's own cipher, then the serial-seed cipher and block
shuffle. The result is decrypted again and checked before anything is written.

Without --out the save is rewritten in place after a backup (SAVE.before-reorder.<ext>).
The on-card layout and ciphers are from zeroz41/pso-decomp."""
import argparse
import importlib.util
import os
import shutil
import struct
import sys

_spec = importlib.util.spec_from_file_location(
    "import_quest", os.path.join(os.path.dirname(os.path.abspath(__file__)), "import_quest.py"))
iq = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(iq)

FILE_SIZE = 0x1156C          # sizeof(CharacterFile)
CIPHER_SEED_OFF = 0x11568    # CharacterFile.cipher_seed; the file cipher covers everything before it
SLOT_BASE = 4                # after CharacterFile.checksum
SLOT_SIZE = 0x2798           # sizeof(CharacterFileSlot)
VISIBLE = 4                  # slots 0-3 are the select screen; 4-6 the hidden copy page
RECORD = 0x41C               # CharacterFileSlot.record
NAME = 0x370                 # the character's name inside its slot (TPlyCharData)
MAGIC = 0xA205B064           # CharacterSaveRecord.magic of a slot that holds a character


def slot(plain, i):
    return plain[SLOT_BASE + i * SLOT_SIZE:SLOT_BASE + (i + 1) * SLOT_SIZE]


def slot_name(s):
    rec = s[RECORD:RECORD + 12]
    if struct.unpack(">I", rec[8:12])[0] != MAGIC:
        return None
    return bytes(s[NAME:NAME + 16]).split(b"\0")[0].decode("latin-1")


def decrypt(enc, seed):
    d = iq.shuffle(enc[:FILE_SIZE], seed, inverse=True)
    d = iq.apply_rng_cipher(d, seed)
    cipher_seed = struct.unpack(">i", d[CIPHER_SEED_OFF:CIPHER_SEED_OFF + 4])[0]
    d = bytearray(d)
    d[:CIPHER_SEED_OFF] = iq.xor_buffer(bytes(d[:CIPHER_SEED_OFF]), cipher_seed)
    stored = struct.unpack(">I", d[0:4])[0]
    chk = bytearray(d)
    chk[0:4] = b"\0\0\0\0"
    if iq.crc32(bytes(chk)) != stored:
        sys.exit("the character file did not decrypt (CRC mismatch): the system save is not from the "
                 "same card, or this is not a GPOE8P PSO_CHARACTER file")
    return bytes(d)


def encrypt(plain, seed):
    """TAdSinglePlyChrSelectGC::encrypt_save_data, keeping the file's own cipher seed"""
    d = bytearray(plain)
    cipher_seed = struct.unpack(">i", d[CIPHER_SEED_OFF:CIPHER_SEED_OFF + 4])[0]
    d[0:4] = b"\0\0\0\0"
    d[0:4] = struct.pack(">I", iq.crc32(bytes(d)))
    d[:CIPHER_SEED_OFF] = iq.xor_buffer(bytes(d[:CIPHER_SEED_OFF]), cipher_seed)
    e = iq.apply_rng_cipher(bytes(d), seed)
    return iq.shuffle(e, seed, inverse=False)


def parse_order(text, names):
    """screen positions 1-4 -> source slot index"""
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != VISIBLE:
        sys.exit("--order needs %d entries, one per screen position (got %d)" % (VISIBLE, len(parts)))
    src = []
    for p in parts:
        if p.lower() in ("-", "empty", ""):
            src.append(None)
        elif p.isdigit() and 1 <= int(p) <= VISIBLE:
            src.append(int(p) - 1)
        else:
            hits = [i for i, n in enumerate(names) if n is not None and n.lower() == p.lower()]
            if len(hits) != 1:
                sys.exit("--order: %r is not a position (1-%d) or the name of exactly one character"
                         % (p, VISIBLE))
            src.append(hits[0])
    used = [i for i in src if i is not None]
    if len(used) != len(set(used)):
        sys.exit("--order names a character more than once")
    for i, n in enumerate(names):
        if n is not None and i not in used:
            sys.exit("--order leaves out %s (position %d); every character must be placed" % (n, i + 1))
    for i in used:
        if names[i] is None:
            sys.exit("--order: position %d is empty; use - for an empty slot" % (i + 1))
    empties = [i for i, n in enumerate(names) if n is None]
    # an empty target takes one of the currently empty slots (their bytes are kept as they are)
    return [s if s is not None else empties.pop(0) for s in src]


def load(args):
    """returns (blob, seed, get_payload, put_payload)"""
    blob = bytearray(open(args.save, "rb").read())
    if blob[0:4] == b"GPOE":
        name = bytes(blob[8:0x28]).split(b"\0")[0]
        if name != b"PSO_CHARACTER":
            sys.exit("%s is a %s save, not PSO_CHARACTER" % (args.save, name.decode("ascii", "replace")))
        if not args.system:
            sys.exit("a character .gci needs the same card's system save: add --system SYSTEM.gci")
        sysblob = open(args.system, "rb").read()
        if bytes(sysblob[8:0x28]).split(b"\0")[0] != b"PSO_SYSTEM":
            sys.exit("%s is not a PSO_SYSTEM save" % args.system)
        seed = iq.system_serial_seed(sysblob[0x40 + iq.CARD_HEADER:])
        off = 0x40 + iq.CARD_HEADER

        def get():
            return bytes(blob[off:off + FILE_SIZE])

        def put(enc):
            blob[off:off + FILE_SIZE] = enc
        return blob, seed, get, put

    if len(blob) < 5 * iq.BLOCK or len(blob) % iq.BLOCK:
        sys.exit("%s is neither a .gci save nor a memory card image" % args.save)
    files = dict(iq.walk_card_files(bytes(blob)))
    if b"PSO_SYSTEM" not in files or b"PSO_CHARACTER" not in files:
        sys.exit("the card has no PSO_SYSTEM and PSO_CHARACTER files")
    seed = iq.system_serial_seed(files[b"PSO_SYSTEM"][iq.CARD_HEADER:])
    blocks = card_file_blocks(blob, b"PSO_CHARACTER")

    def get():
        return files[b"PSO_CHARACTER"][iq.CARD_HEADER:iq.CARD_HEADER + FILE_SIZE]

    def put(enc):
        data = bytearray(b"".join(bytes(blob[b * iq.BLOCK:(b + 1) * iq.BLOCK]) for b in blocks))
        data[iq.CARD_HEADER:iq.CARD_HEADER + FILE_SIZE] = enc
        for k, b in enumerate(blocks):            # same size, same blocks: only file contents change
            blob[b * iq.BLOCK:(b + 1) * iq.BLOCK] = data[k * iq.BLOCK:(k + 1) * iq.BLOCK]
    return blob, seed, get, put


def card_file_blocks(card, want):
    """the block chain of a card file, from the newest directory and BAT copies"""
    B = iq.BLOCK

    def newer(a, b, off):                         # GameCube rule: the copy with the higher counter
        ca = struct.unpack(">h", card[a * B + off:a * B + off + 2])[0]
        cb = struct.unpack(">h", card[b * B + off:b * B + off + 2])[0]
        return a if ((ca - cb) & 0xFFFF) < 0x8000 else b
    d = newer(1, 2, 0x1FFA)
    bat = newer(3, 4, 4)
    for e in range(127):
        ent = card[d * B + e * 0x40:d * B + (e + 1) * 0x40]
        if bytes(ent[8:0x28]).split(b"\0")[0] == want:
            blk, n = struct.unpack(">HH", ent[0x36:0x3A])
            chain = []
            for _ in range(n):
                chain.append(blk)
                blk = struct.unpack(">H", card[bat * B + 0xA + (blk - 5) * 2:bat * B + 0xC + (blk - 5) * 2])[0]
            return chain
    sys.exit("no %s on the card" % want.decode())


def show(names, title):
    print(title)
    for i, n in enumerate(names):
        print("  %d. %s" % (i + 1, n if n is not None else "(empty)"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("save", help="a card image (.raw) or a PSO_CHARACTER .gci")
    ap.add_argument("--system", help="the same card's PSO_SYSTEM .gci (for a character .gci)")
    ap.add_argument("--list", action="store_true", help="show the characters and their positions")
    ap.add_argument("--order", help="the new order, e.g. 2,1,3,4 or \"Zelda,Dr. Navi,ShadoW,falsehead\"")
    ap.add_argument("--out", help="write here instead of rewriting SAVE in place")
    args = ap.parse_args()
    if not args.list and not args.order:
        sys.exit("give --list or --order")

    blob, seed, get, put = load(args)
    plain = decrypt(get(), seed)
    names = [slot_name(slot(plain, i)) for i in range(VISIBLE)]
    show(names, "current order:")
    if not args.order:
        return

    src = parse_order(args.order, names)
    if src == list(range(VISIBLE)):
        print("RESULT: that is the current order; nothing written")
        return
    new = bytearray(plain)
    for pos, s in enumerate(src):
        new[SLOT_BASE + pos * SLOT_SIZE:SLOT_BASE + (pos + 1) * SLOT_SIZE] = slot(plain, s)
    enc = encrypt(bytes(new), seed)

    # check before writing: it decrypts, every slot is byte-for-byte its source, the rest is unchanged
    back = decrypt(enc, seed)
    for pos, s in enumerate(src):
        assert slot(back, pos) == slot(plain, s), "slot %d mismatch" % pos
    for i in range(VISIBLE, 7):
        assert slot(back, i) == slot(plain, i)
    tail = SLOT_BASE + 7 * SLOT_SIZE
    assert back[tail:] == plain[tail:], "card-wide data changed"
    show([names[s] for s in src], "new order:")

    put(enc)
    out = args.out or args.save
    if not args.out:
        root, ext = os.path.splitext(args.save)
        backup = root + ".before-reorder" + ext
        shutil.copyfile(args.save, backup)
        print("  backup: %s" % backup)
    open(out, "wb").write(bytes(blob))
    print("RESULT: wrote %s" % out)


if __name__ == "__main__":
    main()
