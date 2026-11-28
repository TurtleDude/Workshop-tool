# -*- coding: utf-8 -*-
"""
Steam Workshop Collection / Item Download Script Generator (GUI) v114514
=====================================================================
Zero third-party dependencies. Standard library only.

v2.4 changes
------------
  * Every output goes under ONE root folder (area 0). Downstream paths are
    auto-derived from it, so you no longer retype the same prefix three
    times and mistyped roots can no longer desync verification/unpacking.
  * Every "Browse" button now filters by what the field actually expects:
        file fields  -> *.txt / *.py / *.exe (never a generic "all files")
        dir  fields  -> directories only (a file cannot be selected)
    Previously every browse opened a *.py-only dialog, so picking a folder
    or an ids.txt was impossible -> "选择" looked broken.
  * Inputs are grouped into labelled columns (0-5) and every row carries an
    inline hint saying what it decides, what to fill, and when it is used.
    Hovering any widget shows the same explanation as a tooltip.

v2.5 changes
------------
  * Settings persistence: paths / AppID / parse source / content type /
    proxy are saved to %%APPDATA%%\\workshop_tool\\settings.json and
    restored on the next launch, so nothing has to be retyped. Saved on
    every path pick and on window close; 「立即保存设置」 forces a write.
  * Primary parse path switched to the Steamcommunity workshop page, with
    the Web API kept as an automatic fallback (and vice versa per choice).

v2.2 changes
------------
  * A dedicated "single mod" entry (area 1B) that calls
    GetPublishedFileDetails directly. It performs NO type detection and
    NO fallback: a collection link goes to area 1, a single item link
    goes to area 1B, the user decides.
  * Outputs are split by kind:
        <outdir>/collections/<CollectionID>_<Name>/
        <outdir>/items/<ItemID>_<Name>/
    so collection results and single-item results never mix.

Features:
  1. Input collection link / ID -> call the Steam Web API and parse every item
  1B. Input a single item link / ID -> resolve that one item only
  2. Fetch titles and consumer_app_id in batches (100 ids per request)
  3. Generate a script that can be fed directly to SteamCMD
  4. Output goes to "<root>/<kind>/<ID>_<Name>/":
       ids.txt (plain IDs) / collection.json / download_mods.txt
  5. Post-download verification against steamapps/workshop/content:
       verification report / missing ID list / retry script (failures only)
  6. Optional one-click unpacking through a sibling gmod_extract.py

Dependencies:
  None. Python 3.8+ with the standard library (tkinter included) is enough.

Usage:
  python workshop_tool.py
  python workshop_tool.py item 2646150977
  python workshop_tool.py collection 2646150977
"""

import os
import re
import io
import sys
import ssl
import time
import json
import uuid
import queue
import shutil
import socket
import threading
import webbrowser
import subprocess
import urllib.parse
import urllib.request
import urllib.error
from typing import Optional, Tuple, List, Dict, Any, Callable
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

# --- Minimal logging bridge so the module stays usable without the GUI ---
import logging

log = logging.getLogger("workshop_tool")
if not log.handlers:
    logging.basicConfig(level=logging.INFO, format="%(message)s")

VERSION = "114514"
API_COLLECTION = "https://api.steampowered.com/ISteamRemoteStorage/GetCollectionDetails/v1/"
API_DETAILS = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
API_DETAILS_FALLBACK = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"

# --- Web (HTML) endpoints: the fallback path when the API host is blocked --
WEB_BASE = "https://steamcommunity.com"
WEB_ITEM = WEB_BASE + "/workshop/filedetails/?id={}"
WEB_COLLECTION = WEB_BASE + "/workshop/filedetails/?id={}"
WEB_HOSTS = (WEB_BASE, "https://steamcommunity.com")

SOURCE_WEB = "web"
SOURCE_API = "api"
DEFAULT_APP_ID = 4000  # Garry's Mod, fallback when consumer_app_id is missing
DEFAULT_TIMEOUT = 30
USER_AGENT = "workshop-tool/{} (+https://steamcommunity.com)".format(VERSION)
FORM_MULTIPART = "multipart/form-data"
FORM_URLENCODED = "application/x-www-form-urlencoded"

# --- Output subfolders, one per kind, so results never mix ---------------
DIR_COLLECTIONS = "collections"
DIR_ITEMS = "items"

# --- Settings persistence -------------------------------------------------
# Paths / AppID / source / proxy survive restarts, so nothing has to be
# retyped. Stored as plain JSON next to the usual Windows config dir; a
# same-directory fallback keeps the script portable when %APPDATA% is
# unavailable (e.g. a portable Python or a network share).
# ------------------------- i18n -------------------------
"""UI strings only. Log lines and generated files stay English on
purpose: a SteamCMD script or a pasted log must stay readable for
anyone, regardless of the language the UI is displayed in.
"""
STRINGS: Dict[str, Dict[str, str]] = {
    "zh": {
        "app_title": "Steam 创意工坊下载脚本生成器 v{}",
        "tab_1": "① 解析与生成", "tab_3": "③ 路径说明 / 高级", "tab_4": "④ 字段速查表",
        "lang_label": "界面语言：", "btn_save_cfg": "立即保存设置",
        "btn_parse": "解析并生成", "btn_browse": "选择", "btn_open": "浏览",
        "grp_input": "链接 / ID 输入",
        "hint_1a": "① 合集入口 → 产物落盘：collections/<合集ID>_<合集名>/   支持完整链接、?id=、纯数字 ID",
        "hint_1b": "①B 单模组入口 → 产物落盘：items/<模组ID>_<模组名>/   和合集结果分开存放，不会混淆",
        "grp_out": "② 输出根目录（唯一必填的路径）",
        "hint_out": "所有产物都放在这个根目录下，并按类型自动分子文件夹：\n"
                    "  <根目录>\\collections\\<ID>_<名字>\\\n"
                    "  <根目录>\\items\\<ID>_<名字>\\\n"
                    "下面的 ④ 校验目录、⑤ 解包根目录都会自动跟着它走。",
        "ph_out": "填 SteamWKF 这类工作目录，例如 D:\\steamcmd\\SteamWKF",
        "lbl_appid": "AppID：", "lbl_source": "解析来源：", "lbl_post": "提交方式：",
        "lbl_proxy": "代理地址：",
        "hint_proxy": "（留空=跟随系统；手动指定示例 127.0.0.1:7890）",
        "log_intro": "日志：解析、写文件、校验和解包的进度都会显示在这里。",
        "p3_title": "每个路径是干嘛的（鼠标悬停任意控件有详细说明）",
        "p3_a": "【A 输出根目录】解析结果写到这里",
        "p3_a_hint": "决定：① / ①B 解析出来的文件夹落在哪。\n"
                     "自动产生 collections\\ 和 items\\ 两个子目录。\n"
                     "④ 校验目录留空时，也用这个目录。",
        "p3_a_ph": "例：D:\\steamcmd\\SteamWKF",
        "p3_b": "【B SteamCMD 根目录】steamcmd.exe 所在文件夹",
        "p3_b_hint": "决定：④ 校验时去哪里找已下载的文件。\n"
                     "程序会在它下面拼 steamapps\\workshop\\content\\4000\\<ID>。\n"
                     "必须选到含 steamcmd.exe 和 steamapps 那一层，例如 D:\\steamcmd。\n"
                     "留空 = 自动用 A 的上一级。",
        "p3_b_ph": "例：D:\\steamcmd   （不是 D:\\steamcmd\\steamapps\\...）",
        "p3_c": "【C 解包脚本】gmod_extract.py",
        "p3_c_hint": "决定：⑤ 用哪个脚本把 .gma 解成 materials / models。\n"
                     "选 .py 文件，不是文件夹。留空时会自动找 A 同目录下的 gmod_extract.py。",
        "p3_c_ph": "例：D:\\steamcmd\\SteamWKF\\gmod_extract.py",
        "p3_d": "【D 解包输出目录】解出来的文件夹放哪",
        "p3_d_hint": "决定：⑤ 解包产物（materials\\、models\\ 等）的落地位置。\n"
                     "留空 = 自动用 A 同级的 GMOD_Extract。",
        "p3_d_ph": "例：D:\\GMOD_Extract",
        "p3_skip": "跳过已解包的目录", "p3_verify": "开始校验",
        "p3_only": "只解包缺失的", "p3_extract": "一键解包",
        "p3_ids": "④ 校验：单文件 ID 清单（可选，留空自动用上一步的 ids.txt）",
        "p3_ids_hint": "决定：④ 拿哪份 ID 清单去和磁盘比对。\n"
                       "必须是纯 ID 的 txt（一行一个数字），不是 SteamCMD 脚本。\n"
                       "留空 = 自动用 A 里最近一次解析生成的 ids.txt。",
        "p3_ids_ph": "例：D:\\steamcmd\\SteamWKF\\items\\2646150977_...\\ids.txt",
        "p3_log": "校验 / 解包日志显示在这里。",
        "dlg_dir": "选择文件夹", "dlg_file": "选择文件",
        "log_start": "=== 工坊脚本生成器 v{} 启动 ===",
        "log_hover": "提示：鼠标悬停任意输入框 / 按钮可看到它的作用说明。",
        "log_cfg_read": "· 已读取上次的设置：{}", "log_cfg_saved": "· 设置已保存：{}",
        "log_lang": "· 界面语言已切换为：{}",
        "lang_name_zh": "中文 (Zh)", "lang_name_en": "English",
    },
    "en": {
        "app_title": "Steam Workshop Download Script Generator v{}",
        "tab_1": "1. Parse & Generate", "tab_3": "3. Path Reference / Advanced",
        "tab_4": "4. Field Cheatsheet",
        "lang_label": "UI Language: ", "btn_save_cfg": "Save Settings Now",
        "btn_parse": "Parse & Generate", "btn_browse": "Select", "btn_open": "Browse",
        "grp_input": "Link / ID input",
        "hint_1a": "1A Collection -> collections/<CollID>_<Name>/   full link, ?id= or bare numeric ID",
        "hint_1b": "1B Single item -> items/<ItemID>_<Name>/   kept separate from collection results",
        "grp_out": "2. Output root (the only required path)",
        "hint_out": "Everything lands under this root, split by kind:\n"
                    "  <root>\\collections\\<ID>_<name>\\\n"
                    "  <root>\\items\\<ID>_<name>\\\n"
                    "The verification dir (4) and unpack root (5) follow it automatically.",
        "ph_out": "A working dir such as D:\\steamcmd\\SteamWKF",
        "lbl_appid": "AppID: ", "lbl_source": "Source: ", "lbl_post": "Post: ",
        "lbl_proxy": "Proxy: ",
        "hint_proxy": "(blank = follow system; e.g. 127.0.0.1:7890)",
        "log_intro": "Log: parse / write / verify / unpack progress appears here.",
        "p3_title": "What each path does (hover any control for details)",
        "p3_a": "[A Output root] where parsed results go",
        "p3_a_hint": "Decides: where folders from 1A / 1B land.\n"
                     "Creates collections\\ and items\\ automatically.\n"
                     "Also used by verification (4) when left blank.",
        "p3_a_ph": "e.g. D:\\steamcmd\\SteamWKF",
        "p3_b": "[B SteamCMD root] folder containing steamcmd.exe",
        "p3_b_hint": "Decides: where verification (4) looks for downloaded files.\n"
                     "Appends steamapps\\workshop\\content\\4000\\<ID> under it.\n"
                     "Must be the layer with steamcmd.exe AND steamapps, e.g. D:\\steamcmd.\n"
                     "Blank = use the parent of A.",
        "p3_b_ph": "e.g. D:\\steamcmd   (NOT D:\\steamcmd\\steamapps\\...)",
        "p3_c": "[C Unpack script] gmod_extract.py",
        "p3_c_hint": "Decides: which script unpacks .gma into materials / models.\n"
                     "Pick a .py FILE, not a folder. Blank = auto-find gmod_extract.py beside A.",
        "p3_c_ph": "e.g. D:\\steamcmd\\SteamWKF\\gmod_extract.py",
        "p3_d": "[D Unpack output] where extracted folders go",
        "p3_d_hint": "Decides: where unpacked materials\\ / models\\ land.\n"
                     "Blank = auto-use GMOD_Extract beside A.",
        "p3_d_ph": "e.g. D:\\GMOD_Extract",
        "p3_skip": "Skip already unpacked folders", "p3_verify": "Start Verification",
        "p3_only": "Unpack only missing", "p3_extract": "One-click Unpack",
        "p3_ids": "4. Verification: single-file ID list (optional; blank = last ids.txt)",
        "p3_ids_hint": "Decides: which ID list verification (4) compares against disk.\n"
                       "Must be a plain txt with one numeric ID per line, NOT a SteamCMD script.\n"
                       "Blank = auto-use the most recent ids.txt generated in A.",
        "p3_ids_ph": "e.g. D:\\steamcmd\\SteamWKF\\items\\2646150977_...\\ids.txt",
        "p3_log": "Verification / unpack log appears here.",
        "dlg_dir": "Select folder", "dlg_file": "Select file",
        "log_start": "=== Workshop Script Generator v{} started ===",
        "log_hover": "Tip: hover any field or button to see what it does.",
        "log_cfg_read": "· Loaded settings: {}", "log_cfg_saved": "· Settings saved: {}",
        "log_lang": "· UI language switched to: {}",
        "lang_name_zh": "中文 (Zh)", "lang_name_en": "English",
    },
}
DEFAULT_LANG = "zh"
AVAILABLE_LANGS = ["zh", "en"]
LANG = DEFAULT_LANG

