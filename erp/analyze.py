"""Read each page (text layer or OCR), straighten scans, and find where documents start."""
import re

from . import pdf, ocr, qr, layout, templates as tpl
from .parser import parse_invoice, normalize, guess_company

MIN_TEXT_CHARS = 40
PAGE_RE = re.compile(r"(?:ΣΕΛΙΔΑ|ΣΕΛ\.|PAGE)\s*:?\s*(\d{1,3})\s*(?:/|ΑΠΟ|OF)\s*(\d{1,3})")


def has_usable_text(text):
    return sum(ch.isalnum() for ch in text or "") >= MIN_TEXT_CHARS


def analyze_page(path, index, lang="ell+eng", own_vats=(), auto_rotate=True, templates=None):
    """Everything we can learn about one page. Slow for scans (OCR) - run in the background."""
    info = {"index": index, "blank": False, "rotation": 0, "source": "text", "text": ""}
    text = pdf.page_text(path, index)
    qr_texts, words, height, width = [], [], 0, 0
    if has_usable_text(text):
        qr_texts = qr.read_qr_codes(path, index)
        try:
            words = pdf.page_words(path, index)
            width, height, page_rot = pdf.page_frame(path, index)
            info["words_rot"] = (-page_rot) % 360      # words are in the page's unrotated space
        except Exception:
            words = []
    else:
        img = pdf.render(path, index, ocr.OCR_DPI, grayscale=True)
        if pdf.is_blank(img):
            info.update(blank=True, source="blank")
            return info
        if ocr.available():
            if auto_rotate:
                info["rotation"] = ocr.detect_rotation(img)
                if info["rotation"]:
                    img = img.rotate(-info["rotation"], expand=True)
            words = ocr.ocr_words(img, lang)
            width, height = img.size
            info["words_rot"] = info["rotation"]         # words are on the straightened image
            text = layout.text_from_words(words)
            info["source"] = "ocr"
        else:
            info["source"] = "none"
        qr_texts = qr.read_qr_codes(None, image=img)
    info = _fields(info, text, words, height, own_vats, qr_texts)
    if words and width and height:
        info["words"] = [{"text": w["text"], "x0": w["x0"] / width, "y0": w["y0"] / height,
                          "x1": w["x1"] / width, "y1": w["y1"] / height} for w in words]
    info["read"] = {k: info.get(k) for k in ("invoice", "date", "company")}   # before any learning
    if templates:
        tpl.apply(info, templates)
    return info


def _fields(info, text, words, height, own_vats, qr_texts):
    own = set(own_vats)
    f = parse_invoice(text, [], own, qr_texts)
    text_norm = normalize(text)
    lines = [l for l in text.splitlines() if l.strip()]
    tf = layout.table_fields(words) if words else {}
    vats = layout.ordered_vats(text_norm, own) or ([f["supplier_vat"]] if f["supplier_vat"] else [])
    company = (layout.company_from_layout(words, height) if words else "") or guess_company(lines)
    m = PAGE_RE.search(text_norm)
    info.update(
        text=text, vat=vats[0] if vats else "",
        invoice=layout.invoice_from_table(tf) or f["invoice"],
        date=tf.get("date") or f["date"], mark=f["mark"], total=f["total"], company=company,
        qr=qr_texts[0] if qr_texts else "",
        page_no=int(m.group(1)) if m else None, page_of=int(m.group(2)) if m else None,
    )
    return info


def _same(a, b):
    return re.sub(r"[^0-9A-ZΑ-Ω]", "", normalize(a)) == re.sub(r"[^0-9A-ZΑ-Ω]", "", normalize(b))


def smart_split(infos):
    """Given page infos in order, return (start_indices, blank_indices).

    A page starts a new document when it says "Page 1 of N", or its ΜΑΡΚ /
    invoice number / supplier ΑΦΜ differs from the document being built.
    Pages without any of those (terms, continuation pages) stay attached.
    """
    starts, blanks = [], []
    cur = None
    for info in infos:
        if info.get("blank"):
            blanks.append(info["index"])
            continue
        if cur is None:
            new = True
        elif info.get("page_no"):
            new = info["page_no"] == 1
        elif info.get("mark") and cur.get("mark"):
            new = info["mark"] != cur["mark"]
        elif info.get("invoice") and cur.get("invoice"):
            new = not _same(info["invoice"], cur["invoice"])
        elif info.get("vat") and cur.get("vat"):
            new = info["vat"] != cur["vat"]
        elif (info.get("invoice") or info.get("mark")) and not (cur.get("invoice") or cur.get("mark")):
            new = True
        else:
            new = False
        if new:
            starts.append(info["index"])
            cur = dict(info)
        else:
            for k in ("vat", "invoice", "date", "mark", "total", "company", "qr"):
                if not cur.get(k) and info.get(k):
                    cur[k] = info[k]
    return starts or [0], blanks


def merge_fields(infos):
    """Combine what several pages of one document say (first value wins)."""
    out = {}
    for info in infos:
        for k in ("vat", "invoice", "date", "mark", "total", "company", "qr"):
            if not out.get(k) and info.get(k):
                out[k] = info[k]
    return out
