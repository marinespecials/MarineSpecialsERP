"""Auto-name: read every PDF in the inbox and rename them all to COMPANY_INVOICE_DATE in one go."""
import os
import threading

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget,
                               QTableWidgetItem, QHeaderView, QAbstractItemView, QMessageBox)

from .. import pdf, analyze, naming
from . import common

COL_USE, COL_OLD, COL_NEW, COL_NOTE = range(4)


class AutoNameDialog(QDialog):
    def __init__(self, parent, files, ctx, states):
        super().__init__(parent)
        self.setWindowTitle("Auto-name files")
        self.resize(1150, 600)
        self.ctx, self.files, self.states = ctx, list(files), states
        self.cancel = threading.Event()
        self.renamed = []
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("The app reads each PDF and suggests <b>COMPANY_INVOICE_DATE</b>. "
                             "Double-click a new name to change it, untick files to leave them as they are."))
        self.table = QTableWidget(len(self.files), 4)
        self.table.setHorizontalHeaderLabels(["", "Now", "New name", ""])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(COL_OLD, QHeaderView.Stretch)
        hh.setSectionResizeMode(COL_NEW, QHeaderView.Stretch)
        hh.setSectionResizeMode(COL_NOTE, QHeaderView.Stretch)
        self.table.setColumnWidth(COL_USE, 30)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        for r, p in enumerate(self.files):
            use = QTableWidgetItem()
            use.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            use.setCheckState(Qt.Unchecked)
            old = QTableWidgetItem(os.path.basename(p))
            old.setFlags(Qt.ItemIsEnabled)
            new = QTableWidgetItem("")
            note = QTableWidgetItem("⏳ waiting…")
            note.setFlags(Qt.ItemIsEnabled)
            for c, it in enumerate((use, old, new, note)):
                self.table.setItem(r, c, it)
        lay.addWidget(self.table, 1)
        self.table.itemChanged.connect(self.on_edit)
        bar = QHBoxLayout()
        self.progress = QLabel("", objectName="muted")
        bar.addWidget(self.progress, 1)
        self.btn = QPushButton("Rename", objectName="primary")
        self.btn.clicked.connect(self.apply)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        bar.addWidget(self.btn)
        bar.addWidget(close)
        lay.addLayout(bar)
        self.update_button()
        self.start()

    # ------------------------------------------------------------------ reading
    def start(self):
        s = dict(self.ctx.settings)
        own = set(s.get("own_vat_numbers") or [])

        def job():
            for r, path in enumerate(self.files):
                if self.cancel.is_set():
                    return
                try:
                    st = self.states.get(path)
                    if st and all(i is not None for i in st.infos):
                        infos = st.infos
                    else:
                        infos = [analyze.analyze_page(path, i, s.get("ocr_languages", "ell+eng"), own,
                                                      s.get("auto_rotate", True), self.ctx.store.templates)
                                 for i in range(pdf.page_count(path))]
                        if self.cancel.is_set():
                            return
                    result = ("ok", infos)
                except Exception as e:
                    result = ("error", str(e))
                common.on_main(lambda r=r, res=result: self.got(r, res))

        common.analysis_pool.start(job)
        self.progress.setText(f"Reading 0 of {len(self.files)}…")

    def got(self, r, result):
        if self.cancel.is_set():
            return
        path = self.files[r]
        self.table.blockSignals(True)
        new, note, use = self.table.item(r, COL_NEW), self.table.item(r, COL_NOTE), self.table.item(r, COL_USE)
        if result[0] == "error":
            note.setText(f"❌ {result[1][:60]}")
        else:
            infos = result[1]
            starts, blanks = analyze.smart_split(infos)
            pages = [i for i in infos if not i.get("blank")]
            fields = analyze.merge_fields(pages[: (starts[1] if len(starts) > 1 else len(infos))])
            s = self.ctx.settings
            name = naming.suggest(fields, self.ctx.store.names, os.path.basename(path), 1,
                                  s.get("name_template"), s.get("date_format", "%Y-%m-%d"))
            new.setText(name)
            missing = [k for k, lbl in (("invoice", "invoice #"), ("date", "date")) if not fields.get(k)]
            got_all = fields.get("invoice") and fields.get("date")
            if len(starts) > 1:
                note.setText(f"⚠ {len(starts)} documents inside - open it to split")
            elif not got_all:
                note.setText("⚠ missing " + ", ".join(lbl for k, lbl in (("invoice", "invoice #"), ("date", "date"))
                                                       if k in missing) + " - check the name")
            else:
                note.setText("✔ " + " · ".join(x for x in (fields.get("vat") and f"ΑΦΜ {fields['vat']}",) if x) or "✔")
            # tick only names we're confident about and that actually change something
            confident = got_all and len(starts) == 1
            dup = self.duplicate_of(r, name)
            if dup:
                note.setText(f"⧉ same as {dup} - probably a duplicate")
                confident = False
            use.setCheckState(Qt.Checked if confident and name + ".pdf" != os.path.basename(path) else Qt.Unchecked)
        note.setToolTip(note.text())
        self.table.blockSignals(False)
        done = sum(1 for i in range(self.table.rowCount()) if not self.table.item(i, COL_NOTE).text().startswith("⏳"))
        self.progress.setText(f"Read {done} of {len(self.files)}" + ("" if done < len(self.files) else " ✔"))
        self.update_button()

    def duplicate_of(self, row, name):
        """Another file in the folder (or earlier in this list) already has / will get this name."""
        path = self.files[row]
        want = os.path.normcase(name + ".pdf")
        for f in os.listdir(os.path.dirname(path)):
            if os.path.normcase(f) == want and os.path.normcase(f) != os.path.normcase(os.path.basename(path)):
                return f
        for r in range(row):
            if self.table.item(r, COL_USE).checkState() == Qt.Checked and \
                    os.path.normcase(naming.strip_pdf(self.table.item(r, COL_NEW).text()) + ".pdf") == want:
                return self.table.item(r, COL_OLD).text()
        return None

    # ------------------------------------------------------------------ editing / applying
    def on_edit(self, item):
        if item.column() == COL_NEW:
            self.table.blockSignals(True)
            self.table.item(item.row(), COL_USE).setCheckState(Qt.Checked if item.text().strip() else Qt.Unchecked)
            self.table.blockSignals(False)
        self.update_button()

    def chosen(self):
        rows = []
        for r in range(self.table.rowCount()):
            if self.table.item(r, COL_USE).checkState() == Qt.Checked:
                name = naming.safe_name(naming.strip_pdf(self.table.item(r, COL_NEW).text()))
                if name:
                    rows.append((r, self.files[r], name))
        return rows

    def update_button(self):
        n = len(self.chosen())
        self.btn.setText(f"Rename {n} file{'s' if n != 1 else ''}")
        self.btn.setEnabled(n > 0)

    def apply(self):
        rows = self.chosen()
        errors = []
        for r, path, name in rows:
            if not os.path.exists(path):
                continue
            target = os.path.join(os.path.dirname(path), name + ".pdf")
            if os.path.normcase(target) == os.path.normcase(path):
                continue
            target = naming.unique_path(target)
            try:
                os.rename(path, target)
                self.renamed.append((path, target))
                if path in self.states:
                    st = self.states.pop(path)
                    st.path = target
                    self.states[target] = st
            except OSError as e:
                errors.append(f"{os.path.basename(path)}: {e}")
        self.cancel.set()
        if errors:
            QMessageBox.warning(self, "Some files weren't renamed", "\n".join(errors[:15]))
        self.accept()

    def reject(self):
        self.cancel.set()
        super().reject()
