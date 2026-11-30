"""
Link scraper + shared link library for group bot.
"""

import os
import re
import requests
from datetime import datetime, timezone, timedelta
from shared.sheets_safe import safe_cell

TW_TZ = timezone(timedelta(hours=8))
_SHEET_ID = os.environ.get("GOAL_SHEET_ID", "").strip()
_TAB = "連結庫"

_token_cache = {"token": None, "expires_at": 0}


def _get_token():
    import time
    now = time.time()
    if _token_cache["token"] and _token_cache["expires_at"] > now + 60:
        return _token_cache["token"]
    cid = os.environ.get("GOOGLE_CLIENT_ID", "")
    csec = os.environ.get("GOOGLE_CLIENT_SECRET", "")
    rt = os.environ.get("GOOGLE_REFRESH_TOKEN", "")
    if not all([cid, csec, rt]):
        return None
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": cid, "client_secret": csec,
        "refresh_token": rt, "grant_type": "refresh_token",
    }, timeout=10)
    data = r.json()
    if not r.ok or not data.get("access_token"):
        return None
    _token_cache["token"] = data["access_token"]
    _token_cache["expires_at"] = now + data.get("expires_in", 3600)
    return _token_cache["token"]


def _today():
    return datetime.now(TW_TZ).strftime("%Y-%m-%d")


def _now():
    return datetime.now(TW_TZ).strftime("%H:%M")


def _ensure_tab():
    token = _get_token()
    if not token or not _SHEET_ID:
        return
    try:
        meta = requests.get(
            f"https://sheets.googleapis.com/v4/spreadsheets/{_SHEET_ID}",
            headers={"Authorization": f"Bearer {token}"}, timeout=10,
        ).json()
        titles = [s["properties"]["title"] for s in meta.get("sheets", [])]
        if _TAB in titles:
            return
        requests.post(
            f"https://sheets.googleapis.com/v4/spreadsheets/{_SHEET_ID}:batchUpdate",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"requests": [{"addSheet": {"properties": {"title": _TAB}}}]},
            timeout=10,
        )
        requests.post(
            f"https://sheets.googleapis.com/v4/spreadsheets/{_SHEET_ID}/values/{_TAB}!A1:append?valueInputOption=USER_ENTERED",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"values": [["日期", "時間", "成員", "標題", "URL", "摘要"]]},
            timeout=10,
        )
    except Exception:
        pass


def _read_all():
    token = _get_token()
    if not token or not _SHEET_ID:
        return []
    _ensure_tab()
    try:
        r = requests.get(
            f"https://sheets.googleapis.com/v4/spreadsheets/{_SHEET_ID}/values/{_TAB}!A2:F1000",
            headers={"Authorization": f"Bearer {token}"}, timeout=10,
        )
        return r.json().get("values", [])
    except Exception:
        return []


def _append_row(row):
    token = _get_token()
    if not token or not _SHEET_ID:
        return False
    _ensure_tab()
    try:
        r = requests.post(
            f"https://sheets.googleapis.com/v4/spreadsheets/{_SHEET_ID}/values/{_TAB}!A1:append?valueInputOption=USER_ENTERED",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"values": [row]}, timeout=10,
        )
        r.raise_for_status()
        return True
    except Exception as e:
        print(f"[Links] Append failed: {e}")
        return False


# 網址到空白或全形標點為止：「https://…/a，這個好看」的「，」之後不算網址。
# 不能只收 ASCII：維基、蝦皮、Google 地圖的網址路徑和參數裡常有中文，截掉就變壞連結。
_URL_RE = re.compile(
    r'https?://[^\s<>"{}|\\^`\[\]，。！？；：、（）「」『』【】《》〈〉“”‘’…～\u3000]+'
)


def extract_urls(text: str) -> list[str]:
    found = []
    for url in _URL_RE.findall(text):
        url = url.rstrip(".,;:!?'")
        # 「(https://…)」這種包在括號裡的，結尾多出來的 ) 不是網址的一部分
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1].rstrip(".,;:!?'")
        if re.match(r"https?://[^/?#]", url):
            found.append(url)
    return list(dict.fromkeys(found))


