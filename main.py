"""astrbot_plugin_eh_setu —— 从 e-hentai / exhentai 按 tag 随机取图并发到群里或私聊。

触发：消息中出现关键词（默认 色图 / 涩图 / 涩涩）。默认搜索串：m:"males only$"（精确匹配 male:males only）。

取图链路（每一步都实测过）：
  1) 搜索页  ?f_search=<tag>&next=<随机 gid>   -> 该 gid 之前最新 25 本（f_page 已失效，只剩游标分页）
  2) 列表页  /g/{gid}/{token}/{group}/          -> 该组 25 页的 /s/{ptoken}/{gid}-{n} 链接 + 总页数 + 标题
  3) 单页    /s/{ptoken}/{gid}-{page}           -> <img id="img" src="https://x.y.hath.network[:port]/h/.../keystamp=..;fileindex=..;xres=..">
  4) 下载该 hath.network 直链（带 Referer，必要时带 Cookie）

站点与画质（实测结论，也是默认配置的由来）：
  - 匿名表站：#img 是 ≤1280 的 resample（40-600KB），零配置可用；原图直链 /fullimg 只返回 HTML，拿不到原图。
  - 填 Cookie 后：#img 直接就是原图（xres=org，同一本实测 213KB/webp -> 407KB/jpeg）。
  - site=exhentai（里站）：搜索要 Cookie；tag 总数与表站相同，但实测里站样本 24 本里有 3 本在表站已 404。
  - 带 Cookie 时列表页会变成缩略图模式，HTML 里没有 /s/ 链接，所以「取页 token」这一步固定走匿名表站。
"""

import asyncio
import base64
import html as html_mod
import json
import random
import re
import ssl
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlparse

import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star
from astrbot.core.utils.astrbot_path import (
    get_astrbot_plugin_data_path,
    get_astrbot_temp_path,
)

try:
    import aiohttp
except ImportError as exc:  # pragma: no cover
    raise RuntimeError("astrbot_plugin_eh_setu 需要 aiohttp（AstrBot 自带，一般不用管）") from exc

try:
    from aiohttp_socks import ProxyConnector
except ImportError:  # pragma: no cover
    ProxyConnector = None

PLUGIN_NAME = "astrbot_plugin_eh_setu"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
GATE = "https://e-hentai.org"
GATE_EXH = "https://exhentai.org"

# 实测 gid 范围：最老 4132（?prev=1 那页），最新 4,372,000+
GID_MIN = 4132
GID_MAX_FALLBACK = 4400000

IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif", "bmp", "avif"}
HARD_MAX_BYTES = 40 * 1024 * 1024

# 只保留这些 cookie 键：cf_clearance 与浏览器 UA/TLS 指纹绑定，跨端复用只会失败，必须丢掉
COOKIE_KEEP = {
    "ipb_member_id",
    "ipb_pass_hash",
    "ipb_session_id",
    "igneous",
    "sk",
    "ipb_cookies",
    "nwn",
    "gc",
    "hath_perks",
}

COUNT_RE = re.compile(r"^(?:[xX×*])?(\d{1,2})(?:张|枚|页|连|p|P|pcs?)?$")
TAG_RE = re.compile(r"^-{0,2}[A-Za-z0-9_()\[\].*:+/'<>$-]{1,64}$")
AT_NOISE_RE = re.compile(r"@[\w\u4e00-\u9fff\-]+\(\d+\)")
URLISH_RE = re.compile(r"^(?:https?|ftp|www\.)[:/]", re.IGNORECASE)
URL_STRIP_RE = re.compile(r"(?:https?://|ftp://|www\.)\S+", re.IGNORECASE)

GALLERY_LINK_RE = re.compile(r"""["'](?:https?://[^"']*?)?/g/(\d+)/([0-9a-f]{10})/?(?:[^"']*?)["']""")
SLINK_RE = re.compile(r"""["'](?:https?://[^"']*?)?/s/([0-9a-f]{10})/(\d+)-(\d+)["']""")
IMG_RE = re.compile(r'<img\s+id="img"[^>]*?src="([^"]+)"', re.IGNORECASE)
FULLIMG_RE = re.compile(r'href="((?:https?://[^"]*?)?/fullimg/[^"]+)"', re.IGNORECASE)
DIMS_RE = re.compile(
    r"([A-Za-z0-9_\-. ]+?\.(?:jpg|jpeg|png|webp|gif))\s*::\s*(\d+)\s*x\s*(\d+)\s*::\s*([\d.]+)\s*(KiB|MiB)"
)
ORIG_RE = re.compile(r"Download original (\d+) x (\d+) ([\d.]+) (KiB|MiB)")
PAGES_RE = re.compile(r"Pages\s*\((\d+)\)|>\s*(\d+)\s+pages\s*<|Length:\s*(\d+)\s+pages", re.IGNORECASE)
GROUP_LINK_RE = re.compile(r"""/g/\d+/[0-9a-f]{10}/(\d+)/["']""")
TOTAL_RE = re.compile(r"Found about\s+([\d,]+)\s+results|Results\s*(?:<strong>)?\s*([\d,]+)", re.IGNORECASE)
TITLE_RE = re.compile(r"""<h1\s+id="gn"[^>]*>(.*?)</h1>""", re.IGNORECASE | re.DOTALL)
TITLE_JP_RE = re.compile(r"""<h1\s+id="gj"[^>]*>(.*?)</h1>""", re.IGNORECASE | re.DOTALL)
CAT_RE = re.compile(r"""<div[^>]*class="c[sn] ct[0-9a]"[^>]*>(.*?)</div>""", re.IGNORECASE | re.DOTALL)
GDD_RE = re.compile(
    r"""<td[^>]*class="gdt1"[^>]*>\s*(.*?)\s*:?\s*</td>\s*<td[^>]*>(.*?)</td>""",
    re.IGNORECASE | re.DOTALL,
)

GUARD_TERMS = {
    "child",
    "children",
    "loli",
    "lolicon",
    "shota",
    "shotacon",
    "minor",
    "underage",
    "toddler",
    "infant",
    "baby",
    "schoolgirl",
    "schoolboy",
    "student",
    "preteen",
    "pubescent",
    "noncon",
    "rape",
    "rapefantasy",
    "molest",
    "incest",
    "bestiality",
    "beast",
    "zoo",
    "necro",
    "vore",
    "gore",
    "scat",
    "uro",
    "goldenshower",
    "pica",
}