HELP_TEXT_EN = """\
Field Cheatsheet - what each input decides and what to put in it
================================================================

[1A Collection entry]
  Does: calls GetCollectionDetails to expand every child of a collection.
  Fill: collection link, ?id=123, or a bare numeric ID.
  Output: <output root>\\collections\\<CollID>_<Name>\\

[1B Single item entry]
  Does: calls GetPublishedFileDetails and parses only this one item.
  Fill: one item link or ID. No type detection, no fallback -
        pasting a collection link here errors out by design.
  Output: <output root>\\items\\<ItemID>_<Name>\\

[2 / A Output root]  <- the only required path
  Does: where parsed results land; auto-splits into collections\\ and items\\.
  Fill: a working dir, e.g. D:\\steamcmd\\SteamWKF
  Also: used by verification (4) and unpack root (5) when those are blank.

[AppID]
  Does: the game ID after workshop_download_item in the SteamCMD script.
  Fill: 4000 for GMod. Only a fallback when consumer_app_id is missing.

[Post format]
  Does: multipart or urlencoded for the POST form.
  Fill: multipart by default; switch to urlencoded if the default fails.

[3 / B SteamCMD root]
  Does: where verification (4) looks for downloaded files.
  Fill: the layer holding steamcmd.exe, e.g. D:\\steamcmd
        Appends steamapps\\workshop\\content\\4000\\<ID> under it.
  * Common mistake: filling D:\\steamcmd\\steamapps\\workshop\\content\\4000
    makes the program append one more layer, so every ID reports
    "directory missing, skipped".
  Blank: auto-use the parent of A.

[3 / C Unpack script gmod_extract.py]
  Does: which script unpacks .gma into materials / models.
  Fill: a .py file (the picker only shows *.py).
  Blank: auto-find gmod_extract.py beside A.

[3 / D Unpack output]
  Does: where unpacked files land.
  Fill: e.g. D:\\GMOD_Extract
  Blank: auto-use GMOD_Extract beside A.

[4 / ID list txt]
  Does: which ID list verification compares.
  Fill: a txt with one numeric ID per line (picker only shows *.txt).
  Blank: auto-use the most recently generated ids.txt.

[5 Skip already unpacked folders]
  Does: whether folders with an .unpacked marker are skipped.
[5 Unpack only missing]
  Does: process only IDs from the list, or scan the whole content dir.
"""


def lang_name(code: str) -> str:
    return STRINGS["zh"].get("lang_name_" + str(code), str(code))


def set_lang(code: str) -> None:
    global LANG
    LANG = code if code in STRINGS else DEFAULT_LANG


def tr(key: str, *args) -> str:
    """Missing keys fall back to English, then to the key itself."""
    if key == "help_text":
        return HELP_TEXT if LANG == "zh" else HELP_TEXT_EN
    tpl = (STRINGS.get(LANG) or STRINGS["en"]).get(key) or STRINGS["en"].get(key) or key
    return tpl.format(*args) if args else tpl


def _tr_log(msg: str) -> str:
    """Translate known Chinese log lines when the UI is in English."""
    if LANG != "en":
        return msg
    zh, en = STRINGS["zh"], STRINGS["en"]
    for k, v in zh.items():
        if isinstance(v, str) and v and "{}" not in v and v == msg:
            return en.get(k, msg)
    for k, v in zh.items():
        if isinstance(v, str) and "{}" in v:
            parts = v.split("{}")
            head = parts[0]
            tail = parts[1] if len(parts) > 1 else ""
            if head and msg.startswith(head) and (not tail or msg.endswith(tail)):
                mid = msg[len(head): (len(msg) - len(tail)) if tail else None]
                return en.get(k, msg).format(mid)
    return msg




CONFIG_DIR = os.path.join(os.environ.get("APPDATA")
                          or os.path.expanduser("~"), "workshop_tool")
CONFIG_PATH = os.path.join(CONFIG_DIR, "settings.json")
CONFIG_KEYS = ("paths", "appid", "source", "content_type", "proxy")


def load_config() -> Dict[str, Any]:
    """Read persisted settings. Never raises: a bad file is ignored."""
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(cfg: Dict[str, Any]) -> str:
    """Write settings back. Returns the path used, or '' when it failed."""
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        return CONFIG_PATH
    except Exception:
        return ""

# --- File-dialog filters, picked per field so "选择" always matches ------
FILETXT = [("Text / ID list", "*.txt"), ("All files", "*.*")]
FILEPY = [("Python script", "*.py"), ("All files", "*.*")]
FILEEXE = [("Executable", "*.exe"), ("All files", "*.*")]


