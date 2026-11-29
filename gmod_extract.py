#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GMOD 模组解压工具 —— 一个文件同时吃下 .gma 和 .bin
=====================================================

覆盖的两种输入
--------------
1) .gma  : Garry's Mod Addon，官方 gmad.exe 生成的容器格式。
           GMAD 头 + 元数据 + 文件表(路径/长度/CRC32) + 连续文件数据 + 尾部 4 字节整体 CRC。
2) .bin  : 老版 Steam Workshop（legacy addon）下载的模组，本质是
           「raw LZMA (LZMA_ALONE) 压缩过的 .gma」，常被 7-Zip 解出后还要手动改后缀。
           本工具自动识别并完成 LZMA → GMA → 解包 两步，无需 7-Zip、无需装游戏。

另外顺手兼容：改了后缀的 .gma、ZIP / TAR / GZ / BZ2 / XZ，以及有 7-Zip 时的 7z / RAR。
优先按文件头（魔数）判断，不看扩展名；头部有前缀垃圾时会扫描 GMAD 位置。

仅依赖 Python 3.8+ 标准库。用法见 README.md 或 --help。
"""

from __future__ import annotations

import argparse
import bz2
import gzip
import io
import json
import lzma
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

GMAD = b"GMAD"
def _default_out_root() -> Path:
    """默认输出根目录：优先 D:\\GMOD_Extract，没有 D 盘则退到用户目录，可用 -o 覆盖。"""
    try:
        if Path("D:/").exists():
            return Path(r"D:\GMOD_Extract")
    except OSError:
        pass
    return Path.home() / "GMOD_Extract"


DEFAULT_OUT_ROOT = _default_out_root()
DEFAULT_SUFFIXES = {".gma", ".bin", ".lzma"}
ARCHIVE_SUFFIXES = {".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".tbz2", ".xz", ".txz"}
MAX_LZMA_OUT = 2560 * 1024 * 1024      # LZMA 解压后的安全上限 2.5 GiB
UNKNOWN_SIZE = 0xFFFFFFFFFFFFFFFF

_QUIET = False


def vprint(*args, **kwargs):
    """非 quiet 模式下的详细输出。"""
    if not _QUIET:
        print(*args, **kwargs)


class ExtractError(Exception):
    """可预期、可直接展示给用户的错误。"""


# --------------------------------------------------------------------------- #
# 二进制读取小工具
# --------------------------------------------------------------------------- #
class Reader:
    __slots__ = ("data", "pos")

    def __init__(self, data: bytes, pos: int = 0):
        self.data = data
        self.pos = pos

    def take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise ExtractError(f"文件在偏移 {self.pos} 处被截断（需要 {n} 字节）")
        b = self.data[self.pos:self.pos + n]
        self.pos += n
        return b

    def u8(self) -> int:
        return self.take(1)[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def i32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.take(8))[0]

    def cstr(self, limit: int = 1 << 20) -> str:
        end = self.data.find(b"\x00", self.pos, min(len(self.data), self.pos + limit))
        if end < 0:
            raise ExtractError(f"偏移 {self.pos} 处的字符串没有 \\0 结尾")
        raw = self.data[self.pos:end]
        self.pos = end + 1
        return raw.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- #
# GMA 解析
# --------------------------------------------------------------------------- #
@dataclass
class GmaEntry:
    idx: int
    name: str
    size: int
    crc: int
    offset: int = 0          # 在数据块内的起始偏移
    crc_ok: bool = False


@dataclass
class GmaArchive:
    version: int
    steamid: int
    timestamp: int
    name: str
    description: str
    author: str
    addon_version: int
    required: str
    entries: list = field(default_factory=list)
    data_start: int = 0
    trailing: Optional[int] = None
    whole_crc_ok: bool = False
    layout: str = ""
    score: float = 0.0

    @property
    def total_size(self) -> int:
        return sum(e.size for e in self.entries)


def _read_entry_table(r: Reader, data: bytes):
    entries: list = []
    while True:
        idx = r.u32()
        if idx == 0:
            break
        name = r.cstr()
        size = r.u64()
        crc = r.u32()
        # 错误的头部布局通常会把二进制字节当文件名，直接判废
        if not name or len(name) > 4096 or any(ord(c) < 0x20 for c in name):
            raise ExtractError("文件表里出现非法文件名，头部布局不匹配")
        entries.append(GmaEntry(idx, name, size, crc))
        if len(entries) > 200000:
            raise ExtractError("文件表条目过多，疑似损坏")
    return entries, r.pos


def _try_layout(data: bytes, version: int, steamid: int, timestamp: int,
                start: int, nstrings: int, layout: str) -> Optional[GmaArchive]:
    """尝试一种头部布局；返回按可信度打分的候选，失败返回 None。"""
    try:
        r = Reader(data, start)
        strings = [r.cstr() for _ in range(nstrings)]
        addon_version = r.i32() if nstrings else 0
        entries, data_start = _read_entry_table(r, data)
        total = sum(e.size for e in entries)
        end = data_start + total
        if end > len(data):
            return None

        # 逐文件校验 CRC32，用命中率区分正确布局与错位的布局
        view = memoryview(data)
        offset = 0
        hits = 0
        for e in entries:
            e.offset = offset
            e.crc_ok = (zlib.crc32(view[data_start + offset:data_start + offset + e.size]) & 0xffffffff) == e.crc
            hits += e.crc_ok
            offset += e.size

        trailing = None
        whole_ok = False
        if len(data) - end >= 4:
            trailing = struct.unpack_from("<I", data, end)[0]
            whole = zlib.crc32(view[:end]) & 0xffffffff
            whole_ok = (trailing == whole)
            if trailing == 0:            # 部分第三方打包器写占位 0
                whole_ok = True

        idx_ok = all(e.idx == i + 1 for i, e in enumerate(entries))
        score = (hits / len(entries) * 100) if entries else 50.0
        if whole_ok:
            score += 20
        if idx_ok:
            score += 5
        if len(data) - end == 4:
            score += 3
        if nstrings == 4:               # 现行 gmad 布局优先
            score += 1
        if entries and hits == 0 and not whole_ok:
            score -= 30                 # 全不吻合，基本是错位解析

        if nstrings == 4:
            required, name, desc, author = strings
        elif nstrings == 3:
            required, name, desc, author = "", strings[0], strings[1], strings[2]
        else:
            required = name = desc = author = ""

        return GmaArchive(version, steamid, timestamp, name, desc, author,
                          addon_version, required, entries, data_start,
                          trailing, whole_ok, layout, score)
    except (ExtractError, struct.error, ValueError):
        return None


def parse_gma(data: bytes, offset: int = 0) -> GmaArchive:
    """解析 GMA；自动兼容 v1（无元数据）和 v2/v3（含/不含填充字节）几种变体。"""
    r = Reader(data, offset)
    if r.take(4) != GMAD:
        raise ExtractError("不是 GMA 文件（缺少 GMAD 文件头）")
    version = r.u8()
    steamid = r.u64()
    timestamp = r.u64()
    start = r.pos

    layouts = [(4, "v2/3 + 填充(required content) + 元数据")]
    layouts.append((3, "v2/3 无填充字节"))
    if version <= 1:
        layouts.insert(0, (0, "v1 无元数据"))

    candidates = [c for (n, label) in layouts
                  if (c := _try_layout(data, version, steamid, timestamp, start, n, label))]
    if not candidates:
        raise ExtractError("GMA 头部/文件表解析失败，文件可能损坏或使用了未知的私有变体")
    best = max(candidates, key=lambda a: a.score)
    if best.score < 30:
        print(f"  ! 警告：未找到完全可信的头部布局（匹配度 {best.score:.0f}），"
              f"已按 {best.layout} 尽力解包", file=sys.stderr)
    return best


def gma_meta_lines(arc: GmaArchive) -> list:
    ts = ""
    try:
        ts = datetime.fromtimestamp(arc.timestamp, timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        ts = str(arc.timestamp)
    lines = [
        f"格式版本 : GMAD v{arc.version}（{arc.layout}）",
        f"模组名称 : {arc.name or '(空)'}",
        f"作者     : {arc.author or '(空)'}  |  SteamID64: {arc.steamid}",
        f"打包时间 : {ts}  |  模组版本: {arc.addon_version}",
        f"文件数   : {len(arc.entries)}  |  原始大小: {fmt_size(arc.total_size)}",
    ]
    if arc.required:
        lines.append(f"依赖内容 : {arc.required}")
    if arc.description:
        lines.append(f"描述(JSON): {arc.description[:300]}")
    if arc.trailing is not None:
        if arc.trailing == 0:
            state = "占位 0（部分打包器不写校验）"
        elif arc.whole_crc_ok:
            state = "校验通过"
        else:
            state = "与内容不一致（不影响解包）"
        lines.append(f"整体CRC32: {state}")
    return lines


def write_addon_json(arc: GmaArchive, outdir: Path, disabled: bool) -> None:
    """按官方 addon.json 结构落一份，方便之后用 gmad.exe 重新打包。"""
    if disabled:
        return
    target = outdir / "addon.json"
    if target.exists():
        return
    doc = {}
    try:
        parsed = json.loads(arc.description)
        if isinstance(parsed, dict):
            doc.update(parsed)
    except (json.JSONDecodeError, TypeError):
        pass
    doc["title"] = arc.name or outdir.name
    target.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- #
# 路径安全 / 输出
# --------------------------------------------------------------------------- #
_INVALID_WIN = re.compile(r'[<>:"|?*\x00-\x1f]')


def safe_rel(name: str) -> str:
    """把归档内路径收敛到输出目录内，防 .. / 绝对路径 / 盘符穿越。"""
    name = name.replace("\\", "/")
    name = re.sub(r"^[A-Za-z]:", "", name)
    parts = []
    for part in name.split("/"):
        if part in ("", ".", ".."):
            continue
        part = _INVALID_WIN.sub("_", part).rstrip(" .")
        if part:
            parts.append(part)
    return "/".join(parts) or "_unnamed"


def write_entry(outdir: Path, name: str, payload, force: bool) -> Path:
    rel = safe_rel(name)
    dest = outdir.joinpath(*rel.split("/"))
    if dest.exists() and not force:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as f:
        f.write(payload)
    return dest


def unique_dir(base: Path, force: bool) -> Path:
    if force or not base.exists():
        return base
    i = 1
    while True:
        cand = base.with_name(f"{base.name}_{i}")
        if not cand.exists():
            return cand
        i += 1


_STEAM_ADDON_DIR = re.compile(r"(?:^|[\\/])(\d{6,})(?:[\\/])")


def addon_id_of(src) -> str:
    """从源文件路径里提取创意工坊 addon id。

    SteamCMD 的落地结构固定为 workshop/content/<AppID>/<物品ID>/...，
    因此路径里那段 6 位以上的纯数字目录名就是 addon id。
    取不到时原样返回文件名（不含后缀），保证任何输入都能得到合法目录名。
    """
    try:
        parts = [x for x in Path(src).resolve().parts if x]
    except OSError:
        parts = [x for x in Path(src).parts if x]
    # 首选：SteamCMD 固定结构 workshop/content/<AppID>/<物品ID>/...
    for i, part in enumerate(parts):
        if not part.isdigit() or len(part) < 6:
            continue
        if i >= 2 and parts[i - 2].lower() == "workshop" and parts[i - 1].lower() == "content":
            return part
    # 次选：已解压到同名目录后再处理（D:\GMOD_Extract\2910505837\xxx.bin）
    for part in reversed(parts[:-1]):
        if part.isdigit() and len(part) >= 6:
            return part
    # 兜底：文件名本身就是 addon id（2910505837.bin / 2910505837_1.bin）
    stem = Path(src).stem
    m = re.match(r"(\d{6,})(?:[_.].*)?$", stem)
    if m:
        return m.group(1)
    return stem


def resolve_outdir(src, opts) -> Path:
    """决定输出目录：输出到根目录下的 addon id 子目录，重名自动加 __1/__2，不覆盖已有结果。"""
    root = Path(opts.out) if opts.out else DEFAULT_OUT_ROOT
    name = getattr(opts, "name", None) or addon_id_of(src)
    if name != Path(src).stem:
        vprint(f"  · 输出目录采用 addon id：{name}")
    if opts.force:
        return root / name
    cand = root / name
    if not cand.exists():
        return cand
    i = 1
    while True:
        nxt = root / f"{name}__{i}"
        if not nxt.exists():
            return nxt
        i += 1


def fmt_size(n: int) -> str:
    v = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if v < 1024 or unit == "GiB":
            return f"{v:.0f} B" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024.0
    return f"{v:.1f} GiB"


# --------------------------------------------------------------------------- #
# 魔数识别 / 各格式解包
# --------------------------------------------------------------------------- #
def looks_like_raw_lzma(b: bytes) -> bool:
    if len(b) < 14:
        return False
    props = b[0]
    # props = (pb*5 + lp)*9 + lc；LZMA 约束 lc+lp <= 4
    pb, rem = divmod(props, 45)
    lp, lc = divmod(rem, 9)
    if pb > 4 or lp > 4 or lc > 8 or lc + lp > 4:
        return False
    dict_size = struct.unpack_from("<I", b, 1)[0]
    if not (4096 <= dict_size <= (1 << 30)) or (dict_size & (dict_size - 1)):
        return False                      # 字典大小一般是 2 的幂
    declared = struct.unpack_from("<Q", b, 5)[0]
    if declared != UNKNOWN_SIZE and declared > (1 << 33):
        return False
    return True


def sniff(data: bytes) -> str:
    if data.startswith(GMAD):
        return "gma"
    if data.startswith(b"PK\x03\x04") or data.startswith(b"PK\x05\x06") or data.startswith(b"PK\x07\x08"):
        return "zip"
    if data.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7z"
    if data.startswith(b"Rar!\x1a\x07\x00") or data.startswith(b"Rar!\x1a\x07\x01\x00"):
        return "rar"
    if data.startswith(b"\x1f\x8b"):
        return "gzip"
    if data.startswith(b"BZh"):
        return "bzip2"
    if data.startswith(b"\xfd7zXZ\x00"):
        return "xz"
    if len(data) > 262 and data[257:262] == b"ustar":
        return "tar"
    # 带前缀字节的裸 GMA：先于 LZMA 判断，避免前缀被误当成 LZMA 头
    if not data.startswith(GMAD) and GMAD in data[:65536]:
        return "prefixed-gma"
    if looks_like_raw_lzma(data):
        return "lzma"
    return "unknown"


def lzma_alone_decompress(data: bytes) -> bytes:
    d = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE,
                              memlimit=512 * 1024 * 1024)
    try:
        out = d.decompress(data, max_length=MAX_LZMA_OUT)
    except lzma.LZMAError as e:
        raise ExtractError(f"LZMA 解压失败：{e}") from e
    if not d.eof:
        raise ExtractError("LZMA 数据流未正常结束（文件可能不完整）")
    return out


def fix_zip_name(name: str, encoding: Optional[str]) -> str:
    """ZIP 未标记 UTF-8 时，zipfile 会按 cp437 解码；尝试修复中文 GBK 名。"""
    if encoding:
        try:
            return name.encode("cp437").decode(encoding)
        except (UnicodeEncodeError, UnicodeDecodeError, LookupError):
            return name
    try:
        return name.encode("cp437").decode("gbk")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def extract_zip(data: bytes, outdir: Path, opts) -> int:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        members = [i for i in zf.infolist() if not i.is_dir()]
        for info in members:
            name = info.filename
            if not (info.flag_bits & 0x800):
                name = fix_zip_name(name, opts.zip_encoding)
            try:
                write_entry(outdir, name, zf.read(info), opts.force)
            except (RuntimeError, zipfile.BadZipFile) as e:
                raise ExtractError(f"ZIP 成员 {info.filename!r} 解压失败：{e}") from e
    return len(members)


def extract_tarish(data: bytes, outdir: Path, opts) -> Optional[int]:
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
            count = 0
            for m in tf.getmembers():
                if not m.isfile():
                    continue
                f = tf.extractfile(m)
                if f is None:
                    continue
                write_entry(outdir, m.name, f.read(), opts.force)
                count += 1
            return count
    except tarfile.TarError:
        return None


def external_extract(data: bytes, src: Optional[Path], outdir: Path, kind: str) -> int:
    """7z / RAR：优先 Python 可选库，其次调用本机 7-Zip。"""
    if kind == "7z":
        try:
            import py7zr  # type: ignore
            with py7zr.SevenZipFile(io.BytesIO(data)) as z:
                z.extractall(path=str(outdir))
            return sum(1 for _ in outdir.rglob("*") if _.is_file())
        except ImportError:
            pass
    if kind == "rar":
        try:
            import rarfile  # type: ignore
            tmp = _temp_file(data, src, ".rar")
            with rarfile.RarFile(str(tmp)) as rf:
                rf.extractall(path=str(outdir))
                return len(rf.namelist())
        except ImportError:
            pass

    exe = shutil.which("7z") or shutil.which("7za")
    if not exe and os.name == "nt":
        for p in (r"C:\Program Files\7-Zip\7z.exe",
                  r"C:\Program Files (x86)\7-Zip\7z.exe"):
            if Path(p).exists():
                exe = p
                break
    if not exe:
        raise ExtractError("检测到 7z/RAR，但本机没有 7-Zip，也未安装 py7zr/rarfile。"
                           "安装 7-Zip 或执行 pip install py7zr 后重试")
    tmp = _temp_file(data, src, ".7z" if kind == "7z" else ".rar")
    proc = subprocess.run([exe, "x", "-y", f"-o{outdir}", str(tmp)],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise ExtractError(f"7-Zip 解压失败：{(proc.stderr or proc.stdout).strip()[:400]}")
    return sum(1 for _ in outdir.rglob("*") if _.is_file())


def _temp_file(data: bytes, src: Optional[Path], suffix: str) -> Path:
    """需要落盘给外部程序时，写同目录临时文件。"""
    base = src.parent if src else Path.cwd()
    p = base / (f"._gmod_extract_{os.getpid()}{suffix}")
    p.write_bytes(data)
    return p


# --------------------------------------------------------------------------- #
# 主分发
# --------------------------------------------------------------------------- #
def list_contents(data: bytes, label: str, depth: int = 0) -> list:
    """--list 用：返回 (说明行列表, [(文件名, 大小, CRC状态)])"""
    kind = sniff(data)
    if kind == "prefixed-gma":
        return list_contents(data[data.find(GMAD):], label, depth)
    if kind == "lzma":
        if depth >= 4:
            raise ExtractError("嵌套层数过多")
        return list_contents(lzma_alone_decompress(data), label + " -> GMA", depth + 1)
    if kind == "gma":
        arc = parse_gma(data)
        return gma_meta_lines(arc), [(e.name, e.size, "OK" if e.crc_ok else "CRC不符") for e in arc.entries]
    if kind == "zip":
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return [f"ZIP 压缩包，共 {len(zf.infolist())} 项"], [(i.filename, i.file_size, "-") for i in zf.infolist()]
    if kind in ("gzip", "bzip2", "xz", "tar"):
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
                return [f"TAR 归档，共 {len(tf.getmembers())} 项"], [(m.name, m.size, "-") for m in tf.getmembers()]
        except tarfile.TarError:
            pass
        payload = {"gzip": gzip.decompress, "bzip2": bz2.decompress,
                   "xz": lambda b: lzma.decompress(b, format=lzma.FORMAT_XZ)}[kind](data)
        return list_contents(payload, label, depth + 1)
    if kind in ("7z", "rar"):
        return [f"{kind.upper()} 压缩包（列出内容需本机 7-Zip）"], []
    return [f"未识别格式（{label}）"], []


def process_bytes(data: bytes, label: str, outdir: Path, opts,
                  src: Optional[Path] = None, depth: int = 0) -> str:
    """识别 -> 解压 -> 落盘，返回给用户的摘要。"""
    if depth > 5:
        raise ExtractError("嵌套压缩层数过多，已停止")
    kind = sniff(data)

    if kind == "prefixed-gma":
        off = data.find(GMAD)
        vprint(f"  · 检测到 {off} 字节前缀，从 GMAD 头开始解析")
        return process_bytes(data[off:], label, outdir, opts, src, depth + 1)

    if kind == "lzma":
        vprint("  · legacy .bin：raw LZMA 流解压")
        try:
            raw = lzma_alone_decompress(data)
        except ExtractError:
            # 误判兜底：若后面藏着裸 GMAD，就改按带前缀的 GMA 处理
            off = data.find(GMAD)
            if off > 0:
                vprint(f"  · LZMA 头不成立，改用偏移 {off} 处的 GMAD 头")
                return process_bytes(data[off:], label, outdir, opts, src, depth + 1)
            raise
        if opts.save_gma and src is not None:
            # 中间 GMA 也落在输出根目录下，不往源文件旁边写
            gma_root = Path(opts.out) if opts.out else DEFAULT_OUT_ROOT
            gma_root.mkdir(parents=True, exist_ok=True)
            gma_path = gma_root / f"{src.stem}.gma"
            if gma_path.exists() and not opts.force:
                i = 1
                while gma_path.exists():
                    gma_path = gma_root / f"{src.stem}_{i}.gma"
                    i += 1
            if not gma_path.exists() or opts.force:
                gma_path.write_bytes(raw)
                vprint(f"  · 已另存解出的 GMA：{gma_path}")
        return process_bytes(raw, label, outdir, opts, src, depth + 1)

    if kind == "gma":
        arc = parse_gma(data)
        for line in gma_meta_lines(arc):
            vprint(f"  | {line}")
        view = memoryview(data)
        bad = 0
        renamed = 0
        for e in arc.entries:
            a = arc.data_start + e.offset
            before = e.name.replace("\\", "/")
            write_entry(outdir, e.name, view[a:a + e.size], opts.force)
            if safe_rel(e.name) != before.lstrip("/").lstrip("\\"):
                renamed += 1
            if not e.crc_ok:
                bad += 1
        write_addon_json(arc, outdir, opts.no_addon_json)
        msg = f"GMA 解出 {len(arc.entries)} 个文件 / {fmt_size(arc.total_size)}"
        if bad:
            msg += f"，{bad} 个文件 CRC 不符（已保留内容，请留意）"
        if renamed:
            msg += f"，{renamed} 个路径被安全规范化"
        return msg

    if kind == "zip":
        n = extract_zip(data, outdir, opts)
        return f"ZIP 解出 {n} 个文件"

    if kind in ("gzip", "bzip2", "xz", "tar"):
        n = extract_tarish(data, outdir, opts)
        if n is not None:
            return f"TAR 归档解出 {n} 个文件"
        payload = {"gzip": gzip.decompress, "bzip2": bz2.decompress,
                   "xz": lambda b: lzma.decompress(b, format=lzma.FORMAT_XZ)}[kind](data)
        vprint(f"  · {kind} 单流解压 -> {sniff(payload)}")
        return process_bytes(payload, label, outdir, opts, src, depth + 1)

    if kind in ("7z", "rar"):
        n = external_extract(data, src, outdir, kind)
        return f"{kind.upper()} 解出 {n} 个文件"

    # 兜底 1：头部启发式没认出来时，放宽条件再试一次 raw LZMA
    # （兼容非 2 的幂字典、少见 props 的老版创意工坊包）
    if len(data) >= 14:
        try:
            raw = lzma_alone_decompress(data)
            if raw.startswith(GMAD) or sniff(raw) != "unknown":
                vprint("  · 按宽松条件识别为内嵌 raw LZMA 流")
                return process_bytes(raw, label, outdir, opts, src, depth + 1)
        except ExtractError:
            pass

    # 兜底 2：某些 .bin 头部有自定义包装，扫描 LZMA props 或 GMAD
    pos = data.find(b"\x5d\x00\x00\x00")
    if pos > 0 and looks_like_raw_lzma(data[pos:]):
        vprint(f"  · 在偏移 {pos} 处发现内嵌 LZMA 流")
        return process_bytes(data[pos:], label, outdir, opts, src, depth + 1)
    raise ExtractError(f"无法识别文件格式（头 16 字节: {data[:16].hex()}）。"
                       "若这是加密/私有容器，请先用对应工具解密")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def collect_files(paths: list, opts) -> list:
    suffixes = set(DEFAULT_SUFFIXES)
    if opts.all_archives:
        suffixes |= ARCHIVE_SUFFIXES
    out = []
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            it = p.rglob("*") if opts.recursive else p.glob("*")
            vprint(f"[扫描] {p}（{'递归全部子目录' if opts.recursive else '仅当前层'}）")
            for f in it:
                if f.is_file() and (opts.all_files or f.suffix.lower() in suffixes):
                    out.append(f)
        else:
            print(f"! 路径不存在，跳过：{p}", file=sys.stderr)
    # 去重并排序，保证输出稳定
    return sorted(set(out), key=lambda p: str(p).lower())


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="gmod_extract.py",
        description="GMOD 模组解压工具：.gma 与 legacy .bin（LZMA 压缩的 GMA）通吃，"
                    "兼容 ZIP/TAR/7z/RAR，按文件头识别，不依赖扩展名。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  python gmod_extract.py 2910505837.bin            # 解到 D:\\GMOD_Extract\\2910505837\\（用 addon id 命名）
  python gmod_extract.py addon.gma                 # 取不到 id 时退回 D:\\GMOD_Extract\\addon\\
  python gmod_extract.py 123456789.bin            # 自动 LZMA -> GMA -> 解包
  python gmod_extract.py ./addons                 # 扫目录（默认递归所有子文件夹），统一进 D:\\GMOD_Extract
  python gmod_extract.py -R ./addons              # 只扫这一层，不进子文件夹
  python gmod_extract.py -o ./out addon.gma       # 临时换到别的输出目录
  python gmod_extract.py -l addon.gma             # 只看内容/校验，不落盘
  python gmod_extract.py --save-gma legacy.bin    # 顺手留一份 .gma
  gmod_extract.bat addon.gma                      # Windows 直接把文件拖到 bat 上
""")
    p.add_argument("paths", nargs="+", help="一个或多个 .gma/.bin 文件，或目录")
    p.add_argument("-o", "--out", "--output", dest="out",
                   help=f"输出目录；缺省为 {DEFAULT_OUT_ROOT}（单输入时直接解到该目录，多个输入时作为父目录）。"
                        "GUI 调用用的 --output 与 -o/--out 等价")
    p.add_argument("-r", "--recursive", dest="recursive", action="store_true", default=True,
                   help="目录模式递归扫描子目录（默认开启，扫所有层级）")
    p.add_argument("-R", "--no-recursive", dest="recursive", action="store_false",
                   help="只扫目录下这一层，不进子文件夹")
    p.add_argument("--all-archives", action="store_true", help="目录模式把 zip/7z/rar/tar 等也纳入扫描")
    p.add_argument("--all-files", action="store_true", help="目录模式不按后缀过滤（逐个嗅探）")
    p.add_argument("-l", "--list", action="store_true", help="只列出内容与校验信息，不解压")
    p.add_argument("-f", "--force", action="store_true", help="覆盖已有文件；默认自动换用 _1/_2 目录")
    p.add_argument("--save-gma", action="store_true", help="legacy .bin 解出的 GMA 另存为同名 .gma")
    p.add_argument("--no-addon-json", action="store_true", help="不在输出目录生成 addon.json")
    p.add_argument("--zip-encoding", help="ZIP 非 UTF-8 文件名编码，如 gbk / cp936 / shift_jis")
    p.add_argument("--name", default=None, help="强制指定输出目录名（覆盖自动识别的 addon id）")
    p.add_argument("--use-filename", action="store_true",
                   help="关闭 addon id 命名，退回用解压文件的文件名做目录名")
    p.add_argument("-q", "--quiet", action="store_true", help="只打印每份文件的最终摘要")
    return p


