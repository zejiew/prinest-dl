import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import requests

from core.models import BoardItem, FetchResult, PinItem, UserProfile

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

PINIMG_SIZE_RE = re.compile(
    r"^(https?://i\.pinimg\.com/)(?:236x|474x|564x|736x|1200x|originals)(/.+)$"
)
INVALID_FILENAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def upgrade_pinimg_url(url: str, size: str = "originals") -> str:
    """Convert an i.pinimg.com URL to the requested size tier."""
    if not url:
        return ""
    m = PINIMG_SIZE_RE.match(url.strip())
    if m:
        return f"{m.group(1)}{size}{m.group(2)}"
    return url


def sanitize_filename(name: str, max_len: int = 60) -> str:
    cleaned = INVALID_FILENAME_RE.sub("_", (name or "").strip()).strip(". ")
    return cleaned[:max_len]


def _extract_pin_from_dict(item: dict[str, Any]) -> PinItem | None:
    if not isinstance(item, dict):
        return None
    pin_id = str(item.get("id") or "").strip()
    images = item.get("images")
    if not isinstance(images, dict) or not images:
        # Sometimes video/story pins nest images differently
        story_pin = item.get("story_pin_data")
        if isinstance(story_pin, dict):
            pages = story_pin.get("pages") or []
            if pages and isinstance(pages[0], dict):
                blocks = pages[0].get("blocks") or []
                for b in blocks:
                    if isinstance(b, dict) and isinstance(b.get("image"), dict):
                        images = b["image"].get("images")
                        break
    if not isinstance(images, dict) or not images:
        return None

    orig = images.get("orig") or images.get("originals") or {}
    img_736 = images.get("736x") or {}
    img_474 = images.get("474x") or {}
    img_236 = images.get("236x") or {}

    original_url = orig.get("url") or img_736.get("url") or img_474.get("url") or ""
    preview_url = img_736.get("url") or orig.get("url") or img_474.get("url") or ""
    thumb_url = img_474.get("url") or img_236.get("url") or preview_url or original_url

    if not original_url and not thumb_url:
        return None

    width = int(orig.get("width") or img_736.get("width") or 0)
    height = int(orig.get("height") or img_736.get("height") or 0)
    title = (
        item.get("grid_title")
        or item.get("title")
        or item.get("seo_alt_text")
        or item.get("description")
        or ""
    )
    if isinstance(title, str):
        title = " ".join(title.split())
    else:
        title = ""

    board = item.get("board")
    board_name = board.get("name", "") if isinstance(board, dict) else ""

    return PinItem(
        pin_id=pin_id or str(abs(hash(original_url))),
        title=title,
        thumb_url=thumb_url,
        preview_url=preview_url,
        original_url=original_url,
        width=width,
        height=height,
        board_name=board_name,
        pin_url=f"https://www.pinterest.com/pin/{pin_id}/" if pin_id else "",
    )


