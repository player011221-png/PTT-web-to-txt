#!/usr/bin/env python3
"""
網頁文字提取器（本機輕量服務）
純使用 Python 內建標準庫，支援 PTT（自動通過滿 18 歲詢問頁）與一般文章網頁，
預設只保留標題與乾淨內文，方便匯出為 .txt 檔案閱讀收藏。
"""

from __future__ import annotations

import gzip
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zlib
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INDEX_HTML_PATH = os.path.join(BASE_DIR, "index.html")

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

# HTML 空標籤（不會觸發 handle_endtag，絕不能用來增加巢狀深度）
VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}


def is_ptt_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    return host == "ptt.cc" or host.endswith(".ptt.cc")


def is_ptt_list_url(url: str) -> bool:
    """判斷是否為 PTT 搜尋結果頁或看板文章列表頁（而非單篇文章）。"""
    if not is_ptt_url(url):
        return False
    path = urllib.parse.urlparse(url).path.lower()
    if "/bbs/" not in path:
        return False
    if re.search(r"/bbs/[^/]+/search/?$", path):
        return True
    if re.search(r"/bbs/[^/]+/(?:index\d*\.html)?$", path):
        return True
    return False


def normalize_url_for_request(url: str) -> str:
    """將網址中的中文等非 ASCII 字元轉為合法的百分號編碼，避免 urllib 報錯。"""
    parts = urllib.parse.urlsplit(url)
    safe_path = urllib.parse.quote(parts.path, safe="/:@!$&'()*+,;=-._~%")
    safe_query = urllib.parse.quote(parts.query, safe="=&+/:@!$'()*,;?-._~%")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, safe_path, safe_query, ""))


def fetch_html(url: str) -> tuple[str, str]:
    """抓取指定網址並回傳 (解碼後的 HTML 字串, 最終網址)。"""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("請輸入完整的 http:// 或 https:// 網址。")

    request_url = normalize_url_for_request(url)

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept-Encoding": "gzip, deflate",
    }
    if is_ptt_url(url):
        # 自動通過 PTT 滿 18 歲看板詢問頁
        headers["Cookie"] = "over18=1"

    req = urllib.request.Request(request_url, headers=headers)
    ctx = ssl.create_default_context()

    try:
        with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
            final_url = resp.geturl()
            raw = resp.read()
            encoding_header = (resp.headers.get("Content-Encoding") or "").lower()
            content_type = resp.headers.get("Content-Type") or ""
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise RuntimeError("找不到這個網頁（404），請確認網址是否正確或文章已被刪除。")
        if exc.code == 403:
            raise RuntimeError("目標網站拒絕存取（403），該網站可能有防爬蟲或登入限制。")
        raise RuntimeError(f"無法讀取網頁（HTTP {exc.code}）。")
    except urllib.error.URLError as exc:
        raise RuntimeError(f"連線失敗，請檢查網路狀態或網址是否正確（{exc.reason}）。")
    except socket.timeout:
        raise RuntimeError("連線逾時，目標網站回應太慢，請稍後再試。")

    if "gzip" in encoding_header:
        raw = gzip.decompress(raw)
    elif "deflate" in encoding_header:
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            raw = zlib.decompress(raw, -zlib.MAX_WBITS)

    charset = detect_charset(content_type, raw)
    return raw.decode(charset, errors="replace"), final_url


def detect_charset(content_type: str, raw: bytes) -> str:
    m = re.search(r"charset=([^\s;\"']+)", content_type, re.IGNORECASE)
    if m:
        return m.group(1).strip()

    head = raw[:4096].decode("ascii", errors="ignore")
    m2 = re.search(r"<meta[^>]+charset=[\"']?\s*([^\s\"'>/]+)", head, re.IGNORECASE)
    if m2:
        return m2.group(1).strip()

    for enc in ("utf-8", "cp950", "big5", "gb18030"):
        try:
            raw.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    return "utf-8"


def normalize_text(text: str) -> str:
    """整理多餘空白與連續空行，保留自然段落。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _display_width(text: str) -> int:
    """計算字串在 BBS（80 欄）中的顯示寬度：全形字算 2 欄、半形字算 1 欄。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _first_token_width(text: str) -> int:
    """估算下一行開頭第一個字／英文單字的顯示寬度，用來判斷上一行是否因寬度不足被迫斷行。"""
    s = text.lstrip()
    if not s:
        return 0
    if unicodedata.east_asian_width(s[0]) in ("W", "F"):
        return 2
    m = re.match(r"\S+", s)
    return _display_width(m.group(0)) if m else 1


