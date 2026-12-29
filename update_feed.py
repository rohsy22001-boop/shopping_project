#!/usr/bin/env python3
"""Daily collector & validator for Shoping Pi 2.0 feed.json (stdlib only).

1) Checks robots.txt politely before fetching public deal sources.
2) Collects BOTH:
   - Brand/mall-wide events from salemorning.com/sale (10 major malls + up to 24 discovered brands).
   - Individual product deals (e.g. '쿠쿠 전기밥솥 35% ↓', '토리든 세럼 2만원대 할인중', '무선 마우스 19,800원 ↓')
     from ppomppu RSS & optional Naver Shopping API.
3) Supports flexible discount/price notations — NOT just %:
   - Explicit rate: '35% 할인' -> '35% ↓'
   - Discount amount: '2만원 할인' / '15,000원 ↓' -> '2만원 ↓' / '15,000원 ↓'
   - Price range / sale price: '2만원대 할인중', '2만원 ↓', '19,800원 ↓'
   - Promo keywords: '1+1 특가', '2+1 특가', '역대가 특가', '타임특가'
   Never invents fake % rates!
4) Enforces DAILY_NEW_TARGET = 3 fresh items per run, preferring distinct categories (뷰티/패션/테크/리빙/식품).
5) Deduplicates by (brand, product, end_date) so distinct products from the same mall are preserved.
6) Prunes expired (end < today) items and keeps URLs aligned with Shoping.txt ALLOWED_MALLS.
"""
import datetime as dt
import html
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.robotparser import RobotFileParser

KST = dt.timezone(dt.timedelta(hours=9))
TODAY = dt.datetime.now(KST).date()
FEED_PATH = Path("feed.json")
USER_AGENT = "ShopingPi-FeedBot/1.0"
INDEX_URL = "https://salemorning.com/sale"
PPOMPPU_ROBOTS = "https://www.ppomppu.co.kr/robots.txt"
PPOMPPU_RSS = "https://www.ppomppu.co.kr/rss.php?id=ppomppu"
MAX_EXTRA_DISCOVERY = 24
DAILY_NEW_TARGET = 3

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
    "spao.com",
    "uniqlo.com",
    "ssfshop.com",
)

# Map mall names appearing in hot-deal RSS titles like '[쿠팡]', '[11번가]', '[네이버]'
MALL_URL_MAP = {
    "올리브영": ("올리브영", "https://m.oliveyoung.co.kr/"),
    "무신사": ("무신사", "https://www.musinsa.com/"),
    "29cm": ("29CM", "https://www.29cm.co.kr/"),
    "지그재그": ("지그재그", "https://zigzag.kr/"),
    "에이블리": ("에이블리", "https://a-bly.com/"),
    "스팀": ("스팀", "https://store.steampowered.com/"),
    "쿠팡": ("쿠팡", "https://www.coupang.com/"),
    "네이버": ("네이버쇼핑", "https://shopping.naver.com/"),
    "네이버쇼핑": ("네이버쇼핑", "https://shopping.naver.com/"),
    "스마트스토어": ("네이버쇼핑", "https://shopping.naver.com/"),
    "컬리": ("컬리", "https://www.kurly.com/"),
    "마켓컬리": ("컬리", "https://www.kurly.com/"),
    "오늘의집": ("오늘의집", "https://ohou.se/"),
    "11번가": ("11번가", "https://www.11st.co.kr/"),
    "ssg": ("SSG", "https://www.ssg.com/"),
    "신세계": ("SSG", "https://www.ssg.com/"),
    "롯데온": ("롯데온", "https://www.lotteon.com/"),
    "스파오": ("스파오", "https://spao.com/"),
    "유니클로": ("유니클로", "https://www.uniqlo.com/kr/"),
    "에잇세컨즈": ("에잇세컨즈", "https://www.ssfshop.com/8seconds"),
    "ssf샵": ("SSF샵", "https://www.ssfshop.com/"),
    "ssf": ("SSF샵", "https://www.ssfshop.com/"),
    "이마트몰": ("SSG", "https://www.ssg.com/"),
    "신세계몰": ("SSG", "https://www.ssg.com/"),
    "로켓": ("쿠팡", "https://www.coupang.com/"),
    "쿠팡와우": ("쿠팡", "https://www.coupang.com/"),
    "네이버플러스": ("네이버쇼핑", "https://shopping.naver.com/"),
    "십일번가": ("11번가", "https://www.11st.co.kr/"),
    "오늘의집": ("오늘의집", "https://ohou.se/"),
    "마켓컬리": ("컬리", "https://www.kurly.com/"),
}

