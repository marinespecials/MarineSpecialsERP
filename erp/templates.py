"""Learning where each supplier prints things.

Every supplier puts the invoice number and the date in the same place on every
invoice. When you correct one of them (by typing or by clicking on the page),
we remember *where* on the page the right value was, keyed by the supplier's
ΑΦΜ. Next time that supplier's invoice is read, we look at that spot first.

templates = {"047686555": {"invoice": {"x": .62, "y": .14, "prefix": "ΤΔΑ"},
                           "date":    {"x": .80, "y": .14}}}
Positions are fractions of the (upright) page, so scan resolution doesn't matter.
"""
import re

from .parser import normalize, parse_date

FIELDS = ("invoice", "date")
MAX_DIST = 0.06          # how far (fraction of the page) a value may move between invoices


def _key(s):
    return re.sub(r"[\s|:;,]", "", normalize(s or ""))


def _center(w):
    return (w["x0"] + w["x1"]) / 2, (w["y0"] + w["y1"]) / 2


def _word_date(w):
    return parse_date(normalize(w["text"]))


def locate(words, field, value):
    """The word on the page that holds `value` for `field`, plus a prefix the user adds
    (e.g. page says '47', file name says 'ΤΔΑ47'). Returns (word, prefix) or (None, "")."""
    if not value or not words:
        return None, ""
    if field == "date":
        for w in words:
            if _word_date(w) == value:
                return w, ""
        return None, ""
    want = _key(value)
    best = None
    for w in words:
        t = _key(w["text"])
        if not t or not re.search(r"\d", t):
            continue
        if t == want:
            return w, ""
        if want.endswith(t) and len(t) >= 1 and (best is None or len(t) > len(_key(best["text"]))):
            best = w
    if best is not None:
        t = _key(best["text"])
        return best, value[:len(value) - len(t)] if _key(value).endswith(t) else ""
    return None, ""


def learn(templates, vat, field, words, value):
    """Remember where `value` is printed for this supplier. Returns True if something was learned."""
    if not vat or field not in FIELDS or not value:
        return False
    w, prefix = locate(words, field, value)
    if w is None:
        return False
    x, y = _center(w)
    entry = {"x": round(x, 4), "y": round(y, 4)}
    if field == "invoice" and prefix:
        entry["prefix"] = prefix
    if templates.setdefault(vat, {}).get(field) == entry:
        return False
    templates[vat][field] = entry
    return True


def read_at(words, field, spot):
    """Value of `field` from the word nearest to a learned spot (or None)."""
    best = None
    for w in words:
        x, y = _center(w)
        d = ((x - spot["x"]) ** 2 + (y - spot["y"]) ** 2) ** 0.5
        if d > MAX_DIST or (best and d >= best[0]):
            continue
        if field == "date":
            iso = _word_date(w)
            if iso:
                best = (d, iso)
        else:
            t = w["text"].strip(" |:;,.")
            if re.search(r"\d", t) and not parse_date(normalize(t)):
                best = (d, spot.get("prefix", "") + t)
    return best[1] if best else None


def apply(info, templates):
    """Override fields of a page with what the supplier's learned spots say."""
    spots = templates.get(info.get("vat") or "", {})
    words = info.get("words") or []
    used = []
    for field in FIELDS:
        if field in spots and words:
            v = read_at(words, field, spots[field])
            if v:
                info[field] = v
                used.append(field)
    info["learned"] = used
    return info
