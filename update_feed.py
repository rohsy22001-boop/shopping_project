#!/usr/bin/env python3
"""Daily updater for Shoping Pi 2.0 feed.json (stdlib only)."""
import datetime as dt
import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path

KST = dt.timezone(dt.timedelta(hours=9))
TODAY = dt.datetime.now(KST).date()
FEED_PATH = Path("feed.json")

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
    found: list[dict] = []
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
            try:
                lprice = int(row.get("lprice") or 0)
            except ValueError:
                continue
            if lprice <= 0:
                continue
            title = re.sub(r"<[^>]+>", "", str(row.get("title") or ""))
            brand = clean_text(row.get("brand") or row.get("mallName") or where, 18)
            product = clean_text(title, 24)
            # Naver Search API returns lowest price only; keep item only when user fills regular price manually.
            print(f"[info] naver candidate: [{category}] {brand} / {product} ({lprice}원) {link}")
    return found


def main() -> int:
    existing = load_existing()
    kept: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in existing + fetch_naver_candidates():
        if not isinstance(item, dict) or not is_valid_item(item):
            continue
        key = (item["brand"].lower(), item["product"].lower(), str(item["start"])[:10])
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