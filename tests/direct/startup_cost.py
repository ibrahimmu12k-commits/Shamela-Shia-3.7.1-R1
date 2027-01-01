"""Offscreen widget benchmark. A fresh process is not a cold Windows boot."""
import sys
import os
import time
import subprocess
from pathlib import Path


def once():
    from test_gallery import app, W, wait, C
    from shamela_ext.ui_startup_gallery import Gallery

    w = W.QWidget()
    w.resize(1366, 768)
    w.show()
    app.processEvents()
    start = time.perf_counter()
    g = Gallery(w, lambda: None, lambda: None, motion=False)
    g.show()
    app.processEvents()
    interactive = time.perf_counter()
    wait(lambda: 0 in g.images, 6)
    app.processEvents()
    image = time.perf_counter()
    g.leave()
    C.QThreadPool.globalInstance().waitForDone(5000)
    app.processEvents()
    w.close()
    return (interactive - start) * 1000, (image - start) * 1000


if __name__ == "__main__":
    if "--child" in sys.argv:
        print(*once())
    else:
        from measure import metrics

        child = []
        for _ in range(30):
            result = subprocess.check_output(
                [sys.executable, "-B", str(Path(__file__).resolve()), "--child"]
            )
            child.append(tuple(float(x) for x in result.split()))
        for label, items in [("fresh_process", child), ("same_process", [once() for _ in range(30)])]:
            buttons, images = zip(*items)
            metrics(label + "_input", buttons)
            metrics(label + "_image", images)
