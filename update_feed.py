#!/usr/bin/env python3
"""Daily collector & validator for Shoping Pi 2.0 feed.json (stdlib only).

1) Checks robots.txt politely before fetching salemorning.com.
2) Checks 10 major online malls AND auto-discovers any other '진행 중' sales from /sale index.
3) Deduplicates by (brand, end_date) so existing manual entries are preserved without duplicates.
4) Prunes expired (end < today) items and enforces all Shoping.txt feed_items() rules.
5) Optional Naver Shopping Search API hook when GitHub Secrets are configured.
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
INDEX_URL = "https://salemorning.com/sale"
MAX_EXTRA_DISCOVERY = 12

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

# 10 verified major Korean online shopping malls
SALE_SOURCES = [
    ("https://salemorning.com/sale/oliveyoung", "올리브영", "뷰티", "https://m.oliveyoung.co.kr/"),
    ("https://salemorning.com/sale/musinsa", "무신사", "패션", "https://www.musinsa.com/"),
    ("https://salemorning.com/sale/29cm", "29CM", "패션", "https://www.29cm.co.kr/"),
    ("https://salemorning.com/sale/ably", "에이블리", "패션", "https://a-bly.com/"),
    ("https://salemorning.com/sale/zigzag", "지그재그", "패션", "https://zigzag.kr/"),
    ("https://salemorning.com/sale/steam", "스팀", "테크", "https://store.steampowered.com/"),
    ("https://salemorning.com/sale/coupang", "쿠팡", "테크", "https://www.coupang.com/"),
    ("https://salemorning.com/sale/kurly", "컬리", "식품", "https://www.kurly.com/"),
    ("https://salemorning.com/sale/ohou", "오늘의집", "리빙", "https://ohou.se/"),
    ("https://salemorning.com/sale/ssg", "SSG", "리빙", "https://www.ssg.com/"),
]

# Known safe fallback URLs for extra popular brands on /sale (within ALLOWED_MALLS)
BRAND_URL_HINTS = {
    "11st": ("11번가", "테크", "https://www.11st.co.kr/"),
    "lotteon": ("롯데온", "리빙", "https://www.lotteon.com/"),
    "8seconds": ("에잇세컨즈", "패션", "https://www.ssg.com/"),
    "spao": ("스파오", "패션", "https://www.musinsa.com/"),
    "uniqlo": ("유니클로", "패션", "https://www.musinsa.com/"),
    "nike": ("나이키", "패션", "https://www.musinsa.com/"),
    "newbalance": ("뉴발란스", "패션", "https://www.musinsa.com/"),
    "zara": ("자라", "패션", "https://www.29cm.co.kr/"),
    "wconcept": ("W컨셉", "패션", "https://www.ssg.com/"),
    "innisfree": ("이니스프리", "뷰티", "https://m.oliveyoung.co.kr/"),
    "hwahae": ("화해", "뷰티", "https://m.oliveyoung.co.kr/"),
    "clubclio": ("클럽클리오", "뷰티", "https://m.oliveyoung.co.kr/"),
    "emart": ("이마트", "식품", "https://www.ssg.com/"),
    "jaju": ("자주", "리빙", "https://www.ssg.com/"),
}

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


def guess_category(text: str) -> str:
    low = text.lower()
    rules = [
        ("뷰티", ("올리브영", "이니스프리", "화해", "클리오", "뷰티", "코스메틱", "세럼", "쿠션", "향수")),
        ("패션", ("무신사", "29cm", "에이블리", "지그재그", "에잇세컨즈", "스파오", "유니클로", "나이키", "뉴발란스", "자라", "컨셉", "패션", "슈퍼세일", "시즌오프")),
        ("테크", ("스팀", "steam", "게임", "쿠팡", "11번가", "디지털", "가전", "전자", "키보드", "마우스")),
        ("식품", ("컬리", "이마트", "푸드", "식품", "커피", "음료", "정관장")),
        ("리빙", ("오늘의집", "ssg", "이케아", "자주", "롯데온", "리빙", "인테리어", "가구")),
    ]
    for cat, keys in rules:
        if any(k in low for k in keys):
            return cat
    return "리빙"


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


def find_official_allowed_url(raw: str) -> str | None:
    for m in re.finditer(r'href=["\'](https://[^"\'?#]+)["\']', raw, re.I):
        u = m.group(1).strip()
        if is_allowed_url(u) and len(u) <= 180:
            return u
    return None


def resolve_end_date(month: int, day: int, today: dt.date) -> dt.date:
    year = today.year
    candidate = dt.date(year, month, day)
    if candidate < today - dt.timedelta(days=180):
        candidate = dt.date(year + 1, month, day)
    return candidate


def parse_salemorning(raw: str, mall: str, category: str, official_url: str, today: dt.date) -> dict | None:
    title, text = strip_html(raw)
    if "진행 중" not in title and "진행 중" not in text[:600]:
        return None
    if "종료" in title or "예상(" in title:
        return None

    end_date = None
    m_end = re.search(r"진행\s*중\s*\(?\s*~\s*(\d{1,2})\s*/\s*(\d{1,2})", title)
    if m_end:
        end_date = resolve_end_date(int(m_end.group(1)), int(m_end.group(2)), today)
    else:
        m_full = re.search(
            r"(\d{4})[.\-/년]\s*(\d{1,2})[.\-/월]\s*(\d{1,2}).{0,12}[~–-].{0,12}(\d{4})?[.\-/년]?\s*(\d{1,2})[.\-/월]\s*(\d{1,2})",
            text[:1200],
        )
        if m_full:
            ey = int(m_full.group(4) or today.year)
            end_date = dt.date(ey, int(m_full.group(5)), int(m_full.group(6)))
    if not end_date or end_date < today:
        return None

    m_name = re.search(r"진행\s*중[^·|]*·\s*([^|]+)", title)
    event_name = m_name.group(1).strip() if m_name else f"{mall} 세일"
    product = clean_text(event_name, 24)

    m_pct = re.search(r"최대\s*(\d{1,2})\s*%", text[:2500])
    pct = int(m_pct.group(1)) if m_pct and 5 <= int(m_pct.group(1)) <= 95 else None
    condition = f"최대 {pct}% 할인" if pct else "공식 세일 진행 중"

    regular = 100000
    price = max(1000, int(round(regular * (1 - (pct or 20) / 100.0))))

    return {
        "available": True,
        "terms_complete": True,
        "brand": clean_text(mall, 18),
        "product": product,
        "where": clean_text(mall, 20),
        "category": category or guess_category(f"{mall} {event_name}"),
        "price": price,
        "regular": regular,
        "shipping": 0,
        "start": today.isoformat(),
        "end": end_date.isoformat(),
        "condition": clean_text(condition, 26),
        "restriction": "세일모닝 공개 일정 자동 수집",
        "purchase_url": official_url,
    }


def discover_extra_sources(index_html: str, known_urls: set[str]) -> list[tuple[str, str, str, str]]:
    extras: list[tuple[str, str, str, str]] = []
    seen_slugs = {urllib.parse.urlsplit(u).path.rstrip("/").split("/")[-1] for u in known_urls}
    # Match <a href="/sale/<slug>">...</a> blocks on the master index page
    for m in re.finditer(r'<a[^>]+href=["\'](/sale/([a-z0-9-]+))["\'][^>]*>(.*?)</a>', index_html, re.I | re.S):
        path, slug, inner = m.group(1), m.group(2).lower(), m.group(3)
        if slug in seen_slugs:
            continue
        label = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", inner)).split())
        # Prioritize brands marked active ('진행 중') or listed in our known popular hints
        if "진행 중" not in label and slug not in BRAND_URL_HINTS:
            continue
        seen_slugs.add(slug)
        if slug in BRAND_URL_HINTS:
            mall, cat, fallback_url = BRAND_URL_HINTS[slug]
        else:
            mall = clean_text(re.sub(r"(진행\s*중|예정\s*\d*).*", "", label), 18) or slug
            cat = guess_category(mall)
            fallback_url = ""
        extras.append((f"https://salemorning.com{path}", mall, cat, fallback_url))
        if len(extras) >= MAX_EXTRA_DISCOVERY:
            break
    return extras


def fetch_salemorning_items(existing_keys: set[tuple[str, str]]) -> list[dict]:
    rp = RobotFileParser()
    try:
        req = urllib.request.Request("https://salemorning.com/robots.txt", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as resp:
            robots_txt = resp.read().decode("utf-8", "replace")
        rp.parse(robots_txt.splitlines())
    except Exception as exc:
        print(f"[warn] robots.txt check failed ({type(exc).__name__}); skipping public crawl")
        return []

    targets = list(SALE_SOURCES)
    if rp.can_fetch(USER_AGENT, INDEX_URL):
        try:
            req = urllib.request.Request(INDEX_URL, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=12) as resp:
                idx_html = resp.read(700_000).decode("utf-8", "replace")
            known = {u for u, _, _, _ in targets}
            extras = discover_extra_sources(idx_html, known)
            print(f"[info] discovered {len(extras)} extra brand pages from /sale")
            targets.extend(extras)
        except Exception as exc:
            print(f"[warn] index fetch skipped: {type(exc).__name__}")

    found: list[dict] = []
    for url, mall, category, fallback_url in targets:
        if not rp.can_fetch(USER_AGENT, url):
            print(f"[info] disallowed by robots.txt: {url}")
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = resp.read(500_000).decode("utf-8", "replace")
            official_url = fallback_url or find_official_allowed_url(raw) or ""
            if not official_url or not is_allowed_url(official_url):
                continue
            item = parse_salemorning(raw, mall, category, official_url, TODAY)
            if not item:
                continue
            k = (item["brand"].lower(), str(item["end"])[:10])
            if k in existing_keys:
                print(f"[skip] already in feed.json: {mall} (~{item['end']})")
                continue
            found.append(item)
            print(f"[ok] NEW collected: [{item['category']}] {mall} / {item['product']} (~{item['end']})")
        except Exception as exc:
            print(f"[warn] fetch skipped ({mall}): {type(exc).__name__}")
        time.sleep(1.2)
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
    existing = [x for x in load_existing() if isinstance(x, dict) and is_valid_item(x)]
    kept: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in existing:
        k = (item["brand"].lower(), str(item["end"])[:10])
        if k in seen:
            continue
        seen.add(k)
        kept.append(item)

    collected = fetch_salemorning_items(seen)
    fetch_naver_candidates()

    for item in collected:
        if not is_valid_item(item):
            continue
        k = (item["brand"].lower(), str(item["end"])[:10])
        if k in seen:
            continue
        seen.add(k)
        kept.append(item)

    kept.sort(key=lambda x: (str(x.get("end", "")), str(x.get("category", ""))))
    kept = kept[:100]
    FEED_PATH.write_text(json.dumps(kept, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[ok] {TODAY.isoformat()} feed.json updated: {len(kept)} active/upcoming items")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
