# -*- coding: utf-8 -*-
"""Unified Multi-Volume Ahlulbayt Library Ultra-Fast Download, PDF, Native Install
& Disk Space Eviction Dialog (Python 3.7 + PySide2, v3.0).

Bound to Shamela's top-left Checkmark (✓) toolbar button (UpdateToolbar / Ctrl+U).
"""
from __future__ import print_function

import json
import os
import sqlite3
import subprocess
import queue
import threading
import time
import traceback

from qtpy import QtCore as C
from qtpy import QtGui as G
from qtpy import QtWidgets as W

from shamela_ext import shamela_sync
from shamela_ext.abl_bridge import indexer, manual


def _format_size(num_bytes):
    b = int(num_bytes or 0)
    if b <= 0:
        return "—"
    if b < 1024 * 1024:
        return "{:.0f} ك.ب".format(max(1.0, b / 1024.0))
    if b < 1024 * 1024 * 1024:
        return "{:.1f} م.ب".format(b / (1024.0 * 1024.0))
    return "{:.2f} غ.ب".format(b / (1024.0 * 1024.0 * 1024.0))


def close_open_tabs_for_bids(bids):
    """Close any open DisplayBook tabs in Shamela windows showing any of `bids`
    so SQLite file handles are released cleanly before deleting from disk.
    """
    bid_set = set(int(b) for b in (bids or []))
    if not bid_set:
        return
    try:
        app = W.QApplication.instance()
        if app is None:
            return
        for top in list(app.topLevelWidgets()):
            tabs = getattr(top, "tabs", None)
            if tabs is None or not hasattr(tabs, "count"):
                continue
            for idx in range(tabs.count() - 1, -1, -1):
                w = tabs.widget(idx)
                w_bid = getattr(w, "book_id", None)
                if w_bid is not None and int(w_bid) in bid_set:
                    try:
                        if hasattr(w, "stopReading"):
                            w.stopReading()
                        elif hasattr(w, "closeTab"):
                            w.closeTab()
                    except Exception:
                        pass
                    try:
                        if hasattr(top, "closeTab"):
                            top.closeTab(idx)
                        else:
                            tabs.removeTab(idx)
                            w.deleteLater()
                    except Exception:
                        pass
    except Exception:
        traceback.print_exc()


class UnifiedWorksModel(C.QAbstractTableModel):
    HEADERS = [
        "العنوان",
        "المؤلف",
        "المجلدات / الأجزاء",
        "التصنيف",
        "المحقق / الطبعة",
        "الصفحات",
        "الحجم",
        "الحالة",
    ]
    ROLE_BID = C.Qt.UserRole + 1
    ROLE_INSTALLED = C.Qt.UserRole + 2
    ROLE_VOLS_COUNT = C.Qt.UserRole + 3
    ROLE_SEARCH_TEXT = C.Qt.UserRole + 4

    def __init__(self, parent=None):
        super(UnifiedWorksModel, self).__init__(parent)
        self.rows = []
        self._bid_to_row = {}
        self.show_pdf_sizes = False

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self._bid_to_row = {r["bid"]: idx for idx, r in enumerate(rows)}
        self.endResetModel()

    def set_show_pdf_sizes(self, enabled):
        enabled = bool(enabled)
        if self.show_pdf_sizes == enabled:
            return
        self.show_pdf_sizes = enabled
        if self.rows:
            left = self.index(0, 6)
            right = self.index(len(self.rows) - 1, 7)
            self.dataChanged.emit(left, right)

    def mark_installed(self, bid, pages_count=None, pdf_attached=False):
        idx = self._bid_to_row.get(int(bid))
        if idx is None:
            return
        r = self.rows[idx]
        r["installed"] = 1
        if pdf_attached:
            r["pdf_installed"] = 1
        if pages_count:
            r["total_pages"] = int(pages_count)
        left = self.index(idx, 0)
        right = self.index(idx, len(self.HEADERS) - 1)
        self.dataChanged.emit(left, right)

    def mark_uninstalled(self, bids):
        changed_indices = []
        for bid in bids:
            idx = self._bid_to_row.get(int(bid))
            if idx is not None:
                r = self.rows[idx]
                r["installed"] = 0
                r["pdf_installed"] = 0
                changed_indices.append(idx)
        if changed_indices:
            left = self.index(min(changed_indices), 0)
            right = self.index(max(changed_indices), len(self.HEADERS) - 1)
            self.dataChanged.emit(left, right)

    def rowCount(self, parent=C.QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=C.QModelIndex()):
        return len(self.HEADERS)

    def headerData(self, section, orientation, role=C.Qt.DisplayRole):
        if role == C.Qt.DisplayRole and orientation == C.Qt.Horizontal:
            if 0 <= section < len(self.HEADERS):
                return self.HEADERS[section]
        return None

    def data(self, index, role=C.Qt.DisplayRole):
        if not index.isValid():
            return None
        r = self.rows[index.row()]
        col = index.column()

        if role == C.Qt.DisplayRole:
            if col == 0:
                return r["title"]
            if col == 1:
                return r["authors"]
            if col == 2:
                return r["volumes_label"]
            if col == 3:
                return r["category"]
            if col == 4:
                return r["editor_edition"]
            if col == 5:
                return str(r["total_pages"]) if r["total_pages"] else "—"
            if col == 6:
                if self.show_pdf_sizes and r["pdf_bytes"] > 0:
                    return _format_size(r["total_bytes"] + r["pdf_bytes"])
                return r["size_label"]
            if col == 7:
                if r["installed"]:
                    if r["pdf_installed"]:
                        return "✓ منصّب + PDF"
                    if r["pdf_vols"] > 0:
                        return "✓ منصّب (PDF متاح)"
                    return "✓ منصّب"
                if r["pdf_vols"] > 0:
                    return "غير منصّب (+ PDF)"
                return "غير منصّب"

        elif role == C.Qt.ToolTipRole:
            if col in (6, 7):
                tip = "حجم النص: {}".format(r["size_label"])
                if r["pdf_vols"] > 0:
                    tip += "\nحجم PDF ({} مجلد): {}".format(r["pdf_vols"], _format_size(r["pdf_bytes"]))
                else:
                    tip += "\nلا يتوفر ملف PDF لهذا الكتاب في المصدر"
                return tip
            return self.data(index, C.Qt.DisplayRole)

        elif role == C.Qt.TextAlignmentRole:
            if col in (2, 5, 6, 7):
                return int(C.Qt.AlignCenter)
            return int(C.Qt.AlignRight | C.Qt.AlignVCenter)

        elif role == C.Qt.ForegroundRole:
            if col == 7:
                try:
                    from shamela_ext import ui_design_tokens
                    if ui_design_tokens.is_design_layer_enabled():
                        tok = ui_design_tokens.get_tokens()
                        if r["installed"]:
                            return G.QBrush(G.QColor(tok["accent"]))
                        return G.QBrush(G.QColor(tok["secondary"]))
                except Exception:
                    pass
                if r["installed"]:
                    if r["pdf_installed"]:
                        return G.QBrush(G.QColor("#0f6b28"))
                    return G.QBrush(G.QColor("#1b8a3d"))
                return G.QBrush(G.QColor("#1565c0"))

        elif role == self.ROLE_BID:
            return r["bid"]
        elif role == self.ROLE_INSTALLED:
            return r["installed"]
        elif role == self.ROLE_VOLS_COUNT:
            return r["volumes_count"]
        elif role == self.ROLE_SEARCH_TEXT:
            return r["search_blob"]

        return None