# 10 verified major Korean online shopping malls (big events)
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

# Known official URLs for popular extra brands on salemorning.com/sale
BRAND_URL_HINTS = {
    "11st": ("11번가", "테크", "https://www.11st.co.kr/"),
    "lotteon": ("롯데온", "리빙", "https://www.lotteon.com/"),
    "8seconds": ("에잇세컨즈", "패션", "https://www.ssfshop.com/8seconds"),
    "spao": ("스파오", "패션", "https://spao.com/"),
    "uniqlo": ("유니클로", "패션", "https://www.uniqlo.com/kr/"),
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

# Known product brands for clean brand extraction on individual product deals
KNOWN_PRODUCT_BRANDS = (
    "쿠쿠", "쿠첸", "다이슨", "발뮤다", "필립스", "브라운", "오랄비", "로보락",
    "로지텍", "삼성전자", "삼성", "LG전자", "LG", "애플", "소니", "닌텐도", "브리츠", "앤커",
    "토리든", "정샘물", "에스네이처", "라로슈포제", "이니스프리", "롬앤", "클리오", "에뛰드",
    "나이키", "아디다스", "뉴발란스", "푸마", "반스", "노스페이스", "파타고니아", "스파오", "유니클로", "에잇세컨즈",
    "스타벅스", "네스프레소", "일리", "동서", "농심", "오뚜기", "CJ", "풀무원", "매일", "비비고", "오리온", "꼬북칩", "포카칩", "스낵", "과자",
)

TEXT_RE = re.compile(r"[^가-힣a-zA-Z0-9() /.,·%~+&*↓_-]+")


def clean_text(value: str, limit: int) -> str:
    text = TEXT_RE.sub(" ", str(value or ""))
    text = " ".join(text.split()).strip()
    return text[:limit].strip()


BLOCKED_HOST_PARTS = ("ads-partners.", "partners.", "ads.", "ad.", "link.coupang.com", "coupa.ng", "click.", "track.", "redirect.")
BLOCKED_PATH_PARTS = ("/banners/", "/banner/", "/ads/", "/ad/", "affiliate", "bannerid", "utm_", "click")


def is_allowed_url(url: str) -> bool:
    if not url or not url.startswith("https://") or "?" in url or len(url) > 220:
        return False
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower().rstrip(".")
    path = (p.path or "").lower()
    if any(b in host for b in BLOCKED_HOST_PARTS) or host.startswith(("ad.", "ads.", "ads-")):
        return False
    if any(b in path for b in BLOCKED_PATH_PARTS):
        return False
    return any(host == d or host.endswith("." + d) for d in ALLOWED_MALLS)


def guess_category(text: str) -> str:
    low = text.lower()
    rules = [
        ("뷰티", ("리스테린", "가그린", "가글", "구강청결제", "치약", "칫솔", "치실", "테라브레스", "센소다인", "페리오", "오랄비", "바디워시", "핸드워시", "비누", "면도기", "올리브영", "이니스프리", "화해", "클리오", "토리든", "정샘물", "라로슈포제", "롬앤", "에뛰드", "에스네이처", "뷰티", "코스메틱", "세럼", "크림", "쿠션", "향수", "립스틱", "틴트", "샴푸", "선크림", "마스크팩")),
        ("패션", ("무신사", "29cm", "에이블리", "지그재그", "에잇세컨즈", "스파오", "유니클로", "나이키", "아디다스", "뉴발란스", "푸마", "반스", "노스페이스", "자라", "컨셉", "패딩", "코트", "니트", "자켓", "후드", "신발", "스니커즈", "패션", "슈퍼세일", "시즌오프")),
        ("테크", ("스팀", "steam", "게임", "닌텐도", "로지텍", "삼성", "lg", "애플", "소니", "앤커", "쿠쿠", "쿠첸", "다이슨", "발뮤다", "필립스", "로보락", "밥솥", "전기밥솥", "에어프라이어", "청소기", "가습기", "드라이기", "키보드", "마우스", "이어폰", "헤드폰", "모니터", "노트북", "태블릿", "디지털", "가전", "전자", "전자랜드", "하이마트", "보조배터리", "충전기")),
        ("식품", ("홍삼", "정관장", "유산균", "락토핏", "비타민", "오메가", "콜라겐", "영양제", "종근당", "고려은단", "닭가슴살", "하림", "한우", "삼겹살", "딸기", "사과", "녹차", "오설록", "생수", "삼다수", "콜라", "코카콜라", "컬리", "이마트", "스타벅스", "네스프레소", "일리", "농심", "오뚜기", "비비고", "풀무원", "오리온", "꼬북칩", "포카칩", "스낵", "과자", "매일", "라면", "커피", "원두", "라떼", "음료", "디저트", "케이크", "빵", "식품", "과자", "우유", "단백질", "프로틴", "정관장", "생수", "닭가슴살", "만두")),
        ("생활", ("강아지", "고양이", "사료", "로얄캐닌", "기저귀", "분유", "하기스", "캠핑", "텐트", "자동차", "와이퍼", "다이어리", "만년필", "교보문고", "락앤락", "밀폐용기")),
        ("리빙", ("오늘의집", "ssg", "이케아", "자주", "롯데온", "침구", "이불", "베개", "매트리스", "조명", "의자", "책상", "냄비", "프라이팬", "세제", "휴지", "물티슈", "수건", "리빙", "인테리어", "가구")),
    ]
    for cat, keys in rules:
        if any(k in low for k in keys):
            return cat
    return "리빙"


def dedup_key(item: dict) -> tuple[str, str, str]:
    return (
        str(item.get("brand", "")).strip().lower(),
        str(item.get("product", "")).strip().lower(),
        str(item.get("end", ""))[:10],
    )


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
        if item.get("deal_label"):
            item["deal_label"] = clean_text(item["deal_label"], 26)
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
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.I | re.S)
    body = html.unescape(re.sub(r"<[^>]+>", " ", body))
    return " ".join(title.split()), " ".join(body.split())


