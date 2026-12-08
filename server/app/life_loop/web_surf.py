"""实时联网搜索、大众生活热榜聚合与热点配图抓取模块。

数据通道（全部显式 `trust_env=False` 直连国内接口）：
1. 搜索：`DeepSeek /v1/tools/search`（主）→ 可选 Bocha / Tavily → 必应中文兜底；
2. 生活热榜：抖音热搜、豆瓣热门电影/剧集/图书、今日头条热榜、百度热搜，并同步提取封面配图直链；
3. 网页深读：`DeepSeek /v1/tools/fetch` 读取正文 Markdown；
4. 热点配图抓取（`fetch_topic_images`）：按“热榜直链 → 网页 `og:image`/正文图 → 必应中文搜图”三级拉取，
   内置电商/Logo 屏蔽、标题关键词相关性过滤以及代理 URL 文件名 + SHA-256 内容双去重。
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import random
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urljoin

import httpx

from app.core.config import settings
from app.core.media import download_remote_image, read_upload_bytes

logger = logging.getLogger(__name__)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


@dataclass(slots=True)
class SurfItem:
    title: str
    summary: str
    url: str
    source: str
    category: str
    published_at: str = ""
    image_url: str = ""


def _clean_text(raw: str, max_len: int = 220) -> str:
    if not raw:
        return ""
    txt = html.unescape(raw)
    txt = _HTML_TAG_RE.sub(" ", txt)
    txt = _WHITESPACE_RE.sub(" ", txt).strip()
    if len(txt) > max_len:
        return txt[: max_len - 1].rstrip() + "…"
    return txt


def _parse_rss_xml(xml_text: str, source: str, category: str, limit: int = 8) -> list[SurfItem]:
    items: list[SurfItem] = []
    try:
        root = ET.fromstring(xml_text)
    except Exception:
        return items

    nodes = root.findall(".//item")
    if not nodes:
        nodes = root.findall(".//{http://www.w3.org/2005/Atom}entry")

    for node in nodes:
        if len(items) >= limit:
            break
        title = _clean_text(
            (node.findtext("title") or node.findtext("{http://www.w3.org/2005/Atom}title") or ""),
            max_len=110,
        )
        link = (node.findtext("link") or "").strip()
        if not link:
            link_el = node.find("{http://www.w3.org/2005/Atom}link")
            if link_el is not None:
                link = str(link_el.attrib.get("href") or "").strip()

        desc = (
            node.findtext("description")
            or node.findtext("{http://www.w3.org/2005/Atom}summary")
            or node.findtext("{http://www.w3.org/2005/Atom}content")
            or ""
        )
        summary = _clean_text(desc, max_len=180)
        if not title:
            continue
        items.append(
            SurfItem(
                title=title,
                summary=summary or title,
                url=link,
                source=source,
                category=category,
            )
        )
    return items


async def _fetch_douyin_hot(client: httpx.AsyncClient, limit: int = 12) -> list[SurfItem]:
    try:
        resp = await client.get("https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/")
        if resp.status_code != 200:
            return []
        word_list = resp.json().get("word_list") or []
        results: list[SurfItem] = []
        for idx, row in enumerate(word_list[:limit], start=1):
            word = _clean_text(str(row.get("word") or ""), max_len=80)
            if not word:
                continue
            hot_val = int(row.get("hot_value") or 0)
            hot_w = f"{hot_val / 10000:.0f}万热度" if hot_val >= 10000 else "正在上升"
            wc = row.get("word_cover") or {}
            cover_list = wc.get("url_list") if isinstance(wc, dict) else None
            img_u = str(cover_list[0]).strip() if cover_list else ""
            results.append(
                SurfItem(
                    title=word,
                    summary=f"抖音实时热搜榜第{idx}位（{hot_w}），全网刷屏讨论中",
                    url=f"https://www.douyin.com/search/{word}",
                    source="抖音热搜",
                    category="social_hot",
                    image_url=img_u,
                )
            )
        return results
    except Exception as exc:
        logger.debug("Douyin hot fetch failed: %s", exc)
        return []


async def _fetch_douban_collection(
    client: httpx.AsyncClient,
    collection: str,
    source_label: str,
    limit: int = 8,
) -> list[SurfItem]:
    try:
        resp = await client.get(
            f"https://m.douban.com/rexxar/api/v2/subject_collection/{collection}/items",
            params={"count": limit},
            headers={**_HEADERS, "Referer": "https://m.douban.com/"},
        )
        if resp.status_code != 200:
            return []
        rows = resp.json().get("subject_collection_items") or []
        results: list[SurfItem] = []
        for row in rows[:limit]:
            title = _clean_text(str(row.get("title") or ""), max_len=80)
            if not title:
                continue
            subtitle = _clean_text(str(row.get("card_subtitle") or row.get("info") or ""), max_len=140)
            rating_obj = row.get("rating") or {}
            rating_val = rating_obj.get("value")
            rating_str = f"豆瓣 {rating_val} 分" if rating_val else "豆瓣热议中"
            desc = _clean_text(str(row.get("description") or ""), max_len=120)
            summary = f"{rating_str} · {subtitle}" + (f"（{desc}）" if desc else "")
            cover_obj = row.get("cover") or {}
            pic_obj = row.get("pic") or {}
            img_u = str(
                (cover_obj.get("url") if isinstance(cover_obj, dict) else "")
                or (pic_obj.get("normal") if isinstance(pic_obj, dict) else "")
                or ""
            ).strip()
            results.append(
                SurfItem(
                    title=f"《{title}》",
                    summary=summary[:200],
                    url=str(row.get("url") or "").strip(),
                    source=source_label,
                    category="douban_culture",
                    image_url=img_u,
                )
            )
        return results
    except Exception as exc:
        logger.debug("Douban %s fetch failed: %s", collection, exc)
        return []


async def _fetch_toutiao_hot(client: httpx.AsyncClient, limit: int = 10) -> list[SurfItem]:
    try:
        resp = await client.get("https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc")
        if resp.status_code != 200:
            return []
        rows = resp.json().get("data") or []
        results: list[SurfItem] = []
        for row in rows[:limit]:
            title = _clean_text(str(row.get("Title") or ""), max_len=90)
            if not title:
                continue
            label = str(row.get("LabelDesc") or row.get("Label") or "").strip()
            hot_val = str(row.get("HotValue") or "").strip()
            url = str(row.get("Url") or "").strip()
            summary = f"今日头条实时热榜" + (f"（{label}）" if label else "") + (f" · 热度 {hot_val}" if hot_val else "")
            img_obj = row.get("Image") or {}
            img_u = str(img_obj.get("url") if isinstance(img_obj, dict) else "").strip()
            results.append(
                SurfItem(
                    title=title,
                    summary=summary,
                    url=url,
                    source="头条热榜",
                    category="social_hot",
                    image_url=img_u,
                )
            )
        return results
    except Exception as exc:
        logger.debug("Toutiao hot fetch failed: %s", exc)
        return []


async def _fetch_baidu_hot(client: httpx.AsyncClient, limit: int = 10) -> list[SurfItem]:
    try:
        resp = await client.get("https://top.baidu.com/api/board?platform=wise&tab=realtime")
        if resp.status_code != 200:
            return []
        cards = ((resp.json().get("data") or {}).get("cards")) or []
        results: list[SurfItem] = []
        for card in cards:
            for block in card.get("content") or []:
                inner_list = (
                    block.get("content") if isinstance(block, dict) and "content" in block else [block]
                )
                for row in inner_list or []:
                    if not isinstance(row, dict):
                        continue
                    title = _clean_text(str(row.get("word") or row.get("query") or ""), max_len=90)
                    desc = _clean_text(str(row.get("desc") or ""), max_len=180)
                    url = str(row.get("rawUrl") or row.get("url") or "").strip()
                    img_u = str(row.get("img") or "").strip()
                    if not title:
                        continue
                    results.append(
                        SurfItem(
                            title=title,
                            summary=desc or title,
                            url=url,
                            source="百度热搜",
                            category="social_hot",
                            image_url=img_u,
                        )
                    )
                    if len(results) >= limit:
                        return results
        return results
    except Exception as exc:
        logger.debug("Baidu hot fetch failed: %s", exc)
        return []


async def _fetch_rss_feed(
    client: httpx.AsyncClient,
    url: str,
    source: str,
    category: str,
    limit: int = 6,
) -> list[SurfItem]:
    try:
        resp = await client.get(url)
        if resp.status_code != 200:
            return []
        return _parse_rss_xml(resp.text, source=source, category=category, limit=limit)
    except Exception as exc:
        logger.debug("RSS fetch failed for %s: %s", source, exc)
        return []


async def _search_deepseek_tool(client: httpx.AsyncClient, query: str, limit: int = 5) -> list[SurfItem]:
    """DeepSeek official Search Tool API (POST /v1/tools/search) using the same DEEPSEEK_API_KEY."""
    if not settings.deepseek_api_key:
        return []
    try:
        base = settings.deepseek_base_url.rstrip("/")
        resp = await client.post(
            f"{base}/v1/tools/search",
            headers={
                "Authorization": f"Bearer {settings.deepseek_api_key}",
                "Content-Type": "application/json",
            },
            json={"query": query},
        )
        if resp.status_code != 200:
            logger.debug("DeepSeek search tool HTTP %s: %s", resp.status_code, resp.text[:160])
            return []
        rows = resp.json().get("results") or []
        results: list[SurfItem] = []
        for r in rows[:limit]:
            title = _clean_text(str(r.get("title") or ""), max_len=110)
            summary = _clean_text(str(r.get("summary") or r.get("snippet") or ""), max_len=280)
            site = str(r.get("site_name") or "DeepSeek搜索").strip()
            pub = str(r.get("date") or "")[:10]
            if title:
                img_u = str(r.get("image") or r.get("cover") or r.get("thumbnail") or "").strip()
                results.append(
                    SurfItem(
                        title=title,
                        summary=(f"[{pub}] {summary}" if pub and summary else summary or title)[:300],
                        url=str(r.get("url") or "").strip(),
                        source=f"全网·{site}",
                        category="web_search",
                        published_at=pub,
                        image_url=img_u,
                    )
                )
        return results
    except Exception as exc:
        logger.warning("DeepSeek search tool failed: %s", exc)
        return []


async def _search_bocha(client: httpx.AsyncClient, query: str, limit: int = 5) -> list[SurfItem]:
    """Optional high-accuracy Chinese AI web search API (Bocha AI) when BOCHA_API_KEY is configured."""
    if not settings.bocha_api_key:
        return []
    try:
        resp = await client.post(
            "https://api.bochaai.com/v1/web-search",
            headers={
                "Authorization": f"Bearer {settings.bocha_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "query": query,
                "freshness": "oneWeek",
                "summary": True,
                "count": limit,
            },
        )
        if resp.status_code != 200:
            return []
        pages = (((resp.json().get("data") or {}).get("webPages") or {}).get("value")) or []
        results: list[SurfItem] = []
        for p in pages[:limit]:
            title = _clean_text(str(p.get("name") or ""), max_len=100)
            snippet = _clean_text(str(p.get("summary") or p.get("snippet") or ""), max_len=200)
            site = str(p.get("siteName") or "全网搜索").strip()
            if title:
                results.append(
                    SurfItem(
                        title=title,
                        summary=snippet or title,
                        url=str(p.get("url") or "").strip(),
                        source=f"博查搜索·{site}",
                        category="web_search",
                    )
                )
        return results
    except Exception as exc:
        logger.warning("Bocha web search failed: %s", exc)
        return []


async def _search_tavily(client: httpx.AsyncClient, query: str, limit: int = 5) -> list[SurfItem]:
    """Optional Tavily Web Search API when TAVILY_API_KEY is configured."""
    if not settings.tavily_api_key:
        return []
    try:
        resp = await client.post(
            "https://api.tavily.com/search",
            json={
                "api_key": settings.tavily_api_key,
                "query": query,
                "max_results": limit,
                "search_depth": "basic",
            },
        )
        if resp.status_code != 200:
            return []
        rows = resp.json().get("results") or []
        results: list[SurfItem] = []
        for r in rows[:limit]:
            title = _clean_text(str(r.get("title") or ""), max_len=100)
            snippet = _clean_text(str(r.get("content") or ""), max_len=200)
            if title:
                results.append(
                    SurfItem(
                        title=title,
                        summary=snippet or title,
                        url=str(r.get("url") or "").strip(),
                        source="Tavily全网搜索",
                        category="web_search",
                    )
                )
        return results
    except Exception as exc:
        logger.warning("Tavily web search failed: %s", exc)
        return []


async def _search_bing_cn_html(client: httpx.AsyncClient, query: str, limit: int = 5) -> list[SurfItem]:
    """Free zero-key Chinese web search via Bing China HTML result extraction."""
    try:
        resp = await client.get(
            "https://cn.bing.com/search",
            params={"q": query, "ensearch": "0"},
        )
        if resp.status_code != 200:
            return []
        algos = re.findall(r'<li class="b_algo"[^>]*>(.*?)</li>', resp.text, re.S)
        results: list[SurfItem] = []
        for block in algos:
            if len(results) >= limit:
                break
            h2_m = re.search(r"<h2[^>]*>(.*?)</h2>", block, re.S)
            href_m = re.search(r'<h2[^>]*>.*?href="([^"]+)"', block, re.S)
            p_m = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
            title = _clean_text(h2_m.group(1), max_len=100) if h2_m else ""
            snippet = _clean_text(p_m.group(1), max_len=180) if p_m else ""
            if not title or len(title) < 4:
                continue
            results.append(
                SurfItem(
                    title=title,
                    summary=snippet or title,
                    url=href_m.group(1) if href_m else "",
                    source="必应实时搜索",
                    category="web_search",
                )
            )
        return results
    except Exception as exc:
        logger.debug("Bing CN search failed: %s", exc)
        return []


async def search_live_web(query: str, limit: int = 5, timeout_sec: float = 6.5) -> list[SurfItem]:
    """
    Multi-tier live Chinese Web Search:
      1. DeepSeek official Search Tool API (POST /v1/tools/search, same API key) — crisp full summaries!
      2. Optional BOCHA_API_KEY / TAVILY_API_KEY if configured.
      3. Free built-in fallback: Douyin/Douban live feeds + Bing CN HTML.
    """
    q = query.strip()
    if not q:
        return []

    async with httpx.AsyncClient(
        trust_env=False,
        timeout=timeout_sec,
        follow_redirects=True,
        headers=_HEADERS,
    ) as client:
        # Tier 1: DeepSeek official Search Tool API (primary high-accuracy engine & fallback!)
        if settings.deepseek_api_key:
            ds_res = await _search_deepseek_tool(client, q, limit=limit)
            if ds_res:
                return ds_res

        # Tier 2: Optional Bocha / Tavily API
        if settings.bocha_api_key:
            bocha_res = await _search_bocha(client, q, limit=limit)
            if bocha_res:
                return bocha_res
        if settings.tavily_api_key:
            tavily_res = await _search_tavily(client, q, limit=limit)
            if tavily_res:
                return tavily_res

        # Tier 3: Free platform-targeted live feeds + Bing CN HTML fallback
        tasks: list[Any] = []
        if "抖音" in q:
            tasks.append(_fetch_douyin_hot(client, limit=6))
        if "豆瓣" in q or any(k in q for k in ("电影", "新片", "好看的剧", "热播剧", "书单")):
            tasks.append(_fetch_douban_collection(client, "movie_real_time_hotest", "豆瓣热门电影", limit=5))
            tasks.append(_fetch_douban_collection(client, "tv_real_time_hotest", "豆瓣热门剧集", limit=5))
        tasks.append(_search_bing_cn_html(client, q, limit=limit))

        batches = await asyncio.gather(*tasks, return_exceptions=True)

    merged: list[SurfItem] = []
    seen: set[str] = set()
    for b in batches:
        if not isinstance(b, list):
            continue
        for item in b:
            key = item.title.strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(item)
            if len(merged) >= limit:
                return merged
    return merged


async def fetch_fresh_discovery_pool(
    exclude_titles: set[str] | None = None,
    exclude_urls: set[str] | None = None,
    topic_hint: str | None = None,
    max_items: int = 8,
    timeout_sec: float = 5.5,
) -> list[SurfItem]:
    """
    Fetch a vibrant, non-programmer-heavy live discovery pool for Lin Zhixia:
    ~80% lifestyle & social trending (Douyin Hot Search, Douban Hot Movies/TV/Books,
    Toutiao Hot, Baidu Realtime Hot, XHS lifestyle topics), ~20% sspai lifestyle/tools spice.
    """
    excluded_t = {t.strip().lower() for t in (exclude_titles or set()) if t}
    excluded_u = {u.strip() for u in (exclude_urls or set()) if u}

    async with httpx.AsyncClient(
        trust_env=False,
        timeout=timeout_sec,
        follow_redirects=True,
        headers=_HEADERS,
    ) as client:
        tasks: list[Any] = [
            _fetch_douyin_hot(client, limit=10),
            _fetch_baidu_hot(client, limit=8),
            _fetch_toutiao_hot(client, limit=8),
        ]

        # Randomly pick 1-2 Douban collections (movies, TV, or hot books)
        douban_choices = [
            ("movie_real_time_hotest", "豆瓣热门电影"),
            ("tv_real_time_hotest", "豆瓣热门剧集"),
            ("book_hot", "豆瓣热门图书"),
        ]
        for col, label in random.sample(douban_choices, k=2):
            tasks.append(_fetch_douban_collection(client, col, label, limit=6))

        # Mix in 1 rich Xiaohongshu/Douban/Douyin everyday lifestyle & fun-meme query via DeepSeek Search!
        xhs_topic = random.choice([
            "小红书 最近火的 网红零食 美食 打卡",
            "小红书 最近爆火 搞笑 梗 吐槽",
            "抖音 最近爆火 搞笑 日常 趣事",
            "豆瓣 最近热议 电影 剧集 综艺 吐槽",
            "最近 网上 很火的 宠物 猫狗 奇葩 趣闻",
            "最近 年轻人 很火的 周末 城市 玩法 咖啡 奶茶",
        ])
        if settings.deepseek_api_key:
            tasks.append(_search_deepseek_tool(client, xhs_topic, limit=5))
        elif settings.bocha_api_key:
            tasks.append(_search_bocha(client, xhs_topic, limit=4))
        elif random.random() < 0.45:
            tasks.append(_search_bing_cn_html(client, xhs_topic, limit=3))

        if topic_hint and topic_hint.strip():
            tasks.append(search_live_web(topic_hint.strip(), limit=4, timeout_sec=timeout_sec))

        raw_batches = await asyncio.gather(*tasks, return_exceptions=True)

    candidates: list[SurfItem] = []
    seen_titles: set[str] = set()
    for batch in raw_batches:
        if not isinstance(batch, list):
            continue
        for item in batch:
            norm_title = item.title.strip().lower()
            if not norm_title or norm_title in seen_titles:
                continue
            if norm_title in excluded_t or (item.url and item.url in excluded_u):
                continue
            if any(et and (et in norm_title or norm_title in et) for et in excluded_t if len(et) >= 5):
                continue
            seen_titles.add(norm_title)
            candidates.append(item)

    hint_items = [c for c in candidates if c.category == "web_search"]
    other_items = [c for c in candidates if c.category != "web_search"]
    random.shuffle(other_items)

    # Round-robin across diverse lifestyle sources (Douyin, Douban, Baidu, Toutiao, etc.)
    by_source: dict[str, list[SurfItem]] = {}
    for c in other_items:
        by_source.setdefault(c.source, []).append(c)
    source_keys = list(by_source.keys())
    random.shuffle(source_keys)

    mixed: list[SurfItem] = list(hint_items[:3]) if topic_hint else []
    while len(mixed) < max_items and source_keys:
        next_keys: list[str] = []
        for sk in source_keys:
            bucket = by_source[sk]
            if bucket and len(mixed) < max_items:
                mixed.append(bucket.pop(0))
            if bucket:
                next_keys.append(sk)
        source_keys = next_keys

    return mixed[:max_items]


async def fetch_webpage_markdown(url: str, max_chars: int = 1800, timeout_sec: float = 8.0) -> str:
    """Read a webpage as clean Markdown via DeepSeek official Fetch Tool API (POST /v1/tools/fetch)."""
    target = url.strip()
    if not target.startswith(("http://", "https://")) or not settings.deepseek_api_key:
        return ""
    try:
        base = settings.deepseek_base_url.rstrip("/")
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=timeout_sec,
            follow_redirects=True,
        ) as client:
            resp = await client.post(
                f"{base}/v1/tools/fetch",
                headers={
                    "Authorization": f"Bearer {settings.deepseek_api_key}",
                    "Content-Type": "application/json",
                },
                json={"url": target},
            )
            if resp.status_code != 200:
                logger.debug("DeepSeek fetch tool HTTP %s for %s", resp.status_code, target)
                return ""
            data = resp.json()
            text = str(
                data.get("content")
                or data.get("markdown")
                or data.get("text")
                or data.get("summary")
                or ""
            ).strip()
            if len(text) > max_chars:
                text = text[: max_chars - 1].rstrip() + "…"
            return text
    except Exception as exc:
        logger.debug("DeepSeek fetch tool failed for %s: %s", target, exc)
        return ""


_BAD_IMAGE_URL_RE = re.compile(
    r"(?:logo|favicon|avatar|icon|qrcode|wx_qr|wechat_qr|sprite|blank|1x1|pixel|placeholder|"
    r"loading|default_head|badge|watermark|ad_|banner_ad|\.svg(?:\?|$)|\.ico(?:\?|$)|base64,|"
    r"cbu01\.alicdn\.com|1688\.com|pddpic\.com|img\.alicdn\.com)",
    re.IGNORECASE,
)


def _is_caption_relevant_to_query(query: str, caption: str) -> bool:
    """Reject Bing fallback images whose caption doesn't meaningfully match the query subject."""
    q = query.strip().lower()
    cap = caption.strip().lower()
    if not q or not cap:
        return True
    # Extract meaningful Chinese / alphanumeric terms (2+ chars)
    raw_terms = [t for t in re.split(r"[\s,，。、|/_《》「」\"']+", q) if len(t) >= 2]
    # Drop ultra-generic filler words so matching only "景区" or "搞笑" isn't enough!
    generic = {"最近", "热点", "新闻", "搞笑", "好玩", "视频", "图片", "配图", "剧照", "海报", "景区", "网友", "热搜", "2026"}
    core_terms = [t for t in raw_terms if t not in generic]
    if not core_terms:
        core_terms = raw_terms
    if not core_terms:
        return True

    matched = 0
    for term in core_terms:
        if term in cap:
            matched += 1
        elif len(term) >= 4:
            # Allow 2-char core sub-phrase match for compound Chinese phrases
            if any(term[i : i + 2] in cap for i in range(0, len(term) - 1, 2)):
                matched += 0.6
    # Single core entity (e.g. "疯狂动物城2"): must match; multi-term: at least half (or >=1.5) must match
    needed = 1.0 if len(core_terms) <= 2 else min(2.0, len(core_terms) * 0.5)
    return matched >= needed


