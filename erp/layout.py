"""Read invoices by *position*, not just by text order.

Greek invoices often print a header row (ΣΕΙΡΑ | ΑΡΙΘΜΟΣ | ΗΜΕΡΟΜΗΝΙΑ) with the
values in the row underneath. Reading the page as plain text loses that link,
so here every word keeps its box and we look *below* each header for its value.

A "word" is a dict: {"text", "x0", "y0", "x1", "y1"} in pixels/points, y downwards.
"""
import re

from .parser import normalize, DATE_RE, ISO_DATE_RE, COMPANY_SKIP_RE, parse_date

# header word (accent-free, upper case)  ->  field
LABELS = [
    (re.compile(r"^(ΣΕΙΡΑ|SERIES)$"), "series"),
    (re.compile(r"^(ΑΡΙΘΜΟΣ|ΑΡΙΘΜ\.?|ΑΡ\.?|NO\.?|NUMBER|Α/Α|ΑΡ\.?ΠΑΡ\.?|ΑΡΙΘΜΟΣ:)$"), "number"),
    (re.compile(r"^(ΗΜΕΡΟΜΗΝΙΑ|ΗΜΕΡΟΜΗΝΙΑ:|ΗΜ/ΝΙΑ|ΗΜΕΡ\.?|DATE|ΗΜ\.)$"), "date"),
]
LABEL_WORDS = re.compile(r"^(ΣΕΙΡΑ|ΑΡΙΘΜΟΣ|ΗΜΕΡΟΜΗΝΙΑ|ΕΙΔΟΣ|ΠΑΡΑΣΤΑΤΙΚΟΥ|ΩΡΑ|ΣΕΛΙΔΑ|SERIES|NUMBER|DATE)")
CUSTOMER_RE = re.compile(r"(ΠΕΛΑΤ|ΑΓΟΡΑΣΤ|ΠΑΡΑΛΗΠΤ|ΠΡΟΣ\b|ΚΥΡΙΟ|BILL\s*TO|SOLD\s*TO|CUSTOMER|SHIP\s*TO)")
# Α.Φ.Μ as printed, or as OCR misreads it ("A.®.M", "Α.Ο.Μ", "ΑΦΜ.")
VAT_LABEL_RE = re.compile(r"([ΑA]\W{0,2}[ΦO0®@ΘF]\W{0,2}[ΜM]|VAT|TAX\s*ID|Α\.?\s?Φ\.?\s?Μ)")


def _h(w):
    return w["y1"] - w["y0"]


def group_lines(words):
    """Words -> lines (top to bottom, words left to right)."""
    lines = []
    for w in sorted(words, key=lambda w: (w["y0"] + w["y1"]) / 2):
        cy = (w["y0"] + w["y1"]) / 2
        for line in lines:
            if abs(line["cy"] - cy) <= 0.55 * max(line["h"], _h(w)):
                line["words"].append(w)
                n = len(line["words"])
                line["cy"] += (cy - line["cy"]) / n
                line["h"] = max(line["h"], _h(w))
                break
        else:
            lines.append({"cy": cy, "h": _h(w), "words": [w]})
    for line in lines:
        line["words"].sort(key=lambda w: w["x0"])
    lines.sort(key=lambda l: l["cy"])
    return lines


def line_text(line):
    """Join words; big gaps become 3 spaces so columns stay apart."""
    out, prev = "", None
    for w in line["words"]:
        if prev is not None:
            gap = w["x0"] - prev["x1"]
            out += "   " if gap > 1.5 * line["h"] else " "
        out += w["text"]
        prev = w
    return out


def text_from_words(words):
    return "\n".join(line_text(l) for l in group_lines(words))