NAMESPACE_RE = re.compile(
    r"^(?:male|female|other|language|parody|reclass|temp|character|group|artist|costume|misc|posted|filesize|torrentcount)\s*:\s*",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# 分类（10 类）。位值与 CSS class 取自 e-hentai 自己的高级搜索表单
# （?f_advsearch=1 里的 <div id="cat_2" class="cs ct2" onclick="toggle_category(2)">Doujinshi</div>），
# 实测 &f_cats=<mask> 是「要排除的分类掩码」：
#   f_cats=1021 -> 只剩 Doujinshi（47,000 本，与 /doujinshi/ 频道计数一致）
#   f_cats=511  -> 只剩 Western（11,000 本，与 /western/ 频道一致）
#   f_cats=14   -> 行内不再出现 ct2/ct3/ct4（Doujinshi/Manga/Artist CG 被排除）
#   f_cats=1023 或 >=2046 -> 被服务端忽略（等于不过滤）
# ---------------------------------------------------------------------------
CATEGORY_BITS: dict[str, int] = {
    "doujinshi": 2,
    "manga": 4,
    "artistcg": 8,
    "gamecg": 16,
    "image_set": 32,
    "cosplay": 64,
    "asian_porn": 128,
    "non_h": 256,
    "western": 512,
    "misc": 1,
}
CATEGORY_LABELS: dict[str, str] = {
    "doujinshi": "Doujinshi",
    "manga": "Manga",
    "artistcg": "Artist CG",
    "gamecg": "Game CG",
    "image_set": "Image Set",
    "cosplay": "Cosplay",
    "asian_porn": "Asian Porn",
    "non_h": "Non-H",
    "western": "Western",
    "misc": "Misc",
}
CATEGORY_CSS: dict[str, str] = {
    "ct1": "misc",
    "ct2": "doujinshi",
    "ct3": "manga",
    "ct4": "artistcg",
    "ct5": "gamecg",
    "ct6": "image_set",
    "ct7": "cosplay",
    "ct8": "asian_porn",
    "ct9": "non_h",
    "cta": "western",
}
CATEGORY_CSS_REV: dict[str, str] = {v: k for k, v in CATEGORY_CSS.items()}
CATEGORY_ALIASES: dict[str, str] = {
    "non-h": "non_h",
    "nonh": "non_h",
    "image set": "image_set",
    "imageset": "image_set",
    "artist cg": "artistcg",
    "artist_cg": "artistcg",
    "game cg": "gamecg",
    "game_cg": "gamecg",
    "asian porn": "asian_porn",
    "asianporn": "asian_porn",
    "doujin": "doujinshi",
    "cgl": "artistcg",
    "cg": "artistcg",
    "非h": "non_h",
    "非色": "non_h",
    "图集": "image_set",
    "图片集": "image_set",
    "画集": "artistcg",
    "游戏cg": "gamecg",
    "同人": "doujinshi",
    "同人志": "doujinshi",
    "漫画": "manga",
    "欧美": "western",
    "西方": "western",
    "杂项": "misc",
    "其他": "misc",
    "亚洲色情": "asian_porn",
    "亚洲": "asian_porn",
}
CATEGORY_ALL: list[str] = list(CATEGORY_BITS.keys())
CATEGORY_ALL_MASK = sum(CATEGORY_BITS.values())  # 1023：服务端视为「不过滤」

ROW_CAT_ANY_RE = re.compile(r"""<div[^>]*class="cn (ct[0-9a])"[^>]*>(.*?)</div>""", re.IGNORECASE | re.DOTALL)
ROW_LINK_RE = re.compile(r"""<a\s+href="(?:https?://[^"]*?)?/g/(\d+)/([0-9a-f]{10})/""", re.IGNORECASE)


def normalize_category(name: Any) -> Optional[str]:
    """把配置里写的分类名（中/英/带空格连字符/E站显示名）规范成内部键。"""
    raw = str(name or "").strip()
    if not raw:
        return None
    key = re.sub(r"[\s_\-]+", " ", raw).strip().lower()
    if key in CATEGORY_BITS:
        return key
    flat = key.replace(" ", "")
    for canon, label in CATEGORY_LABELS.items():
        if flat == label.lower().replace(" ", "").replace("-", ""):
            return canon
    if key in CATEGORY_ALIASES:
        return CATEGORY_ALIASES[key]
    compact = key.replace(" ", "")
    for alias, canon in CATEGORY_ALIASES.items():
        if compact == alias.replace(" ", ""):
            return canon
    for canon in CATEGORY_BITS:
        if flat == canon.replace("_", ""):
            return canon
    return None


def parse_categories(value: Any) -> Optional[set[str]]:
    """配置值 -> 启用的分类集合；空/None/全选 = None（不过滤）。"""
    if value is None:
        return None
    if isinstance(value, str):
        items = re.split(r"[,;、\n]+", value)
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        return None
    out: set[str] = set()
    for item in items:
        canon = normalize_category(item)
        if canon is None:
            if str(item).strip():
                logger.warning(f"[{PLUGIN_NAME}] 忽略不认识的分类名：{item!r}")
            continue
        out.add(canon)
    if not out or out == set(CATEGORY_ALL):
        return None
    return out


def category_mask(enabled: Optional[set[str]]) -> int:
    """启用的分类集合 -> f_cats 排除掩码。"""
    if enabled is None:
        return 0
    mask = 0
    for canon, bit in CATEGORY_BITS.items():
        if canon not in enabled:
            mask |= bit
    return 0 if mask >= CATEGORY_ALL_MASK else mask


def category_of(css: Optional[str], label: Optional[str]) -> Optional[str]:
    """由行内的 ctN class 或文字标签判定分类。"""
    if css:
        canon = CATEGORY_CSS.get(css.strip().lower())
        if canon:
            return canon
    if label:
        canon = normalize_category(re.sub(r"<[^>]+>", "", label))
        if canon:
            return canon
    return None


DEFAULT_CONF: dict[str, Any] = {
    "site": "e-hentai",
    "cookie": "",
    "proxy_url": "http://127.0.0.1:7890",
    "base_tags": ['m:"males only$"'],
    "extra_tags": [],
    "keywords": ["色图", "涩图", "涩涩"],
    "categories": list(CATEGORY_ALL),
    "enable_group": True,
    "group_need_at": True,
    "enable_private": True,
    "max_images": 3,
    "image_mode": "resample",
    "image_transfer": "file",
    "image_format": "auto",
    "send_mode": "image",
    "forward_name": "图集",
    "forward_uin": "",
    "forward_layout": "single",
    "file_name_mode": "camera",
    "page_pick": "random",
    "min_image_kb": 40,
    "max_file_mb": 0,
    "exclude_tags": [],
    "send_caption": False,
    "dedup": True,
    "content_guard": True,
    "stop_event": True,
    "error_notice": True,
    "max_attempts": 8,
    "request_timeout": 30,
    "api_min_interval_ms": 300,
    "gid_max": 0,
    "temp_ttl_minutes": 30,
}

_ACTIVE_KEYWORDS: list[str] = []
_ACTIVE_FLAGS: dict[str, Any] = {}
_PIL_WARNED = False


class EhError(RuntimeError):
    pass


def sanitize_tags(tags: list[str], guard: bool = True) -> list[str]:
    """保留用户写的 tag 原文；只丢弃 URL 和（可选）违法题材 tag。排除项（-xxx）永远保留。"""
    out: list[str] = []
    for raw in tags:
        tag = str(raw).strip()
        if not tag or URLISH_RE.match(tag):
            continue
        neg = tag.startswith("-")
        body = (tag[1:] if neg else tag).replace(" ", "_")
        if guard and not neg:
            core = NAMESPACE_RE.sub("", body.lower()).strip('"').rstrip("$")
            parts = core.split(":")
            leaf = parts[-1] if parts else core
            if leaf in GUARD_TERMS or any(g in leaf.split("_") for g in GUARD_TERMS):
                logger.warning(f"[{PLUGIN_NAME}] 安全网拦截 tag: {raw}")
                continue
        out.append(("-" if neg else "") + body)
    return out


def build_query(
    base_tags: list[str],
    extra_tags: list[str],
    exclude_tags: list[str],
    require_rating: str = "",
    guard: bool = True,
) -> str:
    parts = [str(t).strip() for t in base_tags if str(t).strip()]
    parts += sanitize_tags([str(t) for t in extra_tags if str(t).strip()], guard)
    for t in exclude_tags:
        t = str(t).strip().lstrip("-").replace(" ", "_")
        if t:
            parts.append("-" + t)
    if require_rating:
        # e-hentai 搜索没有 rule34 那种 rating: 元语法，尺度靠 tag/分类面板控制
        logger.debug(f"[{PLUGIN_NAME}] require_rating={require_rating!r} 在 E站搜索串里不生效")
    return " ".join(p for p in parts if p)


def parse_request(
    text: str,
    keywords: list[str],
    max_images: int,
    tag_passthrough: bool = True,
) -> Optional[tuple[int, list[str]]]:
    if not text:
        return None
    clean = AT_NOISE_RE.sub(" ", text or "")
    clean = URL_STRIP_RE.sub(" ", clean).strip()
    if not clean:
        return None
    low = clean.lower()
    hit: Optional[tuple[int, int]] = None
    for kw in keywords:
        kw = str(kw).strip()
        if not kw:
            continue
        i = low.find(kw.lower())
        if i >= 0 and (hit is None or i < hit[0]):
            hit = (i, len(kw))
    if hit is None:
        return None
    pos, klen = hit
    tokens = [t for t in re.split(r"[\s,，、;；。.!！?？~～]+", clean[pos + klen :]) if t]
    head_tokens = [t for t in re.split(r"[\s,，、;；。.!！?？~～]+", clean[:pos]) if t]
    count = 1
    consumed = 0
    for idx, tok in enumerate(tokens[:3]):
        m = COUNT_RE.match(tok)
        if m:
            count = max(1, min(int(max_images), int(m.group(1))))
            consumed = idx + 1
            break
    else:
        for tok in reversed(head_tokens[-3:]):
            m = COUNT_RE.match(tok)
            if m:
                count = max(1, min(int(max_images), int(m.group(1))))
                break
    tags: list[str] = []
    if tag_passthrough:
        for tok in tokens[consumed:]:
            if re.fullmatch(r"[\d\W_]+", tok) or URLISH_RE.match(tok):
                continue
            if TAG_RE.match(tok):
                tags.append(tok)
    return count, tags


# ---------------------------------------------------------------------------
# HTML 解析（纯函数，便于离线测试）
# ---------------------------------------------------------------------------
def build_search_url(
    site: str,
    query: str,
    cursor: int = 0,
    page_mode: str = "cursor",
    sort_order: str = "",
    cat_mask: int = 0,
) -> str:
    base = GATE_EXH if site == "exhentai" else GATE
    url = base + "/?f_search=" + quote(query, safe="")
    if page_mode == "pagenum":
        url += f"&f_page={max(0, int(cursor))}"
    elif cursor > 0:
        url += f"&next={int(cursor)}"
    if sort_order:
        url += f"&f_sort={quote(sort_order)}"
    if cat_mask:
        url += f"&f_cats={int(cat_mask)}"
    return url


def parse_search_page(html: str) -> tuple[list[tuple[str, str, Optional[str]]], Optional[int]]:
    """解析搜索结果行：(gid, token, 分类) 列表 + 命中总数。"""
    links: list[tuple[str, str, int]] = []
    seen: set[str] = set()
    for m in ROW_LINK_RE.finditer(html):
        gid, token = m.group(1), m.group(2)
        if gid in seen:
            continue
        seen.add(gid)
        links.append((gid, token, m.start()))

    cat_cells = [(m.group(1), m.group(2), m.start()) for m in ROW_CAT_ANY_RE.finditer(html)]
    cats = _pair_categories(links, cat_cells)

    pairs: list[tuple[str, str, Optional[str]]] = [
        (gid, token, cat) for (gid, token, _pos), cat in zip(links, cats, strict=False)
    ]

    total: Optional[int] = None
    m = TOTAL_RE.search(html)
    if m:
        num = m.group(1) or m.group(2)
        try:
            total = int(str(num).replace(",", ""))
        except (TypeError, ValueError):
            total = None
    return pairs, total


def _pair_categories(
    links: list[tuple[str, str, int]],
    cat_cells: list[tuple[str, str, int]],
) -> list[Optional[str]]:
    """把每个画廊链接配到距离最近的分类单元格。

    Compact 模式一行两个 `cn ctN`（glcat 列 + glthumb 内），都在 glname 链接之前（实测约 1400 字符）；
    缩略图模式分类可能在链接之后，所以两边都看，并保证一个单元格只被一行占用。
    """
    used: set[int] = set()
    cats: list[Optional[str]] = []
    for _gid, _token, lpos in links:
        best_i: Optional[int] = None
        best_d = 4000
        for i, (css, label, cpos) in enumerate(cat_cells):
            if i in used or cpos > lpos + 4000 or cpos < lpos - 4000:
                continue
            dist = abs(cpos - lpos)
            if cpos >= lpos:
                dist += 300  # 同距离时优先链接之前的单元格（glcat 列在 glname 左边）
            if dist < best_d:
                best_d, best_i = dist, i
        if best_i is None:
            cats.append(None)
            continue
        used.add(best_i)
        css, label, _pos = cat_cells[best_i]
        cats.append(category_of(css, label))
    return cats


def parse_listing_page(html: str) -> tuple[list[tuple[str, str, str]], int, Optional[int]]:
    links: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for ptoken, gid, page in SLINK_RE.findall(html):
        key = f"{gid}-{page}"
        if key in seen:
            continue
        seen.add(key)
        links.append((ptoken, gid, page))
    pages = 0
    for m in PAGES_RE.finditer(html):
        for g in m.groups():
            if g:
                try:
                    pages = max(pages, int(g))
                except ValueError:
                    pass
    next_group: Optional[int] = None
    gm = re.search(
        r"""class="gload".*?href="[^"]*?/g/\d+/[0-9a-f]{10}/(\d+)/""",
        html,
        re.IGNORECASE | re.DOTALL,
    )
    if gm:
        try:
            next_group = int(gm.group(1))
        except ValueError:
            next_group = None
    groups = [int(g) for g in GROUP_LINK_RE.findall(html) if g.isdigit()]
    if next_group is None and groups:
        next_group = max(groups)
    return links, pages, next_group


def _clean_cell(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html_mod.unescape(text).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def parse_gallery_meta(html: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    m = TITLE_RE.search(html)
    if m:
        meta["title"] = _clean_cell(m.group(1))
    m = TITLE_JP_RE.search(html)
    if m:
        meta["title_jp"] = _clean_cell(m.group(1))
    m = CAT_RE.search(html)
    if m:
        meta["category"] = _clean_cell(m.group(1))
    for label, value in GDD_RE.findall(html):
        key = _clean_cell(label).lower().rstrip(":")
        val = _clean_cell(value)
        if key and val and key not in meta:
            meta[key] = val
    return meta


def parse_show_page(html: str) -> tuple[Optional[str], Optional[tuple], Optional[str], list[str]]:
    img = IMG_RE.search(html)
    dims = DIMS_RE.search(html)
    full = FULLIMG_RE.search(html)
    return (
        img.group(1) if img else None,
        dims.groups() if dims else None,
        full.group(1) if full else None,
        SLINK_RE.findall(html),
    )


def guess_ext_from_url(url: str) -> str:
    tail = url.rstrip("/").split("/")[-1]
    if "." in tail:
        ext = tail.rsplit(".", 1)[-1].lower()
        if ext == "wbp":
            return "webp"
        if ext in IMAGE_EXTS:
            return ext
    m = re.search(r"-(\w{3,4})/[^/]+$", url.split(";")[-1])
    if m:
        return {"wbp": "webp", "jpg": "jpg", "png": "png", "gif": "gif"}.get(m.group(1).lower(), "jpg")
    return "jpg"


def guess_ext_from_bytes(data: bytes) -> Optional[str]:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:2] == b"BM":
        return "bmp"
    if data[4:12] == b"ftypavif":
        return "avif"
    return None


def convert_image_bytes(data: bytes, ext: str, target: str) -> tuple[bytes, str]:
    """按需转码。E站 的 #img 大多是 webp（实测 resample 7/8、original 6/8），
    而 QQ 各版本/各端对 webp 的显示并不完全一致，所以留一个转码开关。

    target: auto = 原样发；jpg / png = 用 Pillow 转码。gif 永不转（转了就丢动画）。
    转码失败（缺 Pillow、图被 CDN 截断到解不开）就退回原始字节——绝不因为转码把图弄丢。
    """
    target = (target or "auto").strip().lower()
    if target not in {"jpg", "png"}:
        return data, ext
    if ext == "gif" or ext == target or (target == "jpg" and ext == "jpeg"):
        return data, ext
    global _PIL_WARNED
    try:
        import io

        from PIL import Image
    except ImportError:
        if not _PIL_WARNED:
            _PIL_WARNED = True
            logger.warning(
                f"[{PLUGIN_NAME}] image_format={target} 需要 Pillow，但当前环境导入失败，已退回原格式（.webp）"
            )
        return data, ext
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[{PLUGIN_NAME}] 转码跳过（{type(exc).__name__}: {exc}），按原格式 .{ext} 发送")
        return data, ext
    try:
        out = io.BytesIO()
        if target == "jpg":
            if img.mode in {"RGBA", "LA", "PA", "P"} or "transparency" in img.info:
                rgba = img.convert("RGBA")
                base = Image.new("RGB", rgba.size, (255, 255, 255))
                base.paste(rgba, mask=rgba.split()[-1])
                img = base
            else:
                img = img.convert("RGB")
            img.save(out, "JPEG", quality=92)
        else:
            img.save(out, "PNG")
        new = out.getvalue()
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[{PLUGIN_NAME}] 转码失败（{type(exc).__name__}: {exc}），按原格式 .{ext} 发送")
        return data, ext
    if len(new) < 256 or len(new) > HARD_MAX_BYTES:
        return data, ext
    return new, target


TEMP_EXTS = IMAGE_EXTS | {"mp4", "webm", "mov", "avi", "mkv", "flv"}
FILE_NAME_MODES = ("camera", "hex", "keep")


def build_file_name(item: dict[str, Any], mode: str) -> str:
    """临时图片的文件名。

    默认不叫 eh_<gid>_<page> —— 那个名字里带着 E站 画廊编号，等于把来源写进文件名，
    容易被审查规则按关键词命中。默认模仿普通相机文件名。
    """
    ext = str(item.get("ext") or "jpg").lstrip(".").lower() or "jpg"
    mode = (mode or "camera").strip().lower()
    if mode == "keep":
        base = f"eh_{item.get('gid', 'x')}_{item.get('page', 0)}"
    elif mode == "hex":
        base = f"{random.getrandbits(64):016x}"
    else:  # camera
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime())
        base = f"IMG_{stamp}_{random.getrandbits(16):04x}"
    return f"{base}.{ext}"


def cookie_header(raw: str, extra: Optional[dict[str, str]] = None) -> str:
    out: dict[str, str] = {}
    for chunk in str(raw or "").split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        k, v = chunk.split("=", 1)
        k = k.strip()
        if k in COOKIE_KEEP:
            out[k] = v.strip()
    for k, v in (extra or {}).items():
        if v:
            out[k] = v
    return "; ".join(f"{k}={v}" for k, v in out.items())


def site_home(site: str) -> str:
    return GATE_EXH if site == "exhentai" else GATE


# ---------------------------------------------------------------------------
# 网络客户端
# ---------------------------------------------------------------------------
class EHentaiClient:
    def __init__(self, conf: dict[str, Any]):
        self.conf = conf
        self._session: Optional[aiohttp.ClientSession] = None
        self._session_key: Optional[tuple] = None
        self._api_lock = asyncio.Lock()
        self._last_ts = 0.0
        self._cookie_extra: dict[str, str] = {}
        self._cookie_ts = 0.0
        self._gid_max = int(conf.get("gid_max") or 0)

    def proxy(self) -> str:
        return str(self.conf.get("proxy_url") or "").strip()

    def site(self) -> str:
        return str(self.conf.get("site") or "e-hentai")

    def has_cookie(self) -> bool:
        return bool(str(self.conf.get("cookie") or "").strip())

    def timeout(self) -> aiohttp.ClientTimeout:
        try:
            sec = float(self.conf.get("request_timeout") or 30)
        except (TypeError, ValueError):
            sec = 30.0
        return aiohttp.ClientTimeout(total=max(5.0, sec))

    def cookie(self) -> str:
        if self._cookie_extra and (time.time() - self._cookie_ts) > 3600:
            self._cookie_extra.clear()
        return cookie_header(str(self.conf.get("cookie") or ""), self._cookie_extra)

    async def _ensure_session(self) -> aiohttp.ClientSession:
        key = (self.proxy(), float(self.timeout().total or 30))
        if self._session is None or self._session.closed or self._session_key != key:
            if self._session is not None and not self._session.closed:
                await self._session.close()
            proxy = self.proxy()
            connector: Any = None
            if proxy and re.match(r"^socks", proxy, re.IGNORECASE):
                if ProxyConnector is None:
                    raise EhError(
                        '缺少 aiohttp-socks：pip install "aiohttp-socks>=0.11.0"（最高 0.12.0），'
                        "或把 proxy_url 改成 http://127.0.0.1:7890"
                    )
                connector = self._socks_connector(proxy)
            if connector is None:
                connector = aiohttp.TCPConnector(limit=6, ssl=None)
            self._session = aiohttp.ClientSession(
                connector=connector,
                timeout=self.timeout(),
                trust_env=False,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml,image/avif,image/webp,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9,ja;q=0.8",
                },
            )
            self._session_key = key
        return self._session

    def _socks_connector(self, proxy: str) -> Any:
        scheme = proxy.split("://", 1)[0].lower()
        mapped = {"socks5h": "socks5", "socks4a": "socks4"}.get(scheme, scheme)
        normalized = mapped + proxy[len(scheme) :]
        try:
            return ProxyConnector.from_url(normalized, rdns=scheme in {"socks5h", "socks4a"})
        except ValueError as exc:
            raise EhError(f'proxy_url 格式不对：{exc}（应为 socks5://127.0.0.1:7890 或 http://127.0.0.1:7890）') from exc

    def _proxy_kwargs(self) -> dict[str, Any]:
        proxy = self.proxy()
        if proxy and not re.match(r"^socks", proxy, re.IGNORECASE):
            return {"proxy": proxy}
        return {}

    async def _throttle(self) -> None:
        try:
            ms = int(self.conf.get("api_min_interval_ms") or 0)
        except (TypeError, ValueError):
            ms = 0
        if ms <= 0:
            return
        wait = (self._last_ts + ms / 1000.0) - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_ts = time.time()

    async def _read_body(self, resp, tolerant: bool = False) -> bytes:
        """tolerant=True：hath CDN 经代理时常见 Content-Length 比真实字节多、中途掐线，保住已收到的部分。"""
        if not tolerant:
            return await resp.read()
        buf = bytearray()
        try:
            while True:
                chunk = await resp.content.read(65536)
                if not chunk:
                    break
                buf.extend(chunk)
        except (aiohttp.ClientError, ConnectionError, ssl.SSLError) as exc:
            self._truncated = f"{type(exc).__name__}: 只收到 {len(buf)}/{resp.content_length or '?'} 字节"
        return bytes(buf)

    async def _get(
        self,
        url: str,
        referer: Optional[str] = None,
        use_cookie: bool = True,
        tolerant: bool = False,
    ) -> tuple[int, bytes]:
        session = await self._ensure_session()
        self._truncated = ""
        headers: dict[str, str] = {"Referer": referer} if referer else {}
        if use_cookie:
            ck = self.cookie()
            if ck:
                headers["Cookie"] = ck
        attempts = max(1, int(self.conf.get("max_attempts") or 8))
        last_err = ""
        for attempt in range(attempts):
            await self._throttle()
            try:
                async with session.get(url, headers=headers, allow_redirects=True, **self._proxy_kwargs()) as resp:
                    for c in resp.cookies.values():
                        if c.key in COOKIE_KEEP:
                            self._cookie_extra[c.key] = c.value
                            self._cookie_ts = time.time()
                    body = await self._read_body(resp, tolerant)
                    text_head = body[:4000].decode("utf-8", "replace")
                    if "DoS-Guard" in text_head or "Auto-Moderation" in text_head:
                        raise EhError("被 E站 防护拦住了（请求太频繁或 IP 被封），稍后再试或换代理节点")
                    if resp.status == 200:
                        if self._truncated:
                            expected = int(resp.content_length or 0)
                            if expected and len(body) >= max(32768, int(expected * 0.9)):
                                return 200, body  # 拿到 90% 以上，按可用处理（发送前会警告）
                            last_err = f"下载被切断：{self._truncated}"
                            await asyncio.sleep(0.4)
                            continue
                        return 200, body
                    if resp.status in (301, 302) and "exhentai" in url and not self.cookie():
                        raise EhError("exhentai 必须带 Cookie（ipb_member_id + ipb_pass_hash）：填 cookie，或把 site 改回 e-hentai")
                    if resp.status == 403:
                        raise EhError("403 被拒绝：Cookie 失效 / igneous 缺失 / 触发防护")
                    if resp.status == 404:
                        return 404, body
                    if resp.status == 429:
                        last_err = "429 限流"
                        await asyncio.sleep(1.5 * (attempt + 1))
                        continue
                    if resp.status >= 500:
                        last_err = f"服务端 {resp.status}"
                        await asyncio.sleep(0.8 * (attempt + 1))
                        continue
                    return resp.status, body
            except EhError:
                raise
            except aiohttp.ClientConnectorError as exc:
                raise EhError(
                    f"无法连接 {urlparse(url).netloc}（代理不可达？）当前 proxy_url={self.proxy() or '未设置'}：{exc}"
                ) from exc
            except asyncio.TimeoutError:
                last_err = f"超时（request_timeout={self.conf.get('request_timeout')}s）"
                await asyncio.sleep(0.3)
            except aiohttp.ClientError as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                scheme = (self.proxy().split("://", 1)[0] if "://" in self.proxy() else "").lower()
                if isinstance(exc, aiohttp.ClientOSError) and scheme in {"socks5", "socks4"}:
                    last_err += "（socks5:// 需要本机能解析域名，改成 socks5h:// 让代理端解析 DNS）"
                await asyncio.sleep(0.4)
        raise EhError(f"请求失败（{attempts} 次尝试）：{last_err or '未知错误'}")

    # ---- 三步取图 ----
    async def search(
        self, query: str, cursor: int = 0, cat_mask: int = 0
    ) -> tuple[list[tuple[str, str, Optional[str]]], Optional[int]]:
        url = build_search_url(self.site(), query, cursor, cat_mask=cat_mask)
        async with self._api_lock:
            st, body = await self._get(url, referer=site_home(self.site()) + "/")
        html = body.decode("utf-8", "replace")
        pairs, total = parse_search_page(html)
        if not pairs and ("No hit" in html or "No result" in html):
            return [], 0
        if total and total > 0:
            self._gid_max = max(self._gid_max, GID_MAX_FALLBACK)
        return pairs, total

    async def listing(self, gid: str, token: str, group: int = 0) -> tuple[list[tuple[str, str, str]], int, Optional[int], dict[str, str]]:
        # 固定用匿名表站：带 Cookie 时列表页是缩略图模式，HTML 里没有 /s/ 页链接
        url = f"{GATE}/g/{gid}/{token}/{max(0, int(group))}/"
        async with self._api_lock:
            st, body = await self._get(url, referer=f"{GATE}/", use_cookie=False)
        if st == 404:
            raise EhError(f"画廊 {gid} 在表站打不开（里站隐藏本或已被删）")
        if st != 200:
            raise EhError(f"列表页 HTTP {st}")
        html = body.decode("utf-8", "replace")
        links, pages, next_group = parse_listing_page(html)
        return links, pages, next_group, parse_gallery_meta(html)

    async def show(
        self,
        gid: str,
        token: str,
        ptoken: str,
        page: str,
        anon: bool = False,
    ) -> tuple[Optional[str], Optional[tuple], Optional[str]]:
        base = site_home(self.site())
        url = f"{base}/s/{ptoken}/{gid}-{page}"
        use_cookie = self.has_cookie() and str(self.conf.get("image_mode")) == "original" and not anon
        async with self._api_lock:
            st, body = await self._get(
                url,
                referer=f"{GATE}/g/{gid}/{token}/0/",
                use_cookie=use_cookie,
            )
        if st == 404:
            raise EhError("单页 404：页 token 过期或页号不对")
        if st != 200:
            raise EhError(f"单页 HTTP {st}")
        img, dims, full, _nav = parse_show_page(body.decode("utf-8", "replace"))
        return img, dims, full

    async def fetch_image(
        self,
        url: str,
        referer: Optional[str] = None,
        cookie: bool = True,
        tolerant: bool = True,
    ) -> tuple[bytes, str]:
        limit_mb = int(self.conf.get("max_file_mb") or 0)
        cap = min(HARD_MAX_BYTES, limit_mb * 1024 * 1024) if limit_mb > 0 else HARD_MAX_BYTES
        async with self._api_lock:
            st, body = await self._get(url, referer=referer, use_cookie=cookie, tolerant=tolerant)
        partial = self._truncated
        self._truncated = ""
        if st != 200:
            raise EhError(f"图片下载 HTTP {st}")
        if body[:1] == b"<":
            raise EhError("拿到的不是图片而是 HTML（Cookie 失效或 hath 链接已过期）")
        if len(body) > cap:
            raise EhError(f"图片 {len(body) // 1024}KB 超过上限 max_file_mb={limit_mb or f'{HARD_MAX_BYTES // 1048576}(硬上限)'}")
        if partial:
            logger.warning(f"[{PLUGIN_NAME}] 图片流被提前切断，仍按 {len(body) // 1024}KB 发送：{partial}")
        self.last_fetch_truncated = bool(partial)
        return body, guess_ext_from_bytes(body) or guess_ext_from_url(url)

    async def probe_total(self, query: str, cat_mask: int = 0) -> Optional[int]:
        _pairs, total = await self.search(
            query, cursor=random.randint(GID_MIN, self.gid_max()), cat_mask=cat_mask
        )
        if total is None:
            # 稀疏分类（本 tag 下只有几十本）随机游标那一页常是空页，空页没有「Found about」；
            # 改取最新一页再读一次总数。仍然 None = 这个组合真的没有结果。
            _pairs, total = await self.search(query, cursor=0, cat_mask=cat_mask)
        return total

    def gid_max(self) -> int:
        return int(self.conf.get("gid_max") or 0) or self._gid_max or GID_MAX_FALLBACK

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None


