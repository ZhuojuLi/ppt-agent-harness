"""Web/image search through an OpenAI-compatible search route.

Credentials come from the environment at call time and are never stored in session state:
  PPT_SEARCH_API_KEY  (or SEARCH_API_KEY)   — required; without it the tool reports "not configured"
  PPT_SEARCH_BASE_URL (or SEARCH_BASE_URL)  — default https://api.example.com/v1
  PPT_SEARCH_MODEL                          — default baidu-search
Requests try direct connection first and fall back to the configured proxy if needed in
environment proxy only if the direct attempt fails at the network level.
"""
from __future__ import annotations

import hashlib
import html
import io
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_BASE_URL = "https://api.example.com/v1"
SEARCH_TIMEOUT = 45
IMAGE_TIMEOUT = 20
MAX_IMAGE_DOWNLOAD = 15_000_000
MAX_SAVED_SIDE = 2400
SNIPPET_CHARS = 500
TAG = re.compile(r"<[^>]+>|<[a-zA-Z/][^>]*$")   # closed tags, or one cut off at the end
# Baidu truncates titles mid-tag ("p>月神闪蝶, i>morpho /i>"); drop those orphan fragments too.
TAG_FRAGMENT = re.compile(r"(?<![\w<])/?(?:p|i|b|em|strong|span|a|br|div|font)\s*/?>")


class SearchError(RuntimeError):
    pass


def search_settings() -> dict[str, Any]:
    key = os.getenv("PPT_SEARCH_API_KEY") or os.getenv("SEARCH_API_KEY") or ""
    base = (os.getenv("PPT_SEARCH_BASE_URL") or os.getenv("SEARCH_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    return {"api_key": key, "base_url": base, "model": os.getenv("PPT_SEARCH_MODEL") or "baidu-search"}


def _open(request, timeout) -> Any:
    """Direct first; fall back to env proxies (if any) on network-level failure only."""
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        return direct.open(request, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, OSError) as first:
        if not urllib.request.getproxies():
            raise
        try:
            return urllib.request.build_opener().open(request, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError):
            raise first from None


def _clean(text, limit=None) -> Any:
    text = TAG_FRAGMENT.sub("", html.unescape(TAG.sub("", str(text or "")))).strip()
    text = re.sub(r"\s+", " ", text)
    if limit and len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def raw_search(query, search_type="web", top_k=5, time_range=None, settings=None) -> Any:
    settings = settings or search_settings()
    if not settings["api_key"]:
        raise SearchError("web search is not configured in this deployment (no PPT_SEARCH_API_KEY); "
                          "continue with the provided material and do not invent facts")
    parameters = {"search_type": search_type, "top_k": top_k}
    if time_range:
        parameters["time_range"] = time_range
    payload = {"model": settings["model"], "messages": [{"role": "user", "content": query}],
               "stream": False, "search_parameters": parameters}
    request = urllib.request.Request(settings["base_url"] + "/chat/completions",
                                     data=json.dumps(payload, ensure_ascii=False).encode(),
                                     headers={"Authorization": f"Bearer {settings['api_key']}",
                                              "Content-Type": "application/json"}, method="POST")
    try:
        with _open(request, SEARCH_TIMEOUT) as response:
            data = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read()).get("error", {}).get("message", "")
        except Exception:
            message = ""
        hint = {401: "search API key rejected", 422: "invalid search parameters",
                502: "search backend failed or timed out; retry once or continue without it"}.get(exc.code, "")
        raise SearchError(f"HTTP {exc.code} {hint}: {message}".strip()) from None
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise SearchError(f"search service unreachable ({type(exc).__name__}); continue with the provided material") from None
    except ValueError:
        raise SearchError("search service returned non-JSON") from None
    try:
        content = data["choices"][0]["message"]["content"]
        results = json.loads(content) if isinstance(content, str) else content
        return results.get("results") or []
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        raise SearchError("unexpected search response shape") from None


def compact(item, search_type) -> dict[str, Any]:
    entry = {"title": _clean(item.get("title"), 120), "url": item.get("url", ""),
             "site": _clean(item.get("website")), "date": str(item.get("date") or "")[:10]}
    if search_type == "web":
        entry["snippet"] = _clean(item.get("content"), SNIPPET_CHARS)
        mentioned = []
        for match in MENTIONED_SITE.finditer(_clean(item.get("content")) + " " + entry["title"]):
            site = match.group(1).rstrip("./")
            if site.lower() not in (m.lower() for m in mentioned) and site.lower() not in entry["url"].lower():
                mentioned.append(site)
        if mentioned:
            entry["mentioned_sites"] = mentioned[:5]
    image = item.get("image")
    if isinstance(image, dict) and image.get("url"):
        entry["image_url"] = image["url"]
        if image.get("width") and image.get("height"):
            entry["size"] = f"{image['width']}x{image['height']}"
    video = item.get("video")
    if isinstance(video, dict):
        entry["video"] = {k: video[k] for k in ("url", "duration", "hover_pic") if video.get(k)}
    entry["reliability"] = reliability(entry["url"])
    return {k: v for k, v in entry.items() if v not in ("", None, {})}


def download_image(url, directory: Path, stem) -> Any:
    """Fetch one image, verify it decodes, normalize to PNG/JPEG ≤ MAX_SAVED_SIDE. Returns metadata."""
    _check_host(url)
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (ppt-agent)",
                                                   "Accept": "image/*"})
    with _open(request, IMAGE_TIMEOUT) as response:
        data = response.read(MAX_IMAGE_DOWNLOAD + 1)
    if len(data) > MAX_IMAGE_DOWNLOAD:
        raise SearchError("image larger than 15 MB")
    return save_image_bytes(data, directory, stem)