def _is_candidate_photo_url(url: str) -> bool:
    u = url.strip()
    if not u.startswith(("http://", "https://")):
        return False
    if len(u) > 900 or _BAD_IMAGE_URL_RE.search(u):
        return False
    return True


async def _extract_page_image_urls(client: httpx.AsyncClient, page_url: str, limit: int = 4) -> list[tuple[str, str]]:
    """Extract og:image / article <img> candidates from a real webpage HTML."""
    if not page_url.startswith(("http://", "https://")):
        return []
    try:
        resp = await client.get(page_url, timeout=5.5)
        if resp.status_code != 200 or "text/html" not in (resp.headers.get("content-type") or "").lower():
            return []
        body = resp.text[:160_000]
        title_m = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
        page_title = _clean_text(title_m.group(1), max_len=50) if title_m else ""

        raw_urls: list[str] = []
        # Priority 1: OpenGraph / Twitter card cover image
        for pat in (
            r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\']',
        ):
            for m in re.findall(pat, body, re.I):
                raw_urls.append(html.unescape(m.strip()))

        # Priority 2: Standard content <img> src / data-src / data-original
        for m in re.findall(
            r'<img[^>]+(?:data-original|data-src|src)=["\']([^"\']+)["\']',
            body,
            re.I,
        ):
            raw_urls.append(html.unescape(m.strip()))

        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for ru in raw_urls:
            abs_u = urljoin(page_url, ru)
            if abs_u in seen or not _is_candidate_photo_url(abs_u):
                continue
            seen.add(abs_u)
            out.append((abs_u, page_title))
            if len(out) >= limit:
                break
        return out
    except Exception as exc:
        logger.debug("Page image extraction failed for %s: %s", page_url[:80], exc)
        return []


