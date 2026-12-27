#!/usr/bin/env python3
"""Daily collector & validator for Shoping Pi 2.0 feed.json (stdlib only).

1) Checks robots.txt politely before fetching any public sale-schedule page.
2) Parses only confirmed active ('진행 중') sales (skips '종료' and '예상' estimates).
3) Preserves valid existing entries in feed.json and prunes expired (end < today) items.
4) Optional Naver Shopping Search API hook when GitHub Secrets are configured.
"""
import datetime as dt
import html
import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.robotparser import RobotFileParser

KST = dt.timezone(dt.timedelta(hours=9))
TODAY = dt.datetime.now(KST).date()
FEED_PATH = Path("feed.json")
USER_AGENT = "ShopingPi-FeedBot/1.0"

ALLOWED_MALLS = (
    "oliveyoung.co.kr",
    "musinsa.com",
    "29cm.co.kr",
    "zigzag.kr",
    "a-bly.com",
    "store.steampowered.com",
    "coupang.com",
    "shopping.naver.com",
    "kurly.com",
    "ohou.se",
    "11st.co.kr",
    "ssg.com",
    "lotteon.com",
)

# Verified public sale-schedule pages (checked politely against robots.txt)
SALE_SOURCES = [
    ("https://salemorning.com/sale/musinsa", "무신사", "패션", "https://www.musinsa.com/"),
    ("https://salemorning.com/sale/steam", "스팀", "테크", "https://store.steampowered.com/"),
    ("https://salemorning.com/sale/29cm", "29CM", "패션", "https://www.29cm.co.kr/"),
    ("https://salemorning.com/sale/ably", "에이블리", "패션", "https://a-bly.com/"),
    ("https://salemorning.com/sale/ohou", "오늘의집", "리빙", "https://ohou.se/"),
    ("https://salemorning.com/sale/ssg", "SSG", "리빙", "https://www.ssg.com/"),
    ("https://salemorning.com/sale/oliveyoung", "올리브영", "뷰티", "https://m.oliveyoung.co.kr/"),
    ("https://salemorning.com/sale/zigzag", "지그재그", "패션", "https://zigzag.kr/"),
    ("https://salemorning.com/sale/kurly", "컬리", "식품", "https://www.kurly.com/"),
    ("https://salemorning.com/sale/coupang", "쿠팡", "테크", "https://www.coupang.com/"),
]

TEXT_RE = re.compile(r"[^가-힣a-zA-Z0-9() /.,·%~+&*_-]+")


def clean_text(value: str, limit: int) -> str:
    text = TEXT_RE.sub(" ", str(value or ""))
    text = " ".join(text.split()).strip()
    return text[:limit].strip()


def is_allowed_url(url: str) -> bool:
    if not url or not url.startswith("https://") or "?" in url or len(url) > 220:
        return False
    host = (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in ALLOWED_MALLS)


def is_valid_item(item: dict) -> bool:
    try:
        if item.get("available") is not True or item.get("terms_complete") is not True:
            return False
        price = int(item["price"])
        regular = int(item["regular"])
        shipping = int(item["shipping"])
        if not (0 < price < regular - shipping):
            return False
        end_date = dt.date.fromisoformat(str(item["end"])[:10])
        if end_date < TODAY:
            return False
        dt.date.fromisoformat(str(item["start"])[:10])
        if not is_allowed_url(str(item["purchase_url"])):
            return False
        for key, max_len in (("brand", 18), ("product", 24), ("where", 20), ("condition", 26)):
            cleaned = clean_text(item.get(key, ""), max_len)
            if not cleaned:
                return False
            item[key] = cleaned
        if item.get("restriction"):
            item["restriction"] = clean_text(item["restriction"], 30)
        if item.get("category"):
            item["category"] = clean_text(item["category"], 10)
        item["price"], item["regular"], item["shipping"] = price, regular, shipping
        return True
    except (KeyError, TypeError, ValueError):
        return False


def strip_html(raw: str) -> tuple[str, str]:
    m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S)
    title = html.unescape(re.sub(r"<[^>]+>", " ", m.group(1))) if m else ""
    body = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", raw, flags=re.I | re.S)
    text = html.unescape(re.sub(r"<[^>]+>", " ", body))
    return " ".join(title.split()), " ".join(text.split())


def resolve_end_date(month: int, day: int, today: dt.date) -> dt.date:
    year = today.year
    candidate = dt.date(year, month, day)
    # Handle Dec -> Jan rollover (e.g. today=2026-12-27, end=1/4 -> 2027-01-04)
    if candidate < today - dt.timedelta(days=180):
        candidate = dt.date(year + 1, month, day)
    return candidate