def main(argv: Optional[list] = None) -> int:
    global _QUIET
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass
    opts = build_parser().parse_args(argv)
    _QUIET = opts.quiet
    files = collect_files(opts.paths, opts)
    if not files:
        print("没有找到可处理的文件。目录模式默认递归扫全部子文件夹，且只认 .gma/.bin/.lzma，"
              "可加 --all-archives 或 --all-files 放宽。", file=sys.stderr)
        return 1

    ok = fail = 0
    for src in files:
        vprint(f"\n[{src.name}]  ({fmt_size(src.stat().st_size)})")
        try:
            data = src.read_bytes()
        except OSError as e:
            print(f"  ! 读取失败：{e}", file=sys.stderr)
            fail += 1
            continue

        if opts.list:
            try:
                meta, entries = list_contents(data, src.name)
                for line in meta:
                    print(f"  | {line}")
                for name, size, crc in entries:
                    print(f"    {fmt_size(size):>10}  {crc:<8}  {name}")
                ok += 1
            except ExtractError as e:
                print(f"  ! {e}", file=sys.stderr)
                fail += 1
            continue

        # 一律落到 <输出根>\<addon id>\（取不到 id 才退回文件名），不再用解压文件的文件名
        outdir = resolve_outdir(src, opts)
        try:
            outdir.mkdir(parents=True, exist_ok=True)
            summary = process_bytes(data, src.name, outdir, opts, src=src)
            print(f"  ✓ {summary}  ->  {outdir}")
            ok += 1
        except (ExtractError, OSError, ValueError, struct.error, lzma.LZMAError) as e:
            print(f"  ! {e}", file=sys.stderr)
            fail += 1
        finally:
            # 清掉给外部程序用的临时文件
            for ext in (".7z", ".rar"):
                tmp = src.parent / f"._gmod_extract_{os.getpid()}{ext}"
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass

    print(f"\n完成：成功 {ok} 个，失败 {fail} 个。")
    if fail:
        print("提示：.bin 应为老版创意工坊的 LZMA 压缩 GMA；若文件来自网盘且被二次打包，"
              "可先用 7-Zip 解开外层再喂给本工具。")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