async def _search_bing_cn_images(client: httpx.AsyncClient, query: str, limit: int = 6) -> list[tuple[str, str]]:
    """Zero-key Chinese image search via Bing China HTML metadata extraction."""
    q = query.strip()
    if not q:
        return []
    try:
        resp = await client.get(
            "https://cn.bing.com/images/search",
            params={"q": q, "first": "1", "form": "HDRSC2", "qft": "+filterui:imagesize-medium"},
            timeout=6.0,
        )
        if resp.status_code != 200:
            return []
        text = resp.text
        # Bing embeds JSON inside HTML-escaped attributes: m="{...&quot;murl&quot;:&quot;https://...&quot;...&quot;t&quot;:&quot;...&quot;}"
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for m_blob in re.findall(r'm="(\{[^"]*murl[^"]*\})"', text):
            unesc = html.unescape(m_blob)
            murl_m = re.search(r'"murl"\s*:\s*"([^"]+)"', unesc)
            title_m = re.search(r'"t"\s*:\s*"([^"]*)"', unesc)
            if not murl_m:
                continue
            img_u = murl_m.group(1).replace("\\/", "/").strip()
            if img_u in seen or not _is_candidate_photo_url(img_u):
                continue
            seen.add(img_u)
            cap = _clean_text(title_m.group(1), max_len=50) if title_m else ""
            if cap and not _is_caption_relevant_to_query(q, cap):
                continue
            out.append((img_u, cap or q[:40]))
            if len(out) >= limit:
                break
        return out
    except Exception as exc:
        logger.debug("Bing CN image search failed for %r: %s", q, exc)
        return []