_MAX_FETCH_BYTES = 256 * 1024   # 標題和摘要都在檔頭，256KB 綽綽有餘；大檔不會被整包讀進記憶體
_MAX_REDIRECTS = 3
_FETCH_DEADLINE = 10            # 秒，整次抓取的總時限


def _host_is_public(host: str) -> bool:
    """解析主機名，所有 IP 都必須是公開位址（擋 localhost、內網、link-local、metadata 等）。"""
    import ipaddress
    import socket
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
        except ValueError:
            return False
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            return False
    return True


def _safe_get_html(url: str, headers: dict, timeout: int) -> str | None:
    """只抓公開網址的 HTML，自己逐跳跟轉址（每跳都重查主機），最多讀 _MAX_FETCH_BYTES。
    不符合條件（內網、非 HTML、轉址太多、逾時）回 None。"""
    import time
    from urllib.parse import urljoin, urlparse
    deadline = time.monotonic() + _FETCH_DEADLINE
    for _ in range(_MAX_REDIRECTS + 1):
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not _host_is_public(parsed.hostname or ""):
            print(f"[Links] Skip non-public url: {parsed.scheme}://{parsed.hostname}")
            return None
        r = requests.get(url, headers=headers, timeout=timeout, allow_redirects=False, stream=True)
        try:
            if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
                loc = r.headers.get("Location")
                if not loc:
                    return None
                url = urljoin(url, loc)
                continue
            r.raise_for_status()
            ctype = r.headers.get("Content-Type", "").lower()
            if "html" not in ctype:
                return None
            buf = bytearray()
            for chunk in r.iter_content(chunk_size=16384):
                buf.extend(chunk)
                if len(buf) >= _MAX_FETCH_BYTES or time.monotonic() > deadline:
                    break
            enc = r.encoding or "utf-8"
            try:
                return bytes(buf[:_MAX_FETCH_BYTES]).decode(enc, errors="replace")
            except LookupError:
                return bytes(buf[:_MAX_FETCH_BYTES]).decode("utf-8", errors="replace")
        finally:
            r.close()
    return None


def fetch_title(url: str, timeout: int = 8) -> tuple[str, str]:
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
        }
        html = _safe_get_html(url, headers, timeout)
        if html is None:
            return url, ""
        title = url
        m = re.search(r'<title[^>]*>(.*?)</title>', html, re.IGNORECASE | re.DOTALL)
        if m:
            import html as _html
            title = _html.unescape(m.group(1)).strip().replace("\n", " ").replace("\r", "")
            if len(title) > 200:
                title = title[:200]
        snippet = ""
        md = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)', html, re.IGNORECASE)
        if not md:
            md = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']description["\']', html, re.IGNORECASE)
        if md:
            snippet = md.group(1).strip()
        else:
            mp = re.search(r'<p[^>]*>(.*?)</p>', html, re.IGNORECASE | re.DOTALL)
            if mp:
                import html as _html
                snippet = re.sub(r'<[^>]+>', '', mp.group(1))
                snippet = _html.unescape(snippet).strip().replace("\n", " ")
                snippet = snippet[:200]
        return title, snippet
    except Exception as e:
        print(f"[Links] Fetch failed for {url}: {e}")
        return url, ""


def save_link(member: str, url: str, title: str = "", snippet: str = "") -> bool:
    if not title:
        title, snippet = fetch_title(url)
    # 標題和摘要是從外部網頁抓來的，成員暱稱是使用者自訂的，都不能被 Sheets 當成公式
    return _append_row([_today(), _now(), safe_cell(member), safe_cell(title), url, safe_cell(snippet)])


def list_links(limit: int = 10) -> list[dict]:
    rows = _read_all()
    links = []
    for r in reversed(rows):
        if len(r) >= 5:
            links.append({
                "date": r[0] if len(r) > 0 else "",
                "time": r[1] if len(r) > 1 else "",
                "member": r[2] if len(r) > 2 else "",
                "title": r[3] if len(r) > 3 else "",
                "url": r[4] if len(r) > 4 else "",
                "snippet": r[5] if len(r) > 5 else "",
            })
        if len(links) >= limit:
            break
    return links