def stem_for(query, index, url) -> str:
    return f"{hashlib.sha1((query + url).encode()).hexdigest()[:8]}-{index}"


# ---------------------------------------------------------------- page fetching (fetch_url)

import ipaddress  # noqa: E402
import socket  # noqa: E402
from html.parser import HTMLParser  # noqa: E402
from urllib.parse import urljoin, urlsplit  # noqa: E402

FETCH_TIMEOUT = 25
MAX_PAGE_BYTES = 5_000_000
ALLOW_PRIVATE_HOSTS = False      # tests flip this to reach a local server
EMBEDDED_IMAGE = re.compile(r'["\'(]((?:https?:)?(?:\\?/[\w.%-]+)+\.(?:png|jpe?g|webp))(?:\?[^"\'()\s]*)?["\')]', re.I)
LOGO_HINT = re.compile(r"(favicon|sprite|avatar|badge|icon[-_.]|qrcode|qr[-_]?code)", re.I)
MENTIONED_SITE = re.compile(r"(?<![\w@.-])((?:[a-z0-9-]+\.)+(?:com|cn|net|org|io|ai|tech|dev|co)(?:/[\w./-]*)?)(?![\w-])", re.I)
LOW_RELIABILITY_HOSTS = ("xueqiu.com", "guba.eastmoney.com", "tieba.baidu.com", "bbs.", "club.")
SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "iframe", "canvas", "head"}
QUIET_TAGS = {"nav", "footer"}   # links kept, text dropped
BLOCK_TAGS = {"p", "div", "section", "article", "main", "header", "aside", "br", "tr", "table", "ul", "ol",
              "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "figure", "figcaption", "dd", "dt"}


def reliability(url) -> Any:
    host = (urlsplit(url).hostname or "").lower()
    if any(host == h or host.endswith("." + h) or (h.endswith(".") and h in host) for h in LOW_RELIABILITY_HOSTS):
        return "low: forum/stock-discussion post, not a fact source"
    return None


def _check_host(url) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SearchError("only http(s) URLs can be fetched")
    if ALLOW_PRIVATE_HOSTS:
        return
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    except socket.gaierror:
        raise SearchError(f"host not found: {parts.hostname}. Do not guess domains: take the official URL from "
                          "web_search results (result urls or mentioned_sites in snippets)") from None
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split("%")[0])
        if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved or address.is_multicast:
            raise SearchError("private/internal addresses cannot be fetched")


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl) -> Any:
        _check_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_raw(url) -> Any:
    """Direct first, env proxy as fallback (like search); redirects re-checked against internal hosts."""
    _check_host(url)
    request = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36 ppt-agent",
        "Accept": "text/html,application/xhtml+xml,text/plain,application/json,image/*;q=0.8,*/*;q=0.5",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
    openers = [urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirects)]
    if urllib.request.getproxies():
        openers.append(urllib.request.build_opener(_Redirects))
    error = None
    for opener in openers:
        try:
            with opener.open(request, timeout=FETCH_TIMEOUT) as response:
                data = response.read(MAX_PAGE_BYTES + 1)
                return response.geturl(), response.headers, data
        except urllib.error.HTTPError as exc:
            raise SearchError(f"HTTP {exc.code} for {url}") from None
        except SearchError:
            raise
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            error = error or exc
    raise SearchError(f"could not fetch {url} ({type(error).__name__}: {str(error)[:120]}). If this address was "
                      "guessed, take the official URL from web_search results (urls or mentioned_sites) instead")