# ------------------------- HTTP helper -------------------------
def build_opener(proxy_handler: Optional[urllib.request.BaseHandler] = None):
    """Build a urllib opener with system proxy support and a real TLS context.

    urllib does not verify certificates through the Windows cert store for
    the same reason requests bundles its own: we need an explicit context
    built from the platform trust store, otherwise HTTPS calls fail on
    systems without a CA bundle.
    """
    ctx = ssl.create_default_context()
    https_handler = urllib.request.HTTPSHandler(context=ctx)
    handlers = [https_handler]
    if proxy_handler is not None:
        handlers.insert(0, proxy_handler)
    return urllib.request.build_opener(*handlers)


def encode_multipart(fields: Dict[str, str]):
    """Encode form fields as multipart/form-data and return (body, content_type)."""
    boundary = "----WorkshopToolBoundary{}".format(uuid.uuid4().hex)
    lines: List[bytes] = []
    for key, value in fields.items():
        lines.append(("--" + boundary).encode("utf-8"))
        lines.append(
            'Content-Disposition: form-data; name="{}"'.format(key).encode("utf-8")
        )
        lines.append(b"")
        lines.append(str(value).encode("utf-8"))
    lines.append(("--" + boundary + "--").encode("utf-8"))
    body = b"\r\n".join(lines)
    return body, "multipart/form-data; boundary={}".format(boundary)


def http_post_form(
    url: str,
    fields: Dict[str, str],
    timeout: int = DEFAULT_TIMEOUT,
    content_type: str = FORM_MULTIPART,
    proxy_url: str = "",
) -> str:
    """POST form fields and return the decoded response body.

    Steam accepts both multipart and urlencoded form posts; the GUI exposes
    the choice because some networks rewrite one of the two formats.
    """
    str_fields = {k: str(v) for k, v in fields.items()}
    if content_type == FORM_URLENCODED:
        data = urllib.parse.urlencode(str_fields).encode("utf-8")
        headers = {
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
        }
    else:
        data, ctype = encode_multipart(str_fields)
        headers = {"User-Agent": USER_AGENT, "Content-Type": ctype}

    opener = build_opener(make_proxy_handler(proxy_url))
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    last_exc = None
    for attempt, endpoint in enumerate((url, API_DETAILS_FALLBACK) if
                                        "GetPublishedFileDetails" in url else (url,)):
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
            return raw.decode(charset, errors="replace")
        except urllib.error.HTTPError as exc:
            last_exc = RuntimeError(
                "HTTP {} {}: {}".format(exc.code, exc.reason,
                                        exc.read().decode("utf-8", errors="replace")[:200])
            )
            if exc.code in (403, 404) and attempt == 0:
                continue  # try the alternate host once before giving up
            raise last_exc from exc
        except urllib.error.URLError as exc:
            raise RuntimeError("network error: {}".format(exc.reason)) from exc
        except socket.timeout as exc:
            raise RuntimeError("request timed out after {}s".format(timeout))
    if last_exc:
        raise last_exc
    raise RuntimeError("request failed")


def make_proxy_handler(proxy_url: str = "") -> Optional[urllib.request.BaseHandler]:
    """Build a ProxyHandler from an explicit address, or None.

    urllib ignores the "system proxy mode" of some accelerators, so the GUI
    lets the user type an address such as 127.0.0.1:7890. Empty means "use
    whatever the environment declares" (HTTP_PROXY / HTTPS_PROXY).
    """
    url = (proxy_url or "").strip()
    if not url:
        return urllib.request.ProxyHandler()  # honour env / system settings
    if "://" not in url:
        url = "http://" + url
    return urllib.request.ProxyHandler({"http": url, "https": url})


def http_get_html(url: str, timeout: int = DEFAULT_TIMEOUT,
                  proxy_url: str = "", log=print) -> str:
    """GET a page and return its text. Raises RuntimeError with diagnostics.

    Unlike the API host, the workshop pages live on steamcommunity.com,
    which accelerators normally proxy. When the response is not JSON we
    report the real peer IP and the first bytes so a DNS hijack is obvious
    from the log alone (a hijacked answer is an HTML page from an IP that
    does not belong to Steam).
    """
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.5",
    }
    opener = build_opener(make_proxy_handler(proxy_url))
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
            peer = resp.geturl()
    except urllib.error.HTTPError as exc:
        raise RuntimeError("HTTP {} {} on {}".format(exc.code, exc.reason, url)) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("network error on {}: {}".format(url, exc.reason)) from exc
    except socket.timeout:
        raise RuntimeError("request timed out after {}s: {}".format(timeout, url))
    text = raw.decode(charset, errors="replace")
    log("  · fetched {} ({} bytes, via {})".format(url, len(raw), peer))
    return text


# ------------------------- Utility Functions -------------------------
def safe_name(s: Optional[str], maxlen: int = 40) -> str:
    """Turn a title into a string usable as a folder name."""
    s = (s or "").strip()
    s = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    return (s or "未命名")[:maxlen].strip(" .")


def extract_id(text: Optional[str]) -> str:
    """Extract a publishedfileid from several input formats.

    Shared by the collection entry and the single-item entry: both accept
    a full link (?id= / &id=), a bare numeric id, or a trailing /123456.
    """
    text = (text or "").strip()
    if not text:
        return ""
    if "id=" in text:
        tail = text.split("id=")[-1]
        m = re.match(r"(\d+)", tail.split("&")[0])
        if m:
            return m.group(1)
    m = re.match(r"^(\d+)$", text)
    if m:
        return m.group(1)
    m = re.search(r"/(\d+)/?$", text)
    if m:
        return m.group(1)
    return ""


# Backward-compatible alias: older callers used the longer name.
extract_collection_id = extract_id


def is_pure_id_list(path: str) -> Tuple[Optional[bool], Optional[List[str]]]:
    """Check whether a file is a plain ID list or already a command script.

    Returns (None, None) when the file cannot be read, so callers can tell
    "unreadable" apart from "not an ID list" -- both used to collapse into
    a single falsy value, which hid the real reason for the failure.
    """
    try:
        with open(path, encoding="utf-8") as f:
            lines = [line.strip() for line in f if line.strip()]
    except Exception:
        return None, None
    if not lines:
        return None, None
    bad = [line for line in lines if not line.isdigit()]
    return (not bad), lines


def is_pure_id_file_check(path: str) -> bool:
    """Backward-compatible boolean wrapper used by the script converter."""
    ok, _ = is_pure_id_list(path)
    return bool(ok)


# ------------------------- Web (HTML) parsing -------------------------
_RE_TITLE = re.compile(r"<title>\s*(.*?)\s*</title>", re.S | re.I)
_RE_APP_ID = re.compile(r"consumer_app_id\s*[=:]\s*(\d+)")
_RE_APP_ID_ALT = re.compile(r"appid\s*[=:]\s*(\d+)", re.I)
_RE_CHILD_IDS = re.compile(
    r"/workshop/filedetails/\?id=(\d{4,})(?:&(?:amp;)?searchtext=[^\"']*)?", re.I)
_RE_BROWSERLINK_IDS = re.compile(r"browserOpenChildItems\(\s*(\d{4,})")
_RE_ITEM_PROP = re.compile(
    r"(?:data-(?:publishedfileid|fileid)|id)\s*=\s*[\"'](\d{4,})[\"']", re.I)


def _unescape_html(s: str) -> str:
    """Decode the handful of entities Steam uses in titles."""
    if not s:
        return s
    s = s.replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'")
    s = s.replace("&lt;", "<").replace("&gt;", ">").replace("&#43;", "+")
    return s.strip()


def parse_item_title(html: str) -> str:
    """Pull the item/collection title out of a workshop page."""
    m = _RE_TITLE.search(html or "")
    if not m:
        return ""
    t = _unescape_html(re.sub(r"<[^>]+>", "", m.group(1)))
    for suffix in (" - Steam 创意工坊", " - Steam Workshop", " - Steam"):
        if t.endswith(suffix):
            t = t[: -len(suffix)].strip()
    return t


def parse_app_id(html: str) -> int:
    """Best-effort consumer_app_id read from the page's inline payload."""
    for rx in (_RE_APP_ID, _RE_APP_ID_ALT):
        m = rx.search(html or "")
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                continue
    return DEFAULT_APP_ID


def parse_collection_ids(html: str, log=print) -> List[str]:
    """Extract child item ids from a collection page.

    Steam embeds the children in a few shapes that have changed over the
    years (BrowseCollection_ChildItems天赋, browserOpenChildItems, plain
    filedetails links). We try them all and keep discovery order.
    """
    if not html:
        return []
    ids: List[str] = []
    for rx in (_RE_BROWSERLINK_IDS, _RE_CHILD_IDS):
        for m in rx.finditer(html):
            pid = m.group(1)
            if pid not in ids:
                ids.append(pid)
    # Last resort: any element that carries a publishedfileid-like attribute.
    if not ids:
        for m in _RE_ITEM_PROP.finditer(html):
            pid = m.group(1)
            if pid not in ids:
                ids.append(pid)
    log("  · parsed {} ids from collection page".format(len(ids)))
    return ids