def unwrap_ptt_lines(text: str) -> str:
    """
    還原 PTT BBS 因 80 欄字數限制而被硬生生切斷的句子，
    讓同一段落自然連在一起，放進手機閱讀器時不會出現斷字或標點符號單獨換行。
    """
    divider_re = re.compile(r"^[\s\-_=*─═~～]{6,}$")
    list_or_url_re = re.compile(
        r"^(https?://|[•●▪◆◇▶▷►➤※]|[-*]\s+|\d+[\.\)、]\s*|\(\d+\)|（[一二三四五六七八九十\d]+）|註[一二三四五六七八九十\d])"
    )
    leading_punct = set("。，、：；！？）」』》】〉…—.,:;!?)")
    ending_punct = set("。！？…」』）》】”\"：:")

    raw_lines = text.split("\n")
    out: list[str] = []
    prev_raw = ""

    for raw in raw_lines:
        stripped = raw.strip()
        if not stripped:
            out.append("")
            prev_raw = ""
            continue

        if not out or out[-1] == "":
            out.append(stripped)
            prev_raw = stripped
            continue

        should_merge = False
        if (
            not divider_re.match(prev_raw)
            and not divider_re.match(stripped)
            and not list_or_url_re.match(stripped)
            and not re.search(r"https?://\S+$", prev_raw)
        ):
            prev_w = _display_width(prev_raw)
            next_tok_w = _first_token_width(stripped)

            if stripped[0] in leading_punct:
                # 下一行開頭是句號、冒號、逗號等標點，一定是上一行被切斷
                should_merge = True
            elif prev_w + next_tok_w > 76:
                # 上一行已逼近 PTT 78~80 欄硬性折行上限
                should_merge = True
            elif prev_w >= 50 and prev_raw[-1] not in ending_punct:
                # 上一行夠長且沒有以句末標點收尾，代表句子還沒寫完就被切斷
                should_merge = True

        if should_merge:
            prev_char = out[-1][-1]
            next_char = stripped[0]
            need_space = (
                prev_char.isascii()
                and prev_char.isalnum()
                and next_char.isascii()
                and (next_char.isalnum() or next_char in "(\"'")
            )
            out[-1] = f"{out[-1]} {stripped}" if need_space else f"{out[-1]}{stripped}"
        else:
            out.append(stripped)

        prev_raw = stripped

    return "\n".join(out)


_TRAILING_DATE_RE = re.compile(
    r"""
    [\s\-_|｜·]*
    (?:
        [\(\（\[\【]\s*
        (?:
            \d{4}[\-/\.]\d{1,2}[\-/\.]\d{1,2}
            | \d{1,2}[\-/\.]\d{1,2}[\-/\.]\d{2,4}
            | \d{1,2}[\-/]\d{1,2}
            | (?:\d{4}年)?\d{1,2}月\d{1,2}日?
        )
        \s*[\)\）\]\】]
      |
        (?:
            \d{4}[\-/\.]\d{1,2}[\-/\.]\d{1,2}
            | \d{1,2}[\-/\.]\d{1,2}[\-/\.]\d{2,4}
            | \d{1,2}/\d{1,2}
            | (?:\d{4}年)?\d{1,2}月\d{1,2}日?
        )
    )
    \s*$
    """,
    re.VERBOSE,
)