class _Extractor(HTMLParser):
    """Readable text from HTML: drops scripts/styles, nav/footer text and lines made only of link text
    (menus, related-article lists, rankings); prefers <article>/<main> when it holds the real content."""
    def __init__(self, base) -> None:
        super().__init__(convert_charrefs=True)
        self.base, self.parts, self.links, self.images = base, [], [], []
        self.title, self.description, self.skip, self.quiet, self.main, self.article = "", "", 0, 0, 0, 0
        self._in_title, self._link = False, None

    def _add(self, text, link=False) -> None:
        self.parts.append((text, link, self.main > 0, self.article > 0))

    def handle_starttag(self, tag, attrs) -> None:
        attrs = dict(attrs)
        if tag == "title":
            self._in_title = True
        if tag == "meta" and (attrs.get("name") or attrs.get("property") or "").lower() in ("description", "og:description"):
            self.description = self.description or (attrs.get("content") or "").strip()
        if tag in SKIP_TAGS:
            self.skip += 1
            return
        if tag in QUIET_TAGS:
            self.quiet += 1
        if tag == "main":
            self.main += 1
        if tag == "article":
            self.article += 1
        if tag in BLOCK_TAGS:
            self._add("\n")
            if tag in ("h1", "h2", "h3", "h4"):
                self._add("#" * int(tag[1]) + " ")
            elif tag == "li":
                self._add("- ")
        if tag == "a" and attrs.get("href") and not self.skip:
            href = urljoin(self.base, attrs["href"]).split("#")[0]
            if href.startswith(("http://", "https://")):
                self._link = [href, ""]
        if tag == "img" and not self.skip:
            src = attrs.get("src") or attrs.get("data-src") or ""
            if src and not src.startswith("data:") and not src.lower().split("?")[0].endswith((".svg", ".ico", ".gif")):
                url = re.sub(r"^(https://github\.com/[^/]+/[^/]+)/blob/", r"\1/raw/", urljoin(self.base, src))
                rank = 0 if self.article else 1 if self.main else 2      # body images before page chrome
                self.images.append({"url": url, "alt": (attrs.get("alt") or "").strip()[:80], "rank": rank})

    def handle_endtag(self, tag) -> None:
        if tag == "title":
            self._in_title = False
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if tag in QUIET_TAGS:
            self.quiet = max(0, self.quiet - 1)
        if tag == "a" and self._link:
            self.links.append({"url": self._link[0], "text": re.sub(r"\s+", " ", self._link[1]).strip()[:60]})
            self._link = None
        if tag in BLOCK_TAGS:
            self._add("\n")
        if tag == "main":
            self.main = max(0, self.main - 1)
        if tag == "article":
            self.article = max(0, self.article - 1)

    def handle_data(self, data) -> None:
        if self._in_title:
            self.title += data
        if self.skip:
            return
        if self._link is not None:
            self._link[1] += data
        if not self.quiet:
            self._add(data, self._link is not None)

    def _lines(self, parts) -> Any:
        lines, current = [], []
        for text, link, *_ in parts + [("\n", False, False, False)]:
            pieces = text.split("\n")
            for index, piece in enumerate(pieces):
                if index:
                    lines.append(current)
                    current = []
                if piece:
                    current.append((piece, link))
        out = []
        for segments in lines:
            line = re.sub(r"[ \t\r\f\v]+", " ", "".join(t for t, _ in segments)).strip()
            plain = "".join(t for t, link in segments if not link).strip(" -#·|丨>»")
            if not line or line in ("#", "##", "###", "####", "-") or not plain:   # empty or link-only line
                continue
            if not out or out[-1] != line:
                out.append(line)
        return "\n".join(out)

    def text(self) -> Any:
        """<article> (news body, GitHub README) if substantial, else <main>, else the whole page."""
        for index in (3, 2):
            body = self._lines([p for p in self.parts if p[index]])
            if len(body) >= 300:
                return body
        return self._lines(self.parts)