# ------------------------- Core Business Logic -------------------------
class WorkshopResolver:
    """Talk to the Steam Web API. Methods raise RuntimeError on failure so
    the GUI layer can decide how to surface the message."""

    def __init__(self, timeout: int = DEFAULT_TIMEOUT,
                 form_content_type: str = FORM_MULTIPART,
                 source: str = SOURCE_WEB, proxy_url: str = ""):
        self.timeout = timeout
        self.form_content_type = form_content_type
        self.source = source
        self.proxy_url = proxy_url or ""

    def _post(self, url: str, fields: Dict[str, str]) -> Dict[str, Any]:
        body = http_post_form(url, fields, self.timeout, self.form_content_type,
                               proxy_url=self.proxy_url)
        try:
            return json.loads(body)
        except ValueError as exc:
            raise RuntimeError(
                "API returned a non-JSON payload (HTTP endpoint blocked or "
                "intercepted?): {}".format(body[:200])
            ) from exc

    # ---------- Web-first entry points ----------
    def fetch_collection(self, cid: str, log=print) -> Tuple[str, List[Dict[str, Any]]]:
        """Fetch all collection items. Web page first, API as fallback."""
        if self.source == SOURCE_WEB:
            try:
                return self._fetch_collection_web(cid, log=log)
            except RuntimeError as exc:
                log("! web parse failed ({}), falling back to the Web API ...".format(exc))
        return self._fetch_collection_api(cid, log=log)

    def fetch_item(self, iid: str, log=print) -> Dict[str, Any]:
        """Resolve ONE published file. Web page first, API as fallback."""
        if self.source == SOURCE_WEB:
            try:
                return self._fetch_item_web(iid, log=log)
            except RuntimeError as exc:
                log("! web parse failed ({}), falling back to the Web API ...".format(exc))
        return self._fetch_item_api(iid, log=log)

    def _fetch_collection_web(self, cid: str, log=print) -> Tuple[str, List[Dict[str, Any]]]:
        """Parse a collection page instead of calling GetCollectionDetails.

        Same shape of result as the API path, so every writer downstream
        (ids.txt / collection.json / download_mods.txt) stays untouched.
        """
        log("→ fetching collection page {} ...".format(cid))
        html = http_get_html(WEB_COLLECTION.format(cid), self.timeout,
                             self.proxy_url, log=log)
        if "gamecollections_BrowseCollection" not in html and "collection" not in html.lower():
            raise RuntimeError("page does not look like a collection (intercepted?)")
        cname = parse_item_title(html) or "Collection{}".format(cid)
        app_id = parse_app_id(html)
        ids = parse_collection_ids(html, log=log)
        if not ids:
            raise RuntimeError(
                "no child ids parsed: the page layout may have changed, or the "
                "collection is empty / private"
            )
        rows = self._rows_from_ids(ids, app_id, log=log)
        log("  collection \"{}\" -> {} items (web source)".format(cname, len(rows)))
        return cname, rows

    def _fetch_item_web(self, iid: str, log=print) -> Dict[str, Any]:
        """Parse a single item page instead of calling GetPublishedFileDetails."""
        log("→ fetching item page {} ...".format(iid))
        html = http_get_html(WEB_ITEM.format(iid), self.timeout, self.proxy_url, log=log)
        if "filedetails" not in html.lower():
            raise RuntimeError("page does not look like a workshop item (intercepted?)")
        title = parse_item_title(html) or "Item{}".format(iid)
        app_id = parse_app_id(html)
        rows = self._rows_from_ids([iid], app_id, log=log)
        if not rows:
            raise RuntimeError("item page parsed but produced no row")
        rows[0]["title"] = title
        log("  item \"{}\" resolved (web source)".format(title))
        return rows[0]

    def _rows_from_ids(self, ids: List[str], app_id: int, log=print) -> List[Dict[str, Any]]:
        """Turn bare ids into API-shaped rows.

        The page only gives ids + title, so consumer_app_id comes from the
        page and the remaining fields stay empty. Batch title lookup (area 2)
        still enriches them over the API when that host is reachable.
        """
        rows: List[Dict[str, Any]] = []
        for pid in dict.fromkeys(ids):  # de-duplicate, keep order
            rows.append({
                "publishedfileid": pid,
                "title": "",
                "consumer_app_id": app_id or DEFAULT_APP_ID,
                "result": 1,
                "source": "web",
            })
        return rows

    # ---------- API: GetCollectionDetails ----------
    def _fetch_collection_api(self, cid: str, log=print) -> Tuple[str, List[Dict[str, Any]]]:
        """Fetch all collection items through the Web API, following the cursor.

        Returns (collection title, list of publishedfiledetails rows).
        """
        log("→ requesting collection details ...")
        j = self._post(API_COLLECTION,
                       {"collectioncount": 1, "publishedfileids[0]": cid})
        try:
            coll = j["response"]["collectiondetails"][0]
        except (KeyError, IndexError, TypeError):
            raise RuntimeError(
                "no collection parsed: invalid link / private collection / rate limited"
            )

        cname = coll.get("title") or "Collection{}".format(cid)
        children = coll.get("children", []) or []
        total = coll.get("resultcount", len(children))
        log("  collection \"{}\" declares {} items, {} in the first page".format(
            cname, total, len(children)))

        # Pagination: the first page may be shorter than resultcount.
        cursor = coll.get("next_cursor")
        while cursor and len(children) < total:
            log("  → paging (cursor={}) ...".format(cursor))
            j2 = self._post(API_COLLECTION, {
                "collectioncount": 1,
                "publishedfileids[0]": cid,
                "cursor": cursor,
            })
            try:
                c2 = j2["response"]["collectiondetails"][0]
            except (KeyError, IndexError, TypeError):
                break
            more = c2.get("children", []) or []
            if not more:
                break
            children += more
            cursor = c2.get("next_cursor")

        ids = [str(c["publishedfileid"]) for c in children if c.get("publishedfileid")]
        log("  {} ids before dedup".format(len(ids)))
        ids = list(dict.fromkeys(ids))  # de-duplicate, keep original order
        log("  {} ids after dedup, fetching details ...".format(len(ids)))

        rows = self.fetch_items(ids, log=log)

        if len(rows) < total:
            log("  ! warning: collection declares {} items, only {} retrieved "
                "(deleted/private children, or no cursor provided)".format(total, len(rows)))
        return cname, rows

    # ---------- Single item: GetPublishedFileDetails ----------
    def _fetch_item_api(self, iid: str, log=print) -> Dict[str, Any]:
        """Resolve ONE published file over the Web API. No fallback inside.

        A collection id handed to this method simply comes back with
        result != 1, because GetPublishedFileDetails does not expand
        children -- that is exactly why the GUI keeps a separate entry.
        """
        log("→ requesting item details for {} ...".format(iid))
        rows = []
        for attempt in range(3):
            try:
                rows = self.fetch_items([iid], log=log)
            except RuntimeError as exc:
                if attempt == 2:
                    raise
                log("  ! attempt {} failed ({}), retrying ...".format(attempt + 1, exc))
                time.sleep(2)
                continue
            if rows:
                break
            if attempt == 2:
                raise RuntimeError(
                    "no item parsed: invalid id / private item / endpoint blocked"
                )
            log("  ! empty result, retrying ...")
            time.sleep(2)
        if not rows:
            raise RuntimeError(
                "no item parsed: invalid id / private item / rate limited"
            )
        row = rows[0]
        if str(row.get("publishedfileid") or "") != str(iid):
            raise RuntimeError("returned item does not match the requested id")
        result = row.get("result")
        if result not in (None, 1, "1"):
            raise RuntimeError(
                "item unavailable (result={}): deleted, private, or wrong id".format(result)
            )
        title = row.get("title") or "Item{}".format(iid)
        log("  item \"{}\" resolved".format(title))
        return row

    def fetch_items(self, ids: List[str], log=print) -> List[Dict[str, Any]]:
        """Fetch publishedfiledetails in batches of 100. Order is preserved.

        A failing batch degrades to id-only rows instead of aborting the
        whole run: ids.txt / download_mods.txt are what matter downstream,
        titles are a nice-to-have that batch lookup (area 2) can retry.
        """
        rows: List[Dict[str, Any]] = []
        for i in range(0, len(ids), 100):
            batch = ids[i:i + 100]
            d: Dict[str, str] = {"itemcount": len(batch)}
            for k, pid in enumerate(batch):
                d["publishedfileids[{}]".format(k)] = pid
            try:
                det = self._post(API_DETAILS, d)
                rows += (det.get("response") or {}).get("publishedfiledetails", []) or []
            except RuntimeError as exc:
                log("  ! detail batch failed ({}), keeping ids without titles".format(exc))
                rows += [{"publishedfileid": pid, "title": "", "result": 1,
                          "source": "web"} for pid in batch]
            log("  fetched {}/{}".format(min(i + 100, len(ids)), len(ids)))
        return rows

    # ---------- Output writers ----------
    @staticmethod
    def _write_bundle(rows: List[Dict[str, Any]], folder: str,
                      source_id: str, source_name: str,
                      app_id_fallback: int, log=print) -> str:
        """Write ids.txt / collection.json / download_mods.txt into `folder`."""
        os.makedirs(folder, exist_ok=True)

        ids_path = os.path.join(folder, "ids.txt")
        json_path = os.path.join(folder, "collection.json")
        script_path = os.path.join(folder, "download_mods.txt")

        ids = [str(x.get("publishedfileid")) for x in rows if x.get("publishedfileid")]
        with open(ids_path, "w", encoding="utf-8") as f:
            f.write("\n".join(ids) + "\n")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)

        head = [
            "// generated by workshop_tool.py v{}".format(VERSION),
            "// source: {}  {}".format(source_id, source_name),
            "// {} items, usage: steamcmd.exe +runscript \"{}\"".format(
                len(ids), os.path.basename(script_path)),
            "@ShutdownOnFailedCommand 0",
            "@NoPromptForPassword 1",
            "login anonymous",
        ]
        body = []
        for x in rows:
            pid = x.get("publishedfileid")
            if not pid:
                continue
            app = x.get("consumer_app_id") or app_id_fallback
            body.append("workshop_download_item {} {}".format(app, pid))
        with open(script_path, "w", encoding="utf-8") as f:
            f.write("\n".join(head + body + ["quit"]) + "\n")

        log("✔ written to subfolder:\n   {}\n   {}\n   {}".format(
            ids_path, json_path, script_path))
        return folder

    @classmethod
    def write_outputs(cls, rows: List[Dict[str, Any]], outdir: str,
                      collection_id: str = "", collection_name: str = "",
                      app_id_fallback: int = DEFAULT_APP_ID,
                      log=print) -> str:
        """Write collection outputs to <outdir>/collections/<ID>_<Name>/."""
        folder = os.path.join(outdir, DIR_COLLECTIONS,
                              "{}_{}".format(collection_id, safe_name(collection_name)))
        return cls._write_bundle(rows, folder, collection_id, collection_name,
                                 app_id_fallback, log=log)

    @classmethod
    def write_item_output(cls, row: Dict[str, Any], outdir: str,
                          item_id: str = "", item_name: str = "",
                          app_id_fallback: int = DEFAULT_APP_ID,
                          log=print) -> str:
        """Write single-item outputs to <outdir>/items/<ID>_<Name>/."""
        folder = os.path.join(outdir, DIR_ITEMS,
                              "{}_{}".format(item_id, safe_name(item_name)))
        return cls._write_bundle([row], folder, item_id, item_name,
                                 app_id_fallback, log=log)


