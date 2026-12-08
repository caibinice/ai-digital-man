"""本地图片媒体存储与多模态转码工具（`/uploads/` 静态资源目录）。

主要能力：
- 校验并落盘用户上传图片与远端拉取图片（魔数校验 JPEG/PNG/WebP/GIF、大小与防缩略图下限限制）；
- 自动按域名推断防盗链 `Referer`（豆瓣/微博/B站/头条/小红书等），保障热点配图下载成功率；
- 提供 `image_url_to_data_uri`（供 DeepSeek Vision 识图）与 `read_upload_bytes`（供 QQ OpenAPI v2 `file_data` 上传）。
"""

from __future__ import annotations

import base64
import logging
import mimetypes
import uuid
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.core.config import DATA_DIR

logger = logging.getLogger(__name__)

UPLOADS_DIR = DATA_DIR / "uploads"
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

MAX_IMAGE_BYTES = 8 * 1024 * 1024
ALLOWED_IMAGE_MIMES = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


def save_image_bytes(raw: bytes, content_type: str | None = None, filename: str | None = None) -> tuple[str, str]:
    """Validate and save image bytes under data/uploads, returning ('/uploads/<name>', mime)."""
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("图片为空或超过 8MB 大小限制")

    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if mime not in ALLOWED_IMAGE_MIMES and filename:
        guessed, _ = mimetypes.guess_type(filename)
        if guessed and guessed.lower() in ALLOWED_IMAGE_MIMES:
            mime = guessed.lower()
    if mime not in ALLOWED_IMAGE_MIMES:
        # Magic-byte fallback
        if raw.startswith(b"\x89PNG"):
            mime = "image/png"
        elif raw.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        elif raw.startswith(b"GIF8"):
            mime = "image/gif"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            mime = "image/webp"
        else:
            raise ValueError("仅支持 JPG / PNG / WebP / GIF 格式图片")

    ext = ALLOWED_IMAGE_MIMES[mime]
    name = f"{uuid.uuid4().hex}{ext}"
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    (UPLOADS_DIR / name).write_bytes(raw)
    return f"/uploads/{name}", mime


def _infer_referer(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if "doubanio.com" in host or "douban.com" in host:
        return "https://www.douban.com/"
    if "sinaimg.cn" in host or "weibo" in host:
        return "https://weibo.com/"
    if "hdslb.com" in host or "bilibili" in host:
        return "https://www.bilibili.com/"
    if "byteimg.com" in host or "toutiaoimg.com" in host or "pstatp.com" in host:
        return "https://www.toutiao.com/"
    if "xhscdn.com" in host or "xiaohongshu" in host:
        return "https://www.xiaohongshu.com/"
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}/"
    return ""


async def download_remote_image(
    url: str,
    content_type: str | None = None,
    filename: str | None = None,
    referer: str | None = None,
    min_bytes: int = 0,
    timeout_sec: float = 10.0,
) -> str | None:
    """Download an image (QQ CDN or news/feed photo) with anti-hotlink Referer & size check into /uploads/."""
    target = url.strip()
    if not target:
        return None
    if target.startswith("//"):
        target = "https:" + target
    elif not target.startswith(("http://", "https://")):
        target = "https://" + target

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    ref = referer if referer is not None else _infer_referer(target)
    if ref:
        headers["Referer"] = ref

    try:
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=timeout_sec,
            follow_redirects=True,
            headers=headers,
        ) as client:
            resp = await client.get(target)
            if resp.status_code != 200:
                logger.debug("Failed to download image HTTP %s: %s", resp.status_code, target[:90])
                return None
            raw = resp.content
            if min_bytes and len(raw) < min_bytes:
                logger.debug("Skipped tiny image (%d bytes < %d): %s", len(raw), min_bytes, target[:90])
                return None
            ct = content_type or resp.headers.get("content-type")
            rel_url, _mime = save_image_bytes(raw, content_type=ct, filename=filename)
            return rel_url
    except Exception as exc:
        logger.debug("Remote image download error (%s): %s", target[:90], exc)
        return None


def read_upload_bytes(image_url: str) -> tuple[bytes, str, str] | None:
    """Read raw bytes, filename, and mime of a local '/uploads/<name>' image safely."""
    if not image_url or not image_url.startswith("/uploads/"):
        return None
    fname = Path(image_url).name
    fpath = (UPLOADS_DIR / fname).resolve()
    if not str(fpath).startswith(str(UPLOADS_DIR.resolve())) or not fpath.is_file():
        return None
    raw = fpath.read_bytes()
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        return None
    guessed, _ = mimetypes.guess_type(fpath.name)
    mime = guessed if guessed in ALLOWED_IMAGE_MIMES else "image/jpeg"
    return raw, fpath.name, mime


def image_url_to_data_uri(image_url: str) -> str | None:
    """Convert a local '/uploads/<name>' URL into a 'data:<mime>;base64,...' URI for Vision API."""
    if not image_url:
        return None
    if image_url.startswith("data:image/"):
        return image_url
    if not image_url.startswith("/uploads/"):
        return None
    fname = Path(image_url).name
    fpath = (UPLOADS_DIR / fname).resolve()
    if not str(fpath).startswith(str(UPLOADS_DIR.resolve())) or not fpath.is_file():
        return None
    raw = fpath.read_bytes()
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        return None
    guessed, _ = mimetypes.guess_type(fpath.name)
    mime = guessed if guessed in ALLOWED_IMAGE_MIMES else "image/jpeg"
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}"
