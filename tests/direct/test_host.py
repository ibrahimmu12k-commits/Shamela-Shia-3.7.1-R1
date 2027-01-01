"""Real toolbar + isolated catalog fixture from tag. Run as a separate process."""
import tempfile, os, sys
from pathlib import Path
from qtpy import QtWidgets as W, QtCore as C
from shamela_ext import folio_native_smoke as native, ui_cloud
from unittest.mock import patch

done = []


def check(win):
    app = W.QApplication.instance()
    access = win._direct_access
    assert access.c is app._direct
    if done:
        assert access.gallery is None
        done.append("second")
        return
    done.append("first")

    def aligned():
        field = access.stack.currentWidget()
        btn = win.searchModeButton
        center = lambda widget: widget.mapTo(win, widget.rect().center()).y()
        assert abs(center(field) - center(btn)) <= 3, (center(field), center(btn))
        assert field.width() >= 90 and field.isVisible()
        assert win._folio_bar.height() < 100, win._folio_bar.height()

    def first():
        g = access.gallery
        assert g is not None and g.isVisible() and g.size() == win.size()
        assert g.status.text() == "لم تتأكد جاهزية البحث"
        assert win.childAt(70, 70) is g or g.isAncestorOf(win.childAt(70, 70))
        g.enter.click()
        assert access.gallery is None
        aligned()
        for width in (900, 1366, 1920, 1200):
            win.resize(width, 760)
            app.processEvents()
            aligned()
        access.field.setText("مصطنع")
        assert not win.searchLine.text()
        access.submit()
        assert not access.panel.search_button.isEnabled()
        assert access.panel.notice.isVisible()
        if os.environ.get("PANEL_CAPTURE"):
            access.panel.grab().save(os.environ["PANEL_CAPTURE"])
        access.panel.use_local()
        assert not access.panel.edit.text()
        assert not win.searchLine.text() and not access.field.text()
        assert access.stack.currentWidget() is win.searchLine
        aligned()
        access.choose(0)
        access.replay()
        assert access.gallery.isVisible()
        assert access.c is app._direct
        access.gallery.enter.click()
        if os.environ.get("HOST_CAPTURE"):
            win.grab().save(os.environ["HOST_CAPTURE"])
        done.append("modes")

    C.QTimer.singleShot(0, first)


if __name__ == "__main__":
    errors = []
    sys.excepthook = lambda *e: (errors.append(e), sys.__excepthook__(*e))
    install = ui_cloud.install
    with patch.object(ui_cloud, "install", lambda win: (install(win), check(win))):
        with tempfile.TemporaryDirectory() as folder:
            native.exercise(folder)
    assert not errors and done == ["first", "modes", "second"], done
    print(
        "PASS T01 T03 T24 two native MainWindow instances, one startup, replay and aligned independent search fields"
    )
