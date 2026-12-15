"""Big page viewer: fit-to-width, Ctrl + mouse wheel zoom, page navigation, full screen."""
import os

from PIL import ImageQt
from PySide6.QtCore import Qt, QTimer, Signal, QPointF, QPoint, QRectF, QEvent
from PySide6.QtGui import QPixmap, QShortcut, QKeySequence, QPainter, QColor, QPen, QFont
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QDialog, QFrame)

from .. import pdf

MAX_DPI = 400


class _Area(QScrollArea):
    """Scroll area that turns Ctrl + wheel into zoom (keeping the point under the mouse in place)."""
    zoom_requested = Signal(float, QPointF)
    page_step = Signal(int)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            steps = e.angleDelta().y() / 120
            if steps:
                self.zoom_requested.emit(1.15 ** steps, e.position())
            e.accept()
            return
        # scrolling past the end of a page moves to the next / previous page
        bar = self.verticalScrollBar()
        down = e.angleDelta().y() < 0
        at_end = bar.value() >= bar.maximum() if down else bar.value() <= bar.minimum()
        super().wheelEvent(e)
        if at_end and abs(e.angleDelta().y()) >= 120:
            self.page_step.emit(1 if down else -1)


class PageViewer(QWidget):
    """Shows one page large. Pages come from a callback so rotations / removed pages stay in sync."""
    page_changed = Signal(int)          # index of the page now shown
    fullscreen_requested = Signal()
    page_clicked = Signal(int, float, float, QPoint)
    shown = Signal(int)                  # a page was (re)rendered   # page index, x / y as fractions of the shown page, screen pos

    def __init__(self, show_fullscreen_button=True):
        super().__init__()
        self.path = None
        self.pages = []                  # list of (page_index, rotation) in display order
        self.pos = 0
        self.zoom = None                 # None = fit width, else factor relative to fit width
        self._fit_dpi = 100
        self._anchor = None
        self._render_timer = QTimer(self, singleShot=True, interval=40, timeout=self._render)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        bar = QHBoxLayout()
        self.prev_btn = QPushButton("◀")
        self.next_btn = QPushButton("▶")
        self.page_lbl = QLabel("", objectName="muted")
        for b in (self.prev_btn, self.next_btn):
            b.setFixedWidth(38)
        self.prev_btn.clicked.connect(lambda: self.step(-1))
        self.next_btn.clicked.connect(lambda: self.step(1))
        bar.addWidget(self.prev_btn)
        bar.addWidget(self.page_lbl)
        bar.addWidget(self.next_btn)
        bar.addStretch()
        self.zoom_lbl = QLabel("", objectName="muted")
        bar.addWidget(self.zoom_lbl)
        for text, tip, fn in (("−", "Zoom out  (Ctrl + wheel)", lambda: self.zoom_by(1 / 1.25)),
                              ("Fit width", "Fit the page to the width", self.fit_width),
                              ("Fit page", "Show the whole page", self.fit_page),
                              ("+", "Zoom in  (Ctrl + wheel)", lambda: self.zoom_by(1.25))):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            bar.addWidget(b)
        if show_fullscreen_button:
            fs = QPushButton("Full screen")
            fs.setToolTip("Full screen  (F11)")
            fs.clicked.connect(self.fullscreen_requested.emit)
            bar.addWidget(fs)
        lay.addLayout(bar)

        self.area = _Area()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.StyledPanel)
        self.area.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.label = QLabel(alignment=Qt.AlignHCenter | Qt.AlignTop)
        self.label.installEventFilter(self)
        self.label.setCursor(Qt.CrossCursor)
        self._base = None            # rendered page without the coloured boxes
        self.overlays = []           # [(x0, y0, x1, y1, "#color", "label")] as fractions of the shown page
        self.label.setText("Click a page to see it here")
        self.area.setWidget(self.label)
        self.area.zoom_requested.connect(self.zoom_at)
        self.area.page_step.connect(self.step)
        lay.addWidget(self.area, 1)
        for key, fn in (("PgDown", lambda: self.step(1)), ("PgUp", lambda: self.step(-1)),
                        ("Ctrl++", lambda: self.zoom_by(1.25)), ("Ctrl+=", lambda: self.zoom_by(1.25)),
                        ("Ctrl+-", lambda: self.zoom_by(1 / 1.25)), ("Ctrl+0", self.fit_width)):
            QShortcut(QKeySequence(key), self, fn, context=Qt.WidgetWithChildrenShortcut)
        self._update_bar()

    # ------------------------------------------------------------------ content
    def set_document(self, path, pages, pos=0):
        """pages: [(page_index, rotation), ...]"""
        same = path == self.path
        self.path, self.pages = path, list(pages)
        self.pos = max(0, min(pos, len(self.pages) - 1)) if self.pages else 0
        if not same:
            self.zoom = None
        self._schedule()

    def show_page(self, page_index):
        for n, (idx, _) in enumerate(self.pages):
            if idx == page_index:
                self.pos = n
                self._schedule(scroll_top=True)
                return

    def clear(self):
        self.path, self.pages = None, []
        self._base = None
        self.overlays = []
        self.label.setPixmap(QPixmap())
        self.label.setText("Click a page to see it here")
        self._update_bar()

    def current_page(self):
        return self.pages[self.pos][0] if self.pages else None

    def step(self, delta):
        if not self.pages:
            return
        new = max(0, min(self.pos + delta, len(self.pages) - 1))
        if new != self.pos:
            self.pos = new
            self._schedule(scroll_top=delta > 0, scroll_bottom=delta < 0)
            self.page_changed.emit(self.current_page())

    # ------------------------------------------------------------------ zoom
    def fit_width(self):
        self.zoom = None
        self._schedule()

    def fit_page(self):
        if not self.pages:
            return
        idx, rot = self.pages[self.pos]
        w, h = pdf.page_size(self.path, idx)
        if rot % 180:
            w, h = h, w
        vp = self.area.viewport()
        self.zoom = min(1.0, ((vp.height() - 12) / h) / ((vp.width() - 24) / w))
        self._schedule()

    def zoom_by(self, factor):
        vp = self.area.viewport()
        self.zoom_at(factor, QPointF(vp.width() / 2, vp.height() / 2))

    def zoom_at(self, factor, point):
        if not self.pages:
            return
        cur = self.zoom or 1.0
        new = max(0.25, min(cur * factor, MAX_DPI / max(self._fit_dpi, 1)))
        if abs(new - cur) < 1e-3:
            return
        h, v = self.area.horizontalScrollBar(), self.area.verticalScrollBar()
        pm = self.label.pixmap()
        if pm and not pm.isNull() and pm.width():
            # remember which spot of the page is under the mouse
            off_x = max(0, (self.label.width() - pm.width()) / 2)
            fx = (h.value() + point.x() - off_x) / pm.width()
            fy = (v.value() + point.y()) / pm.height()
            self._anchor = (fx, fy, point)
        self.zoom = new
        self._schedule()

    # ------------------------------------------------------------------ rendering
    def _schedule(self, scroll_top=False, scroll_bottom=False):
        self._scroll_to = "top" if scroll_top else "bottom" if scroll_bottom else None
        self._update_bar()
        self._render_timer.start()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.zoom is None and self.pages:
            self._render_timer.start()

    def _render(self):
        if not self.pages or not self.path or not os.path.exists(self.path):
            return
        idx, rot = self.pages[self.pos]
        try:
            w, h = pdf.page_size(self.path, idx)
        except Exception as e:
            self.label.setText(f"Can't show this page: {e}")
            return
        if rot % 180:
            w, h = h, w
        avail = max(200, self.area.viewport().width() - 24)
        self._fit_dpi = avail / (w / 72)
        dpi = min(MAX_DPI, self._fit_dpi * (self.zoom or 1.0))
        img = pdf.render(self.path, idx, dpi, rotation=rot).convert("RGB")
        self._base = QPixmap.fromImage(ImageQt.ImageQt(img))
        self._paint()
        self.shown.emit(idx)
        hbar, vbar = self.area.horizontalScrollBar(), self.area.verticalScrollBar()
        if self._anchor:
            fx, fy, point = self._anchor
            self._anchor = None
            QTimer.singleShot(0, lambda: (hbar.setValue(int(fx * img.width - point.x())),
                                          vbar.setValue(int(fy * img.height - point.y()))))
        elif self._scroll_to == "top":
            QTimer.singleShot(0, lambda: vbar.setValue(0))
        elif self._scroll_to == "bottom":
            QTimer.singleShot(0, lambda: vbar.setValue(vbar.maximum()))
        self._update_bar()

    def set_overlays(self, overlays):
        """Coloured boxes over the page (no re-render)."""
        if overlays != self.overlays:
            self.overlays = list(overlays)
            self._paint()

    def _paint(self):
        if self._base is None:
            return
        pm = QPixmap(self._base)
        if self.overlays:
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            W, H = pm.width(), pm.height()
            f = QFont()
            f.setPointSize(8)
            f.setBold(True)
            p.setFont(f)
            for x0, y0, x1, y1, color, text in self.overlays:
                c = QColor(color)
                r = QRectF(x0 * W - 3, y0 * H - 3, (x1 - x0) * W + 6, (y1 - y0) * H + 6)
                fill = QColor(c)
                fill.setAlpha(40)
                p.fillRect(r, fill)
                p.setPen(QPen(c, 2))
                p.drawRect(r)
                if text:
                    tw = p.fontMetrics().horizontalAdvance(text) + 8
                    tag = QRectF(r.left(), r.top() - 15, tw, 14)
                    p.fillRect(tag, c)
                    p.setPen(QColor("white"))
                    p.drawText(tag, Qt.AlignCenter, text)
            p.end()
        self.label.setPixmap(pm)
        self.label.adjustSize()

    def eventFilter(self, obj, ev):
        if obj is self.label and ev.type() == QEvent.MouseButtonRelease and ev.button() == Qt.LeftButton \
                and self.pages and self._base is not None:
            pm = self.label.pixmap()
            off_x = max(0, (self.label.width() - pm.width()) / 2)
            x = (ev.position().x() - off_x) / pm.width()
            y = ev.position().y() / pm.height()
            if 0 <= x <= 1 and 0 <= y <= 1:
                self.page_clicked.emit(self.current_page(), x, y, ev.globalPosition().toPoint())
        return super().eventFilter(obj, ev)

    def _update_bar(self):
        n = len(self.pages)
        if n:
            idx = self.pages[self.pos][0]
            self.page_lbl.setText(f"page {idx + 1}  ({self.pos + 1} of {n})")
        else:
            self.page_lbl.setText("")
        self.prev_btn.setEnabled(n > 0 and self.pos > 0)
        self.next_btn.setEnabled(n > 0 and self.pos < n - 1)
        self.zoom_lbl.setText("fit width" if self.zoom is None else f"{round((self.zoom or 1) * 100)}%")


class FullscreenViewer(QDialog):
    """The same viewer, maximised. Esc closes it."""

    def __init__(self, parent, path, pages, pos):
        super().__init__(parent)
        self.setWindowTitle(os.path.basename(path))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        self.viewer = PageViewer(show_fullscreen_button=False)
        lay.addWidget(self.viewer)
        hint = QLabel("Ctrl + wheel = zoom · wheel = scroll / next page · PgUp / PgDn = pages · Esc = close",
                      objectName="muted")
        lay.addWidget(hint)
        self.viewer.set_document(path, pages, pos)
        QShortcut(QKeySequence("F11"), self, self.close)
        self.setWindowState(Qt.WindowMaximized)