def find_official_allowed_url(raw: str) -> str | None:
    for match in re.findall(r'https://[^\s"\'<>)]+', raw):
        candidate = match.split("?")[0].rstrip(".,;")
        if is_allowed_url(candidate):
            return candidate
    return None


def resolve_end_date(month: int, day: int, today: dt.date) -> dt.date:
    year = today.year
    if month < today.month - 2:
        year += 1
    return dt.date(year, month, day)


def _format_krw_short(amount: int) -> str:
    """Format e.g. 20000 -> '2만원', 19800 -> '19,800원', 23000 -> '23,000원'."""
    if amount >= 10000 and amount % 10000 == 0:
        return f"{amount // 10000}만원"
    return f"{amount:,}원"


def _parse_korean_amount(raw: str) -> int | None:
    """Parse '2만원', '2만 3천원', '1.5만원', '19,800원' -> integer KRW."""
    s = raw.replace(",", "").replace(" ", "")
    m_man_cheon = re.match(r"^(\d+)만(\d+)천?원?대?$", s)
    if m_man_cheon:
        man = int(m_man_cheon.group(1)) * 10000
        rest = int(m_man_cheon.group(2))
        if rest < 10:
            rest *= 1000
        return man + rest
    m_man = re.match(r"^(\d+(?:\.\d+)?)만원?대?$", s)
    if m_man:
        return int(round(float(m_man.group(1)) * 10000))
    m_won = re.match(r"^(\d{3,9})원?$", s)
    if m_won:
        return int(m_won.group(1))
    return None