def _values_below(label, words, lines):
    """Text of the words directly under a header word (same column, next line or two)."""
    lx0, lx1, ly1, lh = label["x0"], label["x1"], label["y1"], _h(label)
    cx = (lx0 + lx1) / 2
    half = max((lx1 - lx0) / 2, 3 * lh) * 1.2
    below = [l for l in lines if l["cy"] > ly1 + 0.2 * lh and l["cy"] < ly1 + 6 * lh]
    for line in below:
        hit = [w for w in line["words"] if abs((w["x0"] + w["x1"]) / 2 - cx) <= half
               and not LABEL_WORDS.match(normalize(w["text"]))]
        hit = [w for w in hit if re.search(r"[0-9A-Za-zΑ-Ωα-ω]", w["text"])]
        if hit:
            return " ".join(w["text"] for w in hit).strip(" |:")
    return ""


def _value_to_the_right(label, lines):
    lh = _h(label)
    cy = (label["y0"] + label["y1"]) / 2
    for line in lines:
        if abs(line["cy"] - cy) > 0.55 * max(line["h"], lh):
            continue
        right = [w for w in line["words"] if w["x0"] >= label["x1"] - 1]
        if right:
            nxt = right[0]
            close = nxt["x0"] - label["x1"] < 2.5 * lh
            return close and not LABEL_WORDS.match(normalize(nxt["text"]).strip(" :|."))
    return False


def table_fields(words):
    """{"series", "number", "date"} found as header -> value-below pairs."""
    lines = group_lines(words)
    out = {}
    for w in words:
        n = normalize(w["text"]).strip(" :|.,;")
        for rx, field in LABELS:
            if field in out or not rx.match(n):
                continue
            if _value_to_the_right(w, lines):
                continue        # "Invoice No: 123" - an inline label, the text parser handles it
            val = _values_below(w, words, lines)
            if not val:
                continue
            if field == "date":
                iso = parse_date(normalize(val))
                if iso:
                    out["date"] = iso
            elif field == "number":
                m = re.search(r"[A-ZΑ-Ωa-zα-ω]{0,4}[-/ ]?\d[\w\-/]{0,15}", val)
                if m and not DATE_RE.fullmatch(m.group(0)) and not ISO_DATE_RE.fullmatch(m.group(0)):
                    out["number"] = m.group(0).replace(" ", "")
            elif field == "series":
                m = re.fullmatch(r"[\wΑ-Ωα-ω\-]{1,6}", val.split()[0]) if val.split() else None
                if m and not re.fullmatch(r"\d{5,}", m.group(0)):
                    out["series"] = m.group(0)
    return out


def invoice_from_table(tf):
    """'ΤΔΑ' + '47' -> 'ΤΔΑ47' (the way invoices are usually filed)."""
    num = tf.get("number", "")
    if not num:
        return ""
    series = tf.get("series", "")
    if series and not normalize(num).startswith(normalize(series)) and not series.isdigit():
        return f"{series}{num}"
    return num


def company_from_layout(words, page_height):
    """The company is usually the biggest text near the top of the page."""
    lines = [l for l in group_lines(words) if l["cy"] < page_height * 0.3]
    best = None
    for l in lines:
        t = line_text(l).split("   ")[0].strip()
        n = normalize(t)
        letters = sum(ch.isalpha() for ch in t)
        if letters < 4 or COMPANY_SKIP_RE.search(n) or DATE_RE.search(n) or re.search(r"\d{5,}", t):
            continue
        # mostly real letters, not OCR noise
        if letters < 0.6 * len(t.replace(" ", "")):
            continue
        if best is None or l["h"] > best[0] * 1.15:
            best = (l["h"], t)
    return _tidy_company(best[1]) if best else ""