_LEADING_PREFIX_RE = re.compile(
    r"""
    ^\s*
    (?:
        (?:Re|Fw|Fwd)\s*[:：]\s*
      | [\(\（\[\【\{\｛][^)\）\]\】\}\｝]{0,30}[\)\）\]\】\}\｝]\s*
      | (?:\d{4}[\-/\.]\d{1,2}[\-/\.]\d{1,2}|\d{1,2}[\-/\.]\d{1,2}[\-/\.]\d{2,4}|\d{1,2}/\d{1,2}|(?:\d{4}年)?\d{1,2}月\d{1,2}日?|\d{1,2}:\d{2}(?::\d{2})?)\s*
      | [\-–—_|｜·:：/~～*#・•>＞]+\s*
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)


def clean_article_title(title: str) -> str:
    """
    清理文章標題與檔名：
    1. 自動刪除開頭多餘的括號標籤（如 [翻譯]、[找文]、(...)、{...}、【...】）、Re:/Fw:、日期時間與前導符號。
    2. 自動刪除尾端的日期數字組合（如 (1/12)、2-3-2026、2026-10-3）。
    3. 保留真正的文章名稱與章節集數（如 （1）、（9完）、(7-完)）。
    """
    text = (title or "").strip()
    # 1. 清理開頭多餘標籤、日期時間與符號
    while True:
        updated = _LEADING_PREFIX_RE.sub("", text).strip()
        if updated == text or not updated:
            break
        text = updated

    # 2. 清理尾端日期數字
    while True:
        updated = _TRAILING_DATE_RE.sub("", text).strip()
        if updated == text or not updated:
            break
        text = updated

    return text


def strip_trailing_date(title: str) -> str:
    """向後相容別名：呼叫 clean_article_title 進行完整標題清理。"""
    return clean_article_title(title)


def make_safe_filename(title: str) -> str:
    cleaned = clean_article_title(title)
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", cleaned).strip()
    name = re.sub(r"\s+", " ", name)
    if not name:
        name = "網頁文字"
    if len(name) > 80:
        name = name[:80].rstrip()
    return f"{name}.txt"


class PttArticleParser(HTMLParser):
    """專用 PTT 文章解析器：精準分離標題資訊、文章內文與推文。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_title_tag = False
        self.page_title_parts: list[str] = []

        self.in_main = False
        self.main_depth = 0

        self.in_metaline = False
        self.metaline_depth = 0
        self.in_meta_tag = False
        self.in_meta_value = False
        self.current_meta_key = ""
        self.current_meta_val = ""
        self.meta: dict[str, str] = {}

        self.in_push = False
        self.push_depth = 0
        self.push_field = ""
        self.current_push: dict[str, str] = {}
        self.pushes: list[dict[str, str]] = []

        self.skip_depth = 0
        self.body_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls = attr_map.get("class") or ""
        classes = set(cls.split())
        el_id = attr_map.get("id") or ""

        if tag == "title":
            self.in_title_tag = True
            return

        if not self.in_main:
            if tag == "div" and el_id == "main-content":
                self.in_main = True
                self.main_depth = 1
            return

        is_void = tag in VOID_TAGS
        if not is_void:
            self.main_depth += 1

        if self.skip_depth > 0:
            if not is_void:
                self.skip_depth += 1
            return

        if self.in_metaline:
            if not is_void:
                self.metaline_depth += 1
            if "article-meta-tag" in classes:
                self.in_meta_tag = True
            elif "article-meta-value" in classes:
                self.in_meta_value = True
            return

        if self.in_push:
            if not is_void:
                self.push_depth += 1
            if "push-tag" in classes:
                self.push_field = "tag"
            elif "push-userid" in classes:
                self.push_field = "userid"
            elif "push-content" in classes:
                self.push_field = "content"
            elif "push-ipdatetime" in classes:
                self.push_field = "time"
            return

        if "article-metaline" in classes or "article-metaline-right" in classes:
            if not is_void:
                self.in_metaline = True
                self.metaline_depth = 1
                self.current_meta_key = ""
                self.current_meta_val = ""
            return

        if "push" in classes:
            if not is_void:
                self.in_push = True
                self.push_depth = 1
                self.current_push = {"tag": "", "userid": "", "content": "", "time": ""}
            return

        if "richcontent" in classes or tag in ("script", "style"):
            if not is_void:
                self.skip_depth = 1
            return

        if tag == "br":
            self.body_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title_tag = False
            return

        if not self.in_main:
            return

        if self.skip_depth > 0:
            self.skip_depth -= 1
            self.main_depth -= 1
            if self.main_depth <= 0:
                self.in_main = False
            return

        if self.in_metaline:
            if tag == "span":
                self.in_meta_tag = False
                self.in_meta_value = False
            self.metaline_depth -= 1
            if self.metaline_depth <= 0:
                key = self.current_meta_key.strip()
                val = self.current_meta_val.strip()
                if key:
                    self.meta[key] = val
                self.in_metaline = False
            self.main_depth -= 1
            if self.main_depth <= 0:
                self.in_main = False
            return

        if self.in_push:
            if tag == "span":
                self.push_field = ""
            self.push_depth -= 1
            if self.push_depth <= 0:
                if self.current_push.get("userid") or self.current_push.get("content"):
                    self.pushes.append(self.current_push)
                self.in_push = False
            self.main_depth -= 1
            if self.main_depth <= 0:
                self.in_main = False
            return

        self.main_depth -= 1
        if self.main_depth <= 0:
            self.in_main = False

    def handle_data(self, data: str) -> None:
        if self.in_title_tag:
            self.page_title_parts.append(data)
            return

        if not self.in_main or self.skip_depth > 0:
            return

        if self.in_metaline:
            if self.in_meta_tag:
                self.current_meta_key += data
            elif self.in_meta_value:
                self.current_meta_val += data
            return

        if self.in_push:
            if self.push_field:
                self.current_push[self.push_field] += data
            return

        self.body_parts.append(data)


def parse_ptt_article(
    html_text: str,
    source_url: str,
    include_meta: bool = False,
    include_pushes: bool = False,
) -> dict:
    parser = PttArticleParser()
    parser.feed(html_text)
    parser.close()

    title = parser.meta.get("標題", "").strip()
    if not title:
        raw_title = "".join(parser.page_title_parts).strip()
        title = re.sub(r"\s*-\s*看板.*$", "", raw_title).strip() or "PTT 文章"
    title = clean_article_title(title) or title

    body = "".join(parser.body_parts)
    # 移除 PTT 文章結尾的系統發信站與文章網址資訊
    body = re.sub(
        r"\n*--\s*\n※ 發信站: 批踢踢實業坊\(ptt\.cc\)[\s\S]*$",
        "",
        body,
    )
    body = re.sub(
        r"\n*※ 發信站: 批踢踢實業坊\(ptt\.cc\)[\s\S]*$",
        "",
        body,
    )
    # 清除 PTT 編輯紀錄行（若在文末）
    body = re.sub(r"(\n※ 編輯: [^\n]+)+\s*$", "", body)
    body = normalize_text(body)
    body = unwrap_ptt_lines(body)

    sections = [title]
    if include_meta:
        meta_lines = []
        for label in ("作者", "看板", "時間"):
            if parser.meta.get(label):
                meta_lines.append(f"{label}：{parser.meta[label]}")
        meta_lines.append(f"來源：{source_url}")
        sections.append("\n".join(meta_lines))

    if body:
        sections.append(body)

    if include_pushes and parser.pushes:
        push_lines = ["--- 推文 ---"]
        for p in parser.pushes:
            tag = p["tag"].strip()
            uid = p["userid"].strip()
            content = p["content"].strip()
            ts = p["time"].strip()
            push_lines.append(f"{tag} {uid}{content} ({ts})".strip())
        sections.append("\n".join(push_lines))

    full_text = "\n\n".join(sections).strip() + "\n"
    return {
        "mode": "ptt",
        "title": title,
        "meta": parser.meta,
        "push_count": len(parser.pushes),
        "text": full_text,
        "filename": make_safe_filename(title),
        "char_count": len(full_text.strip()),
        "line_count": len(full_text.strip().splitlines()),
    }


class GeneralArticleParser(HTMLParser):
    """一般文章網頁解析器：過濾廣告、導覽與雜訊，優先取 <article> 或 <main> 內容。"""

    SKIP_TAGS = {
        "script",
        "style",
        "noscript",
        "svg",
        "iframe",
        "nav",
        "header",
        "footer",
        "aside",
        "form",
        "button",
        "select",
        "textarea",
        "canvas",
        "template",
        "dialog",
    }
    BLOCK_TAGS = {
        "p",
        "div",
        "section",
        "article",
        "main",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "li",
        "blockquote",
        "pre",
        "tr",
        "hr",
        "figcaption",
    }
    NOISE_PATTERN = re.compile(
        r"(sidebar|breadcrumb|cookie|consent|advert|adsense|ad-box|social-share|"
        r"share-btn|comment|related-post|recommend|navbar|nav-menu|site-footer|"
        r"site-header|popup|modal|newsletter|subscribe)",
        re.IGNORECASE,
    )
    CONTENT_HINT_PATTERN = re.compile(
        r"(article|post-content|entry-content|main-content|story-body)",
        re.IGNORECASE,
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self.title_parts: list[str] = []
        self.og_title = ""
        self.in_h1 = False
        self.h1_parts: list[str] = []

        self.in_body = False
        self.skip_depth = 0
        self.primary_depth = 0
        self.primary_parts: list[str] = []
        self.fallback_parts: list[str] = []

    def _append(self, text: str) -> None:
        if self.primary_depth > 0:
            self.primary_parts.append(text)
        self.fallback_parts.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "meta":
            prop = (attr_map.get("property") or attr_map.get("name") or "").lower()
            if prop in ("og:title", "twitter:title") and attr_map.get("content"):
                if not self.og_title:
                    self.og_title = attr_map["content"].strip()
            return

        if tag == "title":
            self.in_title = True
            return

        if tag == "body":
            self.in_body = True
            return

        if not self.in_body:
            return

        is_void = tag in VOID_TAGS
        if self.skip_depth > 0:
            if not is_void:
                self.skip_depth += 1
            return

        cls_id = f"{attr_map.get('class') or ''} {attr_map.get('id') or ''}"
        role = (attr_map.get("role") or "").lower()
        is_noise = (
            tag in self.SKIP_TAGS
            or role in ("navigation", "banner", "contentinfo", "complementary", "search")
            or (
                self.NOISE_PATTERN.search(cls_id) is not None
                and self.CONTENT_HINT_PATTERN.search(cls_id) is None
                and tag not in ("article", "main")
            )
        )
        if is_noise:
            if not is_void:
                self.skip_depth = 1
            return

        if not is_void:
            if tag in ("article", "main") or role == "main":
                self.primary_depth += 1
            elif self.primary_depth > 0:
                self.primary_depth += 1

        if tag == "h1" and not self.h1_parts:
            self.in_h1 = True

        if tag == "br":
            self._append("\n")
        elif tag == "li":
            self._append("\n• ")
        elif tag in self.BLOCK_TAGS:
            self._append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
            return

        if tag == "body":
            self.in_body = False
            return

        if not self.in_body:
            return

        if self.skip_depth > 0:
            self.skip_depth -= 1
            return

        if tag == "h1":
            self.in_h1 = False

        if tag in self.BLOCK_TAGS:
            self._append("\n")

        if self.primary_depth > 0:
            self.primary_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
            return

        if not self.in_body or self.skip_depth > 0:
            return

        if self.in_h1:
            self.h1_parts.append(data)

        cleaned = re.sub(r"[ \t\f\v]+", " ", data)
        if cleaned.strip():
            self._append(cleaned)


def parse_general_article(
    html_text: str,
    source_url: str,
    include_meta: bool = False,
) -> dict:
    parser = GeneralArticleParser()
    parser.feed(html_text)
    parser.close()

    h1_title = normalize_text("".join(parser.h1_parts))
    page_title = normalize_text("".join(parser.title_parts))
    title = h1_title or parser.og_title or page_title or "網頁文章"
    title = clean_article_title(title) or title

    primary_text = normalize_text("".join(parser.primary_parts))
    fallback_text = normalize_text("".join(parser.fallback_parts))
    body = primary_text if len(primary_text) >= 120 else fallback_text

    # 若正文第一行與標題完全相同，避免重複出現兩次
    lines = body.splitlines()
    if lines and lines[0].strip() == title.strip():
        body = "\n".join(lines[1:]).strip()

    sections = [title]
    if include_meta:
        sections.append(f"來源：{source_url}")
    if body:
        sections.append(body)

    full_text = "\n\n".join(sections).strip() + "\n"
    return {
        "mode": "general",
        "title": title,
        "meta": {},
        "push_count": 0,
        "text": full_text,
        "filename": make_safe_filename(title),
        "char_count": len(full_text.strip()),
        "line_count": len(full_text.strip().splitlines()),
    }


def extract_from_url(
    url: str,
    include_meta: bool = False,
    include_pushes: bool = False,
) -> dict:
    raw_html, final_url = fetch_html(url.strip())
    if is_ptt_url(final_url):
        result = parse_ptt_article(
            raw_html,
            final_url,
            include_meta=include_meta,
            include_pushes=include_pushes,
        )
    else:
        result = parse_general_article(
            raw_html,
            final_url,
            include_meta=include_meta,
        )
    result["source_url"] = final_url
    return result


def make_safe_foldername(name: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name or "").strip()
    clean = re.sub(r"\s+", " ", clean)
    if not clean:
        clean = "PTT文章合集"
    if len(clean) > 60:
        clean = clean[:60].rstrip()
    return clean


class PttListParser(HTMLParser):
    """解析 PTT 搜尋結果頁與看板列表頁中的所有文章連結。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_ent = False
        self.ent_depth = 0
        self.in_title = False
        self.in_title_link = False
        self.in_author = False
        self.in_date = False

        self.current: dict[str, str] = {}
        self.items: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        classes = set((attr_map.get("class") or "").split())

        if not self.in_ent:
            if tag == "div" and "r-ent" in classes:
                self.in_ent = True
                self.ent_depth = 1
                self.current = {"title": "", "href": "", "author": "", "date": ""}
            return

        if tag not in VOID_TAGS:
            self.ent_depth += 1

        if tag == "div" and "title" in classes:
            self.in_title = True
        elif tag == "a" and self.in_title:
            self.in_title_link = True
            self.current["href"] = (attr_map.get("href") or "").strip()
        elif tag == "div" and "author" in classes:
            self.in_author = True
        elif tag == "div" and "date" in classes:
            self.in_date = True

    def handle_endtag(self, tag: str) -> None:
        if not self.in_ent:
            return

        if tag == "a" and self.in_title_link:
            self.in_title_link = False
        elif tag == "div":
            if self.in_title:
                self.in_title = False
            elif self.in_author:
                self.in_author = False
            elif self.in_date:
                self.in_date = False

        self.ent_depth -= 1
        if self.ent_depth <= 0:
            self.in_ent = False
            if self.current.get("href") and self.current.get("title"):
                self.items.append({
                    "title": self.current["title"].strip(),
                    "href": self.current["href"],
                    "author": self.current["author"].strip(),
                    "date": self.current["date"].strip(),
                })

    def handle_data(self, data: str) -> None:
        if not self.in_ent:
            return
        if self.in_title_link:
            self.current["title"] += data
        elif self.in_author:
            self.current["author"] += data
        elif self.in_date:
            self.current["date"] += data


def extract_ptt_list(url: str) -> dict:
    raw_html, final_url = fetch_html(url.strip())
    parser = PttListParser()
    parser.feed(raw_html)
    parser.close()

    parsed = urllib.parse.urlparse(final_url)
    qs = urllib.parse.parse_qs(parsed.query)
    query_word = (qs.get("q") or [""])[0].strip()
    board_match = re.search(r"/bbs/([^/]+)/", parsed.path)
    board_name = board_match.group(1) if board_match else "PTT"

    default_folder = f"PTT搜尋_{query_word}" if query_word else f"PTT_{board_name}"
    folder_name = make_safe_foldername(default_folder)

    items = []
    for item in parser.items:
        full_url = urllib.parse.urljoin("https://www.ptt.cc", item["href"])
        items.append({
            "title": strip_trailing_date(item["title"]),
            "url": full_url,
            "author": item["author"],
            "date": item["date"],
        })

    if not items:
        raise RuntimeError("這個搜尋頁面目前找不到可下載的文章。")

    return {
        "mode": "ptt_list",
        "title": default_folder,
        "folder_name": folder_name,
        "source_url": final_url,
        "items": items,
    }


def batch_save_urls(
    urls: list[str],
    folder_name: str,
    include_meta: bool = False,
    include_pushes: bool = False,
) -> dict:
    """批次抓取多篇網址，各自存成獨立 .txt 檔並放進「下載項目/<資料夾>」。"""
    safe_folder = make_safe_foldername(folder_name)
    target_dir = os.path.join(os.path.expanduser("~/Downloads"), safe_folder)
    os.makedirs(target_dir, exist_ok=True)

    saved_files: list[str] = []
    failed: list[dict[str, str]] = []
    used_names: set[str] = set()

    for idx, url in enumerate(urls):
        if idx > 0:
            time.sleep(0.25)
        try:
            res = extract_from_url(
                url,
                include_meta=include_meta,
                include_pushes=include_pushes,
            )
            base_filename = res["filename"]
            stem, ext = os.path.splitext(base_filename)
            candidate = base_filename
            counter = 2
            while candidate.lower() in used_names:
                candidate = f"{stem} ({counter}){ext}"
                counter += 1
            used_names.add(candidate.lower())

            out_path = os.path.join(target_dir, candidate)
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(res["text"])
            saved_files.append(candidate)
        except Exception as exc:
            failed.append({"url": url, "error": str(exc)})

    return {
        "folder_name": safe_folder,
        "folder_path": target_dir,
        "saved_count": len(saved_files),
        "failed_count": len(failed),
        "files": saved_files,
        "failed": failed,
    }


class ExtractorHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        # 保持終端機輸出清爽
        pass

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path in ("/", "/index.html"):
            try:
                with open(INDEX_HTML_PATH, "rb") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            except FileNotFoundError:
                self._send_json(500, {"error": "找不到 index.html 檔案。"})
            return

        if path == "/api/health":
            self._send_json(200, {"status": "ok"})
            return

        self._send_json(404, {"error": "找不到頁面。"})

    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path not in ("/api/extract", "/api/batch-save"):
            self._send_json(404, {"error": "找不到 API 路徑。"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length)
            data = json.loads(raw_body.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "請求格式錯誤。"})
            return

        if path == "/api/batch-save":
            urls = data.get("urls") or []
            folder_name = (data.get("folder_name") or "PTT文章合集").strip()
            include_meta = bool(data.get("include_meta", False))
            include_pushes = bool(data.get("include_pushes", False))
            if not isinstance(urls, list) or not urls:
                self._send_json(400, {"error": "請至少勾選一篇文章。"})
                return
            try:
                summary = batch_save_urls(
                    [str(u).strip() for u in urls if str(u).strip()],
                    folder_name=folder_name,
                    include_meta=include_meta,
                    include_pushes=include_pushes,
                )
                self._send_json(200, summary)
            except Exception as exc:
                self._send_json(500, {"error": f"批次儲存失敗：{exc}"})
            return

        url = (data.get("url") or "").strip()
        include_meta = bool(data.get("include_meta", False))
        include_pushes = bool(data.get("include_pushes", False))

        if not url:
            self._send_json(400, {"error": "請先貼上網址。"})
            return

        try:
            if is_ptt_list_url(url):
                result = extract_ptt_list(url)
            else:
                result = extract_from_url(
                    url,
                    include_meta=include_meta,
                    include_pushes=include_pushes,
                )
            self._send_json(200, result)
        except (ValueError, RuntimeError) as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": f"解析網頁時發生未預期的錯誤：{exc}"})


def find_available_port(start_port: int = 8765) -> int:
    for port in range(start_port, start_port + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("找不到可用的本機埠號。")


def _mac_choose_articles(items: list[dict[str, str]], title: str) -> list[dict[str, str]]:
    """呼叫 macOS 原生打勾清單視窗（Cocoa Checkboxes），直接點擊即可多選，完全不用按鍵盤。"""
    labels = []
    for i, item in enumerate(items, 1):
        clean_title = strip_trailing_date(item["title"].replace("\n", " ").strip())
        labels.append(f"{i:02d}. {clean_title}")

    jxa_script = r"""
ObjC.import('Cocoa');
ObjC.import('stdlib');

var raw = $.getenv('PTT_PICKER_DATA');
var payload = JSON.parse(ObjC.unwrap(raw));
var labels = payload.labels;
var winTitle = payload.title;

var app = $.NSApplication.sharedApplication;
app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
app.activateIgnoringOtherApps(true);

var width = 520;
var rowH = 26;
var headerH = 34;
var listContentH = Math.max(labels.length * rowH + 12, 120);
var scrollH = Math.min(listContentH, 380);
var totalH = scrollH + headerH;

var container = $.NSView.alloc.initWithFrame($.NSMakeRect(0, 0, width, totalH));

// 建立所有文章的核取方塊（從上到下排列）
var docView = $.NSView.alloc.initWithFrame($.NSMakeRect(0, 0, width - 20, listContentH));
var checkboxes = [];
for (var i = 0; i < labels.length; i++) {
    var y = listContentH - (i + 1) * rowH - 6;
    var cb = $.NSButton.alloc.initWithFrame($.NSMakeRect(8, y, width - 36, rowH - 2));
    cb.setButtonType($.NSButtonTypeSwitch);
    cb.setTitle(labels[i]);
    cb.setState($.NSControlStateValueOff);
    cb.setFont($.NSFont.systemFontOfSize(13));
    docView.addSubview(cb);
    checkboxes.push(cb);
}

var scrollView = $.NSScrollView.alloc.initWithFrame($.NSMakeRect(0, 0, width, scrollH));
scrollView.setDocumentView(docView);
scrollView.setHasVerticalScroller(true);
scrollView.setBorderType($.NSBezelBorder);
// 捲動到最頂端（顯示第 01 篇）
docView.scrollPoint($.NSMakePoint(0, listContentH));
container.addSubview(scrollView);

// 頂部「全選 / 取消全選」開關
ObjC.registerSubclass({
    name: 'PttSelectAllHandler',
    methods: {
        'toggleAll:': {
            types: ['void', ['id']],
            implementation: function(sender) {
                var state = sender.state;
                for (var k = 0; k < checkboxes.length; k++) {
                    checkboxes[k].setState(state);
                }
            }
        }
    }
});
var handler = $.PttSelectAllHandler.alloc.init;

var selectAllCb = $.NSButton.alloc.initWithFrame($.NSMakeRect(4, scrollH + 8, width - 16, 22));
selectAllCb.setButtonType($.NSButtonTypeSwitch);
selectAllCb.setTitle('全選全部（共 ' + labels.length + ' 篇）');
selectAllCb.setFont($.NSFont.boldSystemFontOfSize(13));
selectAllCb.setState($.NSControlStateValueOff);
selectAllCb.setTarget(handler);
selectAllCb.setAction('toggleAll:');
container.addSubview(selectAllCb);

var alert = $.NSAlert.alloc.init;
alert.setMessageText(winTitle);
alert.setInformativeText('直接用滑鼠點擊方框打勾就能多選（不用按鍵盤）：');
alert.setAccessoryView(container);
alert.addButtonWithTitle('一次下載');
alert.addButtonWithTitle('取消');

var resp = alert.runModal;
if (resp === $.NSAlertFirstButtonReturn) {
    var picked = [];
    for (var j = 0; j < checkboxes.length; j++) {
        if (checkboxes[j].state === $.NSControlStateValueOn) {
            picked.push(j);
        }
    }
    JSON.stringify(picked);
} else {
    '[]';
}
"""

    env = os.environ.copy()
    env["PTT_PICKER_DATA"] = json.dumps(
        {"title": title, "labels": labels},
        ensure_ascii=False,
    )
    output = subprocess.check_output(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", jxa_script],
        text=True,
        env=env,
    ).strip()

    if not output:
        return []

    try:
        indices = json.loads(output)
    except json.JSONDecodeError:
        return []

    return [items[idx] for idx in indices if isinstance(idx, int) and 0 <= idx < len(items)]


def _mac_notify(title: str, subtitle: str, message: str) -> None:
    def esc(val: str) -> str:
        return val.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")

    subprocess.run(
        [
            "/usr/bin/osascript",
            "-e",
            f'display notification "{esc(message)}" with title "{esc(title)}" subtitle "{esc(subtitle)}"',
        ],
        check=False,
    )


def run_clipboard_mode() -> None:
    """直接從 Mac 剪貼板讀取網址：單篇直接靜默存檔；PTT 搜尋／列表頁則跳出多選清單一次批次存檔。"""
    clip = subprocess.check_output(["/usr/bin/pbpaste"], text=True).strip()
    m = re.search(r"https?://[^\s<>\"'）」』》】]+", clip)
    if not m:
        preview = (clip[:40] + "…") if len(clip) > 40 else (clip or "（空白）")
        raise ValueError(f"剪貼板裡目前沒有網址（目前內容：{preview}）。請先複製網頁網址再執行。")

    target_url = m.group(0)

    if is_ptt_list_url(target_url):
        list_res = extract_ptt_list(target_url)
        chosen = _mac_choose_articles(list_res["items"], list_res["title"])
        if not chosen:
            print("已取消批次下載。")
            return
        summary = batch_save_urls(
            [item["url"] for item in chosen],
            folder_name=list_res["folder_name"],
        )
        _mac_notify(
            "批次下載完成",
            f"下載項目 / {summary['folder_name']}",
            f"已安靜存好 {summary['saved_count']} 篇 .txt 檔！",
        )
        print(summary["folder_path"])
        return

    result = extract_from_url(target_url)
    downloads_dir = os.path.expanduser("~/Downloads")
    os.makedirs(downloads_dir, exist_ok=True)
    out_path = os.path.join(downloads_dir, result["filename"])
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(result["text"])

    _mac_notify("下載完成", result["filename"], "已靜默存到「下載項目」！")
    print(out_path)


def main() -> None:
    if "--clipboard" in sys.argv:
        try:
            run_clipboard_mode()
        except Exception as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(1)
        return

    open_browser = "--open" in sys.argv
    port = find_available_port(8765)
    for arg in sys.argv[1:]:
        if arg.startswith("--port="):
            port = int(arg.split("=", 1)[1])

    server = ThreadingHTTPServer(("127.0.0.1", port), ExtractorHandler)
    url = f"http://127.0.0.1:{port}"
    print("=" * 48)
    print("  網頁文字提取器已啟動！")
    print(f"  請在瀏覽器開啟：{url}")
    print("  關閉此視窗即可停止工具。")
    print("=" * 48)
    sys.stdout.flush()

    if open_browser:
        webbrowser.open(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止網頁文字提取器。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