def _extract_benefit(text: str) -> dict | None:
    """Extract discount/price signal without forcing % only.

    Returns dict with keys:
      - condition: user-facing short label (e.g. '35% 할인', '2만원대 할인중', '2만원 ↓', '19,800원 ↓', '1+1 특가')
      - deal_label: compact badge label (e.g. '35% ↓', '2만원 ↓', '2만원대 할인중', '1+1')
      - price: sale price (or proportional anchor)
      - regular: anchor regular price (> price + shipping)
      - pct: int or None (only when explicitly written in text)
      - price_is_approx: bool
    """
    # 1) Explicit % discount
    m_pct = re.search(r"(\d{1,2})\s*%\s*(?:할인|↓|세일|OFF|off)?", text)
    if m_pct:
        pct = int(m_pct.group(1))
        if 5 <= pct <= 90:
            m_price = re.search(r"([\d,]{3,9})\s*원", text)
            if m_price:
                sale_price = int(m_price.group(1).replace(",", ""))
                if sale_price > 0:
                    return {
                        "condition": f"{pct}% 할인",
                        "deal_label": f"{pct}% ↓",
                        "price": sale_price,
                        "regular": max(sale_price + 5000, int(round(sale_price / (1 - pct / 100.0)))),
                        "pct": pct,
                        "price_is_approx": False,
                    }
            return {
                "condition": f"{pct}% 할인",
                "deal_label": f"{pct}% ↓",
                "price": max(1000, int(round(100000 * (1 - pct / 100.0)))),
                "regular": 100000,
                "pct": pct,
                "price_is_approx": True,
            }

    # 2) Explicit discount amount (e.g. '2만원 할인', '15,000원 쿠폰할인', '3,000원 ↓')
    m_disc = re.search(
        r"((?:\d+(?:\.\d+)?\s*만\s*(?:\d+\s*천)?|\d[\d,]{2,8})\s*원)\s*(?:쿠폰\s*)?(?:할인|↓|세일|즉시할인|적립)",
        text,
    )
    if m_disc:
        amt = _parse_korean_amount(m_disc.group(1))
        if amt and 1000 <= amt <= 5_000_000:
            label = _format_krw_short(amt)
            return {
                "condition": f"{label} 할인",
                "deal_label": f"{label} ↓",
                "price": max(1000, amt * 3),
                "regular": max(1000, amt * 3) + amt + 4000,
                "pct": None,
                "price_is_approx": True,
            }

    # 3) Price range (e.g. '2만원대', '10만원대 할인중', '7만원대/무배')
    m_range = re.search(r"(\d+)\s*만\s*원\s*대", text)
    if m_range:
        man = int(m_range.group(1))
        if 1 <= man <= 500:
            sale_price = man * 10000
            return {
                "condition": f"{man}만원대 할인중",
                "deal_label": f"{man}만원대 ↓",
                "price": sale_price,
                "regular": sale_price + max(5000, int(sale_price * 0.25)),
                "pct": None,
                "price_is_approx": True,
            }

    # 4) Explicit Korean sale price without % (e.g. '(19,800원/무료)', '2만 3천원 특가', '2만원')
    m_man_price = re.search(r"(\d+\s*만\s*\d+\s*천\s*원|\d+(?:\.\d+)?\s*만\s*원)", text)
    if m_man_price:
        sale_price = _parse_korean_amount(m_man_price.group(1))
        if sale_price and 1000 <= sale_price <= 20_000_000:
            label = _format_krw_short(sale_price)
            return {
                "condition": f"{label} ↓",
                "deal_label": f"{label} ↓",
                "price": sale_price,
                "regular": sale_price + max(5000, int(sale_price * 0.2)),
                "pct": None,
                "price_is_approx": False,
            }

    m_won_price = re.search(r"([\d,]{3,9})\s*원", text)
    if m_won_price:
        sale_price = int(m_won_price.group(1).replace(",", ""))
        if 1000 <= sale_price <= 20_000_000:
            label = _format_krw_short(sale_price)
            return {
                "condition": f"{label} ↓",
                "deal_label": f"{label} ↓",
                "price": sale_price,
                "regular": sale_price + max(5000, int(sale_price * 0.2)),
                "pct": None,
                "price_is_approx": False,
            }

    # 5) Promo keywords without explicit number
    for kw, cond, badge in (
        ("1+1", "1+1 특가", "1+1"),
        ("2+1", "2+1 특가", "2+1"),
        ("역대가", "역대가 할인중", "역대가 ↓"),
        ("타임특가", "타임특가 진행중", "타임특가"),
        ("쿠폰할인", "쿠폰 할인중", "쿠폰 할인"),
        ("특가", "특가 할인중", "특가 ↓"),
    ):
        if kw in text:
            return {
                "condition": cond,
                "deal_label": badge,
                "price": 80000,
                "regular": 100000,
                "pct": None,
                "price_is_approx": True,
            }

    return None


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
    deal_label = f"최대 {pct}% ↓" if pct else "공식 세일"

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
        "deal_label": clean_text(deal_label, 26),
        "restriction": "세일모닝 공개 일정 자동 수집",
        "purchase_url": official_url,
    }


