"""Tesseract OCR (bundled with the app in the release build)."""
import os
import re

from PIL import ImageOps

from . import paths

try:
    import pytesseract
except ImportError:
    pytesseract = None

OCR_DPI = 300

TESSERACT_CMD = paths.find_tesseract()
TESSDATA = paths.tessdata_dir(TESSERACT_CMD)
if pytesseract and TESSERACT_CMD:
    pytesseract.pytesseract.tesseract_cmd = TESSERACT_CMD
if TESSDATA:
    # Tell Tesseract where the bundled language files are via the environment.
    # (Passing --tessdata-dir "path" breaks on Windows: pytesseract keeps the quote
    # characters, so Tesseract looked for ...\tessdata"/ell.traineddata.)
    os.environ["TESSDATA_PREFIX"] = TESSDATA


def available():
    return pytesseract is not None and TESSERACT_CMD is not None


_lang_cache = {}


def installed_languages():
    if "all" not in _lang_cache:
        try:
            _lang_cache["all"] = set(pytesseract.get_languages(config=""))
        except Exception:
            _lang_cache["all"] = set()
    return _lang_cache["all"]


def languages(preferred="ell+eng"):
    if not available():
        return None
    wanted = [l for l in preferred.split("+") if l in installed_languages()]
    return "+".join(wanted) if wanted else "eng"


def problems():
    if not available():
        return ["Tesseract not found - scanned pages can't be read (splitting still works)."]
    langs = installed_languages()
    if not langs:
        return [f"Tesseract can't find its language files ({TESSDATA or 'tessdata'})."]
    if "ell" not in langs:
        return ["Tesseract Greek language (ell) missing - Greek scans will read badly."]
    return []


def detect_rotation(img):
    """Degrees to turn the page clockwise so the text is upright (0/90/180/270)."""
    if not available() or "osd" not in installed_languages():
        return 0
    try:
        osd = pytesseract.image_to_osd(img, config="--psm 0")
    except Exception:
        return 0   # too little text to tell
    rot = re.search(r"Rotate:\s*(\d+)", osd)
    conf = re.search(r"Orientation confidence:\s*([\d.]+)", osd)
    if rot and conf and float(conf.group(1)) >= 1.5:
        return int(rot.group(1)) % 360
    return 0


def _runs(mask, length, axis):
    """Pixels that belong to a straight run of >= length dark pixels along axis (lines)."""
    import numpy as np
    m = mask.astype(np.int32)
    if axis == 1:
        m = m.T
    c = np.cumsum(np.pad(m, ((0, 0), (1, 0))), axis=1)
    full = (c[:, length:] - c[:, :-length]) == length          # window fully dark, starts at j
    hit = np.zeros_like(m, dtype=bool)
    starts = np.pad(full, ((0, 0), (0, length - 1)))
    # dilate: mark every pixel covered by a full window
    cs = np.cumsum(np.pad(starts.astype(np.int32), ((0, 0), (1, 0))), axis=1)
    idx = np.arange(m.shape[1])
    lo = np.maximum(idx - length + 1, 0)
    hit = (cs[:, idx + 1] - cs[:, lo]) > 0
    return hit.T if axis == 1 else hit


def clean_image(img, dpi=OCR_DPI):
    """Make scans easier to read: grey header bars -> white, table rules removed."""
    import numpy as np
    from PIL import Image
    a = np.asarray(ImageOps.autocontrast(img.convert("L"), cutoff=1))
    dark = a < 125
    if dark.mean() > 0.25:          # very dark scan: fall back to a mid threshold
        dark = a < 90
    length = int(dpi * 0.5)         # lines longer than half an inch are rules, not letters
    lines = _runs(dark, length, 0) | _runs(dark, length, 1)
    dark &= ~lines
    return Image.fromarray(np.where(dark, 0, 255).astype(np.uint8))


def ocr_words(img, lang="ell+eng"):
    """Every word with its box. Uses sparse-text mode so table cells and side columns survive."""
    if not available():
        raise RuntimeError("Tesseract is not available")
    d = pytesseract.image_to_data(clean_image(img), lang=languages(lang), config="--psm 11",
                                  output_type=pytesseract.Output.DICT)
    words = []
    for i, t in enumerate(d["text"]):
        t = (t or "").strip()
        conf = float(d["conf"][i]) if str(d["conf"][i]) not in ("", "-1") else -1
        if not t or conf < 20:
            continue
        x, y, w, h = d["left"][i], d["top"][i], d["width"][i], d["height"][i]
        words.append({"text": t, "x0": x, "y0": y, "x1": x + w, "y1": y + h, "conf": conf})
    return words


def ocr_image(img, lang="ell+eng"):
    if not available():
        raise RuntimeError("Tesseract is not available")
    img = ImageOps.autocontrast(img.convert("L"))
    # psm 4: single column of variable-size text - works well on invoices
    return pytesseract.image_to_string(img, lang=languages(lang), config="--psm 4")