class WorksFilterProxy(C.QSortFilterProxyModel):
    def __init__(self, parent=None):
        super(WorksFilterProxy, self).__init__(parent)
        self.query = ""
        self.status_mode = 0   # 0: all, 1: not installed, 2: installed, 3: has PDF available
        self.vols_mode = 0     # 0: all, 1: multi-volume only, 2: single-volume only

    def set_filters(self, query=None, status_mode=None, vols_mode=None):
        if query is not None:
            self.query = query.strip().lower()
        if status_mode is not None:
            self.status_mode = int(status_mode)
        if vols_mode is not None:
            self.vols_mode = int(vols_mode)
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row, source_parent):
        model = self.sourceModel()
        if not model or source_row >= len(model.rows):
            return False
        r = model.rows[source_row]
        if self.status_mode == 1 and r["installed"]:
            return False
        if self.status_mode == 2 and not r["installed"]:
            return False
        if self.status_mode == 3 and r["pdf_vols"] <= 0:
            return False
        if self.vols_mode == 1 and r["volumes_count"] <= 1:
            return False
        if self.vols_mode == 2 and r["volumes_count"] > 1:
            return False
        if self.query:
            blob = r["search_blob"]
            for tok in self.query.split():
                if tok not in blob:
                    return False
        return True


class DownloadInstallThread(C.QThread):
    status_text = C.Signal(str)
    progress_changed = C.Signal(int, int)
    book_installed = C.Signal(int, str, int, bool)
    book_failed = C.Signal(int, str, str)
    batch_finished = C.Signal(int, int, bool, list, float)

    def __init__(self, bids, with_pdf=False, parent=None):
        super(DownloadInstallThread, self).__init__(parent)
        self.bids = [int(x) for x in (bids or [])]
        if not self.bids:
            raise ValueError("empty selection")
        self.with_pdf = bool(with_pdf)
        self._proc = None
        self._stop_flag = False
        self._stop_file = None
        self.fatal_error = None

    def request_stop(self):
        self._stop_flag = True
        self.requestInterruption()
        # Signal graceful stop to sharded worker first so current books commit cleanly
        sf = self._stop_file
        if sf:
            try:
                with open(sf, "wb") as f:
                    f.write(b"stop")
            except Exception:
                pass
            return
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    def run(self):
        start_ts = time.monotonic()
        committed_cnt_box = [0]
        indexed_cnt_box = [0]
        total_works = len(self.bids)
        failed = []
        last_status_emit = [0.0]

        def _speed_suffix(done_n):
            elapsed = max(0.05, time.monotonic() - start_ts)
            if done_n <= 0:
                return ""
            sec_per_book = elapsed / float(done_n)
            books_per_sec = float(done_n) / elapsed
            return "  •  السرعة: {:.1f} كتاب/ث ({:.2f} ث/كتاب)".format(books_per_sec, sec_per_book)

        def _on_indexed(bid, title, pages_cnt):
            indexed_cnt_box[0] += 1
            now = time.monotonic()
            if (now - last_status_emit[0]) >= 0.25:
                last_status_emit[0] = now
                tot = max(1, total_works)
                self.progress_changed.emit(min(tot * 100, indexed_cnt_box[0] * 100), tot * 100)
                self.status_text.emit(
                    "فهرسة متوازية فائقة: {} من {} — «{}»{}".format(
                        indexed_cnt_box[0], tot, title, _speed_suffix(indexed_cnt_box[0])
                    )
                )

        def _on_committed(bid, title, pages_cnt, pdf_attached):
            committed_cnt_box[0] += 1
            self.book_installed.emit(int(bid), title or "", int(pages_cnt or 0), bool(pdf_attached))
            tot = max(1, total_works)
            self.progress_changed.emit(min(tot * 100, committed_cnt_box[0] * 100), tot * 100)

        def _on_failed(bid, title, err_s):
            failed.append([int(bid), title or "", err_s])
            self.book_failed.emit(int(bid), title or "", err_s)

        is_single = (len(self.bids) <= 1)
        use_sharded = bool(len(self.bids) >= 6)

        try:
            session = indexer.BatchInstallSession(
                batch_size=1 if is_single else 80,
                max_interval_sec=18.0,
                on_book_committed=_on_committed,
                on_book_indexed=_on_indexed,
                on_book_failed=_on_failed,
                target_bids=self.bids,
            )
        except Exception:
            self.fatal_error = "setup"
            self.batch_finished.emit(0, total_works, False, [], 0.0)
            return

        try:
            if use_sharded:
                py_exe, worker_script = indexer.get_sharded_worker_python_and_script()
                stop_dir = indexer.get_db_root() / "abl" / "staging"
                stop_dir.mkdir(parents=True, exist_ok=True)
                import uuid as _uuid
                self._stop_file = str(stop_dir / ".stop-{}".format(_uuid.uuid4().hex))
                cmd = [
                    py_exe, "-B", "-X", "utf8", worker_script,
                    "--shards", str(min(8, max(6, (os.cpu_count() or 4) // 2))), "--wave-size", "60",
                    "--stop-file", self._stop_file,
                ]
            else:
                py_exe, worker_script = indexer.get_worker_python_and_script()
                cmd = [py_exe, "-B", "-X", "utf8", worker_script, "download", "--workers", "28"]

            if self.with_pdf:
                cmd.append("--with-pdf")
            ids = ",".join(str(b) for b in self.bids)
            if use_sharded:
                cmd.append("--bids-stdin")
            else:
                cmd.extend(["--bids", ids])

            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"

            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE if use_sharded else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                creationflags=creationflags,
            )

            if use_sharded:
                with self._proc.stdin as stream:
                    stream.write(ids.encode("ascii"))

            # Drain stdout during the merge, so a busy worker cannot block the
            # next wave on a full pipe. Bound memory to two waves of progress.
            events = queue.Queue(maxsize=128)
            interrupted = threading.Event()

            def read_events():
                try:
                    while not interrupted.is_set():
                        line = self._proc.stdout.readline()
                        while not interrupted.is_set():
                            try:
                                events.put(line, timeout=0.25)
                                break
                            except queue.Full:
                                continue
                        if not line:
                            return
                except Exception:
                    if not interrupted.is_set():
                        events.put(b"")

            reader = threading.Thread(target=read_events, daemon=True)
            reader.start()
            try:
                while True:
                    raw_line = events.get()
                    if not raw_line:
                        break
                    if (self._stop_flag or self.isInterruptionRequested()) and not use_sharded:
                        self.request_stop()
                        break

                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line or not line.startswith("{"):
                        continue
                    ev = json.loads(line)
                    kind = ev.get("event")

                    if kind == "start":
                        total_works = int(ev.get("total_works") or 0)
                        if total_works <= 1:
                            session.batch_size = 1
                        self.progress_changed.emit(0, max(1, total_works * 100))

                    elif kind == "book_indexed":
                        _on_indexed(int(ev.get("bid") or 0), ev.get("title") or "", int(ev.get("pages_count") or 0))

                    elif kind == "wave_ready":
                        self.status_text.emit(
                            "جاري دمج الشرائح المفهرسة ({} كتاباً) في قاعدة المكتبة{}...".format(
                                len(ev.get("items") or []), _speed_suffix(max(indexed_cnt_box[0], committed_cnt_box[0]))
                            )
                        )
                        try:
                            session.merge_wave_shards(ev)
                        except Exception as merge_err:
                            _on_failed(0, "دمج دفعة الشرائح", str(merge_err))

                    elif kind == "book_start":
                        now = time.monotonic()
                        if total_works <= 3 or (now - last_status_emit[0]) >= 0.35:
                            last_status_emit[0] = now
                            tot = max(1, int(ev.get("total_works") or total_works or 1))
                            title = ev.get("title") or ""
                            pdf_tag = " (+ PDF)" if ev.get("with_pdf") else ""
                            done_show = max(indexed_cnt_box[0], committed_cnt_box[0])
                            if ev.get("pdf_only"):
                                self.status_text.emit("جاري تنزيل ملفات PDF لكتاب «{}»...".format(title))
                            else:
                                self.status_text.emit(
                                    "تنزيل وفهرسة متوازية: «{}»{} — أنجز {} من {}{}".format(
                                        title, pdf_tag, done_show, tot, _speed_suffix(done_show)
                                    )
                                )

                    elif kind == "volume_progress":
                        if total_works <= 3:
                            tot = max(1, int(ev.get("total_works") or total_works or 1))
                            done_v = int(ev.get("done_volumes") or 0)
                            v_cnt = max(1, int(ev.get("volumes_count") or 1))
                            title = ev.get("title") or ""
                            self.status_text.emit(
                                "تنزيل «{}»: اكتمل {} من {} مجلد...".format(title, done_v, v_cnt)
                            )
                            base_pct = committed_cnt_box[0] * 100 + int(80.0 * done_v / v_cnt)
                            self.progress_changed.emit(min(tot * 100, base_pct), tot * 100)

                    elif kind == "book_ready":
                        if self._stop_flag or self.isInterruptionRequested():
                            self.request_stop()
                            break
                        bid = int(ev["bid"])
                        title = ev.get("title") or ""
                        try:
                            session.stage_book_ready(ev, flush_immediately=(total_works <= 1))
                        except Exception as idx_err:
                            _on_failed(bid, title, str(idx_err))

                    elif kind == "pdf_only_ready":
                        if self._stop_flag or self.isInterruptionRequested():
                            self.request_stop()
                            break
                        bid = int(ev["bid"])
                        title = ev.get("title") or ""
                        try:
                            session.stage_pdf_only_ready(ev, flush_immediately=(total_works <= 1))
                        except Exception as pdf_err:
                            _on_failed(bid, title, str(pdf_err))

                    elif kind == "book_error":
                        bid = int(ev.get("bid") or 0)
                        title = ev.get("title") or ""
                        err_s = ev.get("error") or "تعذر التنزيل"
                        _on_failed(bid, title, err_s)
            finally:
                interrupted.set()
                try:
                    session.close()
                except Exception as flush_err:
                    failed.append([0, "التزام الدفعة الأخيرة", str(flush_err)])
                if self._stop_file and os.path.isfile(self._stop_file):
                    try:
                        os.remove(self._stop_file)
                    except OSError:
                        pass

            if self._proc is not None:
                try:
                    self._proc.wait(timeout=5)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass

            if self._proc.returncode and not self._stop_flag:
                raise RuntimeError("توقف عامل التنزيل برمز {}".format(self._proc.returncode))
            if committed_cnt_box[0] > 0:
                try:
                    shamela_sync.refresh_shamela_ui_caches()
                except Exception:
                    pass

        except Exception:
            self.fatal_error = traceback.format_exc()

        elapsed_total = max(0.01, time.monotonic() - start_ts)
        self.batch_finished.emit(
            committed_cnt_box[0], total_works, bool(self._stop_flag), failed, float(elapsed_total)
        )


class EvictBooksThread(C.QThread):
    status_text = C.Signal(str)
    progress_changed = C.Signal(int, int)
    finished_evict = C.Signal(dict, str)

    def __init__(self, bids, compact_index=True, parent=None):
        super(EvictBooksThread, self).__init__(parent)
        self.bids = [int(b) for b in (bids or [])]
        self.compact_index = bool(compact_index)

    def run(self):
        try:
            def _prog(pct, msg):
                self.progress_changed.emit(int(pct), 100)
                if msg:
                    self.status_text.emit(msg)

            res = indexer.evict_downloaded_books_from_disk(
                self.bids, compact_index=self.compact_index, progress_cb=_prog
            )
            try:
                shamela_sync.refresh_shamela_ui_caches()
            except Exception:
                pass
            self.finished_evict.emit(res, "")
        except Exception:
            self.finished_evict.emit({}, traceback.format_exc())


class InitialCatalogIndexDialog(W.QProgressDialog):
    def __init__(self, parent=None):
        super(InitialCatalogIndexDialog, self).__init__(
            "جاري تجهيز فهرس المكتبة لأول مرة...", None, 0, 100, parent
        )
        self.setWindowTitle("تجهيز الفهرس")
        self.setWindowModality(C.Qt.ApplicationModal)
        self.setAutoClose(False)
        self.setAutoReset(False)
        self.setMinimumDuration(0)
        self.worker = None

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            event.ignore()
        else:
            super(InitialCatalogIndexDialog, self).closeEvent(event)


def ensure_startup_index(main_window):
    idx_path = indexer.get_db_root() / "abl" / "index.json"
    if not idx_path.is_file():
        return
    try:
        with open(str(idx_path), "rb") as f:
            if json.loads(f.read().decode("utf-8-sig")).get("complete"):
                refresh_checkmark_toolbar_badge()
                return
    except Exception:
        pass

    dlg = InitialCatalogIndexDialog(main_window)

    class _IdxWorker(C.QThread):
        prog = C.Signal(int, int)

        def __init__(self, p):
            super(_IdxWorker, self).__init__(p)
            self.err = None

        def run(self):
            try:
                indexer.build_initial_lucene_catalog(
                    progress_cb=self.prog.emit,
                    stop_fn=self.isInterruptionRequested,
                )
            except Exception:
                self.err = traceback.format_exc()

    w = _IdxWorker(dlg)
    dlg.worker = w
    w.prog.connect(lambda n, tot: (dlg.setRange(0, max(1, tot)), dlg.setValue(n)))

    def _done():
        dlg.hide()
        if w.err:
            W.QMessageBox.critical(main_window, "خطأ في الفهرسة", w.err[-800:])
        else:
            shamela_sync.refresh_shamela_ui_caches()
            refresh_checkmark_toolbar_badge()
        dlg.deleteLater()

    w.finished.connect(_done)
    dlg.show()
    w.start()


def refresh_checkmark_toolbar_badge():
    """Update Shamela's top-left Checkmark (✓) button icon, tooltip, and badge count."""
    try:
        import across
        app = getattr(across.Across, "app", None)
        chain = getattr(app, "updates", None) if app is not None else None
        if chain is None:
            return
        total, inst, pending, vols = indexer.get_counts_summary()
        tip = "تنزيل وتنصيب كتب أهل البيت ومدرسة الفقاهة (العربية) — المنصّب: {} من {} كتاباً موحّداً".format(inst, total)
        chain.master_verified = True
        chain.update_icon = ":/icons/done.png"
        chain.update_visible = True
        chain.update_enabled = True
        chain.button_state = "ready"
        chain.update_description = tip
        chain.update_tip = tip
        chain.folio_installed = inst
        chain.badge = None
        if hasattr(chain, "_changed"):
            chain._changed()
    except Exception:
        traceback.print_exc()


class AhlulbaytDownloadDialog(W.QDialog):
    def __init__(self, parent=None):
        super(AhlulbaytDownloadDialog, self).__init__(parent)
        self.main_window = parent
        self.worker = None
        self.evict_worker = None
        self.setLayoutDirection(C.Qt.RightToLeft)
        self.setWindowTitle("تنزيل يدوي — المكتبة الشيعية الشاملة 3.7.1")
        self.resize(1100, 690)

        root_lay = W.QVBoxLayout(self)
        root_lay.setContentsMargins(12, 12, 12, 12)
        root_lay.setSpacing(8)

        # Summary header
        self.summary_lbl = W.QLabel("")
        font_b = self.summary_lbl.font()
        font_b.setBold(True)
        self.summary_lbl.setFont(font_b)
        root_lay.addWidget(self.summary_lbl)

        # Search & filter bar
        filter_lay = W.QHBoxLayout()
        self.search_edit = W.QLineEdit()
        self.search_edit.setPlaceholderText("بحث فوري بالعنوان أو المؤلف أو المحقق أو التصنيف...")
        self.search_edit.setClearButtonEnabled(True)
        filter_lay.addWidget(self.search_edit, 3)

        self.status_combo = W.QComboBox()
        self.status_combo.addItems([
            "كل الكتب",
            "غير المنصّبة",
            "المنصّبة في المكتبة",
            "الكتب المتوفر لها مصوّرة PDF",
        ])
        filter_lay.addWidget(self.status_combo, 1)

        self.vols_combo = W.QComboBox()
        self.vols_combo.addItems([
            "كل الإصدارات",
            "متعددة المجلدات والأجزاء فقط",
            "مجلد واحد فقط",
        ])
        filter_lay.addWidget(self.vols_combo, 1)
        root_lay.addLayout(filter_lay)

        # Unified works table
        self.model = UnifiedWorksModel(self)
        self.proxy = WorksFilterProxy(self)
        self.proxy.setSourceModel(self.model)

        self.table = W.QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.setContextMenuPolicy(C.Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setStretchLastSection(False)
        self.table.setColumnWidth(0, 285)
        self.table.setColumnWidth(1, 175)
        self.table.setColumnWidth(2, 125)
        self.table.setColumnWidth(3, 130)
        self.table.setColumnWidth(4, 135)
        self.table.setColumnWidth(5, 62)
        self.table.setColumnWidth(6, 72)
        self.table.setColumnWidth(7, 125)
        hdr.setSectionResizeMode(0, W.QHeaderView.Stretch)
        self.table.doubleClicked.connect(self._on_row_double_clicked)
        self.table.installEventFilter(self)
        self.search_edit.installEventFilter(self)
        root_lay.addWidget(self.table, 1)

        # Action buttons + compact "تفريغ المنزّلة" + "تحميل PDF مع الكتب"
        btn_lay = W.QHBoxLayout()
        btn_lay.setSpacing(8)

        self.btn_dl_selected = W.QPushButton("تنزيل يدوي للمحدّد")
        self.btn_dl_all = W.QPushButton("تنزيل يدوي للكل")
        self.btn_stop = W.QPushButton("إيقاف مؤقت")
        self.btn_open_book = W.QPushButton("فتح الكتاب في المكتبة")
        self.btn_stop.setEnabled(False)

        self.btn_evict_all = W.QPushButton("تفريغ المنزّلة")
        self.btn_evict_all.setToolTip(
            "حذف ملفات جميع الكتب المنزّلة من القرص لتوفير المساحة\n"
            "(تبقى أسماء الكتب في الفهرس مع إمكانية إعادة تنزيلها في أي وقت، ولا تمس كتبك المضافة شخصياً)."
        )
        try:
            from shamela_ext import ui_design_tokens
            if not ui_design_tokens.is_design_layer_enabled():
                self.btn_evict_all.setStyleSheet(
                    "QPushButton { color: #9b1c1c; border: 1px solid #d98a8a; border-radius: 4px; "
                    "padding: 4px 10px; background: #fff6f6; } "
                    "QPushButton:hover { background: #ffe4e4; } "
                    "QPushButton:disabled { color: #999; border-color: #ccc; background: #f5f5f5; }"
                )
        except Exception:
            self.btn_evict_all.setStyleSheet(
                "QPushButton { color: #9b1c1c; border: 1px solid #d98a8a; border-radius: 4px; "
                "padding: 4px 10px; background: #fff6f6; } "
                "QPushButton:hover { background: #ffe4e4; } "
                "QPushButton:disabled { color: #999; border-color: #ccc; background: #f5f5f5; }"
            )

        self.chk_with_pdf = W.QCheckBox("تحميل PDF مع الكتب")
        self.chk_with_pdf.setChecked(False)
        self.chk_with_pdf.setToolTip(
            "عند التفعيل يتم تنزيل النسخة المصوّرة (PDF) المتوفرة للكتاب على مكتبة أهل البيت\n"
            "وربطها تلقائياً بصفحات ومجلدات الكتاب داخل الشاملة (ويمكن أيضاً تنزيل PDF لكتاب منصّب نصه مسبقاً)."
        )
        chk_font = self.chk_with_pdf.font()
        chk_font.setBold(True)
        self.chk_with_pdf.setFont(chk_font)

        self.btn_dl_selected.clicked.connect(self.download_selected)
        self.btn_dl_all.clicked.connect(self.download_all_books)
        self.btn_stop.clicked.connect(self.stop_download)
        self.btn_open_book.clicked.connect(self.open_selected_book)
        self.btn_evict_all.clicked.connect(self.evict_all_downloaded_books)
        self.chk_with_pdf.toggled.connect(self.model.set_show_pdf_sizes)

        for b in (self.btn_dl_selected, self.btn_dl_all, self.btn_stop, self.btn_open_book):
            b.setMinimumHeight(32)
            btn_lay.addWidget(b)
        btn_lay.addSpacing(8)
        btn_lay.addWidget(self.chk_with_pdf)
        btn_lay.addStretch(1)
        self.btn_evict_all.setMinimumHeight(32)
        btn_lay.addWidget(self.btn_evict_all)
        root_lay.addLayout(btn_lay)

        try:
            from shamela_ext import ui_design_tokens
            ui_design_tokens.style_dialog_surface(self, role="downloader_dialog")
            ui_design_tokens.style_push_button(self.btn_dl_selected, variant="primary")
            for b in (self.btn_dl_all, self.btn_stop, self.btn_open_book):
                ui_design_tokens.style_push_button(b, variant="secondary")
            ui_design_tokens.style_push_button(self.btn_evict_all, variant="danger")
        except Exception:
            traceback.print_exc()

        # Progress bar & status
        self.progress_bar = W.QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        root_lay.addWidget(self.progress_bar)

        self.status_lbl = W.QLabel(
            "للقراءة حدّد كتابًا ثم اضغط Enter. يتطلب التنزيل اليدوي إذن المصدر وتأكيد المواد والوجهة."
        )
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setTextFormat(C.Qt.PlainText)
        if not manual.GRANTS:
            self.status_lbl.setText("التنزيل اليدوي معطّل حتى ثبوت الإذن. يمكنك فتح الكتب المنصّبة محليًا.")
            for control in (self.btn_dl_selected, self.btn_dl_all, self.chk_with_pdf):
                control.setEnabled(False)
                control.setToolTip(self.status_lbl.text())
        root_lay.addWidget(self.status_lbl)

        self.search_edit.textChanged.connect(self._apply_filters)
        self.status_combo.currentIndexChanged.connect(self._apply_filters)
        self.vols_combo.currentIndexChanged.connect(self._apply_filters)

        W.QApplication.instance().aboutToQuit.connect(self._shutdown_worker)
        for button in self.findChildren(W.QPushButton):
            button.setAutoDefault(False)
            button.setDefault(False)
        self.reload_catalog()

    def _is_busy(self):
        return bool(self.worker is not None or self.evict_worker is not None)

    def _set_controls_enabled(self, enabled):
        self.btn_dl_selected.setEnabled(enabled and bool(manual.GRANTS))
        self.btn_dl_all.setEnabled(enabled and bool(manual.GRANTS))
        self.chk_with_pdf.setEnabled(enabled and bool(manual.GRANTS))
        self.btn_open_book.setEnabled(enabled)
        total, inst, _pending, _vols = indexer.get_counts_summary()
        self.btn_evict_all.setEnabled(enabled and inst > 0)

    def _apply_filters(self, *_):
        self.proxy.set_filters(
            query=self.search_edit.text(),
            status_mode=self.status_combo.currentIndex(),
            vols_mode=self.vols_combo.currentIndex(),
        )
        self._update_summary_header()

    def _update_summary_header(self):
        total, inst, pending, vols = indexer.get_counts_summary()
        shown = self.proxy.rowCount()
        self.summary_lbl.setText(
            "جرد الإصدار: {} كتابًا ({} مجلد/جزء)   •   المنصّبة: {}   •   غير المنصّبة: {}   •   المعروض: {}".format(
                total, vols, inst, pending, shown
            )
        )
        if not self._is_busy():
            self.btn_evict_all.setEnabled(inst > 0)

    def reload_catalog(self):
        bpath = indexer.get_bridge_db_path()
        if not bpath.is_file():
            self.status_lbl.setText("قاعدة فهرس كتب أهل البيت غير موجودة.")
            return
        uri = bpath.resolve().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=15.0)
        try:
            cols = {r[1] for r in con.execute("PRAGMA table_info(works)")}
            has_pdf_cols = "pdf_volumes_count" in cols and "pdf_installed" in cols
            if has_pdf_cols:
                q = (
                    "SELECT bid, title, authors_text, researchers_text, edition_text, "
                    "volumes_count, volumes_label, category_text, total_pages, total_bytes, "
                    "installed, pdf_volumes_count, pdf_total_bytes, pdf_installed "
                    "FROM works ORDER BY source_order, bid"
                )
            else:
                q = (
                    "SELECT bid, title, authors_text, researchers_text, edition_text, "
                    "volumes_count, volumes_label, category_text, total_pages, total_bytes, "
                    "installed, 0, 0, 0 "
                    "FROM works ORDER BY source_order, bid"
                )
            volumes = {}
            for book, sid, size in con.execute(
                    "SELECT bid,sid,pdf_size FROM work_volumes ORDER BY bid,vol_index"):
                volumes.setdefault(book, []).append((sid, bool(size)))
            origins = {}
            for book, sid, meta in con.execute("SELECT bid,primary_sid,meta_json FROM works"):
                data = json.loads(meta)
                src = ("eshia" if data.get("source") == "eshia" else
                       "abl" if "abl2s" in data else "unknown")
                origins[book] = (src, sid)
            rows = []
            for (
                bid,
                title,
                authors,
                researchers,
                edition,
                v_cnt,
                v_lbl,
                cat,
                pages,
                t_bytes,
                inst,
                pdf_vols,
                pdf_bytes,
                pdf_inst,
            ) in con.execute(q):
                ed_parts = [x for x in (researchers, edition) if x and x.strip()]
                ed_str = " — ".join(ed_parts) if ed_parts else "—"
                blob = " ".join([title or "", authors or "", ed_str, cat or "", v_lbl or ""]).lower()
                rows.append({
                    "bid": int(bid),
                    "source": origins[bid][0], "primary_sid": origins[bid][1],
                    "volume_ids": tuple(volumes.get(bid, ())),
                    "title": title or "",
                    "authors": authors or "",
                    "editor_edition": ed_str,
                    "volumes_count": int(v_cnt or 1),
                    "volumes_label": v_lbl or "مجلد واحد",
                    "category": cat or "",
                    "total_pages": int(pages or 0),
                    "total_bytes": int(t_bytes or 0),
                    "size_label": _format_size(t_bytes),
                    "installed": int(inst or 0),
                    "pdf_vols": int(pdf_vols or 0),
                    "pdf_bytes": int(pdf_bytes or 0),
                    "pdf_installed": int(pdf_inst or 0),
                    "search_blob": blob,
                })
            self.model.set_rows(rows)
            self._update_summary_header()
        finally:
            con.close()

    def _selected_rows(self):
        sel = self.table.selectionModel().selectedRows()
        out = []
        for idx in sel:
            src_idx = self.proxy.mapToSource(idx)
            if src_idx.isValid():
                out.append(self.model.rows[src_idx.row()])
        return out

    def _on_table_context_menu(self, pos):
        if self._is_busy():
            return
        idx = self.table.indexAt(pos)
        if idx.isValid():
            sel_model = self.table.selectionModel()
            if sel_model is not None and not sel_model.isRowSelected(idx.row(), idx.parent()):
                self.table.setCurrentIndex(idx)

        rows = self._selected_rows()
        if not rows:
            return

        inst_rows = [r for r in rows if r["installed"]]
        uninst_rows = [r for r in rows if not r["installed"]]

        menu = W.QMenu(self.table)
        menu.setLayoutDirection(C.Qt.RightToLeft)
        try:
            from shamela_ext import ui_design_tokens, ui_motion
            ui_design_tokens.style_context_menu(menu, danger=False)
            ui_motion.attach_menu_margin_motion(menu, danger=False)
        except Exception:
            pass

        act_open = None
        act_dl = None
        act_evict = None

        if len(rows) == 1:
            act_open = menu.addAction("فتح الكتاب في المكتبة" if inst_rows else "قراءة سحابية")

        if uninst_rows:
            dl_lbl = "تنزيل وتنصيب الكتاب" if len(uninst_rows) == 1 else "تنزيل يدوي للمحدّد ({})".format(len(uninst_rows))
            act_dl = menu.addAction(dl_lbl)
            act_dl.setEnabled(bool(manual.GRANTS))

        if inst_rows:
            if act_open or act_dl:
                menu.addSeparator()
            if len(inst_rows) == 1:
                ev_lbl = "حذف الكتاب من القرص (إخلاء المساحة مع إمكانية إعادة التنزيل)"
            else:
                ev_lbl = "حذف الكتب المحددة من القرص ({}) (مع إمكانية إعادة التنزيل)".format(len(inst_rows))
            act_evict = menu.addAction(ev_lbl)

        if not menu.actions():
            return

        chosen = menu.exec_(self.table.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == act_open:
            self._route(rows[0])
        elif chosen == act_dl:
            self._request(False)
        elif chosen == act_evict:
            self._confirm_and_evict_rows(inst_rows, compact_index=(len(inst_rows) >= 5))

    def _confirm_and_evict_rows(self, inst_rows, compact_index=True, is_all=False):
        if self._is_busy() or not inst_rows:
            return
        if is_all:
            msg = (
                "هل تريد حذف ملفات جميع الكتب المنزّلة ({} كتاباً) من على القرص لتوفير المساحة؟\n\n"
                "• ستبقى جميع أسماء الكتب وبياناتها في فهرس المكتبة ويمكنك إعادة تنزيل أي كتاب منها في أي وقت.\n"
                "• لن يتم المساس بكتبك الشخصية المضافة (PDF/OCR/TXT) مطلقاً."
            ).format(len(inst_rows))
            win_title = "تفريغ جميع الكتب المنزّلة من القرص"
            btn_text = "حذف الكل من القرص"
        elif len(inst_rows) == 1:
            msg = (
                "هل تريد حذف ملفات الكتاب التالي من على القرص لتوفير المساحة؟\n\n"
                "«{}»\n\n"
                "• سيبقى الكتاب موجوداً في فهرس المكتبة ويمكنك إعادة تنزيله مرة أخرى في أي وقت."
            ).format(inst_rows[0]["title"])
            win_title = "حذف الكتاب من القرص"
            btn_text = "حذف من القرص"
        else:
            preview = "\n".join("• " + r["title"] for r in inst_rows[:8])
            if len(inst_rows) > 8:
                preview += "\n• ... ({} كتاباً إضافياً)".format(len(inst_rows) - 8)
            msg = (
                "هل تريد حذف ملفات الكتب المحددة ({} كتاباً) من على القرص لتوفير المساحة؟\n\n"
                "{}\n\n"
                "• ستبقى الكتب في الفهرس ويمكنك إعادة تنزيلها في أي وقت."
            ).format(len(inst_rows), preview)
            win_title = "حذف الكتب المحددة من القرص"
            btn_text = "حذف المحدد من القرص"

        box = W.QMessageBox(self)
        box.setLayoutDirection(C.Qt.RightToLeft)
        box.setIcon(W.QMessageBox.Warning)
        box.setWindowTitle(win_title)
        box.setText(msg)
        btn_yes = box.addButton(btn_text, W.QMessageBox.DestructiveRole)
        btn_no = box.addButton("إلغاء", W.QMessageBox.RejectRole)
        box.setDefaultButton(btn_no)
        try:
            from shamela_ext import ui_design_tokens
            ui_design_tokens.style_confirm_messagebox(box, destructive_btn=btn_yes, cancel_btn=btn_no)
        except Exception:
            pass
        box.exec_()
        if box.clickedButton() != btn_yes:
            return

        bids = [int(r["bid"]) for r in inst_rows]
        self._start_eviction(bids, compact_index=compact_index)

    def evict_all_downloaded_books(self):
        if self._is_busy():
            return
        inst_rows = [r for r in self.model.rows if r["installed"]]
        if not inst_rows:
            W.QMessageBox.information(self, "لا توجد كتب منزّلة", "لا توجد كتب منزّلة على القرص حالياً لحذفها.")
            return
        self._confirm_and_evict_rows(inst_rows, compact_index=True, is_all=True)

    def _start_eviction(self, bids, compact_index=True):
        close_open_tabs_for_bids(bids)
        self._set_controls_enabled(False)
        self.btn_stop.setEnabled(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_lbl.setText("جاري حذف ملفات الكتب المحددة من القرص واسترداد المساحة...")

        self.evict_worker = EvictBooksThread(bids, compact_index=compact_index, parent=self)
        self.evict_worker.status_text.connect(self.status_lbl.setText, C.Qt.QueuedConnection)
        self.evict_worker.progress_changed.connect(self._on_progress, C.Qt.QueuedConnection)
        self.evict_worker.finished_evict.connect(self._on_eviction_finished, C.Qt.QueuedConnection)
        self.evict_worker.start()

    def _on_eviction_finished(self, res, err_tb):
        w = self.evict_worker
        self.evict_worker = None
        if w is not None:
            w.deleteLater()

        self._set_controls_enabled(True)
        self.progress_bar.setRange(0, 100)

        if err_tb:
            self.progress_bar.setValue(0)
            self.status_lbl.setText("حدث خطأ أثناء حذف ملفات الكتب من القرص.")
            W.QMessageBox.critical(self, "خطأ أثناء الحذف من القرص", err_tb[-800:])
            return

        evicted_bids = res.get("evicted_bids") or []
        evicted_cnt = int(res.get("evicted_count") or 0)
        freed_bytes = int(res.get("freed_bytes") or 0)
        self.model.mark_uninstalled(evicted_bids)
        self._update_summary_header()
        refresh_checkmark_toolbar_badge()
        self.progress_bar.setValue(100)

        freed_txt = _format_size(freed_bytes) if freed_bytes > 0 else "تم تحرير المساحة"
        msg = "تم حذف {} كتاباً من على القرص بنجاح (المساحة المستردة: {}) — تبقى الكتب متاحة لإعادة التنزيل في أي وقت.".format(
            evicted_cnt, freed_txt
        )
        self.status_lbl.setText(msg)
        W.QMessageBox.information(self, "اكتمل إخلاء المساحة", msg)

    def _on_row_double_clicked(self, proxy_idx):
        if not proxy_idx.isValid() or self._is_busy():
            return
        src_idx = self.proxy.mapToSource(proxy_idx)
        if not src_idx.isValid():
            return
        self._route(self.model.rows[src_idx.row()])

    def eventFilter(self, obj, event):
        if event.type() == C.QEvent.KeyPress and event.key() in (C.Qt.Key_Enter, C.Qt.Key_Return):
            if obj is self.table:
                self._on_row_double_clicked(self.table.currentIndex())
                return True
            if obj is self.search_edit:
                self._apply_filters()
                return True
        return super(AhlulbaytDownloadDialog, self).eventFilter(obj, event)

    def _route(self, row):
        if row["installed"]:
            self._open_book_in_shamela(row["bid"])
        else:
            route = getattr(self.main_window, "_cloud_open_book", None)
            if not route or not route(row):
                self.status_lbl.setText("لم تتأكد إمكانية القراءة السحابية لهذه الطبعة. لم يبدأ أي تنزيل.")

    def open_selected_book(self):
        rows = self._selected_rows()
        if len(rows) == 1 and not self._is_busy():
            self._route(rows[0])
        else:
            self.status_lbl.setText("حدّد كتابًا واحدًا للقراءة.")

    def _open_book_in_shamela(self, bid):
        try:
            import across
            win = self.main_window
            if win is None and getattr(across.Across, "active_main_window", None) is not None:
                win = across.Across.active_main_window
            if win is not None and hasattr(win, "showBook"):
                win.showBook(int(bid))
                win.raise_()
                win.activateWindow()
        except Exception:
            traceback.print_exc()

    def download_selected(self):
        self._request(False)

    def download_all_books(self):
        self._request(True)

    def _plan(self, bulk):
        return manual.selection(self.model.rows if bulk else self._selected_rows(),
                                indexer.get_db_root().parent, self.chk_with_pdf.isChecked(), bulk)

    def _request(self, bulk):
        if self._is_busy() or getattr(self, "_confirming", False):
            return
        plan = self._plan(bulk)
        revision = manual.catalog_revision(indexer.get_db_root())
        if not plan.items:
            self.status_lbl.setText("لا توجد مواد جديدة ضمن التحديد.")
            return
        if not manual.allowed(plan):
            self.status_lbl.setText("التنزيل معطّل لعدم ثبوت إذن المصدر لكل المواد المحدّدة.")
            return
        self._confirming = True
        try:
            if not manual.confirm(self, plan):
                return
            if (self._plan(bulk) != plan or not manual.allowed(plan) or self._is_busy()
                    or revision != manual.catalog_revision(indexer.get_db_root())):
                self.status_lbl.setText("تغيّر التحديد. راجع المواد وأكّد مجددًا.")
                return
        finally:
            self._confirming = False
        bids = [x.bid for x in plan.items]
        with_pdf = bool(sum(x.pdf_count for x in plan.items))
        self._set_controls_enabled(False)
        self.btn_stop.setEnabled(True)
        self.progress_bar.setRange(0, 0)
        self.status_lbl.setText("جاري فتح قنوات التنزيل والفهرسة المتوازية فائقة السرعة...")

        self.worker = DownloadInstallThread(
            bids, with_pdf=with_pdf, parent=self
        )
        self.worker.status_text.connect(self.status_lbl.setText, C.Qt.QueuedConnection)
        self.worker.progress_changed.connect(self._on_progress, C.Qt.QueuedConnection)
        self.worker.book_installed.connect(self._on_book_installed, C.Qt.QueuedConnection)
        self.worker.book_failed.connect(self._on_book_failed, C.Qt.QueuedConnection)
        self.worker.batch_finished.connect(self._on_batch_finished, C.Qt.QueuedConnection)
        self.worker.start()

    def _on_progress(self, val, total):
        self.progress_bar.setRange(0, max(1, int(total)))
        self.progress_bar.setValue(min(int(val), max(1, int(total))))

    def _on_book_installed(self, bid, title, pages_cnt, pdf_attached):
        self.model.mark_installed(bid, pages_cnt, pdf_attached=pdf_attached)
        self._update_summary_header()
        refresh_checkmark_toolbar_badge()

    def _on_book_failed(self, bid, title, err_msg):
        self.status_lbl.setText("تعذر تنزيل «{}»: {}".format(title, err_msg))

    def _on_batch_finished(self, installed_cnt, total_works, was_stopped, failed_list, elapsed_sec):
        w = self.worker
        self.worker = None
        self._set_controls_enabled(True)
        self.btn_stop.setEnabled(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100 if (installed_cnt > 0 and not failed_list and not was_stopped) else 0)
        self._update_summary_header()
        refresh_checkmark_toolbar_badge()

        fatal = getattr(w, "fatal_error", None)
        if w is not None:
            w.deleteLater()

        if fatal:
            self.progress_bar.setValue(0)
            self.status_lbl.setText("حدث خطأ أثناء التنزيل.")
            W.QMessageBox.critical(self, "خطأ في التنزيل", "تعذّر التثبيت. تحقق من الاتصال والمساحة المتاحة ثم راجع حالة الكتب.")
            return

        speed_note = ""
        if installed_cnt > 0 and elapsed_sec > 0:
            speed_note = " — متوسط السرعة: {:.2f} ثانية/كتاب ({:.1f} كتاب/ث)".format(
                elapsed_sec / float(installed_cnt), float(installed_cnt) / elapsed_sec
            )

        if was_stopped:
            msg = "توقف التنزيل. تم تنصيب {} كتاباً بنجاح{}.".format(
                installed_cnt, speed_note
            )
            self.status_lbl.setText(msg)
            return

        if installed_cnt == 0 and not failed_list:
            self.status_lbl.setText("لم يثبت اكتمال أي تنزيل. راجع الاختيار وحالة الاتصال.")
            return
        if failed_list and installed_cnt == 0:
            first_err = "راجع مساحة القرص والإذن قبل إعادة المحاولة."
            msg = "تعذر تنزيل الكتب المحددة ({} خطأ). تحقق من الاتصال بالإنترنت.\n{}".format(
                len(failed_list), first_err
            )
            self.status_lbl.setText(msg)
            W.QMessageBox.warning(self, "تنبيه التنزيل", msg)
        else:
            msg = "اكتمل تنزيل وتنصيب {} كتاباً داخل المكتبة بنجاح{}.".format(installed_cnt, speed_note)
            if failed_list:
                msg += " (تعذر تنزيل {} كتاب)".format(len(failed_list))
            self.status_lbl.setText(msg)
            if total_works == 1 and installed_cnt == 1:
                W.QMessageBox.information(self, "اكتمل التنصيب", msg)

    def stop_download(self):
        if self.worker and self.worker.isRunning():
            self.btn_stop.setEnabled(False)
            self.status_lbl.setText("جاري إيقاف التنزيل وحفظ الدفعة الحالية بأمان...")
            self.worker.request_stop()

    def _shutdown_worker(self):
        if self.worker and self.worker.isRunning():
            self.worker.request_stop()
            self.worker.wait(5000)

    def closeEvent(self, event):
        if self.evict_worker and self.evict_worker.isRunning():
            W.QMessageBox.information(
                self, "عملية جارية", "يرجى الانتظار بضع ثوانٍ حتى يكتمل إخلاء مساحة الكتب من القرص."
            )
            event.ignore()
            return
        if self.worker and self.worker.isRunning():
            ans = W.QMessageBox.question(
                self,
                "تنزيل جارٍ",
                "يوجد تنزيل جارٍ حالياً. هل تريد إيقافه مؤقتاً وحفظ التقدم وإغلاق النافذة؟",
                W.QMessageBox.Yes | W.QMessageBox.No,
                W.QMessageBox.No,
            )
            if ans != W.QMessageBox.Yes:
                event.ignore()
                return
            self._shutdown_worker()
        super(AhlulbaytDownloadDialog, self).closeEvent(event)