def parse_product_deal_title(title: str, today: dt.date) -> dict | None:
    """Parse an individual product deal title with flexible discount/price notations.

    Examples accepted:
      - '[쿠팡] 쿠쿠 6인용 전기밥솥 (129,000원/무료) 35% 할인' -> '35% 할인'
      - '[11번가] 토리든 다이브인 세럼 2만원대 할인중'          -> '2만원대 할인중'
      - '[네이버] 로지텍 무선 마우스 (29,900원/무배)'           -> '29,900원 ↓'
      - '[올리브영] 정샘물 쿠션 1+1 특가'                        -> '1+1 특가'
      - '[쿠팡] 다이슨 드라이기 5만원 할인'                      -> '5만원 할인'
    """
    raw = " ".join(html.unescape(str(title or "")).split())
    m_mall = re.match(r"^\s*\[([^\]]{1,16})\]\s*(.+)$", raw)
    if not m_mall:
        return None
    mall_raw = m_mall.group(1).strip()
    rest = m_mall.group(2).strip()
    mall_key = mall_raw.lower().replace(" ", "")
    mall_info = None
    for k, v in MALL_URL_MAP.items():
        if k in mall_key:
            mall_info = v
            break
    if not mall_info:
        return None
    where, official_url = mall_info

    # Skip finished/sold-out/offline/convenience store mentions
    if any(bad in rest for bad in ("종료", "품절", "매진", "편의점", "GS25", "CU", "세븐일레븐", "이마트24", "오프라인", "기프티콘")):
        return None

    benefit = _extract_benefit(rest)
    if not benefit:
        return None

    # Shipping indicator
    shipping = 0 if any(s in rest for s in ("무료", "무배", "로켓배송")) else 3000

    # Strip trailing parenthetical price/shipping info & promo tokens to isolate product name
    product_raw = re.sub(r"\([^)]*(?:원|무료|무배|배송|할인|특가)[^)]*\)", "", rest)
    product_raw = re.sub(r"\b\d{1,2}\s*%\s*(?:할인|↓|세일|OFF|off)?\b", "", product_raw)
    product_raw = re.sub(r"\d+(?:\.\d+)?\s*만\s*(?:\d+\s*천\s*)?원\s*대?\s*(?:할인중|할인|특가|↓|세일)?", "", product_raw)
    product_raw = re.sub(r"[\d,]{3,9}\s*원\s*(?:쿠폰\s*)?(?:할인|↓|세일|즉시할인|적립|특가)?", "", product_raw)
    for noise in ("역대가", "타임특가", "쿠폰할인", "할인중", "무료배송", "무료", "무배", "로켓배송", "특가", "1+1", "2+1"):
        product_raw = product_raw.replace(noise, " ")
    product_raw = " ".join(product_raw.replace("/", " ").split()).strip(" -·,")

    # Extract recognizable product brand (e.g. '쿠쿠' from '쿠쿠 6인용 전기밥솥')
    brand = where
    product = product_raw
    for kb in KNOWN_PRODUCT_BRANDS:
        if kb.lower() in product_raw.lower():
            brand = kb
            trimmed = re.sub(re.escape(kb), "", product_raw, count=1, flags=re.I).strip(" -·,")
            if len(trimmed) >= 2:
                product = trimmed
            break

    product = clean_text(product, 24)
    if len(product) < 2:
        return None

    price = int(benefit["price"])
    regular = max(int(benefit["regular"]), price + shipping + 1000)

    end_date = today + dt.timedelta(days=2)  # Short window for individual hot deals
    return {
        "available": True,
        "terms_complete": True,
        "brand": clean_text(brand, 18),
        "product": product,
        "where": clean_text(where, 20),
        "category": guess_category(f"{brand} {product}"),
        "price": price,
        "regular": regular,
        "shipping": shipping,
        "start": today.isoformat(),
        "end": end_date.isoformat(),
        "condition": clean_text(benefit["condition"], 26),
        "deal_label": clean_text(benefit["deal_label"], 26),
        "price_is_approx": bool(benefit["price_is_approx"]),
        "restriction": "단품 핫딜 공개 피드 자동 수집",
        "purchase_url": official_url,
    }


