from test_gallery import app, W, wait, pause
from shamela_ext.ui_startup_gallery import Gallery
from pathlib import Path
import sys

dest = Path(sys.argv[1])
dest.mkdir(exist_ok=True)
win = W.QWidget()
win.resize(1920, 1080)
win.show()
g = Gallery(win, lambda: None, lambda: None, motion=False)
g.show()
for n in range(3):
    g.state("unverified")
    g.numbers[n].click()
    wait(lambda: n in g.images, 6)
    pause(150)
    assert g.grab().save(str(dest / ("scene-%d.png" % (n + 1))))
for width, height, state in [
    (390, 844, "offline"),
    (820, 680, "checking"),
    (1440, 900, "partial"),
    (2450, 900, "ready"),
]:
    win.resize(width, height)
    g.state(state)
    pause(600)
    assert g.grab().save(str(dest / ("test-%s-%s.png" % (width, state))))
g.leave()