def search_links(keyword: str) -> list[dict]:
    rows = _read_all()
    kw = keyword.lower()
    results = []
    for r in reversed(rows):
        if len(r) >= 5:
            title = r[3] if len(r) > 3 else ""
            url = r[4] if len(r) > 4 else ""
            snippet = r[5] if len(r) > 5 else ""
            if kw in title.lower() or kw in url.lower() or kw in snippet.lower():
                results.append({
                    "date": r[0] if len(r) > 0 else "",
                    "time": r[1] if len(r) > 1 else "",
                    "member": r[2] if len(r) > 2 else "",
                    "title": title,
                    "url": url,
                    "snippet": snippet,
                })
    return results


# ── webhook handlers ─────────────────────────────

# commands.py 裡「開頭比對」的指令。這些訊息帶網址時要留給後面的指令處理，不能被自動存連結搶走。
# commands.py 新增可帶網址參數的開頭指令時，這裡要一起加。
# 指令字多半也是一般用詞（「寶可夢新片預告 https://…」「打卡點在這 https://…」），
# 所以後面要接空白或冒號才算指令，否則當成一般訊息照舊存連結。
_COMMAND_PREFIX_RE = re.compile(
    r"^(?:!(?:設|查|測試|groupid)"
    r"|(?:記事|筆記|找記事|搜尋記事|記事搜尋|刪除記事|連結庫|找連結|搜尋連結"
    r"|設目標|打卡|完成待辦|幫我想目標|提醒我|摘要|寶可夢|BMI|消耗熱量|配對星座)(?=\s|[:：]|$)"
    # 這幾個在 commands.py 一定要接空白才成立
    r"|(?:完成|提醒|翻|QR|找影片|改寫|投票|答)\s"
    # 不空格的慣用寫法：「摘要https://…」「提醒我明天…」「提醒我12/5…」「提醒我晚上九點…」
    r"|摘要(?=https?://)"
    r"|提醒我(?=今天|明天|後天|明日|\d{1,2}[/月]\d|今晚|晚上|早上|上午|下午|中午|凌晨|傍晚))",
    re.IGNORECASE,
)


def _mentions_bot(text: str) -> bool:
    """跟 commands.py 判斷「被點名」用同一組字，但先拿掉網址（網址裡剛好有 bot 不算）。"""
    rest = _URL_RE.sub(" ", text)
    names = ["小棉襖", "機器人"]
    try:
        from config import BOT_NAME, BOT_DISPLAY_NAME
        names += [BOT_NAME, BOT_DISPLAY_NAME]
    except Exception:
        pass
    return any(n and n in rest for n in names) or "bot" in rest.lower()


def handle_link_command(reply_token: str, text: str, member: str, reply_fn, addressed: bool = False) -> bool:
    """addressed：呼叫端已知這則訊息是對 bot 說的（開頭 @bot 已被去掉，或引用了 bot 的訊息）。"""
    urls = extract_urls(text)
    if urls and not addressed and not _COMMAND_PREFIX_RE.match(text) and not _mentions_bot(text):
        saved = []
        for url in urls:
            if save_link(member or "朋友", url):
                saved.append(url)
        if saved:
            reply_fn(reply_token, f"🔗 已儲存 {len(saved)} 個連結到連結庫")
            return True

    if text == "連結庫":
        links = list_links(10)
        if not links:
            reply_fn(reply_token, "🔗 連結庫還沒有內容\n用法：直接貼網址到群組，我會自動存")
            return True
        lines = ["🔗 連結庫（最近10則）："]
        for li in links:
            snippet = f" — {li['snippet'][:20]}" if li.get("snippet") else ""
            lines.append(f"• {li['date']} {li['title']}{snippet}")
        lines.append("\n🔍 找連結 關鍵字")
        reply_fn(reply_token, "\n".join(lines))
        return True

    m = re.match(r"^(?:找連結|搜尋連結)\s+(.+)", text)
    if m:
        kw = m.group(1)
        results = search_links(kw)
        if not results:
            reply_fn(reply_token, f"🔍 找不到「{kw}」相關連結")
            return True
        lines = [f"🔍 「{kw}」搜尋結果："]
        for r in results[:10]:
            lines.append(f"• {r['title']}\n  {r['url']}")
        reply_fn(reply_token, "\n".join(lines))
        return True

    return False