async def fetch_topic_images(
    query: str = "",
    page_urls: list[str] | None = None,
    image_urls: list[str] | None = None,
    max_images: int = 2,
) -> list[dict[str, str]]:
    """
    Collect and locally cache 1..max_images verified real photos for a news/meme/lifestyle topic:
      1. Direct candidate image_urls (e.g. Douban/Toutiao/Baidu/Douyin covers),
      2. Scraped og:image / article photos from page_urls,
      3. Bing CN image search fallback by query.
    Every returned image is verified (HTTP 200, real JPEG/PNG/WebP/GIF magic bytes, >=10KB) and saved under /uploads/.
    """
    cap_max = max(1, min(3, int(max_images or 2)))
    candidates: list[tuple[str, str]] = []
    seen_urls: set[str] = set()

    def _add_cand(u: str, cap: str) -> None:
        su = (u or "").strip()
        if su and su not in seen_urls and _is_candidate_photo_url(su):
            seen_urls.add(su)
            candidates.append((su, cap or query[:40]))

    for iu in image_urls or []:
        _add_cand(iu, query[:40])

    async with httpx.AsyncClient(
        trust_env=False,
        timeout=6.0,
        follow_redirects=True,
        headers=_HEADERS,
    ) as client:
        valid_pages = [p.strip() for p in (page_urls or []) if p and p.strip().startswith(("http://", "https://"))][:3]
        if valid_pages and len(candidates) < cap_max * 2:
            page_batches = await asyncio.gather(
                *(_extract_page_image_urls(client, pu, limit=3) for pu in valid_pages),
                return_exceptions=True,
            )
            for b in page_batches:
                if isinstance(b, list):
                    for u, cap in b:
                        _add_cand(u, cap)

        if query.strip() and len(candidates) < cap_max * 3:
            bing_cands = await _search_bing_cn_images(client, query.strip(), limit=6)
            for u, cap in bing_cands:
                _add_cand(u, cap)

    saved: list[dict[str, str]] = []
    seen_hashes: set[str] = set()
    seen_stems: set[str] = set()
    for img_u, cap in candidates[: cap_max * 5]:
        if len(saved) >= cap_max:
            break
        # Dedupe proxy-wrapped URLs pointing to the exact same underlying image filename (e.g. 163 nimg proxy)
        decoded_u = unquote(img_u).split("?", 1)[0]
        stem = decoded_u.rsplit("/", 1)[-1].lower()
        if len(stem) >= 12 and stem in seen_stems:
            continue
        local_url = await download_remote_image(img_u, min_bytes=10_000, timeout_sec=7.0)
        if local_url:
            raw_info = read_upload_bytes(local_url)
            if raw_info is not None:
                digest = hashlib.sha256(raw_info[0]).hexdigest()
                if digest in seen_hashes:
                    continue
                seen_hashes.add(digest)
            if len(stem) >= 12:
                seen_stems.add(stem)
            saved.append(
                {
                    "local_url": local_url,
                    "source_url": img_u,
                    "caption": cap or query[:40] or "热点配图",
                }
            )
    return saved