class PinterestClient:
    """Client for Pinterest internal resource APIs, HTML extraction, and image downloads."""

    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
                "Referer": "https://www.pinterest.com/",
            }
        )

    def set_cookies(self, cookies: list[dict[str, Any]]) -> None:
        self.session.cookies.clear()
        seen: set[tuple[str, str]] = set()
        for c in cookies:
            name = c.get("name")
            value = c.get("value")
            if not name or value is None:
                continue
            domain = c.get("domain") or ".pinterest.com"
            if (name, domain) in seen:
                continue
            seen.add((name, domain))
            self.session.cookies.set(
                name=name,
                value=value,
                domain=domain,
                path=c.get("path") or "/",
            )

    def export_cookies(self) -> list[dict[str, str]]:
        return [
            {
                "name": c.name,
                "value": c.value,
                "domain": c.domain,
                "path": c.path,
            }
            for c in self.session.cookies
        ]

    def is_logged_in(self) -> bool:
        return any(c.name == "_auth" and c.value == "1" for c in self.session.cookies)

    def _ensure_csrf(self) -> str:
        csrf = next(
            (c.value for c in self.session.cookies if c.name == "csrftoken" and c.value),
            "",
        )
        if not csrf:
            try:
                self.session.get("https://www.pinterest.com/", timeout=15)
                csrf = next(
                    (
                        c.value
                        for c in self.session.cookies
                        if c.name == "csrftoken" and c.value
                    ),
                    "",
                )
            except requests.RequestException:
                csrf = ""
        return csrf

    def _resource_get(
        self,
        resource_name: str,
        options: dict[str, Any],
        source_url: str = "/",
        pws_handler: str = "www/index.js",
    ) -> dict[str, Any]:
        csrf = self._ensure_csrf()
        headers = {
            "Accept": "application/json, text/javascript, */*, q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "X-Pinterest-AppState": "active",
            "X-Pinterest-Source-Url": source_url,
            "X-Pinterest-PWS-Handler": pws_handler,
            "X-CSRFToken": csrf,
            "Referer": f"https://www.pinterest.com{source_url}",
        }
        params = {
            "source_url": source_url,
            "data": json.dumps({"options": options, "context": {}}),
        }
        url = f"https://www.pinterest.com/resource/{resource_name}/get/"
        resp = self.session.get(url, params=params, headers=headers, timeout=20)
        resp.raise_for_status()
        return resp.json()

    def get_current_user(self) -> UserProfile:
        if not self.is_logged_in():
            return UserProfile(is_logged_in=False)
        try:
            resp = self.session.get("https://www.pinterest.com/", timeout=15)
            m = re.search(
                r'<script[^>]*id="__PWS_INITIAL_PROPS__"[^>]*>(.*?)</script>',
                resp.text,
                re.S,
            )
            if m:
                data = json.loads(m.group(1))
                viewer = self._find_viewer_in_dict(data)
                if viewer:
                    return UserProfile(
                        username=viewer.get("username", ""),
                        full_name=viewer.get("full_name") or viewer.get("username", ""),
                        avatar_url=viewer.get("image_medium_url")
                        or viewer.get("image_large_url")
                        or "",
                        is_logged_in=True,
                    )
            # Fallback via UserResource
            res = self._resource_get(
                "UserSettingsResource",
                {},
                source_url="/settings/",
                pws_handler="www/settings.js",
            )
            u = res.get("resource_response", {}).get("data") or {}
            if isinstance(u, dict) and u.get("username"):
                return UserProfile(
                    username=u.get("username", ""),
                    full_name=u.get("full_name") or u.get("username", ""),
                    avatar_url=u.get("image_medium_url") or "",
                    is_logged_in=True,
                )
        except Exception:
            pass
        return UserProfile(username="Pinterest User", full_name="已登录用户", is_logged_in=True)

    def _find_viewer_in_dict(self, obj: Any) -> dict[str, Any] | None:
        if isinstance(obj, dict):
            if "username" in obj and ("is_authenticated" in obj or "id" in obj) and "email" in obj:
                return obj
            for k, v in obj.items():
                if k == "viewer" and isinstance(v, dict) and v.get("username"):
                    return v
                found = self._find_viewer_in_dict(v)
                if found:
                    return found
        elif isinstance(obj, list):
            for item in obj:
                found = self._find_viewer_in_dict(item)
                if found:
                    return found
        return None

    def get_user_boards(self, username: str) -> list[BoardItem]:
        if not username:
            return []
        boards: list[BoardItem] = []
        bookmark: str | None = None
        for _ in range(10):
            options: dict[str, Any] = {
                "username": username,
                "page_size": 50,
                "field_set_key": "grid_item",
                "privacy_filter": "all",
                "sort": "last_pinned_to",
            }
            if bookmark:
                options["bookmarks"] = [bookmark]
            data = self._resource_get(
                "BoardsResource",
                options,
                source_url=f"/{username}/_saved/",
                pws_handler="www/[username]/_saved.js",
            )
            rr = data.get("resource_response") or {}
            items = rr.get("data") or []
            for b in items:
                if not isinstance(b, dict) or b.get("type") != "board":
                    continue
                cover = ""
                thumbs = b.get("image_thumbnail_url") or ""
                if thumbs:
                    cover = thumbs
                elif isinstance(b.get("images"), dict):
                    cover = (b["images"].get("236x") or [{}])[0].get("url", "")
                elif isinstance(b.get("pin_thumbnail_urls"), list) and b["pin_thumbnail_urls"]:
                    cover = b["pin_thumbnail_urls"][0]
                boards.append(
                    BoardItem(
                        board_id=str(b.get("id", "")),
                        name=b.get("name") or "未命名收藏夹",
                        url=b.get("url") or "",
                        pin_count=int(b.get("pin_count") or 0),
                        cover_url=cover,
                        privacy=b.get("privacy") or "public",
                        description=b.get("description") or "",
                    )
                )
            bookmark = rr.get("bookmark")
            if not bookmark or bookmark == "-end-":
                break
        return boards

    def get_board_pins(
        self,
        board_id: str,
        board_url: str,
        bookmark: str | None = None,
        page_size: int = 50,
    ) -> FetchResult:
        options: dict[str, Any] = {
            "board_id": board_id,
            "board_url": board_url,
            "page_size": page_size,
            "field_set_key": "react_grid_pin",
            "prepend": False,
        }
        if bookmark:
            options["bookmarks"] = [bookmark]
        data = self._resource_get(
            "BoardFeedResource",
            options,
            source_url=board_url or "/",
            pws_handler="www/[username]/[slug].js",
        )
        rr = data.get("resource_response") or {}
        pins = []
        for item in rr.get("data") or []:
            pin = _extract_pin_from_dict(item)
            if pin:
                pins.append(pin)
        next_bm = rr.get("bookmark")
        if next_bm == "-end-":
            next_bm = None
        return FetchResult(pins=pins, bookmark=next_bm)

    def fetch_from_url(self, raw_input: str, bookmark: str | None = None) -> FetchResult:
        text = (raw_input or "").strip()
        if not text:
            return FetchResult(error="请输入 Pinterest 链接或搜索关键词")

        # Treat plain text as search query
        if not text.startswith(("http://", "https://")):
            return self._search_pins(text, bookmark=bookmark)

        parsed = urlparse(text)
        if "pinterest." not in parsed.netloc and "pin.it" not in parsed.netloc:
            return FetchResult(error="请输入有效的 Pinterest 链接 (pinterest.com / pin.it)")

        # Resolve short pin.it links
        if "pin.it" in parsed.netloc:
            try:
                r = self.session.head(text, allow_redirects=True, timeout=12)
                text = r.url
                parsed = urlparse(text)
            except Exception as e:
                return FetchResult(error=f"短链接解析失败: {e}")

        path = parsed.path.rstrip("/")
        qs = parse_qs(parsed.query)

        # 1. Search URL
        if path.startswith("/search"):
            query = unquote((qs.get("q") or [""])[0])
            if query:
                return self._search_pins(query, bookmark=bookmark)

        # 2. News Hub URL (e.g. /news_hub/4106853447856868673/...)
        if path.startswith("/news_hub/"):
            parts = [p for p in path.split("/") if p]
            news_id = parts[1] if len(parts) >= 2 else ""
            if not self.is_logged_in():
                return FetchResult(
                    needs_login=True,
                    source_title="Pinterest 精选推送 (News Hub)",
                    error="该 News Hub 精选页面需要登录 Pinterest 账号后才能访问。",
                )
            # Try NewsHubDetailsResource API
            if news_id:
                try:
                    res = self._try_news_hub_api(news_id, parsed.path, parsed.query, bookmark)
                    if res.pins:
                        return res
                except Exception:
                    pass
            # Try HTML __PWS_DATA__ / __PWS_INITIAL_PROPS__ extraction
            html_res = self._fetch_html_pins(text, default_title="Pinterest 精选推送 (News Hub)")
            if html_res.pins:
                return html_res
            # Fallback to UserHomefeedResource (e.g. landing_page=hf redirects to Homefeed)
            hf_res = self._fetch_homefeed(bookmark=bookmark)
            if hf_res.pins:
                return hf_res
            return FetchResult(
                use_web_fallback=True,
                source_title="Pinterest 精选推送 (News Hub)",
            )

        # 2.5 Homefeed root URL
        if path == "" or path == "/":
            if self.is_logged_in():
                return self._fetch_homefeed(bookmark=bookmark)

        # 3. Single Pin URL (/pin/<id>/)
        m_pin = re.match(r"^/pin/(\d+)", path)
        if m_pin:
            pin_id = m_pin.group(1)
            return self._fetch_single_pin(pin_id)

        # 4. Board URL (/<user>/<board_slug>/)
        parts = [p for p in path.split("/") if p]
        if len(parts) == 2 and parts[0] not in ("ideas", "topics", "today", "videos", "news_hub"):
            username, slug = parts[0], parts[1]
            if slug == "_saved":
                return self._fetch_user_pins(username, bookmark=bookmark)
            return self._fetch_board_by_slug(username, slug, bookmark=bookmark)

        # 5. User profile URL (/<user>/)
        if len(parts) == 1 and parts[0] not in ("ideas", "topics", "today", "login"):
            return self._fetch_user_pins(parts[0], bookmark=bookmark)

        # 6. Generic fallback: HTML parse or webview DOM extraction
        return FetchResult(use_web_fallback=True, source_title="Pinterest 页面")

    def _search_pins(self, query: str, bookmark: str | None = None) -> FetchResult:
        source_url = f"/search/pins/?q={query}"
        options: dict[str, Any] = {
            "query": query,
            "scope": "pins",
            "page_size": 30,
            "rs": "typed",
        }
        if bookmark:
            options["bookmarks"] = [bookmark]
        try:
            data = self._resource_get(
                "BaseSearchResource",
                options,
                source_url=source_url,
                pws_handler="www/search/[scope].js",
            )
            rr = data.get("resource_response") or {}
            raw = rr.get("data") or {}
            items = raw.get("results") if isinstance(raw, dict) else raw
            pins = []
            for item in items or []:
                pin = _extract_pin_from_dict(item)
                if pin:
                    pins.append(pin)
            next_bm = rr.get("bookmark")
            if next_bm == "-end-":
                next_bm = None
            return FetchResult(pins=pins, bookmark=next_bm, source_title=f"搜索: {query}")
        except Exception as e:
            return FetchResult(error=f"搜索失败: {e}")

    def _fetch_single_pin(self, pin_id: str) -> FetchResult:
        try:
            data = self._resource_get(
                "PinResource",
                {"id": pin_id, "field_set_key": "detailed"},
                source_url=f"/pin/{pin_id}/",
                pws_handler="www/pin/[id].js",
            )
            item = (data.get("resource_response") or {}).get("data")
            pin = _extract_pin_from_dict(item)
            if pin:
                return FetchResult(pins=[pin], source_title=pin.title or f"Pin {pin_id}")
        except Exception:
            pass
        return FetchResult(use_web_fallback=True, source_title=f"Pin {pin_id}")

    def _fetch_board_by_slug(
        self, username: str, slug: str, bookmark: str | None = None
    ) -> FetchResult:
        board_url = f"/{username}/{slug}/"
        try:
            b_data = self._resource_get(
                "BoardResource",
                {"username": username, "slug": slug, "field_set_key": "detailed"},
                source_url=board_url,
                pws_handler="www/[username]/[slug].js",
            )
            board = (b_data.get("resource_response") or {}).get("data") or {}
            board_id = str(board.get("id") or "")
            board_name = board.get("name") or slug
            if not board_id:
                return FetchResult(use_web_fallback=True, source_title=board_name)
            res = self.get_board_pins(board_id, board_url, bookmark=bookmark)
            res.source_title = f"画板: {board_name}"
            return res
        except Exception:
            return FetchResult(use_web_fallback=True, source_title=f"{username}/{slug}")

    def _fetch_user_pins(self, username: str, bookmark: str | None = None) -> FetchResult:
        options: dict[str, Any] = {
            "username": username,
            "page_size": 30,
            "field_set_key": "grid_item",
        }
        if bookmark:
            options["bookmarks"] = [bookmark]
        try:
            data = self._resource_get(
                "UserPinsResource",
                options,
                source_url=f"/{username}/_saved/",
                pws_handler="www/[username]/_saved.js",
            )
            rr = data.get("resource_response") or {}
            pins = []
            for item in rr.get("data") or []:
                pin = _extract_pin_from_dict(item)
                if pin:
                    pins.append(pin)
            next_bm = rr.get("bookmark")
            if next_bm == "-end-":
                next_bm = None
            return FetchResult(pins=pins, bookmark=next_bm, source_title=f"用户: {username}")
        except Exception:
            return FetchResult(use_web_fallback=True, source_title=username)

    def _fetch_html_pins(self, url: str, default_title: str = "Pinterest 页面") -> FetchResult:
        """Extract pins from embedded JSON scripts or pinimg URLs in an authenticated HTML response."""
        try:
            resp = self.session.get(url, timeout=20)
            if resp.status_code != 200:
                return FetchResult(error=f"HTTP {resp.status_code}")
            html = resp.text
            pins: list[PinItem] = []
            seen: set[str] = set()

            for script_id in ("__PWS_INITIAL_PROPS__", "__PWS_DATA__"):
                m = re.search(
                    rf'<script[^>]*id="{script_id}"[^>]*>(.*?)</script>',
                    html,
                    re.S,
                )
                if not m:
                    continue
                try:
                    data = json.loads(m.group(1))
                    self._collect_pins_recursive(data, pins, seen)
                except Exception:
                    pass

            if not pins:
                for raw_u in re.findall(
                    r'https://i\.pinimg\.com/(?:originals|736x|564x|474x|236x)/[a-zA-Z0-9/_.-]+\.(?:jpg|jpeg|png|webp|gif)',
                    html,
                ):
                    orig = upgrade_pinimg_url(raw_u, "originals")
                    if orig in seen or "75x75" in raw_u:
                        continue
                    seen.add(orig)
                    pins.append(
                        PinItem(
                            pin_id=str(abs(hash(orig)) % 10_000_000),
                            title="",
                            thumb_url=upgrade_pinimg_url(raw_u, "474x"),
                            preview_url=upgrade_pinimg_url(raw_u, "736x"),
                            original_url=orig,
                        )
                    )

            title_m = re.search(r"<title>(.*?)</title>", html, re.S)
            title = title_m.group(1).replace(" | Pinterest", "").strip() if title_m else default_title
            return FetchResult(pins=pins, source_title=title or default_title)
        except Exception as e:
            return FetchResult(error=str(e))

    def _collect_pins_recursive(
        self, obj: Any, out: list[PinItem], seen: set[str]
    ) -> None:
        if isinstance(obj, dict):
            if "images" in obj and isinstance(obj["images"], dict) and obj.get("id"):
                pin = _extract_pin_from_dict(obj)
                if pin and pin.pin_id not in seen:
                    seen.add(pin.pin_id)
                    out.append(pin)
                return
            for v in obj.values():
                self._collect_pins_recursive(v, out, seen)
        elif isinstance(obj, list):
            for item in obj:
                self._collect_pins_recursive(item, out, seen)

    def _fetch_homefeed(self, bookmark: str | None = None) -> FetchResult:
        options: dict[str, Any] = {
            "page_size": 30,
            "field_set_key": "react_grid_pin",
        }
        if bookmark:
            options["bookmarks"] = [bookmark]
        try:
            data = self._resource_get(
                "UserHomefeedResource",
                options,
                source_url="/",
                pws_handler="www/index.js",
            )
            rr = data.get("resource_response") or {}
            pins = []
            for item in rr.get("data") or []:
                pin = _extract_pin_from_dict(item)
                if pin:
                    pins.append(pin)
            next_bm = rr.get("bookmark")
            if next_bm == "-end-":
                next_bm = None
            return FetchResult(pins=pins, bookmark=next_bm, source_title="Pinterest 精选推荐 (Homefeed)")
        except Exception as e:
            return FetchResult(error=f"获取推荐流失败: {e}")

    def _try_news_hub_api(
        self, news_id: str, path: str, query: str, bookmark: str | None = None
    ) -> FetchResult:
        source_url = f"{path}?{query}" if query else path
        options: dict[str, Any] = {"news_id": news_id, "page_size": 30}
        if bookmark:
            options["bookmarks"] = [bookmark]
        data = self._resource_get(
            "NewsHubDetailsResource",
            options,
            source_url=source_url,
            pws_handler="www/news_hub/[id].js",
        )
        rr = data.get("resource_response") or {}
        pins = []
        raw = rr.get("data") or []
        if isinstance(raw, dict):
            raw = raw.get("pins") or raw.get("results") or []
        for item in raw:
            pin = _extract_pin_from_dict(item)
            if pin:
                pins.append(pin)
        next_bm = rr.get("bookmark")
        if next_bm == "-end-":
            next_bm = None
        return FetchResult(pins=pins, bookmark=next_bm, source_title="Pinterest 精选推送")

    def download_image(
        self, pin: PinItem, save_dir: str | Path, prefer_original: bool = True
    ) -> tuple[bool, str]:
        """Download a pin image to save_dir. Returns (success, file_path_or_error)."""
        target_dir = Path(save_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        candidates = []
        if prefer_original:
            orig = upgrade_pinimg_url(pin.original_url or pin.preview_url or pin.thumb_url, "originals")
            if orig:
                candidates.append(orig)
                # Some originals are .png or .webp instead of .jpg
                stem, ext = os.path.splitext(orig)
                for alt_ext in (".png", ".jpg", ".webp"):
                    if alt_ext != ext.lower():
                        candidates.append(stem + alt_ext)
        for u in (pin.preview_url, pin.thumb_url, pin.original_url):
            if u and u not in candidates:
                candidates.append(u)

        safe_title = sanitize_filename(pin.title)
        base_name = f"{pin.pin_id}_{safe_title}" if safe_title else pin.pin_id

        for url in candidates:
            try:
                resp = self.session.get(url, timeout=25, stream=True)
                if resp.status_code != 200:
                    continue
                ctype = resp.headers.get("Content-Type", "").lower()
                if "image" not in ctype and not url.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
                    continue
                ext = os.path.splitext(urlparse(url).path)[1].lower()
                if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
                    if "png" in ctype:
                        ext = ".png"
                    elif "webp" in ctype:
                        ext = ".webp"
                    elif "gif" in ctype:
                        ext = ".gif"
                    else:
                        ext = ".jpg"

                out_path = target_dir / f"{base_name}{ext}"
                if out_path.exists() and out_path.stat().st_size > 0:
                    return True, str(out_path)

                with open(out_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)
                return True, str(out_path)
            except Exception:
                continue

        return False, "所有清晰度链接均下载失败"