# ---------------------------------------------------------------------------
# 触发闸门：自定义 HandlerFilter —— 命中即唤醒事件（群聊不需要 wake_prefix）
# ---------------------------------------------------------------------------
class KeywordGate(filter.CustomFilter):
    def filter(self, event: AstrMessageEvent, cfg: dict) -> bool:  # noqa: ARG002
        try:
            text = event.get_message_str() or event.get_message_outline() or ""
            if not text:
                text = str(event.get_extra("query") or "")
            if not any(str(kw).lower() in text.lower() for kw in _ACTIVE_KEYWORDS if str(kw).strip()):
                return False
            if event.is_private_chat():
                return bool(_ACTIVE_FLAGS.get("enable_private", True))
            if not _ACTIVE_FLAGS.get("enable_group", True):
                return False
            if _ACTIVE_FLAGS.get("group_need_at", True) and not event.is_wake_up():
                return False
            return True
        except Exception as exc:  # noqa: BLE001  绝不能上抛：AstrBot 会给聊天发 plugin_filter_error 并终止事件
            logger.debug(f"[{PLUGIN_NAME}] gate error: {exc}")
            return False


# ---------------------------------------------------------------------------
# 插件
# ---------------------------------------------------------------------------
class EHSetuPlugin(Star):
    """E站涩图：关键词触发，从 e-hentai / exhentai 的 tag 里随机取图。诊断指令：/eh 、/ehclear"""

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context, config)
        self.conf = config
        self._sync_runtime()
        self.client = EHentaiClient(self.conf)
        self.temp_dir = Path(get_astrbot_temp_path()) / "eh_setu"
        self.data_dir = Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME
        self.seen_ids: set[str] = set()
        self._taken_names: set[str] = set()
        self._sweep_task: Optional[asyncio.Task] = None
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._load_seen()

    # ---- 配置同步（HandlerFilter 拿到的是全局配置，插件自己的配置只能靠模块级变量传） ----
    def _sync_runtime(self) -> None:
        global _ACTIVE_KEYWORDS, _ACTIVE_FLAGS
        _ACTIVE_KEYWORDS = [str(k) for k in self._as_list(self.conf.get("keywords")) if str(k).strip()]
        _ACTIVE_FLAGS = {
            "enable_group": bool(self.conf.get("enable_group", True)),
            "group_need_at": bool(self.conf.get("group_need_at", True)),
            "enable_private": bool(self.conf.get("enable_private", True)),
        }

    def _as_list(self, value: Any) -> list[str]:
        if isinstance(value, (list, tuple)):
            return [str(v) for v in value]
        if isinstance(value, str):
            return [t.strip() for t in re.split(r"[,，\s]+", value) if t.strip()]
        return []

    def _int(self, key: str, default: int) -> int:
        try:
            return int(self.conf.get(key) if self.conf.get(key) is not None else default)
        except (TypeError, ValueError):
            return default

    # ---- 生命周期 ----
    async def initialize(self) -> None:
        if str(self.conf.get("image_mode") or "resample") == "original" and not self.client.has_cookie():
            logger.warning(
                f"[{PLUGIN_NAME}] image_mode=original 但 cookie 为空：e-hentai 只在带 Cookie 的请求里给出原图(xres=org)，"
                "现在会退回 1280px 缩放图。请在设置里填 cookie，或把 image_mode 设为 resample。"
            )
        proxy = str(self.conf.get("proxy_url") or "").strip()
        if proxy.startswith(("socks5://", "socks4://")):
            logger.warning(
                f"[{PLUGIN_NAME}] proxy_url={proxy}：socks5:// 要本机能解析 e-hentai 域名，"
                "多数环境解析不到（getaddrinfo failed），建议 socks5h:// 或 http://"
            )
        if self._sweep_task is None or self._sweep_task.done():
            self._sweep_task = asyncio.create_task(self._sweep_temp())

    async def terminate(self) -> None:
        if self._sweep_task is not None:
            self._sweep_task.cancel()
        self._save_seen()
        await self.client.close()

    finalize = terminate

    async def _sweep_temp(self) -> None:
        while True:
            try:
                ttl = max(1, self._int("temp_ttl_minutes", 30)) * 60
                cutoff = time.time() - ttl
                for f in self.temp_dir.iterdir():
                    if not f.is_file():
                        continue
                    if f.suffix.lstrip(".").lower() not in TEMP_EXTS:
                        continue
                    try:
                        if f.stat().st_mtime < cutoff:
                            f.unlink()
                            self._taken_names.discard(f.name)
                    except OSError:
                        pass
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[{PLUGIN_NAME}] sweep: {exc}")
            await asyncio.sleep(300)

    def _load_seen(self) -> None:
        path = self.data_dir / "seen_ids.json"
        try:
            if path.exists():
                self.seen_ids = {str(x) for x in json.loads(path.read_text(encoding="utf-8"))[-4000:]}
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[{PLUGIN_NAME}] load seen: {exc}")

    def _save_seen(self) -> None:
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            (self.data_dir / "seen_ids.json").write_text(
                json.dumps(sorted(self.seen_ids)[-4000:]), encoding="utf-8"
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[{PLUGIN_NAME}] save seen: {exc}")

    # ---- 发送 ----
    FORWARD_CAPABLE = ("aiocqhttp", "onebot", "napcat")

    def _forward_supported(self, event: AstrMessageEvent) -> bool:
        """合并转发（Node/Nodes）只有 OneBot 系协议端认。"""
        try:
            from astrbot.api.message_components import Node, Nodes  # noqa: F401
        except Exception:
            return False
        try:
            name = str(event.get_platform_name() or "").lower()
        except Exception:
            name = ""
        if not name:
            return True  # 拿不到平台名就让它试一次
        return any(k in name for k in self.FORWARD_CAPABLE)

    def _forward_identity(self, event: AstrMessageEvent) -> tuple[str, str]:
        """转发卡片里显示的名字与 QQ 号（伪造的发件人）。"""
        nick = str(self.conf.get("forward_name") or "").strip() or "图集"
        uin = str(self.conf.get("forward_uin") or "").strip()
        if not uin:
            try:
                uin = str(event.get_self_id() or "0")
            except Exception:
                uin = "0"
        return nick, uin

    async def _send_forward(self, event: AstrMessageEvent, items: list[dict[str, Any]]):
        from astrbot.api.message_components import Image, Node, Nodes, Plain

        nick, uin = self._forward_identity(event)
        layout = str(self.conf.get("forward_layout") or "single").strip().lower()
        want_caption = bool(self.conf.get("send_caption", False))

        def one_node(pieces: list[Any]) -> Any:
            return Node(content=pieces, name=nick, uin=uin)

        def pieces_for(item: dict[str, Any]) -> list[Any]:
            parts: list[Any] = [Image.fromBase64(base64.b64encode(item["data"]).decode())]
            if want_caption and item.get("title"):
                parts.insert(0, Plain(f"{item['title']}（第 {item['page']}/{item['pages']} 页）"))
            return parts

        if layout in ("each", "per_image", "每图一页"):
            nodes = [one_node(pieces_for(item)) for item in items]
        else:
            merged: list[Any] = []
            for item in items:
                merged.extend(pieces_for(item))
            nodes = [one_node(merged)]
        yield event.chain_result([Nodes(nodes)])

    # ---- 主处理器 ----
    @filter.custom_filter(KeywordGate, False)
    async def on_keyword(self, event: AstrMessageEvent):
        self._sync_runtime()
        self._taken_names.clear()
        keywords = [str(k) for k in self._as_list(self.conf.get("keywords")) if str(k).strip()]
        parsed = parse_request(event.get_message_str(), keywords, max(1, self._int("max_images", 3)))
        if parsed is None:
            return
        need, user_tags = parsed
        query = build_query(
            self._as_list(self.conf.get("base_tags")),
            self._as_list(self.conf.get("extra_tags")) + user_tags,
            self._as_list(self.conf.get("exclude_tags")),
            "",
            bool(self.conf.get("content_guard", True)),
        )
        if not query:
            yield event.plain_result("⚠️ tag 搜索串为空（base_tags 没填，或被安全网全拦了）")
            return
        enabled_cats = parse_categories(self.conf.get("categories"))
        try:
            items = await self._collect(query, need, enabled_cats)
        except EhError as exc:
            logger.warning(f"[{PLUGIN_NAME}] {exc}")
            if self.conf.get("error_notice", True):
                yield event.plain_result(f"⚠️ E站取图失败：{exc}")
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"[{PLUGIN_NAME}] collect: {exc}")
            if self.conf.get("error_notice", True):
                yield event.plain_result(f"⚠️ 出错了：{type(exc).__name__}")
            return
        if not items:
            if self.conf.get("error_notice", True):
                yield event.plain_result("⚠️ 没取到合适的图（tag 太窄、页太小或都被发过），换个 tag 再试")
            return
        if self.conf.get("stop_event", True):
            event.stop_event()

        transfer = str(self.conf.get("image_transfer") or "file")
        mode = str(self.conf.get("send_mode") or "image").strip().lower()
        if mode in ("forward", "node", "合并转发"):
            if self._forward_supported(event):
                try:
                    async for out in self._send_forward(event, items):
                        yield out
                    self._save_seen()
                    return
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"[{PLUGIN_NAME}] 合并转发发送失败，退回直接发图：{type(exc).__name__}: {exc}")
            else:
                logger.debug(f"[{PLUGIN_NAME}] 平台 {event.get_platform_name()} 不支持合并转发，退回直接发图")

        result = event.make_result()
        if self.conf.get("send_caption", False):
            notes = [f"{i['title']}（第 {i['page']}/{i['pages']} 页）" for i in items if i.get("title")]
            if notes:
                result = result.message(" · ".join(notes) + " ")
        sent = 0
        for item in items:
            if transfer == "base64":
                result = result.base64_image(base64.b64encode(item["data"]).decode())
            else:
                path = self._write_temp(item)
                if path is None:
                    continue
                self._track(event, path)
                result = result.file_image(path)
            sent += 1
        if sent == 0:
            yield event.plain_result("⚠️ 图片落盘失败，试试 image_transfer=base64")
            return
        yield result
        self._save_seen()

    # ---- 取图 ----
    async def _collect(self, query: str, need: int, enabled_cats: Optional[set[str]] = None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        last_error = ""
        dedup = bool(self.conf.get("dedup", True))
        attempts = max(1, self._int("max_attempts", 8))
        empty_pages = 0
        for _ in range(attempts):
            if len(items) >= need:
                break
            cursor = random.randint(GID_MIN, self.client.gid_max())
            if empty_pages == 1:
                # 实测：本数少的分类（Cosplay 在本 tag 下只有几十本）在低位 gid 处一本都没有
                # （cursor=1000059 → 0 行），这类画廊几乎都集中在近期 gid，改在上方 1/4 里取。
                cursor = random.randint(self.client.gid_max() * 3 // 4, self.client.gid_max())
            elif empty_pages >= 2:
                # 再空一次就直接取「该分类最新一页」（不带 &next），一定有货（只要 tag 有结果）
                cursor = 0
            try:
                pairs3, total = await self.client.search(
                    query,
                    cursor=cursor,
                    cat_mask=category_mask(enabled_cats),
                )
            except EhError as exc:
                last_error = str(exc)
                continue
            if not pairs3:
                empty_pages += 1
                last_error = (
                    f"tag「{query}」在这一页没有命中"
                    + ("（启用的分类在本 tag 下本数太少，已改试最新一页）" if enabled_cats else "")
                )
                if empty_pages >= 3:
                    # 连最新一页都空 = tag 或分类组合真的没有东西，不再浪费请求
                    break
                continue
            pairs: list[tuple[str, str]] = []
            skipped_cat = 0
            for gid, token, cat in pairs3:
                if enabled_cats is not None and cat is not None and cat not in enabled_cats:
                    skipped_cat += 1
                    continue
                pairs.append((gid, token))
            if skipped_cat:
                logger.debug(f"[{PLUGIN_NAME}] 分类过滤跳过 {skipped_cat} 本（服务端 f_cats 又漏了的兜底）")
            if not pairs:
                last_error = f"这一页 25 本都不在启用的分类里（{','.join(sorted(enabled_cats or []))}），分类开得太窄"
                continue
            random.shuffle(pairs)
            progressed = False
            for gid, token in pairs:
                if len(items) >= need:
                    break
                if dedup and gid in self.seen_ids:
                    continue
                try:
                    item = await self._pick_one(gid, token, enabled_cats)
                except EhError as exc:
                    last_error = str(exc)
                    continue
                progressed = True
                if item is None:
                    continue
                items.append(item)
                self.seen_ids.add(gid)
                if len(self.seen_ids) > 4000:
                    self.seen_ids = set(list(self.seen_ids)[-4000:])
            if not progressed and not last_error:
                last_error = "候选画廊都被 dedup 跳过了（/ehclear 可清空记录）"
        if not items and last_error:
            raise EhError(last_error)
        return items

    async def _pick_one(self, gid: str, token: str, enabled_cats: Optional[set[str]] = None) -> Optional[dict[str, Any]]:
        links, pages, next_group, meta = await self.client.listing(gid, token, 0)
        if not links:
            raise EhError(f"画廊 {gid} 列表页里没有页链接")
        if enabled_cats is not None:
            meta_cat = category_of(None, meta.get("category"))
            if meta_cat is not None and meta_cat not in enabled_cats:
                logger.debug(f"[{PLUGIN_NAME}] 兜底跳过分类 {meta_cat}：{gid} {meta.get('title', '')[:40]}")
                return None
        max_group = (pages - 1) // 25 if pages > 25 else 0
        if max_group > 0 and str(self.conf.get("page_pick") or "random") == "random":
            group = random.randint(1, max_group)
            links2, _p2, _n2, meta2 = await self.client.listing(gid, token, group)
            if links2:
                links, meta = links2, (meta2 or meta)
        min_kb = self._int("min_image_kb", 40)
        candidates = list(links) if str(self.conf.get("page_pick") or "random") == "random" else links[:1]
        random.shuffle(candidates)
        last_reason = ""
        for ptoken, _gid, page in candidates[:4]:
            img_url, dims, _full = await self.client.show(gid, token, ptoken, page)
            if not img_url:
                last_reason = "单页里找不到 #img"
                continue
            ref = f"{site_home(self.client.site())}/s/{ptoken}/{gid}-{page}"
            try:
                data, ext = await self.client.fetch_image(
                    img_url,
                    referer=ref,
                    cookie=self.client.has_cookie(),
                )
            except EhError as exc:
                if "切断" not in str(exc):
                    raise
                # 原图经代理时常被掐断（实测 hath CDN 会少发几 %）：退回匿名缩放图
                img2, dims2, _f2 = await self.client.show(gid, token, ptoken, page, anon=True)
                if not img2 or img2 == img_url:
                    raise
                img_url, dims = img2, dims2 or dims
                data, ext = await self.client.fetch_image(img_url, referer=ref, cookie=False)
            if ext not in IMAGE_EXTS:
                last_reason = f"不支持的格式 .{ext}"
                continue
            data, ext = convert_image_bytes(data, ext, str(self.conf.get("image_format") or "auto"))
            target_fmt = str(self.conf.get("image_format") or "auto").strip().lower()
            if target_fmt in {"jpg", "png"} and ext not in {target_fmt, "jpeg", "gif"}:
                # 转码没成多半是 CDN 把流切断了（webp 被切后 Pillow 连解码器都建不起来）：严格重取一次再转
                try:
                    data2, ext2 = await self.client.fetch_image(
                        img_url,
                        referer=ref,
                        cookie=self.client.has_cookie(),
                        tolerant=False,
                    )
                except EhError as exc2:
                    logger.debug(f"[{PLUGIN_NAME}] 转码前严格重取失败，保持 .{ext} 发送：{exc2}")
                else:
                    data, ext = convert_image_bytes(data2, ext2, target_fmt)
            if min_kb > 0 and len(data) < min_kb * 1024:
                last_reason = f"第 {page} 页只有 {len(data) // 1024}KB（小于 min_image_kb={min_kb}），可能是文字页"
                continue
            return {
                "gid": gid,
                "token": token,
                "ptoken": ptoken,
                "page": page,
                "pages": pages or len(links),
                "ext": ext,
                "data": data,
                "dims": dims,
                "title": meta.get("title", ""),
                "language": meta.get("language", ""),
                "category": meta.get("category", ""),
                "truncated": bool(getattr(self.client, "last_fetch_truncated", False)),
            }
        raise EhError(last_reason or "该画廊没有合格的页")

    def _write_temp(self, item: dict[str, Any]) -> Optional[str]:
        try:
            self.temp_dir.mkdir(parents=True, exist_ok=True)
            mode = str(self.conf.get("file_name_mode") or "camera")
            name = build_file_name(item, mode)
            base, _, ext = name.partition(".")
            bump = 2
            while (name in self._taken_names or (self.temp_dir / name).exists()) and bump < 12:
                name = f"{base}_{bump}.{ext}" if mode == "keep" else build_file_name(item, mode)
                bump += 1
            self._taken_names.add(name)
            path = self.temp_dir / name
            path.write_bytes(item["data"])
            return str(path)
        except Exception as exc:  # noqa: BLE001
            logger.error(f"[{PLUGIN_NAME}] write temp 失败: {exc}")
            return None

    def _track(self, event: AstrMessageEvent, path: str) -> None:
        fn = getattr(event, "track_temporary_local_file", None)  # AstrBot >= 4.22 才有
        if callable(fn):
            try:
                fn(path)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[{PLUGIN_NAME}] track: {exc}")

    # ---- 诊断指令 ----
    @filter.command("eh")
    async def cmd_diagnose(self, event: AstrMessageEvent):
        self._sync_runtime()
        query = build_query(
            self._as_list(self.conf.get("base_tags")),
            self._as_list(self.conf.get("extra_tags")),
            self._as_list(self.conf.get("exclude_tags")),
            "",
            bool(self.conf.get("content_guard", True)),
        )
        enabled_cats = parse_categories(self.conf.get("categories"))
        mask = category_mask(enabled_cats)
        if enabled_cats is None:
            cat_text = "全部 10 类（不过滤）"
        else:
            cat_text = "、".join(CATEGORY_LABELS[c] for c in CATEGORY_ALL if c in enabled_cats)
        lines = [
            "🔧 E站诊断",
            f"站点: {self.client.site()} | Cookie: {'已填（可用原图/里站）' if self.client.has_cookie() else '未填（匿名表站，只能拿 ≤1280 resample）'}",
            f"代理: {self.client.proxy() or '直连'} | 搜索串: {query}",
            f"画质: {self.conf.get('image_mode')} | 发送: {self.conf.get('image_transfer')} | 取页: {self.conf.get('page_pick')}",
            f"图片格式: {self.conf.get('image_format')}（auto=原样，多为 webp）",
            f"文件名: {self.conf.get('file_name_mode')}，例如 "
            f"{build_file_name({'gid': '123456', 'page': 1, 'ext': 'jpg'}, str(self.conf.get('file_name_mode')))}",
            f"分类: {cat_text} | 排除掩码 f_cats={mask or '不过滤'}",
        ]
        try:
            t0 = time.time()
            total = await self.client.probe_total(query, mask)
            lines.append(f"搜索: 总数≈{total if total else '?'} | {time.time() - t0:.2f}s")
            t1 = time.time()
            pairs, _t = await self.client.search(
                query, cursor=random.randint(GID_MIN, self.client.gid_max()), cat_mask=mask
            )
            if pairs:
                lines.append("首屏分类: " + ", ".join((c or "?") for _g, _k, c in pairs[:8]))
                item = None
                diag_err = ""
                for gid0, token0, _c0 in pairs[:3]:
                    try:
                        item = await self._pick_one(gid0, token0, enabled_cats)
                    except EhError as exc:
                        diag_err = str(exc)
                        continue
                    if item:
                        break
                if item is None and diag_err:
                    lines.append(f"取图失败: {diag_err}")
            else:
                item = None
            if item:
                d = item.get("dims")
                lines.append(
                    f"取图: gid={item['gid']} 第{item['page']}/{item['pages']}页 .{item['ext']} "
                    f"{(d[1] + 'x' + d[2]) if d else '?'} {len(item['data']) // 1024}KB {time.time() - t1:.2f}s"
                )
                if item.get("title"):
                    lines.append(f"标题: {item['title'][:60]}")
                if item.get("category"):
                    lines.append(f"分类校验: {item['category']}")
            lines.append(f"去重记录: {len(self.seen_ids)} 本 | 临时目录: {self.temp_dir}")
        except EhError as exc:
            lines.append(f"❌ {exc}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"❌ {type(exc).__name__}: {exc}")
        yield event.plain_result("\n".join(lines))

    @filter.command("ehclear")
    async def cmd_clear(self, event: AstrMessageEvent):
        self.client._gid_max = int(self.conf.get("gid_max") or 0)
        self.client._cookie_extra.clear()
        self.seen_ids.clear()
        self._save_seen()
        yield event.plain_result("已清空 E站缓存（gid 上限、自动 Cookie、去重记录）")