def _decode(data, headers) -> Any:
    charset = headers.get_content_charset() if headers else None
    if not charset:
        match = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", data[:4000], re.I)
        charset = match.group(1).decode() if match else None
    for candidate in (charset, "utf-8", "gb18030"):
        if not candidate:
            continue
        try:
            return data.decode(candidate)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


def fetch_page(url) -> Any:
    """Fetch one URL. Returns {"kind": "image", "data", ...} or {"kind": "text", "title", "text", "links", "images"}."""
    final, headers, data = _fetch_raw(url)
    if len(data) > MAX_PAGE_BYTES:
        raise SearchError("page larger than 5 MB")
    ctype = (headers.get_content_type() if headers else "") or ""
    if ctype.startswith("image/"):
        return {"kind": "image", "url": final, "data": data}
    if ctype == "application/pdf" or data[:5] == b"%PDF-":
        raise SearchError("PDF pages are not supported; use web_search snippets or an HTML page instead")
    text = _decode(data, headers)
    if ctype in ("text/html", "application/xhtml+xml") or re.search(r"<html|<body|<div", text[:3000], re.I):
        parser = _Extractor(final)
        parser.feed(text)
        parser.close()
        site = urlsplit(final).hostname
        seen, links = set(), []
        for link in sorted(parser.links, key=lambda l: urlsplit(l["url"]).hostname != site):   # same site first
            if link["url"] in seen or link["url"].rstrip("/") == final.rstrip("/"):
                continue
            seen.add(link["url"])
            links.append(link)
        found = list(parser.images)
        for match in EMBEDDED_IMAGE.finditer(text):      # e.g. "/images/dashboard.png" inside Next.js data
            found.append({"url": urljoin(final, match.group(1).replace("\\/", "/")), "alt": "", "rank": 2})
        found.sort(key=lambda image: image.pop("rank"))
        images, seen, per_folder, crowded = [], set(), {}, {}
        for image in found:
            if image["url"] in seen or LOGO_HINT.search(image["url"].rsplit("/", 1)[-1]):
                continue
            seen.add(image["url"])
            folder = image["url"].rsplit("/", 1)[0]
            per_folder[folder] = per_folder.get(folder, 0) + 1
            if per_folder[folder] > 3:                  # a strip of partner logos/thumbnails: keep 3 + count
                crowded[folder] = crowded.get(folder, 0) + 1
                continue
            images.append(image)
        for folder, extra in crowded.items():
            images.append({"url": folder + "/…", "alt": f"+{extra} more images in this folder (logo strip or gallery)"})
        return {"kind": "text", "url": final, "title": _clean(parser.title, 200),
                "description": _clean(parser.description, 300), "text": parser.text(),
                "links": links, "images": images}
    return {"kind": "text", "url": final, "title": "", "description": "", "text": text.strip(), "links": [], "images": []}


