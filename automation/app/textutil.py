"""Parsing helpers shared by the platform scrapers."""
import html as _html
import re
from typing import Optional, Tuple

_NUM = r"(\d+(?:\.\d+)?)"


def html_to_text(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>|</h\d>", "\n", s)
    s = re.sub(r"(?i)<li[^>]*>", "\n- ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = _html.unescape(s)
    s = re.sub(r"[ \t\xa0]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()


def parse_exp_range(text: str) -> Tuple[Optional[float], Optional[float]]:
    """'2-5 Yrs' -> (2, 5); '3+ years' -> (3, None); '4 - 6 years' -> (4, 6)."""
    if not text:
        return None, None
    t = text.lower().replace("to", "-")
    m = re.search(_NUM + r"\s*-\s*" + _NUM + r"\s*(?:yrs?|years?)?", t)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = re.search(_NUM + r"\s*\+?\s*(?:yrs?|years?)", t)
    if m:
        return float(m.group(1)), None
    return None, None


def _to_lpa(value: float, unit: str) -> float:
    unit = (unit or "").lower()
    if unit.startswith(("cr",)):
        return value * 100
    if unit.startswith(("l", "lac", "lakh", "lpa")):
        return value
    if unit.startswith("k"):
        return value * 1000 / 1e5
    if value >= 10000:          # absolute rupees per year
        return value / 1e5
    return value                # bare small number on Indian portals is almost always LPA


def parse_salary_lpa(text: str) -> Tuple[Optional[float], Optional[float]]:
    """'12-18 Lacs PA' -> (12, 18); '₹2L - ₹20L / yr' -> (2, 20);
    '18,00,000 - 24,00,000 P.A.' -> (18, 24); 'Not disclosed' -> (None, None).
    Monthly figures are annualized; non-INR currencies are ignored."""
    if not text:
        return None, None
    t = text.lower().replace(",", "").replace("₹", " ").replace("inr", " ").replace("rs.", " ")
    if any(w in t for w in ("not disclosed", "competitive", "best in")):
        return None, None
    if "$" in t or "usd" in t or "€" in t or "£" in t:
        return None, None
    monthly = bool(re.search(r"(/\s*m(on)?th|(per|a) month|p\.?m\.?\b|monthly)", t))
    unit_re = r"\s*(cr(?:ore)?s?|l(?:acs?|akhs?|pa)?|k)?\b"
    nums = re.findall(_NUM + unit_re, t)
    vals = []
    for num, unit in nums:
        v = float(num)
        if v == 0 and not unit:
            vals.append(0.0)
            continue
        vals.append(_to_lpa(v, unit))
    vals = [v for v in vals if v < 500]      # drop junk like years/ids
    if not vals or max(vals[:2]) <= 0:       # "0 - 0" = not disclosed
        return None, None
    if monthly:
        vals = [v * 12 for v in vals]
    if len(vals) == 1:
        return vals[0], vals[0]
    return min(vals[:2]), max(vals[:2])


def rupees_to_lpa(v) -> Optional[float]:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    return round(v / 1e5, 2) if v >= 10000 else v


_EXP_IN_TEXT = re.compile(
    r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*(\d{1,2}))?\s*\+?\s*(?:years?|yrs?)\b(?:\s+of)?"
    r"(?:\s+[\w/&.-]+){0,5}?\s+(?:experience|exp)\b", re.I)


def infer_exp_from_text(text: str) -> Tuple[Optional[float], Optional[float]]:
    """'3-5 years of hands-on DevOps experience' -> (3, 5). Used when a listing
    has no structured experience field (LinkedIn, Indeed)."""
    m = _EXP_IN_TEXT.search(text or "")
    if not m:
        return None, None
    lo = float(m.group(1))
    hi = float(m.group(2)) if m.group(2) else None
    if lo > 30 or (hi is not None and hi < lo):
        return None, None
    return lo, hi