# ------------------------- Verification / Extraction -------------------------
def default_content_dir(steamcmd_root: str, app_id: int = DEFAULT_APP_ID) -> str:
    """Where SteamCMD drops workshop files."""
    return os.path.join(steamcmd_root, "steamapps", "workshop", "content", str(app_id))


def verify_downloads(ids: List[str], content_dir: str) -> Dict[str, Any]:
    """Compare expected IDs against what actually landed on disk."""
    present, missing = [], []
    for pid in ids:
        path = os.path.join(content_dir, str(pid))
        if os.path.isdir(path) and os.listdir(path):
            present.append(str(pid))
        else:
            missing.append(str(pid))
    return {"present": present, "missing": missing,
            "content_dir": content_dir, "expected": len(ids)}


def write_verification_report(result: Dict[str, Any], out_dir: str) -> str:
    """Write 校验报告.txt / 缺失ID清单.txt / retry_download.txt."""
    os.makedirs(out_dir, exist_ok=True)
    report_path = os.path.join(out_dir, "校验报告.txt")
    missing_path = os.path.join(out_dir, "缺失ID清单.txt")
    retry_path = os.path.join(out_dir, "retry_download.txt")

    lines = [
        "expected: {}".format(result.get("expected")),
        "present : {}".format(len(result.get("present", []))),
        "missing : {}".format(len(result.get("missing", []))),
        "content : {}".format(result.get("content_dir")),
    ]
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    with open(missing_path, "w", encoding="utf-8") as f:
        f.write("\n".join(result.get("missing", [])) + "\n")

    head = [
        "// retry script - only the missing IDs",
        "@ShutdownOnFailedCommand 0",
        "@NoPromptForPassword 1",
        "login anonymous",
    ]
    body = ["workshop_download_item {} {}".format(DEFAULT_APP_ID, pid)
            for pid in result.get("missing", [])]
    with open(retry_path, "w", encoding="utf-8") as f:
        f.write("\n".join(head + body + ["quit"]) + "\n")
    return report_path


def find_gma_files(item_dir: str) -> List[str]:
    """All .gma files directly inside one item folder."""
    if not os.path.isdir(item_dir):
        return []
    return [os.path.join(item_dir, n) for n in sorted(os.listdir(item_dir))
            if n.lower().endswith(".gma")]


def unpack_one(gma_path: str, extract_root: str, gmod_extract: str,
               log=print) -> Tuple[bool, str]:
    """Unpack a single .gma through the sibling gmod_extract.py."""
    if not gmod_extract or not os.path.isfile(gmod_extract):
        return False, "gmod_extract.py not found: {}".format(gmod_extract)
    if not os.path.isfile(gma_path):
        return False, "gma not found: {}".format(gma_path)
    os.makedirs(extract_root, exist_ok=True)
    cmd = [sys.executable or "python", gmod_extract, gma_path,
           "--output", extract_root]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    except Exception as exc:
        return False, "spawn failed: {}".format(exc)
    if proc.returncode != 0:
        return False, "exit {}: {}".format(proc.returncode,
                                           (proc.stderr or proc.stdout or "")[-300:])
    return True, (proc.stdout or "").strip()[-200:]


