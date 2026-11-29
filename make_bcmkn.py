#!/usr/bin/env python3
"""Build a ready-to-import .bcmkn from a raw machine-code image or ELF.

Examples:
  python tools/make_bcmkn.py program.bin -o program.bcmkn
  python tools/make_bcmkn.py program.bin --rv64 --base 0x10000 -o program.bcmkn
  python tools/make_bcmkn.py program.elf -o program.bcmkn

The input is loaded into the interpreter's 128 KiB guest memory and the
selected NekoC interpreter work is patched with mem/config/regs/stdin/result.
The output is a normal .bcmkn suitable for the Kitten N editor or NekoC player.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import run_tests  # noqa: E402
import run_tests64  # noqa: E402

MEM_BYTES = 131072
MEM_WORDS = 32768
STACK_TOP = 131072
RISC_V = 243


def parse_elf32(path: Path) -> tuple[int, list[tuple[int, bytes, int]]]:
    data = path.read_bytes()
    if data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        raise ValueError("not a little-endian ELF32 file")
    (e_type, e_machine, e_version, e_entry, e_phoff, e_shoff, e_flags,
     e_ehsize, e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx) = struct.unpack_from("<HHIIIIIHHHHHH", data, 16)
    if e_machine != RISC_V:
        raise ValueError(f"not RISC-V (e_machine={e_machine})")
    segments: list[tuple[int, bytes, int]] = []
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags, p_align = struct.unpack_from("<IIIIIIII", data, off)
        if p_type == 1:
            segments.append((p_vaddr, data[p_offset:p_offset + p_filesz], p_memsz))
    return e_entry, segments


def parse_elf64(path: Path) -> tuple[int, list[tuple[int, bytes, int]]]:
    data = path.read_bytes()
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise ValueError("not a little-endian ELF64 file")
    e_type, e_machine, e_version = struct.unpack_from("<HHI", data, 16)
    e_entry, e_phoff, e_shoff = struct.unpack_from("<QQQ", data, 24)
    e_flags, e_ehsize, e_phentsize, e_phnum = struct.unpack_from("<IHHH", data, 48)
    if e_machine != RISC_V:
        raise ValueError(f"not RISC-V (e_machine={e_machine})")
    segments: list[tuple[int, bytes, int]] = []
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_align = struct.unpack_from("<IIQQQQQQ", data, off)
        if p_type == 1:
            segments.append((p_vaddr, data[p_offset:p_offset + p_filesz], p_memsz))
    return e_entry, segments


def parse_elf(path: Path) -> tuple[int, int, list[tuple[int, bytes, int]]]:
    data = path.read_bytes()
    if data[:4] != b"\x7fELF":
        raise ValueError("not an ELF file")
    bits = data[4]
    if bits == 1:
        entry, segments = parse_elf32(path)
        return 32, entry, segments
    if bits == 2:
        entry, segments = parse_elf64(path)
        return 64, entry, segments
    raise ValueError(f"unknown ELF class {bits}")


def find_list(doc: dict, name: str) -> dict:
    for v in doc["variables"]["variablesDict"].values():
        if v.get("type") == "list" and v.get("name") == name:
            return v
    raise KeyError(f"list {name!r} not found in interpreter work")


def main() -> int:
    ap = argparse.ArgumentParser(description="Create a runnable RISCVonKN .bcmkn from a machine-code image or ELF.")
    ap.add_argument("input", help="raw binary or ELF32/ELF64 RISC-V file")
    ap.add_argument("-o", "--out", help="output .bcmkn (default: input with .bcmkn)")
    ap.add_argument("--rv32", action="store_true", help="force RV32 (default for raw binary)")
    ap.add_argument("--rv64", action="store_true", help="force RV64")
    ap.add_argument("--base", type=lambda x: int(x, 0), default=0x10000, help="load address for raw binary")
    ap.add_argument("--entry", type=lambda x: int(x, 0), help="entry address (default: ELF entry or raw base)")
    ap.add_argument("--max-steps", type=int, help="guest instruction budget (default: 200k RV32 / 300k RV64)")
    ap.add_argument("--stack-top", type=lambda x: int(x, 0), default=STACK_TOP)
    ap.add_argument("--input", help="optional stdin data file")
    ap.add_argument("--no-build", action="store_true", help="do not rebuild the base interpreter")
    args = ap.parse_args()

    src = Path(args.input)
    if not src.is_absolute():
        src = ROOT / src
    if not src.exists():
        raise FileNotFoundError(src)
    out = Path(args.out) if args.out else src.with_suffix(".bcmkn")
    if not out.is_absolute():
        out = ROOT / out

    data = src.read_bytes()
    is_elf = data[:4] == b"\x7fELF"
    if is_elf:
        bits, entry, segments = parse_elf(src)
        if args.rv32 and args.rv64:
            raise ValueError("choose only one of --rv32/--rv64")
        if bits == 32 and args.rv64:
            raise ValueError("ELF32 input cannot be forced to RV64")
        if bits == 64 and args.rv32:
            raise ValueError("ELF64 input cannot be forced to RV32")
        rv64 = bits == 64
        if args.entry is not None:
            entry = args.entry
    else:
        if args.rv32 and args.rv64:
            raise ValueError("choose only one of --rv32/--rv64")
        rv64 = args.rv64
        if args.base < 0 or args.base + len(data) > MEM_BYTES:
            raise ValueError("raw image does not fit guest memory")
        segments = [(args.base, data, len(data))]
        entry = args.entry if args.entry is not None else args.base

    if rv64:
        if not args.no_build:
            run_tests64.ensure_tools(False)
        base_work = run_tests64.INTERP
        default_steps = 300000
        reg_count = 64
    else:
        if not args.no_build:
            run_tests.ensure_tools(False)
        base_work = run_tests.INTERP
        default_steps = 200000
        reg_count = 32

    max_steps = args.max_steps if args.max_steps is not None else default_steps
    stack_top = args.stack_top
    if stack_top <= 0 or stack_top > MEM_BYTES:
        raise ValueError(f"stack-top must be in (0, {MEM_BYTES}]")

    memory = bytearray(MEM_BYTES)
    end = 0
    for vaddr, blob, memsz in segments:
        if vaddr < 0 or vaddr + memsz > MEM_BYTES:
            raise ValueError(f"segment 0x{vaddr:x}+0x{memsz:x} does not fit 128 KiB guest memory")
        memory[vaddr:vaddr + len(blob)] = blob
        end = max(end, vaddr + memsz)
    if end > stack_top - 4096:
        raise ValueError(f"image end 0x{end:x} collides with stack below 0x{stack_top:x}")
    if entry < 0 or entry >= MEM_BYTES:
        raise ValueError(f"entry 0x{entry:x} is outside guest memory")

    words = list(struct.unpack("<%dI" % MEM_WORDS, bytes(memory)))
    doc = json.load(open(base_work, encoding="utf-8"))
    find_list(doc, "mem")["value"] = words
    heap_base = (end + 15) & ~15
    find_list(doc, "config")["value"] = [entry, max_steps, stack_top, heap_base]
    find_list(doc, "regs")["value"] = [0] * reg_count
    find_list(doc, "result")["value"] = []
    find_list(doc, "outBytes")["value"] = []
    stdin_data = b""
    if args.input:
        stdin_data = Path(args.input).read_bytes()
    find_list(doc, "stdin")["value"] = list(stdin_data)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))

    print(f"target: {'RV64IMAC' if rv64 else 'RV32IMAC'}")
    print(f"entry:  0x{entry:x}")
    print(f"image:  {len(segments)} segment(s), end 0x{end:x}")
    print(f"output: {out} ({out.stat().st_size} bytes)")
    print("import the .bcmkn into Kitten N, or run:")
    print(f"  .\\tools\\nekoc\\nekoc.exe run {out} --ticks 60 --out snapshot.json")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
