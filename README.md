# Workshop-tool

> A Python tool that parses Steam Workshop collections and individual items, generates SteamCMD download scripts, and unpacks Gmod addons (.gma / .bin).
>
> 解析 Steam 创意工坊合集与单个模组、生成 SteamCMD 下载脚本，并解包 Gmod 模组（.gma / .bin）。

![platform](https://img.shields.io/badge/platform-Windows%20%7C%20Python%203.8%2B-blue)
![deps](https://img.shields.io/badge/dependencies-none-brightgreen)
![license](https://img.shields.io/badge/license-MIT-green)

---

## A note from the author / 作者的话

This is **probably the only release**. It should be bug-free by now :) If you do find one, feel free to open an issue — but no promises on a v2.

**大概只会有这一个版本了，应该没有 bug 了 :）** 真碰上什么奇怪的问题欢迎开 issue，不过不保证还会有下一个版本。

> One small tip: I suggest making a `.bat` file as a fake shortcut, so you don't have to type commands every time. I'll ship one in the releases.
>
> 顺手提一句：我建议搞个 `.bat` 文件做个伪快捷方式，这样就不用每次输代码了 awa。我会把它放进发行里。

---

## Who made this / 关于作者

Made by **TurtleDude** — a **junior high student (Grade 9)**.

Part of this project (v2.0 and later) was **refactored with AI assistance** (Yuanbao / HY-4 flash): the zero-dependency port, the path-picker routing, layout fixes and the web-parsing fallback.

**All design decisions, testing and verification were done by the author.** Every bug in the changelog was found by actually running it on Windows.

由 **TurtleDude** 制作 —— **初三学生**。

v2.0 起部分代码在 **AI 辅助**下完成重构（元宝 / HY-4 flash）：零依赖改造、路径选择器分流、界面布局修复、网页解析兜底。

**所有设计决策、测试与验证均由作者本人完成。** 更新记录里的每个 bug，都是在 Windows 上真跑出来的。

---

## Features / 功能

| # | EN | 中文 |
|---|---|---|
| 1 | Parse a collection → all items with `publishedfileid` + `consumer_app_id` | 解析合集 → 拿到全部子项的 ID 与 AppID |
| 2 | Parse a single item (web parsing, works when the API is blocked) | 解析单个模组（网页解析，API 被墙时也能用） |
| 3 | Generate `download_mods.txt` for SteamCMD | 生成 SteamCMD 用的 `download_mods.txt` |
| 4 | Unpack `.gma` / `.bin` (legacy LZMA-wrapped GMA), plus ZIP / 7z / RAR / TAR / GZ / BZ2 / XZ | 解包 `.gma` / `.bin`（旧版 LZMA 包裹的 GMA），兼支持 ZIP / 7z / RAR / TAR / GZ / BZ2 / XZ |
| 5 | Bilingual UI with hot switching, settings persisted | 中英双语界面，热切换，设置自动保存 |
| 6 | **Zero third-party dependencies** — Python standard library only | **零第三方依赖**，只用标准库 |

---

## Quick start / 快速开始

```
# 1. Python 3.8+ required / 需要 Python 3.8 或更高
python --version

# 2. GUI / 图形界面
python workshop_tool.py

# 3. Unpack / 解包
python gmod_extract.py <file or dir> -o <output dir>
python gmod_extract.py --lang en <file> -o <out>   # English output
```

No `pip install`. Ever. / 不需要 `pip install`，一次都不用。

If you don't want to type those commands, grab the `.bat` from the Releases page and double-click it.

不想每次敲命令的话，去 Releases 页拿那个 `.bat`，双击就行。

---

## Changelog / 更新记录

| Version | What happened |
|---|---|
| **v114514.2** | Added --output alias so the GUI extractor works |
| **v114514** | Bilingual UI with hot switching; settings persistence; three-tab layout restored |
| **v2.5** | Web-parsing fallback (works around DNS poisoning); parse source switch |
| **v2.4** | Fixed grid/pack mixing in the UI |
| **v2.3** | Path picker routing by field type |
| **v2.2** | Entry-point auto-routing |
| **v2.0** | Zero-dependency port, replacing the `requests`-based v1.x |
| **v1.x** | Original implementation, written from scratch by the author |

| 版本 | 做了什么 |
|---|---|
| **v114514.2** | 补上 --output 别名，GUI 一键解包可用 |
| **v114514** | 中英双语热切换、设置持久化、恢复三页结构 |
| **v2.5** | 网页解析兜底（绕开 DNS 污染）、解析来源切换 |
| **v2.4** | 修复界面 grid / pack 混用 |
| **v2.3** | 路径选择器按字段类型分流 |
| **v2.2** | 入口自动分流 |
| **v2.0** | 零依赖改造，替换 v1.x 的 `requests` 实现 |
| **v1.x** | 最初版本，作者独立从零编写 |

---

## Known limitations / 已知保留项

These are honest notes, not excuses. / 如实列出，不找借口。

- Hover tooltips are still Chinese only. / 鼠标悬停提示仍是中文。
- `gmod_extract.py` prints progress in Chinese; the `--lang en` flag exists but is incomplete. / 解包脚本进度输出为中文，`--lang en` 已预留但未做完。
- Only tested on Windows 10/11. / 仅在 Windows 10 / 11 上测试过。
- SteamCMD script comments stay English on purpose, so anyone can read them. / 生成的脚本注释刻意保持英文，谁都能看懂。

---

## Credits

- **v1.x — original author.** Written from scratch before any AI assistance.
- **v2.0+ — refactored with AI assistance** (Yuanbao / HY-4 flash): zero-dependency port, path picker routing, layout fixes, web-parsing fallback.

All design decisions, testing and verification by TurtleDude.

<img width="411" height="346" alt="image" src="https://github.com/user-attachments/assets/4d5814a8-7725-4d3e-b650-31efea55d724" />


## License

MIT © 2026 TurtleDude