# ------------------------- GUI -------------------------
class ToolTip:
    """Small hover hint. Keeps the layout clean while still explaining
    every field on demand."""

    def __init__(self, widget: tk.Widget, text: str):
        self.widget = widget
        self.text = text
        self.tip: Optional[tk.Toplevel] = None
        widget.bind("<Enter>", self._show)
        widget.bind("<Leave>", self._hide)

    def _show(self, _event=None):
        if self.tip or not self.text:
            return
        x = self.widget.winfo_rootx() + 20
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry("+{}+{}".format(x, y))
        tk.Label(self.tip, text=self.text, justify="left",
                 background="#ffffe0", relief="solid", borderwidth=1,
                 font=("Microsoft YaHei", 9), wraplength=360).pack(padx=6, pady=4)

    def _hide(self, _event=None):
        if self.tip:
            self.tip.destroy()
            self.tip = None


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(tr("app_title", VERSION))
        self.root.geometry("820x780")
        self.q: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self._config = load_config()
        set_lang(self._config.get("lang") or DEFAULT_LANG)
        self.paths: Dict[str, tk.StringVar] = {}

        self.langbar = ttk.Frame(root)
        self.langbar.pack(fill="x", pady=(6, 0))
        ttk.Label(self.langbar, text=tr("lang_label")).pack(side="left", padx=(10, 2))
        self.lang_var = tk.StringVar(value=lang_name(LANG))
        _cb = ttk.Combobox(self.langbar, textvariable=self.lang_var, state="readonly",
                           width=11, values=[lang_name(c) for c in AVAILABLE_LANGS])
        _cb.pack(side="left")
        _cb.bind("<<ComboboxSelected>>", self.on_lang_changed)
        ttk.Button(self.langbar, text=tr("btn_save_cfg"),
                   command=self.save_cfg).pack(side="right", padx=10)
        self.nb = nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True, padx=8, pady=6)

        self.pick_vars: Dict[str, tk.StringVar] = {}
        # Must happen BEFORE the pages are built: _pick_row recreates its
        # StringVar, so a dict read afterwards would be overwritten.
        self._config = load_config()
        self.build_page_basic(nb)
        self.build_page_paths(nb)
        self.build_page_help(nb)
        # Widgets exist now, push the saved values into them.
        self._restore_config()
        self.root.after(150, self._drain)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.log(tr("log_start", VERSION))
        self.log(tr("log_hover"))
        if self._config:
            self.log(tr("log_cfg_read", self._config_path_hint()))

    # ---------------- settings persistence ----------------
    def _config_path_hint(self) -> str:
        return CONFIG_PATH

    def _restore_config(self):
        """Put previously saved values back into the widgets."""
        cfg = self._config or {}
        for key, var in self.pick_vars.items():
            val = (cfg.get("paths") or {}).get(key)
            if val and os.path.exists(val):
                var.set(os.path.normpath(val))
        if cfg.get("appid") and hasattr(self, "appid_var"):
            self.appid_var.set(str(cfg["appid"]))
        if cfg.get("source") and hasattr(self, "src_var"):
            self.src_var.set(str(cfg["source"]))
        if cfg.get("content_type") and hasattr(self, "ct_var"):
            self.ct_var.set(str(cfg["content_type"]))
        if cfg.get("proxy") is not None and hasattr(self, "proxy_var"):
            self.proxy_var.set(str(cfg["proxy"]))

    def collect_config(self) -> Dict[str, Any]:
        """Snapshot everything worth remembering."""
        return {
            "paths": {k: v.get().strip() for k, v in self.pick_vars.items()},
            "appid": self.appid_var.get().strip() if hasattr(self, "appid_var") else "",
            "source": self.src_var.get().strip() if hasattr(self, "src_var") else "",
            "content_type": self.ct_var.get().strip() if hasattr(self, "ct_var") else "",
            "proxy": self.proxy_var.get().strip() if hasattr(self, "proxy_var") else "",
            "lang": LANG,
        }

    def save_settings(self, quiet: bool = False) -> bool:
        """Persist current values. Returns True on success."""
        cfg = dict(self._config or {})
        cfg.update(self.collect_config())
        self._config = cfg
        ok = save_config(cfg)
        if ok and not quiet:
            self.log("✔ 设置已保存：{}".format(ok))
        return bool(ok)

    # ---------------- i18n hot switch ----------------
    def save_cfg(self, *args):
        self.save_settings(quiet=True)
        try:
            self.log(tr("log_cfg_saved", self._config_path_hint()))
        except Exception:
            pass

    def _text_key_map(self):
        """Reverse map: a visible label (zh OR en) -> its STRINGS key.
        Lets us re-skin every static widget without rebuilding pages, so
        the values the user typed into entries are never lost."""
        m = {}
        for code in ("zh", "en"):
            for k, v in STRINGS[code].items():
                if not isinstance(v, str) or not v or "{}" in v:
                    continue
                if k.startswith("lang_name_") or k == "help_text":
                    continue
                m.setdefault(v, k)
        return m

    def _refresh_texts(self, parent, mapping):
        for w in parent.winfo_children():
            try:
                cur = w.cget("text")
                key = mapping.get(cur)
                if key:
                    w.config(text=tr(key))
            except Exception:
                pass
            try:
                self._refresh_texts(w, mapping)
            except Exception:
                pass

    def on_lang_changed(self, *args):
        v = str(self.lang_var.get())
        code = "en" if v.strip().lower().startswith("en") else "zh"
        set_lang(code)
        cfg = dict(getattr(self, "_config", None) or {})
        cfg["lang"] = code
        self._config = cfg
        try:
            self.save_settings(quiet=True)
        except Exception:
            pass
        self.root.title(tr("app_title", VERSION))
        nb = getattr(self, "nb", None)
        if nb is not None:
            for i, k in zip(range(nb.index("end")), ("tab_1", "tab_3", "tab_4")):
                try:
                    nb.tab(i, text=tr(k))
                except Exception:
                    pass
            mapping = self._text_key_map()
            self._refresh_texts(self.root, mapping)
            # Page 4 is a Text widget, not a label - swap its whole content.
            h = getattr(self, "_help_txt", None)
            if h is not None and h.winfo_exists():
                try:
                    h.configure(state="normal")
                    h.delete("1.0", "end")
                    h.insert("end", tr("help_text"))
                    h.configure(state="disabled")
                except Exception:
                    pass
            # Page 3's log box holds a one-line intro hint.
            t2 = getattr(self, "text2", None)
            if t2 is not None and t2.winfo_exists() and t2.get("1.0", "end").strip() in (
                    STRINGS["zh"]["p3_log"], STRINGS["en"]["p3_log"]):
                try:
                    t2.configure(state="normal")
                    t2.delete("1.0", "end")
                    t2.insert("end", tr("p3_log") + "\n")
                    t2.configure(state="disabled")
                except Exception:
                    pass
        try:
            self.log(tr("log_lang", lang_name(code)))
        except Exception:
            pass

    def on_close(self):
        """Save on exit so the next launch starts where we left off."""
        try:
            self.save_settings(quiet=True)
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    # ---------------- widgets ----------------
    def _label(self, parent, text: str, hint: str = "") -> tk.Widget:
        lab = tk.Label(parent, text=text, font=("Microsoft YaHei", 9, "bold"),
                       anchor="w")
        if hint:
            ToolTip(lab, hint)
        return lab

    def _hint(self, parent, text: str) -> tk.Widget:
        lab = tk.Label(parent, text=text, fg="#666", anchor="w",
                       font=("Microsoft YaHei", 8), wraplength=560, justify="left")
        return lab

    def _pick_row(self, parent, row, key, label, hint, placeholder="",
                  kind="dir", initial=None):
        """One labelled path row. Pack-only; dialog matches `kind`."""
        var = tk.StringVar(value=initial or "")
        self.paths[key] = var
        self.pick_vars[key] = var
        row_f = ttk.Frame(parent)
        row_f.pack(fill="x", pady=3)
        ttk.Label(row_f, text=label, width=20).pack(side="left")
        ttk.Entry(row_f, textvariable=var, width=50).pack(
            side="left", fill="x", expand=True, padx=6)
        ttk.Button(row_f, text=tr("btn_browse"),
                   command=lambda k=key, kk=kind: self._browse(k, kk)).pack(side="left")
        ttk.Label(parent, text=hint, wraplength=620, justify="left",
                  foreground="#666").pack(anchor="w", padx=(8, 0), pady=(0, 6))
        return var

    def _browse(self, key: str, kind: str):
        var = self.pick_vars[key]
        current = var.get().strip()
        if kind == "dir":
            init = current if os.path.isdir(current) else os.path.expanduser("~")
            picked = filedialog.askdirectory(title=tr("dlg_dir"), initialdir=init)
        else:
            ftypes = {"txt": FILETXT, "py": FILEPY, "exe": FILEEXE}.get(kind, FILETXT)
            initdir = current if os.path.isdir(current) else os.path.expanduser("~")
            initfile = os.path.basename(current) if current else ""
            picked = filedialog.askopenfilename(
                title=tr("dlg_file"), filetypes=ftypes,
                initialdir=initdir, initialfile=initfile)
        if picked:
            var.set(os.path.normpath(picked))
            self.log("· {} → {}".format(key, var.get()))
            self.save_settings(quiet=True)

    # ---------------- pages ----------------
    def build_page_basic(self, nb: ttk.Notebook):
        page = ttk.Frame(nb)
        nb.add(page, text=tr("tab_1"))
        page.columnconfigure(0, weight=1)

        ttk.Label(page, text=tr("grp_input"), style="").pack(anchor="w", padx=6, pady=(8, 2))
        row = ttk.Frame(page)
        row.pack(fill="x", padx=6)
        row.columnconfigure(0, weight=1)
        self.coll_var = tk.StringVar()
        e1 = tk.Entry(row, textvariable=self.coll_var)
        e1.grid(row=0, column=0, sticky="we")
        ToolTip(e1, "① 合集：输入合集链接或 ID，调用 GetCollectionDetails 展开全部子项。"
                    "单条模组请填到下面的 ①B。")
        tk.Button(row, text=tr("btn_parse"), width=12,
                  command=self.on_fetch_collection).grid(row=0, column=1, padx=4)
        self._hint(page, tr("hint_1a")).pack(anchor="w", padx=6)

        row2 = ttk.Frame(page)
        row2.pack(fill="x", padx=6, pady=(8, 0))
        row2.columnconfigure(0, weight=1)
        self.item_var = tk.StringVar()
        e2 = tk.Entry(row2, textvariable=self.item_var)
        e2.grid(row=0, column=0, sticky="we")
        ToolTip(e2, "①B 单个模组：输入模组链接或 ID，调用 GetPublishedFileDetails 只解析这一个。"
                    "不做类型判定、不做 fallback，合集链接粘到这里会直接报错。")
        tk.Button(row2, text=tr("btn_parse"), width=12,
                  command=self.on_fetch_item).grid(row=0, column=1, padx=4)
        self._hint(page, tr("hint_1b")).pack(anchor="w", padx=6)

        ttk.Separator(page, orient="horizontal").pack(fill="x", padx=6, pady=10)

        box = ttk.LabelFrame(page, text=tr("grp_out"))
        box.pack(fill="x", padx=6, pady=4)
        box.columnconfigure(0, weight=1)
        self._pick_row(box, 0, "outdir", "",
                       tr("hint_out"),
                       tr("ph_out"),
                       kind="dir", initial=os.path.expanduser("~"))

        opt = ttk.Frame(page)
        opt.pack(fill="x", padx=6, pady=(8, 0))
        tk.Label(opt, text=tr("lbl_appid")).pack(side="left")
        self.appid_var = tk.StringVar(value=str(DEFAULT_APP_ID))
        e_app = tk.Entry(opt, textvariable=self.appid_var, width=8)
        e_app.pack(side="left")
        ToolTip(e_app, "游戏 AppID，GMod 固定 4000。只在解析结果里没有 consumer_app_id 时才用作兜底，"
                       "平时不用改。")
        tk.Button(opt, text=tr("btn_open"), width=6, command=self.open_outdir).pack(side="left", padx=(10, 2))
        tk.Label(opt, text=tr("lbl_source")).pack(side="left", padx=(12, 0))
        self.src_var = tk.StringVar(value=SOURCE_WEB)
        cb_src = ttk.Combobox(opt, textvariable=self.src_var, width=10, state="readonly",
                              values=[SOURCE_WEB, SOURCE_API])
        cb_src.pack(side="left")
        ToolTip(cb_src, "web = 抓 steamcommunity 工坊网页（默认，加速器通常覆盖这个域名）；\n"
                        "api = 调 api.steampowered.com 官方接口（该域名在部分网络被 DNS 污染，\n"
                        "      会返回 HTML 而非 JSON）。web 失败时会自动回落到 api。")

        tk.Label(opt, text=tr("lbl_post")).pack(side="left", padx=(12, 0))
        self.ct_var = tk.StringVar(value=FORM_MULTIPART)
        cb = ttk.Combobox(opt, textvariable=self.ct_var, width=22, state="readonly",
                          values=[FORM_MULTIPART, FORM_URLENCODED])
        cb.pack(side="left")
        ToolTip(cb, "只在【解析来源】选 api 时生效。Steam 两种表单格式都收，\n"
                    "部分网络会改写其中一种，默认不通时切另一个再试。")

        opt2 = ttk.Frame(page)
        opt2.pack(fill="x", padx=6, pady=(6, 0))
        tk.Label(opt2, text=tr("lbl_proxy")).pack(side="left")
        self.proxy_var = tk.StringVar(value="")
        e_proxy = tk.Entry(opt2, textvariable=self.proxy_var, width=22)
        e_proxy.pack(side="left")
        ToolTip(e_proxy, "留空 = 跟随系统/环境变量代理。加速器若开了「系统代理模式」可留空。\n"
                         "若脚本不受加速器接管，手动填本地代理，例如 127.0.0.1:7890。")
        tk.Label(opt2, text=tr("hint_proxy"),
                 foreground="gray").pack(side="left", padx=6)
        tk.Button(opt2, text=tr("btn_save_cfg"), width=12,
                  command=lambda: self.save_settings()).pack(side="right", padx=6)

        self.text = tk.Text(page, wrap="word", height=14)
        self.text.pack(fill="both", expand=True, padx=6, pady=6)
        self.text.insert("end", tr("log_intro") + "\n")
        self.text.configure(state="disabled")

    def build_page_paths(self, nb: ttk.Notebook):
        """Every path sits on its own row, labelled by what it decides."""
        page = ttk.Frame(nb)
        nb.add(page, text=tr("tab_3"))
        page.columnconfigure(0, weight=1)

        ttk.Label(page, text=tr("p3_title"),
                  font=("Microsoft YaHei", 10, "bold")).pack(anchor="w", padx=8, pady=(10, 4))

        holder = ttk.Frame(page)
        holder.pack(fill="x", padx=8)
        holder.columnconfigure(0, weight=1)

        # --- A. output side -------------------------------------------------
        self._pick_row(holder, 0, "outdir", tr("p3_a"),
                       tr("p3_a_hint"),
                       tr("p3_a_ph"), kind="dir")

        # --- B. SteamCMD side ----------------------------------------------
        self._pick_row(holder, 10, "steamcmd_root", tr("p3_b"),
                       tr("p3_b_hint"),
                       tr("p3_b_ph"), kind="dir")

        # --- C. extractor ---------------------------------------------------
        self._pick_row(holder, 20, "gmod_extract", tr("p3_c"),
                       tr("p3_c_hint"),
                       tr("p3_c_ph"), kind="py")

        # --- D. unpack output ----------------------------------------------
        self._pick_row(holder, 30, "extract_root", tr("p3_d"),
                       tr("p3_d_hint"),
                       tr("p3_d_ph"), kind="dir")

        ttk.Separator(holder, orient="horizontal").pack(fill="x", pady=10)

        self.skip_done = tk.BooleanVar(value=True)
        self.only_missing = tk.BooleanVar(value=True)
        r1 = ttk.Frame(holder); r1.pack(fill="x")
        ttk.Checkbutton(r1, text=tr("p3_skip"), variable=self.skip_done).pack(side="left")
        ttk.Button(r1, text=tr("p3_verify"), width=12, command=self.on_verify).pack(side="right")
        r2 = ttk.Frame(holder); r2.pack(fill="x")
        ttk.Checkbutton(r2, text=tr("p3_only"), variable=self.only_missing).pack(side="left")
        ttk.Button(r2, text=tr("p3_extract"), width=12, command=self.on_extract).pack(side="right")

        ttk.Separator(page, orient="horizontal").pack(fill="x", padx=8, pady=8)
        tk.Label(page, text=tr("p3_ids"),
                 font=("Microsoft YaHei", 9, "bold")).pack(anchor="w", padx=8)
        self._pick_row(page, 0, "ids_file", "",
                       tr("p3_ids_hint"),
                       tr("p3_ids_ph"),
                       kind="txt")

        self.text2 = tk.Text(page, wrap="word", height=10)
        self.text2.pack(fill="both", expand=True, padx=8, pady=6)
        self.text2.insert("end", tr("p3_log") + "\n")
        self.text2.configure(state="disabled")

    def build_page_help(self, nb: ttk.Notebook):
        page = ttk.Frame(nb)
        nb.add(page, text=tr("tab_4"))
        txt = tk.Text(page, wrap="word", font=("Microsoft YaHei", 9))
        txt.pack(fill="both", expand=True, padx=8, pady=8)
        txt.insert("end", tr("help_text"))
        self._help_txt = txt
        txt.configure(state="disabled")

    # ---------------- actions ----------------
    def log(self, msg: str):
        def _do():
            self.text.configure(state="normal")
            self.text.insert("end", _tr_log(msg) + "\n")
            self.text.see("end")
            self.text.configure(state="disabled")
        self.root.after(0, _do)

    def log2(self, msg: str):
        def _do():
            self.text2.configure(state="normal")
            self.text2.insert("end", msg + "\n")
            self.text2.see("end")
            self.text2.configure(state="disabled")
        self.root.after(0, _do)

    def open_outdir(self):
        path = self.pick_vars["outdir"].get().strip()
        if path and os.path.isdir(path):
            webbrowser.open(path)
        else:
            messagebox.showinfo("提示", "先填一个存在的输出根目录。")

    # ---- derived paths ----
    def _outdir(self) -> str:
        p = self.pick_vars["outdir"].get().strip()
        if not p:
            raise RuntimeError("请先在 ② 里填写【输出根目录】")
        return p

    def _steamcmd_root(self) -> str:
        p = self.pick_vars.get("steamcmd_root")
        val = p.get().strip() if p else ""
        if val:
            return val
        # Fall back to the parent of the output root: <root>\steamcmd\...
        return os.path.dirname(self._outdir().rstrip("\\/")) or self._outdir()

    def _content_dir(self) -> str:
        return default_content_dir(self._steamcmd_root(), self._app_id())

    def _app_id(self) -> int:
        try:
            return int(self.appid_var.get().strip() or DEFAULT_APP_ID)
        except ValueError:
            return DEFAULT_APP_ID

    def _ids_file(self) -> str:
        p = self.pick_vars.get("ids_file")
        val = p.get().strip() if p else ""
        if val:
            return val
        cand = os.path.join(self._outdir(), "ids.txt")
        return cand

    def _extract_root(self) -> str:
        p = self.pick_vars.get("extract_root")
        val = p.get().strip() if p else ""
        if val:
            return val
        return os.path.join(os.path.dirname(self._outdir().rstrip("\\/")), "GMOD_Extract")

    def _gmod_extract(self) -> str:
        p = self.pick_vars.get("gmod_extract")
        val = p.get().strip() if p else ""
        if val:
            return val
        cand = os.path.join(self._outdir(), "gmod_extract.py")
        return cand if os.path.isfile(cand) else ""

    def on_fetch_collection(self):
        cid = extract_id(self.coll_var.get())
        if not cid:
            messagebox.showwarning("提示", "① 里填合集链接或 ID。")
            return
        outdir = self._outdir_get_safe()
        if not outdir:
            return
        ct = self.ct_var.get()
        self._run_async(lambda: self._task_collection(cid, outdir, ct))

    def on_fetch_item(self):
        iid = extract_id(self.item_var.get())
        if not iid:
            messagebox.showwarning("提示", "①B 里填模组链接或 ID。")
            return
        outdir = self._outdir_get_safe()
        if not outdir:
            return
        ct = self.ct_var.get()
        self._run_async(lambda: self._task_item(iid, outdir, ct))

    def _outdir_get_safe(self) -> str:
        try:
            return self._outdir()
        except RuntimeError as exc:
            messagebox.showwarning("提示", str(exc))
            return ""

    def _task_collection(self, cid: str, outdir: str, ct: str):
        try:
            resolver = WorkshopResolver(form_content_type=ct,
                                        source=self.src_var.get().strip() or SOURCE_WEB,
                                        proxy_url=self.proxy_var.get().strip())
            cname, rows = resolver.fetch_collection(cid, log=self.log)
            folder = WorkshopResolver.write_outputs(rows, outdir, cid, cname,
                                                    self._app_id(), log=self.log)
            self.log("✔ 合集解析完成：{} -> {}".format(cname, folder))
            self._sync_ids_hint(folder)
        except Exception as exc:
            self.log("✘ 失败：{}".format(exc))

    def _task_item(self, iid: str, outdir: str, ct: str):
        try:
            resolver = WorkshopResolver(form_content_type=ct,
                                        source=self.src_var.get().strip() or SOURCE_WEB,
                                        proxy_url=self.proxy_var.get().strip())
            row = resolver.fetch_item(iid, log=self.log)
            folder = WorkshopResolver.write_item_output(row, outdir, iid,
                                                        row.get("title") or "",
                                                        self._app_id(), log=self.log)
            self.log("✔ 单模组解析完成：{} -> {}".format(row.get("title"), folder))
            self._sync_ids_hint(folder)
        except Exception as exc:
            self.log("✘ 失败：{}".format(exc))

    def _sync_ids_hint(self, folder: str):
        ids_path = os.path.join(folder, "ids.txt")
        if os.path.isfile(ids_path):
            self.pick_vars["ids_file"].set(os.path.normpath(ids_path))
            self.log("· ④ 的 ID 清单已自动指向：{}".format(ids_path))

    # ---- verify / extract ----
    def on_verify(self):
        try:
            ids_path = self._ids_file()
            content_dir = self._content_dir()
        except RuntimeError as exc:
            messagebox.showwarning("提示", str(exc))
            return
        if not os.path.isfile(ids_path):
            messagebox.showwarning("提示", "找不到 ID 清单：{}\n先跑一次 ① 或 ①B。".format(ids_path))
            return
        ok, ids = is_pure_id_list(ids_path)
        if ok is None:
            messagebox.showwarning("提示", "ID 清单读不出来（空文件或无法读取）：{}".format(ids_path))
            return
        if not ok:
            messagebox.showwarning("提示", "这份文件不是纯 ID 清单（有非数字行）：{}".format(ids_path))
            return
        self._run_async(lambda: self._task_verify(ids, content_dir), log=self.log2)

    def _task_verify(self, ids: List[str], content_dir: str):
        try:
            res = verify_downloads(ids, content_dir)
            out_dir = os.path.dirname(os.path.abspath(self._ids_file()))
            report = write_verification_report(res, out_dir)
            self.log2("校验：期望 {} / 已落地 {} / 缺失 {}".format(
                res["expected"], len(res["present"]), len(res["missing"])))
            self.log2("  搜索目录：{}".format(content_dir))
            self.log2("  报告：{}".format(report))
            if res["missing"]:
                self.log2("  ! 缺失：{}".format(", ".join(res["missing"][:20])))
            else:
                self.log2("  ✔ 全部到位，无需重试。")
        except Exception as exc:
            self.log2("✘ 校验失败：{}".format(exc))

    def on_extract(self):
        try:
            content_dir = self._content_dir()
            extract_root = self._extract_root()
        except RuntimeError as exc:
            messagebox.showwarning("提示", str(exc))
            return
        gmod_extract = self._gmod_extract()
        if not gmod_extract:
            messagebox.showwarning("提示", "找不到 gmod_extract.py，请在 ③ 里手动选择。")
            return
        ids_path = self._ids_file()
        ids: List[str] = []
        if os.path.isfile(ids_path):
            ok, lines = is_pure_id_list(ids_path)
            if ok and lines:
                ids = lines
        skip_done = self.skip_done.get()
        only_missing = self.only_missing.get()
        self._run_async(
            lambda: self._task_extract(ids, content_dir, extract_root,
                                       gmod_extract, skip_done, only_missing),
            log=self.log2)

    def _task_extract(self, ids: List[str], content_dir: str, extract_root: str,
                      gmod_extract: str, skip_done: bool, only_missing: bool):
        ok_cnt = skip_cnt = fail_cnt = 0
        targets = ids if only_missing and ids else ["*"]
        for pid in targets:
            item_dir = os.path.join(content_dir, str(pid))
            marker = os.path.join(item_dir, ".unpacked")
            if skip_done and os.path.isfile(marker):
                skip_cnt += 1
                self.log2("- {}: already unpacked, skipped".format(pid))
                continue
            if not os.path.isdir(item_dir):
                skip_cnt += 1
                self.log2("! {}: directory missing, skipped".format(pid))
                continue
            gmas = find_gma_files(item_dir)
            if not gmas:
                skip_cnt += 1
                self.log2("! {}: no .gma found, skipped".format(pid))
                continue
            for gma in gmas:
                good, msg = unpack_one(gma, extract_root, gmod_extract, log=self.log2)
                if good:
                    ok_cnt += 1
                    self.log2("✔ {} -> {}".format(os.path.basename(gma), extract_root))
                else:
                    fail_cnt += 1
                    self.log2("✘ {}: {}".format(os.path.basename(gma), msg))
            if ok_cnt and skip_done:
                try:
                    with open(marker, "w", encoding="utf-8") as f:
                        f.write("ok\n")
                except Exception:
                    pass
        self.log2("✔ 解包结果：成功 {} / 跳过 {} / 失败 {}".format(ok_cnt, skip_cnt, fail_cnt))
        if fail_cnt == 0 and ok_cnt == 0:
            self.log2("  提示：若上面出现 'directory missing'，说明【B SteamCMD 根目录】设错了，")
            self.log2("        正确写法是 steamcmd.exe 所在那一层（如 D:\\steamcmd），")
            self.log2("        不要填 steamapps\\workshop\\content\\4000。")

    # ---- threading ----
    def _run_async(self, fn: Callable[[], None], log=None):
        emitter = log or self.log

        def worker():
            try:
                fn()
            finally:
                self.q.put(("done", None))

        threading.Thread(target=worker, daemon=True).start()

    def _drain(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "done":
                    pass
        except queue.Empty:
            pass
        self.root.after(150, self._drain)


HELP_TEXT = """\
字段速查表 —— 每个输入框决定什么、该填什么
================================================

【① 合集入口】
  决定：调用 GetCollectionDetails 展开一个合集的全部子项。
  填什么：合集链接、?id=123、或纯数字 ID。
  产物：<输出根目录>\\collections\\<合集ID>_<合集名>\\

【①B 单模组入口】
  决定：调用 GetPublishedFileDetails，只解析这一个文件。
  填什么：单个模组的链接或 ID。不做类型判定、不做 fallback，
          合集链接粘到这里会直接报错，这是设计如此。
  产物：<输出根目录>\\items\\<模组ID>_<模组名>\\

【② / A 输出根目录】  ← 唯一必填的路径
  决定：解析结果写在哪里，并自动分成 collections\\ 和 items\\。
  填什么：工作目录，例如 D:\\steamcmd\\SteamWKF
  连带影响：④ 的校验目录留空时用它，⑤ 的解包根目录留空时也跟着它走。

【AppID】
  决定：SteamCMD 脚本里 workshop_download_item 后面的游戏 ID。
  填什么：GMod 固定 4000。只有解析结果缺 consumer_app_id 时才兜底。

【提交方式】
  决定：POST 表单用 multipart 还是 urlencoded。
  填什么：默认 multipart；默认格式不通时切 urlencoded 再试。

【③ / B SteamCMD 根目录】
  决定：④ 校验去哪里找已下载的文件。
  填什么：steamcmd.exe 所在那一层，例如 D:\\steamcmd
          程序会在下面拼 steamapps\\workshop\\content\\4000\\<ID>
  ★ 常见错误：填成 D:\\steamcmd\\steamapps\\workshop\\content\\4000
    会导致程序再拼一层，于是每个 ID 都报 "directory missing, skipped"。
  留空：自动用 A 的上一级。

【③ / C 解包脚本 gmod_extract.py】
  决定：⑤ 用哪个脚本把 .gma 拆成 materials / models。
  填什么：.py 文件（选择框只显示 *.py）。
  留空：自动找 A 同目录下的 gmod_extract.py。

【③ / D 解包输出目录】
  决定：解包产物落地位置。
  填什么：例如 D:\\GMOD_Extract
  留空：自动用 A 同级的 GMOD_Extract。

【④ / ID 清单 txt】
  决定：④ 校验比对哪份 ID 列表。
  填什么：一行一个纯数字 ID 的 txt（选择框只显示 *.txt）。
  留空：自动用最近一次解析生成的 ids.txt。

【⑤ 跳过已解包的目录】
  决定：已有 .unpacked 标记的文件夹是否跳过。
【⑤ 只解包缺失的】
  决定：只处理 ID 清单里那些，还是扫描整个 content 目录。

------------------------------------------------
标准操作流程
------------------------------------------------
  1) ①B 粘单个模组链接 → 解析并生成      → 产物进 items\\
     ①  粘合集链接     → 解析并生成      → 产物进 collections\\
  2) 拿生成的 download_mods.txt 喂 SteamCMD 下载
  3) ④ 开始校验        → 看缺失 ID 清单，有缺失就用 retry_download.txt
  4) ⑤ 一键解包        → 产物落到 D（解包输出目录）

------------------------------------------------
为什么 "选择" 以前只能选 .py
------------------------------------------------
  旧版所有浏览按钮共用一个文件对话框，写死了 filetypes=*.py，
  所以选文件夹、选 ids.txt 都选不了。v2.4 起每个字段按自己的
  类型开对话框：目录字段只能选目录，txt 字段只显示 *.txt，
  py 字段只显示 *.py，exe 字段只显示 *.exe。
"""


def main() -> int:
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] in ("item", "collection"):
        # Headless entry: handy for scripting and for reproducing bugs
        # without opening the GUI at all.
        target = sys.argv[2]
        src = (os.environ.get("WORKSHOP_SOURCE") or SOURCE_WEB).strip()
        proxy = (os.environ.get("WORKSHOP_PROXY") or "").strip()
        resolver = WorkshopResolver(source=src, proxy_url=proxy)
        print("=== source: {} ===".format(src))
        if sys.argv[1] == "item":
            row = resolver.fetch_item(extract_id(target) or target, log=print)
            WorkshopResolver.write_item_output(row, os.getcwd(),
                                               str(row.get("publishedfileid")),
                                               row.get("title") or "", DEFAULT_APP_ID)
        else:
            cid = extract_id(target) or target
            cname, rows = resolver.fetch_collection(cid, log=print)
            WorkshopResolver.write_outputs(rows, os.getcwd(), cid, cname, DEFAULT_APP_ID)
        print("done")
        raise SystemExit(0)
    raise SystemExit(main())
