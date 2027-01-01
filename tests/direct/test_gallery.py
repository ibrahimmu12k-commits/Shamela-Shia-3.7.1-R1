import unittest, os, time, tempfile
from unittest.mock import Mock
from pathlib import Path
from qtpy import QtCore as C, QtWidgets as W, QtGui as G
from PySide2.QtTest import QTest

app = W.QApplication.instance() or W.QApplication([])


def pause(ms):
    until = time.monotonic() + ms / 1000
    while time.monotonic() < until:
        app.processEvents()
        time.sleep(0.002)


def wait(condition, seconds=3):
    until = time.monotonic() + seconds
    while not condition() and time.monotonic() < until:
        pause(15)
    assert condition()


class Scenes(unittest.TestCase):
    def setUp(self):
        from shamela_ext.ui_startup_gallery import Gallery

        self.win = W.QWidget()
        self.win.resize(1366, 768)
        self.win.show()
        self.addCleanup(self.win.close)
        self.done = Mock()
        self.g = Gallery(self.win, self.done, Mock(), motion=True)
        self.g.show()
        wait(lambda: 0 in self.g.images)

    def test_T05_status_is_independent(self):
        g = self.g
        self.assertEqual(g.status.text(), "جاري التحقق من فهرس المكتبة...")
        g.enter.setFocus()
        g.state("ready")
        self.assertEqual(g.status.text(), "البحث السحابي جاهز")
        self.assertEqual(g.enter.text(), "الدخول إلى المكتبة")
        self.assertTrue(g.enter.hasFocus())
        self.assertEqual(g.station, 0)

    def test_T02_wheel_reversal(self):
        g = self.g

        def wheel(d, px=0):
            app.sendEvent(
                g,
                G.QWheelEvent(
                    C.QPointF(40, 50),
                    C.QPointF(40, 50),
                    C.QPoint(0, px),
                    C.QPoint(0, d),
                    C.Qt.NoButton,
                    C.Qt.NoModifier,
                    C.Qt.NoScrollPhase,
                    False,
                ),
            )

        for d, expect in [(-60, 0), (-60, 1), (-120, 2), (120, 1), (120, 0)]:
            wheel(d)
            self.assertEqual(g.station, expect)
        wheel(0, -90)
        pause(180)
        self.assertEqual(g.station, 1)
        self.assertFalse(g.auto.isActive())

    def test_T03_real_clock(self):
        g = self.g
        marks = [0]
        start = time.monotonic()
        while time.monotonic() - start < 12.25:
            pause(35)
            if g.station != marks[-1]:
                marks.append(g.station)
        self.assertEqual(marks, list(range(6)))
        self.assertFalse(g.auto.isActive())
        self.assertEqual(g.position, 5)
        self.assertEqual(g.status.text(), "جاري التحقق من فهرس المكتبة...")

    def test_T04_drag_resize(self):
        g = self.g
        QTest.keyClick(g, C.Qt.Key_Down)
        pause(100)
        for y, station in [(100, 2), (300, 1)]:
            QTest.mousePress(g, C.Qt.LeftButton, pos=C.QPoint(150, 200))
            QTest.mouseRelease(g, C.Qt.LeftButton, pos=C.QPoint(155, y))
            self.assertEqual(g.station, station)
        g.state("offline")
        for w, h in [(390, 844), (820, 680), (1024, 620), (1440, 900), (2560, 1000), (3840, 2160)]:
            self.win.resize(w, h)
            app.processEvents()
            controls = [g.enter, g.retry, g.status] + g.numbers
            for i, x in enumerate(controls):
                self.assertTrue(g.rect().contains(x.geometry()), (w, x.geometry()))
                for other in controls[:i]:
                    self.assertFalse(
                        other.geometry().intersects(x.geometry()), (w, x.text(), other.text())
                    )
            self.assertGreaterEqual(g.enter.height(), 44)
            self.assertGreaterEqual(
                g.status.width(), g.status.fontMetrics().horizontalAdvance(g.status.text())
            )

    def test_T06_enter_once(self):
        self.g.enter.click()
        self.g.enter.click()
        self.done.assert_called_once()
        self.assertFalse(self.g.auto.isActive())
        self.assertFalse(self.g.isVisible())

    def test_T19_still(self):
        from shamela_ext.ui_startup_gallery import Gallery

        g = Gallery(self.win, self.done, Mock(), motion=False)
        g.show()
        self.assertEqual(g.position, 1)
        self.assertFalse(g.auto.isActive())
        for k, step in [(C.Qt.Key_Down, 3), (C.Qt.Key_End, 5), (C.Qt.Key_Home, 1), (C.Qt.Key_3, 5)]:
            QTest.keyClick(g, k)
            self.assertEqual(g.position, step)
        g.numbers[1].click()
        self.assertEqual(g.position, 3)
        g.enter.click()
        self.done.assert_called_once()

    def test_T18_missing(self):
        from shamela_ext.ui_startup_gallery import decode

        g = self.g
        with tempfile.TemporaryDirectory() as loc:
            root = Path(loc)
            self.assertTrue(decode(root, g.scenes[0], 2100).isNull())
            (root / "hd").mkdir()
            f = g.scenes[0]["hd"]["path"]
            (root / f).write_bytes((g.root / f).read_bytes())
            self.assertFalse(decode(root, g.scenes[0], 2100).isNull())

    def test_T25_states(self):
        for state in ("checking", "offline", "partial", "unverified", "ready"):
            g = self.g
            g.state(state)
            self.assertEqual(g.retry.isVisible(), state in ("offline", "partial"))
            self.assertFalse(g.status.wordWrap())
            self.assertNotIn("أهل البيت", g.status.text())
            self.assertNotIn("الفقاهة", g.status.text())

    def test_T18_contrast_and_focus(self):
        from shamela_ext.ui_startup_gallery import Gallery
        from unittest.mock import patch

        with patch.dict(os.environ, SHAMELA_EXT_FORCE_HIGH_CONTRAST="1"):
            g = Gallery(self.win, self.done, Mock())
            g.show()
            app.processEvents()
            self.assertFalse(g.motion)
            self.assertFalse(g.images)
            g.enter.setFocus()
            for _ in range(8):
                g.focusNextPrevChild(True)
                self.assertIn(app.focusWidget(), g.numbers + [g.enter])
            g.leave()
