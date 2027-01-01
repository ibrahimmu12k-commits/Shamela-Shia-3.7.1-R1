import unittest
from unittest.mock import patch, Mock
from qtpy import QtWidgets as W, QtCore as C
from PySide2.QtTest import QTest
from shamela_ext.abl_bridge import downloader_ui as ui

app = W.QApplication.instance() or W.QApplication([])
RealWorker = ui.DownloadInstallThread
original_load = ui.AhlulbaytDownloadDialog.reload_catalog


def row(bid=42, local=False, pdfs=0):
    return dict(
        bid=bid,
        title="كتاب تجريبي",
        authors="",
        editor_edition="أ",
        installed=int(local),
        pdf_vols=pdfs,
        pdf_installed=False,
        volumes_count=2,
        volumes_label="١، ٢",
        category="",
        search_blob="",
        total_pages=25,
        total_bytes=120,
        size_label="120",
        pdf_bytes=pdfs * 100,
        source="abl",
        primary_sid=80 + bid,
    )


class Manual(unittest.TestCase):
    def setUp(self):
        for p in (
            patch.object(ui.AhlulbaytDownloadDialog, "reload_catalog"),
            patch.object(
                ui.indexer,
                "get_db_root",
                return_value=__import__("pathlib").Path(__file__).resolve().parents[2] / "database",
            ),
            patch.object(ui.indexer, "get_counts_summary", return_value=(3, 1, 2, 4)),
            patch.object(ui, "DownloadInstallThread"),
            patch.object(ui.W.QMessageBox, "question", return_value=W.QMessageBox.No),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.d = ui.AhlulbaytDownloadDialog()
        self.d.model.set_rows([row(), row(43, True, 1), row(44, False, 2)])
        self.d.show()
        self.d.table.setCurrentIndex(self.d.proxy.index(0, 0))
        app.processEvents()
        self.addCleanup(self.d.hide)

    def test_T24_double_click_is_read_only(self):
        self.d.table.doubleClicked.emit(self.d.proxy.index(0, 0))
        ui.DownloadInstallThread.assert_not_called()

    def test_T14_no_default_yes(self):
        self.d.download_all_books()
        if W.QMessageBox.question.called:
            self.assertEqual(W.QMessageBox.question.call_args[0][-1], W.QMessageBox.No)
        ui.DownloadInstallThread.assert_not_called()

    def test_T14_explicit_approval_and_pdf(self):
        from shamela_ext.abl_bridge import manual

        self.assertFalse(self.d.chk_with_pdf.isChecked())
        self.d.download_selected()
        ui.DownloadInstallThread.assert_not_called()
        with patch.object(manual, "allowed", return_value=True), patch.object(
            manual, "confirm", side_effect=[False, True]
        ) as confirm:
            self.d.download_selected()
            ui.DownloadInstallThread.assert_not_called()
            self.d.chk_with_pdf.setChecked(True)
            self.d.table.setCurrentIndex(self.d.proxy.index(1, 0))
            self.d.download_selected()
            plan = confirm.call_args[0][1]
            self.assertFalse(plan.items[0].text)
            self.assertEqual(plan.items[0].pdf_count, 1)
            self.assertTrue(plan.destination)
            ui.DownloadInstallThread.assert_called_once_with([43], with_pdf=True, parent=self.d)

    def test_T23_union_and_stale_consent(self):
        from shamela_ext.abl_bridge import manual

        self.d.chk_with_pdf.setChecked(True)

        def change(parent, plan):
            self.assertEqual(len(plan.items), 3)
            self.assertEqual(sum(x.pdf_count for x in plan.items), 3)
            self.assertEqual(sum(x.text for x in plan.items), 2)
            parent.model.set_rows(parent.model.rows + [row(55)])
            return True

        with patch.object(manual, "allowed", return_value=True), patch.object(
            manual, "confirm", side_effect=change
        ):
            self.d.download_all_books()
            ui.DownloadInstallThread.assert_not_called()
        with patch.object(manual, "allowed", return_value=True), patch.object(
            manual, "confirm", return_value=True
        ):
            self.d.download_all_books()
            ui.DownloadInstallThread.assert_called_once_with(
                [42, 43, 44, 55], with_pdf=True, parent=self.d
            )

    def test_T24_enter_context_and_local(self):
        self.d.main_window = Mock()
        self.d.table.setCurrentIndex(self.d.proxy.index(0, 0))
        QTest.keyClick(self.d.table, C.Qt.Key_Return)
        self.d.btn_open_book.click()
        QTest.keyClick(self.d.search_edit, C.Qt.Key_Return)

        def first():
            menu = app.activePopupWidget()
            if menu:
                menu.setActiveAction(menu.actions()[0])
                QTest.keyClick(menu, C.Qt.Key_Return)

        self.d.table.setCurrentIndex(self.d.proxy.index(1, 0))
        C.QTimer.singleShot(40, first)
        self.d._on_table_context_menu(self.d.table.visualRect(self.d.proxy.index(0, 0)).center())
        self.assertEqual(self.d.main_window._cloud_open_book.call_count, 3)
        with patch.object(self.d, "_open_book_in_shamela") as local:
            self.d.table.setCurrentIndex(self.d.proxy.index(1, 0))
            self.d.open_selected_book()
            local.assert_called_once_with(43)
        ui.DownloadInstallThread.assert_not_called()

    def test_T15_setup_error_and_stop(self):
        with patch.object(W.QMessageBox, "critical"), patch.object(W.QMessageBox, "warning"):
            self.d.worker = Mock(fatal_error="ENOSPC")
            self.d._on_batch_finished(0, 1, False, [], 0.1)
            self.assertEqual(self.d.progress_bar.value(), 0)
            self.assertIn("خطأ", self.d.status_lbl.text())
            self.d._on_batch_finished(0, 1, False, [[42, "", "offline"]], 0.1)
            self.assertIn("تعذر", self.d.status_lbl.text())
            self.d._on_batch_finished(0, 1, True, [], 0.1)
            self.assertIn("توقف", self.d.status_lbl.text())

    def test_T14_real_confirmation_escape(self):
        from shamela_ext.abl_bridge import manual

        observed = []

        def cancel():
            box = app.activeModalWidget()
            if box is not None:
                observed.append((box.defaultButton().text(), box.text(), box.detailedText()))
                QTest.keyClick(box, C.Qt.Key_Escape)

        plan = self.d._plan(True)
        C.QTimer.singleShot(60, cancel)
        self.assertFalse(manual.confirm(self.d, plan))
        self.assertEqual(observed[0][0], "إلغاء")
        self.assertIn(plan.destination, observed[0][1])
        self.assertIn("42", observed[0][2])
        ui.DownloadInstallThread.assert_not_called()

    def test_T15_disk_full_before_worker(self):
        # Access a real worker in this test only via the original saved class.
        with patch.object(ui, "DownloadInstallThread", RealWorker):
            w = RealWorker([42])
        end = []
        w.batch_finished.connect(lambda *args: end.append(args))
        with patch.object(
            ui.indexer, "BatchInstallSession", side_effect=OSError(28, "ENOSPC")
        ), patch.object(ui.subprocess, "Popen") as popen:
            w.run()
            popen.assert_not_called()
        self.assertTrue(w.fatal_error)
        self.assertEqual(end[0][:2], (0, 1))

    def test_T16_read_only_catalogue(self):
        from pathlib import Path
        import hashlib

        folder = Path(__file__).resolve().parents[2] / "database"
        db = folder / "abl/bridge.db"
        if not db.is_file():
            self.skipTest("requires tag catalogue")

        def identity():
            return hashlib.sha256(db.read_bytes()).hexdigest()

        before = identity()
        original_load(self.d)
        rows = self.d.model.rows
        self.assertEqual(len(rows), 4823)
        self.assertEqual(sum(r["source"] == "eshia" for r in rows), 79)
        self.assertEqual(sum(r["source"] == "abl" for r in rows), 4744)
        zero = next(r for r in rows if r["bid"] == 115141)
        self.assertEqual(zero["total_pages"], 0)
        self.assertGreater(zero["pdf_vols"], 0)
        self.assertEqual(before, identity())