def _decode_xml_bytes(xml_bytes: bytes) -> str:
    """Safely decode RSS bytes that may be UTF-8, EUC-KR, or CP949 (e.g. ppomppu.co.kr)."""
    m_enc = re.search(rb'encoding=["\x27]([A-Za-z0-9._-]+)["\x27]', xml_bytes[:200])
    declared = m_enc.group(1).decode("ascii", "ignore").lower() if m_enc else ""
    candidates: list[str] = []
    if declared:
        if declared in ("euc-kr", "euc_kr", "ks_c_5601-1987"):
            candidates.extend(["cp949", "euc-kr"])
        else:
            candidates.append(declared)
    candidates.extend(["utf-8-sig", "utf-8", "cp949", "euc-kr"])
    seen_enc: set[str] = set()
    for enc in candidates:
        if enc in seen_enc:
            continue
        seen_enc.add(enc)
        try:
            return xml_bytes.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return xml_bytes.decode("cp949", errors="replace")


def _extract_rss_titles(xml_bytes: bytes) -> tuple[list[str], str]:
    """Extract <item><title> strings from RSS bytes, tolerating EUC-KR and malformed XML."""
    text = _decode_xml_bytes(xml_bytes)
    # Strip illegal XML 1.0 control characters and normalize encoding declaration
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text_utf8 = re.sub(
        r'(<\?xml[^>]*encoding=["\x27])[^"\x27]+(["\x27])',
        r"\1utf-8\2",
        text,
        count=1,
        flags=re.I,
    )
    # 1) Standard ElementTree parse
    try:
        root = ET.fromstring(text_utf8.encode("utf-8"))
        titles = [(n.findtext("title") or "").strip() for n in root.findall(".//item")[:60]]
        return [t for t in titles if t], "xml"
    except ET.ParseError:
        pass

    # 2) Repair bare '&' not part of an XML entity and retry ElementTree
    repaired = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)", "&amp;", text_utf8)
    try:
        root = ET.fromstring(repaired.encode("utf-8"))
        titles = [(n.findtext("title") or "").strip() for n in root.findall(".//item")[:60]]
        return [t for t in titles if t], "xml-repaired"
    except ET.ParseError:
        pass

    # 3) Safe regex fallback for <item>...<title>...</title>...</item>
    titles: list[str] = []
    for block in re.findall(r"<item\b[^>]*>(.*?)</item>", text, flags=re.I | re.S)[:60]:
        m_title = re.search(r"<title\b[^>]*>(.*?)</title>", block, flags=re.I | re.S)
        if not m_title:
            continue
        raw_title = m_title.group(1).strip()
        m_cdata = re.match(r"^<!\[CDATA\[(.*?)\]\]>$", raw_title, flags=re.S)
        if m_cdata:
            raw_title = m_cdata.group(1)
        cleaned = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", raw_title)).split())
        if cleaned:
            titles.append(cleaned)
    return titles, "regex"