def save_image_bytes(data, directory: Path, stem) -> dict[str, Any]:
    """Same normalization as download_image, for bytes already fetched."""
    from PIL import Image
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception:
        raise SearchError("data is not a readable image") from None
    if min(image.size) < 64:
        raise SearchError(f"image too small ({image.size[0]}x{image.size[1]})")
    image.thumbnail((MAX_SAVED_SIDE, MAX_SAVED_SIDE))
    alpha = image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (f"{stem}.png" if alpha else f"{stem}.jpg")
    if alpha:
        image.convert("RGBA").save(target, "PNG", optimize=True)
    else:
        image.convert("RGB").save(target, "JPEG", quality=88, optimize=True)
    return {"path": target, "width": image.size[0], "height": image.size[1]}


def contact_sheet(images: list[tuple[str, Path]], target: Path) -> Path:
    """One numbered sheet of saved search images, so the model judges candidates by what they show.
    Labels are drawn large on a dark tab; tiles keep each picture's aspect ratio."""
    from PIL import Image, ImageDraw, ImageFont
    cols = min(3, len(images)) or 1
    tile_w, tile_h, pad = 400, 260, 12
    rows = (len(images) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (tile_w + pad) + pad, rows * (tile_h + pad) + pad), "#f2f2f2")
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 28)
    except OSError:
        font = ImageFont.load_default()
    for index, (label, path) in enumerate(images):
        x, y = pad + (index % cols) * (tile_w + pad), pad + (index // cols) * (tile_h + pad)
        with Image.open(path) as image:
            picture = image.convert("RGB")
        picture.thumbnail((tile_w, tile_h))
        sheet.paste(picture, (x + (tile_w - picture.width) // 2, y + (tile_h - picture.height) // 2))
        draw.rectangle([x, y, x + 46, y + 38], fill="#111111")
        draw.text((x + 10, y + 3), label, fill="#ffffff", font=font)
    target.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(target, "PNG", optimize=True)
    return target


# gs-v2b bs01: the model read a README whose status table said "Tool proxy, outbound — not implemented" (inside the
# 8000 chars it saw) and still presented the feature as working; another run never noticed the site's GitHub link
# (last in the list, no anchor text). Surface both explicitly. Style-pack runs only.
REPO_HOSTS = ("github.com", "gitlab.com", "gitee.com")
STATUS_WORDS = re.compile(
    r"not (?:yet )?implemented|partly implemented|partially implemented|not exercised|not (?:yet )?validated|untested|"
    r"\bstub\b|ships no\b|experimental|work in progress|\bWIP\b|coming soon|on the roadmap|\bplanned\b|deprecated|\bbeta\b|"
    r"未实现|部分实现|尚未|规划中|实验性|开发中|即将推出|未验证", re.I)


def status_hints(url, text, links) -> Any:
    """Repository links found on a non-repository page, and the page's own implementation-status lines."""
    hints = {}
    host = (urlsplit(url).hostname or "").lower()
    if not host.endswith(REPO_HOSTS):
        repos = []
        for link in links:
            parts = urlsplit(link["url"])
            path = [p for p in parts.path.split("/") if p]
            if (parts.hostname or "").lower().endswith(REPO_HOSTS) and len(path) >= 2:
                repo = f"https://{parts.hostname}/{path[0]}/{path[1]}"
                if repo not in repos:
                    repos.append(repo)
        if repos:
            hints["repositories"] = {"urls": repos[:3], "next": "This site links its code repository: fetch_url its README "
                                     "before listing capabilities; the README/docs decide what is implemented."}
    lines, previous, found = [line.strip() for line in text.splitlines()], "", []
    for line in lines:
        if line and STATUS_WORDS.search(line):
            # Table rows arrive one cell per line: keep the feature name that precedes a short status cell.
            entry = f"{previous} — {line}" if previous and len(line) < 140 and not STATUS_WORDS.search(previous) else line
            if entry[:200] not in found:
                found.append(entry[:200])
        if line:
            previous = line[:80]
    if found:
        hints["implementation_status"] = {
            "lines": found[:12], "more": max(0, len(found) - 12),
            "rule": "The source's own limits. A slide that presents any of these features must carry the same status "
                    "(未实现 / 部分实现 / 代码在但未验证 / 规划), never show it as working today."}
    return hints