def _tidy_company(t):
    """Drop short Latin OCR noise inside a Greek name: 'ΣΠΥΡΙΔΩΝ fF. ΚΑΤΣΙΡΟΥΜΠΑΣ' -> 'ΣΠΥΡΙΔΩΝ ΚΑΤΣΙΡΟΥΜΠΑΣ'."""
    words = t.split()
    greek = sum(1 for w in words if re.search(r"[Α-Ωα-ωά-ώ]", w))
    if greek >= max(1, len(words) // 2):
        words = [w for w in words if re.search(r"[Α-Ωα-ωά-ώ]", w) or len(w.strip(".")) > 3]
    return " ".join(words).strip(" .,-|")


def ordered_vats(text_norm, own_vats=()):
    """ΑΦΜ numbers on the page, issuer first: ones printed under a customer heading go last."""
    lines = text_norm.splitlines()
    found = []
    customer_zone = -99
    for i, line in enumerate(lines):
        if CUSTOMER_RE.search(line):
            customer_zone = i
        for m in re.finditer(r"(?<!\d)(\d{9})(?!\d)", line):
            vat = m.group(1)
            ctx = line[max(0, m.start() - 25):m.start()]
            prev = lines[i - 1] if i else ""
            after = line[m.end():m.end() + 12]
            if not (VAT_LABEL_RE.search(ctx) or VAT_LABEL_RE.search(prev[-30:]) or re.search(r"Δ\.?\s?Ο\.?\s?Υ|DOY", after)):
                continue
            if vat in own_vats or vat in [v for v, _ in found]:
                continue
            is_customer = 0 <= i - customer_zone <= 6 or bool(CUSTOMER_RE.search(line[:m.start()]))
            found.append((vat, is_customer))
    return [v for v, c in found if not c] + [v for v, c in found if c]


# ---------------------------------------------------------------- page geometry (fractions 0..1)
def rotate_point(x, y, deg):
    """Where a point lands when the page is turned `deg` degrees clockwise."""
    deg %= 360
    if deg == 90:
        return 1 - y, x
    if deg == 180:
        return 1 - x, 1 - y
    if deg == 270:
        return y, 1 - x
    return x, y


def rotate_box(w, deg):
    (ax, ay), (bx, by) = rotate_point(w["x0"], w["y0"], deg), rotate_point(w["x1"], w["y1"], deg)
    return min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)


def word_at(words, x, y):
    """The word under a point (or the nearest one very close to it)."""
    pad = 0.004
    for w in words:
        if w["x0"] - pad <= x <= w["x1"] + pad and w["y0"] - pad <= y <= w["y1"] + pad:
            return w
    best = None
    for w in words:
        cx, cy = (w["x0"] + w["x1"]) / 2, (w["y0"] + w["y1"]) / 2
        d = ((cx - x) ** 2 + (cy - y) ** 2) ** 0.5
        if d < 0.02 and (best is None or d < best[0]):
            best = (d, w)
    return best[1] if best else None


def phrase_around(words, w):
    """The word plus its neighbours on the same line (no big gap) - e.g. a whole company name."""
    h = w["y1"] - w["y0"]
    cy = (w["y0"] + w["y1"]) / 2
    line = sorted((v for v in words if abs((v["y0"] + v["y1"]) / 2 - cy) < 0.6 * max(h, v["y1"] - v["y0"])),
                  key=lambda v: v["x0"])
    i = next(k for k, v in enumerate(line) if v is w)
    lo = hi = i
    while lo > 0 and line[lo]["x0"] - line[lo - 1]["x1"] < 1.5 * h:
        lo -= 1
    while hi < len(line) - 1 and line[hi + 1]["x0"] - line[hi]["x1"] < 1.5 * h:
        hi += 1
    return line[lo:hi + 1]


def locate_phrase(words, text):
    """Words on one line that spell (most of) `text` - used to box the company name."""
    want = [normalize(t).strip(".,") for t in (text or "").split() if len(t.strip(".,")) >= 2]
    if not want:
        return []
    for w in words:
        if normalize(w["text"]).strip(".,") == want[0]:
            ph = phrase_around(words, w)
            hits = [v for v in ph if normalize(v["text"]).strip(".,") in want]
            if len(hits) >= min(2, len(want)):
                return hits
    return []
