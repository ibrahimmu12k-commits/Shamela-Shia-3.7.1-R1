"""Test-only, no live I/O. Event filter records first paint of the viewports."""
import math, sys, time, os, signal, uuid
from test_cloud import Source, Coordinator, Capabilities, Hit, Ref, Page
from test_gallery import app, wait, pause, C, W, QTest
from shamela_ext.ui_cloud import Panel
from shamela_ext.ui_startup_gallery import Gallery


def now():
    return time.perf_counter() * 1000


def metrics(name, values):
    data = sorted(values)
    print(
        name,
        "n",
        len(data),
        "p50 p95 p99 ms",
        *[round(data[math.ceil(p * len(data)) - 1], 3) for p in (0.5, 0.95, 0.99)],
        flush=True,
    )


class First(C.QObject):
    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.value = None
        view.installEventFilter(self)

    def eventFilter(self, obj, e):
        if self.value is None and e.type() == C.QEvent.Paint:
            self.value = now()
        return False


def test_read():
    a, b = Source("abl"), Source("eshia")
    c = Coordinator([a, b])
    c.start()
    for s in (a, b):
        s.respond(Capabilities(True, True))
    p = Panel(c)
    p.show()
    app.processEvents()
    results = First(p.list.viewport())
    reader = First(p.body.viewport())
    dispatch, render, first, both, reading = [], [], [], [], []
    marker = os.environ.get("T20_SENTINEL") or uuid.uuid4().hex
    for i in range(100):
        text = marker + str(i)
        p.edit.setText(text)
        p.edit.setFocus()
        start = now()
        QTest.keyClick(p.edit, C.Qt.Key_Return)
        assert a.calls[-1].text == text and b.calls[-1].text == text
        dispatch.append(now() - start)
        if "--kill" not in sys.argv:
            pause(8)
        hit = Hit(Ref("abl", "ed", "v", str(i)), "مثال", str(i), text, "body")
        results.value = None
        received = now()
        a.respond(([hit], None))
        wait(lambda: results.value is not None)
        assert p.list.count() == 1
        render.append(results.value - received)
        first.append(results.value - start)
        b.respond(([], None))
        both.append(now() - start)
        reader.value = None
        start = now()
        p.open_hit(p.list.item(0))
        a.respond(Page(hit.ref, text))
        wait(lambda: reader.value is not None)
        assert p.body.toPlainText() == text
        reading.append(reader.value - start)
        if i < 99:
            p.back.click()
    if "--kill" in sys.argv:
        print("T20 100/100 reads verified, terminating isolated process", flush=True)
        os.kill(os.getpid(), signal.SIGTERM if os.name == "nt" else signal.SIGKILL)
    p.close()
    assert not p.session.query and not p.session.hits and not p.body.toPlainText()
    for title, values in zip(
        ["dispatch", "response_to_paint", "enter_to_paint", "both_returned", "open_to_page_paint"],
        [dispatch, render, first, both, reading],
    ):
        metrics(title, values)
    c.stop()


def measure_gallery():
    costs = []
    win = W.QWidget()
    win.resize(1366, 768)
    win.show()
    for i in range(30):
        t = now()
        g = Gallery(win, lambda: None, lambda: None, motion=False)
        g.show()
        wait(lambda: 0 in g.images)
        app.processEvents()
        costs.append(now() - t)
        g.leave()
        C.QThreadPool.globalInstance().waitForDone(2000)
        app.processEvents()
    metrics("warm_widget_to_first_image", costs)


if __name__ == "__main__":
    test_read()
    measure_gallery()