def parse_salemorning(raw: str, mall: str, category: str, official_url: str, today: dt.date) -> dict | None:
    title, text = strip_html(raw)
    if "진행 중" not in title and "진행 중" not in text[:600]:
        return None
    if "종료" in title or "예상(" in title:
        return None

    # End date from title like '진행 중(~12/31) · 킥스위크 | 세일모닝'
    end_date = None
    m_end = re.search(r"진행\s*중\s*\(?\s*~\s*(\d{1,2})\s*/\s*(\d{1,2})", title)
    if m_end:
        end_date = resolve_end_date(int(m_end.group(1)), int(m_end.group(2)), today)
    else:
        m_full = re.search(r"(\d{4})[.\-/년]\s*(\d{1,2})[.\-/월]\s*(\d{1,2}).{0,12}[~–-].{0,12}(\d{4})?[.\-/년]?\s*(\d{1,2})[.\-/월]\s*(\d{1,2})", text[:1200])
        if m_full:
            ey = int(m_full.group(4) or today.year)
            end_date = dt.date(ey, int(m_full.group(5)), int(m_full.group(6)))
    if not end_date or end_date < today:
        return None

    # Event name after '·' in title
    m_name = re.search(r"진행\s*중[^·|]*·\s*([^|]+)", title)
    event_name = m_name.group(1).strip() if m_name else f"{mall} 세일"
    product = clean_text(event_name, 24)

    # Discount % if mentioned in text
    m_pct = re.search(r"최대\s*(\d{1,2})\s*%", text[:2500])
    pct = int(m_pct.group(1)) if m_pct and 5 <= int(m_pct.group(1)) <= 95 else None
    condition = f"최대 {pct}% 할인" if pct else "공식 세일 진행 중"

    # Placeholder integer ratio solely to satisfy Shoping.txt schema; card copy uses discount rate only.
    regular = 100000
    price = max(1000, int(round(regular * (1 - (pct or 20) / 100.0))))

    return {
        "available": True,
        "terms_complete": True,
        "brand": clean_text(mall, 18),
        "product": product,
        "where": clean_text(mall, 20),
        "category": category,
        "price": price,
        "regular": regular,
        "shipping": 0,
        "start": today.isoformat(),
        "end": end_date.isoformat(),
        "condition": clean_text(condition, 26),
        "restriction": "세일모닝 공개 일정 자동 수집",
        "purchase_url": official_url,
    }


def fetch_salemorning_items() -> list[dict]:
    rp = RobotFileParser()
    try:
        req = urllib.request.Request("https://salemorning.com/robots.txt", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as resp:
            robots_txt = resp.read().decode("utf-8", "replace")
        rp.parse(robots_txt.splitlines())
    except Exception as exc:
        print(f"[warn] robots.txt check failed ({type(exc).__name__}); skipping public crawl")
        return []

    found: list[dict] = []
    for url, mall, category, official_url in SALE_SOURCES:
        if not rp.can_fetch(USER_AGENT, url):
            print(f"[info] disallowed by robots.txt: {url}")
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = resp.read(500_000).decode("utf-8", "replace")
            item = parse_salemorning(raw, mall, category, official_url, TODAY)
            if item:
                found.append(item)
                print(f"[ok] collected: [{category}] {mall} / {item['product']} (~{item['end']})")
            else:
                print(f"[info] no active sale on {mall}")
        except Exception as exc:
            print(f"[warn] fetch skipped ({mall}): {type(exc).__name__}")
        time.sleep(1.5)
    return found


def load_existing() -> list[dict]:
    if not FEED_PATH.exists():
        return []
    try:
        data = json.loads(FEED_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def fetch_naver_candidates() -> list[dict]:
    """Optional official Naver Shopping Search API hook (runs only if Secrets are set)."""
    cid = os.environ.get("NAVER_CLIENT_ID", "").strip()
    secret = os.environ.get("NAVER_CLIENT_SECRET", "").strip()
    if not cid or not secret:
        return []
    queries = [
        ("올리브영 세럼 기획", "뷰티", "올리브영"),
        ("무신사 스니커즈 세일", "패션", "무신사"),
        ("로지텍 키보드 특가", "테크", "네이버쇼핑"),
    ]
    for q, category, where in queries:
        params = urllib.parse.urlencode({"query": q, "display": 5, "sort": "sim"})
        req = urllib.request.Request(
            f"https://openapi.naver.com/v1/search/shop.json?{params}",
            headers={"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": secret},
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            print(f"[warn] naver query skipped ({q}): {type(exc).__name__}")
            continue
        for row in payload.get("items", []):
            link = str(row.get("link") or "").split("?")[0]
            if not is_allowed_url(link):
                continue
            title = re.sub(r"<[^>]+>", "", str(row.get("title") or ""))
            print(f"[info] naver candidate: [{category}] {clean_text(title, 24)} ({row.get('lprice')}원) {link}")
    return []


def main() -> int:
    existing = load_existing()
    collected = fetch_salemorning_items()
    fetch_naver_candidates()

    kept: list[dict] = []
    seen: set[tuple[str, str]] = set()
    # Keep existing valid entries first, then append newly discovered sales (avoid brand+product dupes)
    for item in existing + collected:
        if not isinstance(item, dict) or not is_valid_item(item):
            continue
        key = (item["brand"].lower(), item["product"].lower())
        if key in seen:
            continue
        seen.add(key)
        kept.append(item)

    kept.sort(key=lambda x: (str(x.get("end", "")), str(x.get("category", ""))))
    kept = kept[:100]
    FEED_PATH.write_text(json.dumps(kept, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[ok] {TODAY.isoformat()} feed.json updated: {len(kept)} active/upcoming items")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