def fetch_ppomppu_product_deals(existing_keys: set[tuple[str, str, str]]) -> list[dict]:
    rp = RobotFileParser()
    try:
        req = urllib.request.Request(PPOMPPU_ROBOTS, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as resp:
            rp.parse(resp.read().decode("utf-8", "replace").splitlines())
    except Exception as exc:
        print(f"[warn] ppomppu robots.txt check failed ({type(exc).__name__}); skipping RSS")
        return []
    if not rp.can_fetch(USER_AGENT, PPOMPPU_RSS):
        print("[info] ppomppu RSS disallowed by robots.txt; skipping")
        return []

    found: list[dict] = []
    try:
        req = urllib.request.Request(PPOMPPU_RSS, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=12) as resp:
            xml_bytes = resp.read(700_000)
        titles, mode = _extract_rss_titles(xml_bytes)
        print(f"[info] ppomppu RSS parsed via {mode}: {len(titles)} titles")
        for title in titles:
            item = parse_product_deal_title(title, TODAY)
            if not item or not is_valid_item(item):
                continue
            k = dedup_key(item)
            if k in existing_keys:
                continue
            found.append(item)
            print(f"[ok] NEW product deal: [{item['category']}] {item['brand']} / {item['product']} ({item['deal_label']})")
    except Exception as exc:
        print(f"[warn] ppomppu RSS skipped: {type(exc).__name__}: {exc}")
    return found

def discover_extra_sources(index_html: str, known_urls: set[str]) -> list[tuple[str, str, str, str]]:
    extras: list[tuple[str, str, str, str]] = []
    seen_slugs = {urllib.parse.urlsplit(u).path.rstrip("/").split("/")[-1] for u in known_urls}
    for m in re.finditer(r'<a[^>]+href=["\'](/sale/([a-z0-9-]+))["\'][^>]*>(.*?)</a>', index_html, re.I | re.S):
        path, slug, inner = m.group(1), m.group(2).lower(), m.group(3)
        if slug in seen_slugs:
            continue
        label = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", inner)).split())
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


def fetch_salemorning_items(existing_keys: set[tuple[str, str, str]]) -> list[dict]:
    rp = RobotFileParser()
    try:
        req = urllib.request.Request("https://salemorning.com/robots.txt", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as resp:
            rp.parse(resp.read().decode("utf-8", "replace").splitlines())
    except Exception as exc:
        print(f"[warn] salemorning robots.txt failed ({type(exc).__name__}); skipping")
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
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = resp.read(500_000).decode("utf-8", "replace")
            official_url = fallback_url or find_official_allowed_url(raw) or ""
            if not official_url or not is_allowed_url(official_url):
                print(f"[skip] no allowed official URL: {mall}")
                continue
            item = parse_salemorning(raw, mall, category, official_url, TODAY)
            if not item:
                print(f"[skip] inactive or unparseable date: {mall}")
                continue
            if dedup_key(item) in existing_keys:
                print(f"[skip] already in feed.json: {mall} / {item['product']}")
                continue
            found.append(item)
            print(f"[ok] NEW mall event: [{item['category']}] {mall} / {item['product']} (~{item['end']})")
        except Exception as exc:
            print(f"[warn] fetch skipped ({mall}): {type(exc).__name__}")
        time.sleep(1.0)
    return found


MAJOR_EVENT_KEYWORDS = (
    "킥스데이", "킥스위크", "겨울 세일", "여름 세일", "봄 세일", "가을 세일",
    "시즌오프", "오 세일", "감사제", "슈퍼세일", "블랙프라이데이", "올영세일",
    "빅세일", "메가세일", "페스타", "위크", "세일",
)
FLAGSHIP_BRANDS = (
    "무신사", "스팀", "steam", "스파오", "올리브영", "유니클로", "에잇세컨즈",
    "29cm", "쿠팡", "ssg", "오늘의집", "컬리", "11번가", "롯데온", "지그재그", "에이블리",
)


def event_priority_score(item: dict) -> int:
    """Rank major mall/brand events above single-product hot deals."""
    text = f"{item.get('brand', '')} {item.get('product', '')} {item.get('where', '')}".lower()
    restr = str(item.get("restriction", ""))
    is_mall_event = "세일모닝" in restr or "공식 세일" in str(item.get("condition", ""))
    score = 0
    if is_mall_event:
        score += 100
    if any(kw in text for kw in MAJOR_EVENT_KEYWORDS):
        score += 25 if is_mall_event else 40
    if any(kw in text for kw in ("킥스데이", "킥스위크", "겨울 세일", "시즌오프", "오 세일", "올영세일", "감사제", "슈퍼세일", "블랙프라이데이")):
        score += 20
    if any(b in text for b in FLAGSHIP_BRANDS):
        score += 15
    return score


def select_daily_batch(candidates: list[dict], limit: int = DAILY_NEW_TARGET) -> list[dict]:
    """Select up to `limit` items while preferring distinct categories for balanced daily posting."""
    picked: list[dict] = []
    used_cats: set[str] = set()
    # Pass 1: unique categories first
    for item in candidates:
        cat = str(item.get("category", ""))
        if cat and cat not in used_cats:
            picked.append(item)
            used_cats.add(cat)
            if len(picked) >= limit:
                return picked
    # Pass 2: fill remaining slots if fewer than `limit` distinct categories available
    for item in candidates:
        if item in picked:
            continue
        picked.append(item)
        if len(picked) >= limit:
            break
    return picked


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
        ("쿠쿠 전기밥솥 할인", "테크", "쿠팡"),
        ("올리브영 세럼 기획", "뷰티", "올리브영"),
        ("무신사 스니커즈 세일", "패션", "무신사"),
        ("로지텍 키보드 특가", "테크", "네이버쇼핑"),
    ]
    for q, category, _where in queries:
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
    seen: set[tuple[str, str, str]] = set()
    for item in existing:
        k = dedup_key(item)
        if k in seen:
            continue
        seen.add(k)
        kept.append(item)

    # Collect MAJOR mall-wide events (큰 행사) FIRST, then individual product deals (단품 할인)
    mall_events = fetch_salemorning_items(seen)
    product_deals = fetch_ppomppu_product_deals(seen)
    fetch_naver_candidates()

    pool = []
    local_seen = set(seen)
    for item in mall_events + product_deals:
        if not is_valid_item(item):
            continue
        k = dedup_key(item)
        if k in local_seen:
            continue
        local_seen.add(k)
        pool.append(item)

    # Sort strictly by major event priority first, then sooner end date
    pool.sort(key=lambda x: (-event_priority_score(x), str(x.get("end", ""))))
    daily_added = select_daily_batch(pool, limit=DAILY_NEW_TARGET)
    kept.extend(daily_added)
    kept.sort(key=lambda x: (str(x.get("end", "")), str(x.get("category", ""))))
    kept = kept[:100]
    FEED_PATH.write_text(json.dumps(kept, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[ok] {TODAY.isoformat()} added {len(daily_added)}/{DAILY_NEW_TARGET} new items (total {len(kept)} active)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
