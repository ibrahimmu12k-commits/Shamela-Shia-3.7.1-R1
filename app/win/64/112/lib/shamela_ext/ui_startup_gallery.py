"""Native opening. All image decoding runs outside the GUI thread."""
import atexit
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
from qtpy import QtCore as C, QtGui as G, QtWidgets as W
from PySide2.QtSvg import QSvgRenderer
from . import ui_motion, ui_design_tokens

Qt = C.Qt
HERE = Path(__file__).parent
BRAND = HERE / "branding"
_fonts = {}


def font(face, px):
    if face not in _fonts:
        index = G.QFontDatabase.addApplicationFont(str(BRAND / (face + ".ttf")))
        names = G.QFontDatabase.applicationFontFamilies(index)
        _fonts[face] = names[0] if names else "Tahoma"
    f = G.QFont(_fonts[face])
    f.setWeight(G.QFont.Bold if face.startswith("Amiri") else G.QFont.DemiBold)
    f.setPixelSize(int(px))
    return f


def decode(root, scene, width):
    for scale in ("4k", "hd") if width > 1920 else ("hd", "4k"):
        info = scene[scale]
        try:
            data = (root / info["path"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != info["sha256"]:
                continue
            buf = C.QBuffer()
            buf.setData(data)
            buf.open(C.QIODevice.ReadOnly)
            r = G.QImageReader(buf, b"jpg")
            if r.size() != C.QSize(info["width"], info["height"]):
                continue
            r.setScaledSize(r.size().scaled(int(width), int(width), Qt.KeepAspectRatio))
            img = r.read()
            if not img.isNull():
                return img
        except (OSError, ValueError):
            continue
    return G.QImage()


# The interpreter must wait for image plugins to return before unloading Qt.
# Jobs have no QObject or widget references. Only the GUI thread reads results.
_decoder = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ShamelaArtwork")
atexit.register(_decoder.shutdown)


def tint(color, alpha):
    c = G.QColor(color)
    c.setAlphaF(alpha)
    return c


def glow(p, x, y, rx, ry, color, strength):
    p.save()
    p.translate(x, y)
    p.scale(rx, ry)
    grad = G.QRadialGradient(0, 0, 1)
    grad.setColorAt(0, tint(color, strength))
    grad.setColorAt(0.42, tint(color, strength * 0.8))
    grad.setColorAt(1, tint(color, 0))
    p.fillRect(C.QRectF(-1, -1, 2, 2), grad)
    p.restore()


class Gallery(W.QWidget):
    def __init__(self, parent, done, retry, motion=None):
        super().__init__(parent)
        self.root = HERE / "opening"
        self.spec = json.loads((self.root / "manifest.json").read_text(encoding="utf8"))
        self.scenes = self.spec["scenes"]
        if [s["order"] for s in self.scenes] != [1, 2, 3]:
            raise ValueError("opening manifest")
        self.setLayoutDirection(Qt.RightToLeft)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.motion = ui_motion.animations_enabled() if motion is None else motion
        self.done, self.closed = done, False
        self.high_contrast = ui_design_tokens.is_high_contrast()
        self.station = 0 if self.motion else 1
        self.position = float(self.station)
        self.drag = None
        self.delta = 0
        self.current = -1
        self.dragging = False
        self.images, self.pending = {}, None
        self.poll = C.QTimer(self)
        self.poll.setInterval(12)
        self.poll.timeout.connect(self.loaded)
        self.logo = QSvgRenderer(str(BRAND / "quill.svg"), self)
        art = (BRAND / "ornament.svg").read_bytes()
        self.ornaments = [
            QSvgRenderer(C.QByteArray(art.replace(b"#edcf92", color).replace(b"#efd79e", color)), self)
            for color in (b"#763c18", b"#735126", b"#f4dba3")
        ]
        self.status = W.QLabel(self)
        self.status.setTextFormat(Qt.PlainText)
        self.status.setAlignment(Qt.AlignRight | Qt.AlignVCenter | Qt.AlignAbsolute)
        self.dot = W.QLabel("●", self)
        self.dot.setAlignment(Qt.AlignCenter)
        self.retry = W.QPushButton("إعادة المحاولة", self)
        self.retry.clicked.connect(lambda: retry())
        self.enter = W.QPushButton(self)
        self.enter.clicked.connect(self.leave)
        self.enter.setStyleSheet(
            "QPushButton{background:#000;color:white;border:2px solid black;border-radius:5px} QPushButton:focus{border:2px solid #fcda95}"
        )
        self.numbers = []
        for i, n in enumerate(("٠١", "٠٢", "٠٣")):
            b = W.QPushButton(n, self)
            b.setAccessibleName(self.scenes[i]["title"])
            b.clicked.connect(lambda _=False, i=i: self.go(i * 2 + 1, jump=True))
            self.numbers.append(b)
        for b in [self.enter, self.retry] + self.numbers:
            b.setCursor(Qt.PointingHandCursor)
            b.setAutoDefault(False)
            b.installEventFilter(self)
        self.animation = C.QVariantAnimation(self)
        self.animation.setEasingCurve(C.QEasingCurve.InOutCubic)
        self.animation.valueChanged.connect(self.frame)
        self.auto = C.QTimer(self)
        self.auto.setSingleShot(True)
        self.auto.setTimerType(Qt.PreciseTimer)
        self.auto.timeout.connect(self.advance)
        self.elapsed = C.QElapsedTimer()
        self.settle = C.QTimer(self)
        self.settle.setSingleShot(True)
        self.settle.timeout.connect(lambda: self.go(int(self.position + 0.5)))
        self.resizeTimer = C.QTimer(self)
        self.resizeTimer.setSingleShot(True)
        self.resizeTimer.timeout.connect(self.request)
        self.state("checking")
        parent.installEventFilter(self)
        self.setGeometry(parent.rect())
        self.frame(self.position)
        self.request()

    def state(self, key, can_retry=True):
        if self.closed:
            return
        self.status.setText(self.spec["status"][key])
        self.status.setAccessibleName(self.status.text())
        self.enter.setText(self.spec["primary"][key])
        lost = self.retry.hasFocus()
        self.retry.setVisible(can_retry and key in self.spec["overlay"]["retryOn"])
        if lost and self.retry.isHidden():
            self.enter.setFocus()
        self.dot.setText("◌" if key == "checking" else "●")

    def showEvent(self, e):
        self.raise_()
        self.enter.setFocus()
        self.request()
        if self.motion and not self.elapsed.isValid():
            self.elapsed.start()
            self.auto.start(self.spec["auto"]["image_ms"])

    def advance(self):
        self.go(self.station + 1, manual=False)
        if self.station < 5:
            self.auto.start(
                max(0, self.spec["auto"]["stationStartMs"][self.station + 1] - self.elapsed.elapsed())
            )

    def request(self):
        if self.closed or self.high_contrast:
            return
        w = min(
            3840,
            int(
                min(max(self.width(), self.height() * 1.42), self.height() * 16 / 9)
                * self.devicePixelRatioF()
            ),
        )
        self.target = max(480, w)
        i = min(2, int((self.position + 0.5) / 2))
        needed = (
            {i, min(2, i + 1)} if i == 0 else {i, 0 if self.position < 2.5 else 2} if i == 1 else {1, 2}
        )
        for j in list(self.images):
            if j not in needed:
                del self.images[j]
        if self.pending is not None:
            return
        for j in (i,) + tuple(needed - {i}):
            if j not in self.images or self.images[j][0] != self.target:
                self.pending = (
                    j,
                    self.target,
                    _decoder.submit(decode, self.root, self.scenes[j], self.target),
                )
                self.poll.start()
                break

    def loaded(self):
        if self.closed or self.pending is None:
            return
        i, width, future = self.pending
        if not future.done():
            return
        self.poll.stop()
        self.pending = None
        if width == self.target:
            try:
                img = future.result()
            except Exception:
                img = G.QImage()
            self.images[i] = (width, G.QPixmap.fromImage(img))
            self.update()
        self.request()

    def release(self):
        for t in (self.auto, self.settle, self.animation, self.resizeTimer, self.poll):
            t.stop()
        if self.pending is not None:
            self.pending[2].cancel()
            self.pending = None
        self.images.clear()

    def hideEvent(self, event):
        self.release()
        super().hideEvent(event)

    def leave(self):
        if self.closed:
            return
        self.closed = True
        self.parent().removeEventFilter(self)
        self.release()
        self.hide()
        self.done()
        self.deleteLater()

    def frame(self, x):
        self.position = max(0.0, min(5.0, float(x)))
        i = min(2, int((self.position + 0.5) / 2))
        if self.current != i:
            self.current = i
            self.setAccessibleName(self.scenes[i]["alt"])
            tone = self.scenes[i]["overlay"]
            css = "background:transparent;color:" + tone["text"] + ";border:none;"
            self.dot.setStyleSheet(css)
            self.status.setStyleSheet(css)
            self.retry.setStyleSheet(
                "QPushButton{%s border:1px solid %s;border-radius:5px} QPushButton:focus{border:3px solid %s}"
                % (css, tone["text"], tone["text"])
            )
            for j, b in enumerate(self.numbers):
                b.setStyleSheet(
                    "QPushButton{%s} QPushButton:focus{border:1px dashed %s}" % (css, tone["text"])
                )
        self.request()
        self.update()

    def go(self, n, manual=True, jump=False):
        if self.closed:
            return
        if manual:
            self.auto.stop()
        self.settle.stop()
        self.animation.stop()
        self.station = max(0, min(5, n))
        if not self.motion:
            self.station |= 1
        if jump or not self.motion or self.station == self.position:
            self.frame(self.station)
            return
        self.animation.setStartValue(self.position)
        self.animation.setEndValue(float(self.station))
        key = "dissolve_ms" if int(min(self.position, self.station)) % 2 else "title_reveal_ms"
        self.animation.setDuration(self.spec["auto"][key] if not manual else 330)
        self.animation.start()

    def step(self, direction):
        self.go(self.station + direction * (1 if self.motion else 2))

    def wheelEvent(self, e):
        px = e.pixelDelta().y()
        if px and self.motion:
            self.auto.stop()
            self.animation.stop()
            self.frame(self.position - px / 150.0)
            self.settle.start(120)
        else:
            self.auto.stop()
            self.delta += -e.angleDelta().y() if not px else -px * 2
            if abs(self.delta) >= 120:
                self.step(1 if self.delta > 0 else -1)
                self.delta = 0
        e.accept()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.settle.stop()
            self.dragging = False
            self.drag = (e.pos().y(), self.position, self.station)

    def mouseMoveEvent(self, e):
        if self.drag:
            dy = self.drag[0] - e.pos().y()
            if abs(dy) > 4 or self.dragging:
                if not self.dragging:
                    self.drag = (self.drag[0], self.position, self.station)
                self.dragging = True
                self.auto.stop()
                self.animation.stop()
                if self.motion:
                    self.frame(self.drag[1] + min(1, max(-1, dy / 115.0)))

    def mouseReleaseEvent(self, e):
        if self.drag:
            y, start, n = self.drag
            self.drag = None
            dy = y - e.pos().y()
            if abs(dy) >= min(65, 0.18 * self.height()):
                self.go(n + (1 if dy > 0 else -1) * (1 if self.motion else 2))
            elif self.dragging or abs(dy) > 4:
                self.go(n)

    def eventFilter(self, obj, e):
        if obj is self.parent():
            if e.type() == C.QEvent.Resize:
                self.setGeometry(obj.rect())
            elif e.type() == C.QEvent.Show:
                self.raise_()
            elif e.type() == getattr(C.QEvent, "ScreenChangeInternal", 216):
                self.resizeTimer.start(80)
        elif e.type() == C.QEvent.KeyPress:
            if e.key() in (Qt.Key_Return, Qt.Key_Enter):
                obj.click()
                return True
            return self.navigation(e.key())
        return False

    def navigation(self, key):
        if key in (Qt.Key_Up, Qt.Key_PageUp, Qt.Key_Right):
            self.step(-1)
        elif key in (Qt.Key_Down, Qt.Key_PageDown, Qt.Key_Left):
            self.step(1)
        elif key in (Qt.Key_Home, Qt.Key_End, Qt.Key_1, Qt.Key_2, Qt.Key_3):
            self.go(
                {Qt.Key_Home: 0, Qt.Key_End: 5, Qt.Key_1: 1, Qt.Key_2: 3, Qt.Key_3: 5}[key], jump=True
            )
        else:
            return False
        return True

    def focusNextPrevChild(self, forward):
        buttons = [b for b in [self.enter, self.retry] + self.numbers if b.isVisible()]
        if not buttons:
            return False
        focused = W.QApplication.focusWidget()
        i = buttons.index(focused) if focused in buttons else 0
        buttons[(i + (1 if forward else -1)) % len(buttons)].setFocus(Qt.TabFocusReason)
        return True

    def keyPressEvent(self, e):
        if not self.navigation(e.key()):
            super().keyPressEvent(e)

    def resizeEvent(self, e):
        w, h = self.width(), self.height()
        small = w < 760
        pad = max(10, int(0.034 * w))
        self.narrow = w / h < 1.04
        self.base = h - max(58, int(0.14 * h))
        f = font("IBMPlexSansArabic-SemiBold", max(13, min(28, w * 0.0128)) if not small else 13)
        self.status.setFont(f)
        self.dot.setFont(f)
        self.enter.setFont(font("IBMPlexSansArabic-SemiBold", max(14, min(26, w * 0.012))))
        self.retry.setFont(font("IBMPlexSansArabic-SemiBold", 14))
        bh = max(48, int(f.pixelSize() * 3.15))
        y = h - bh - max(12, int(0.043 * h))
        sw = max(G.QFontMetrics(f).horizontalAdvance(x) for x in self.spec["status"].values()) + 6
        bw = max(236, int(self.enter.font().pixelSize() * 16.8))
        if small:
            self.enter.setGeometry(pad, y, w - 2 * pad, bh)
            y -= bh + 8
            self.retry.setGeometry(w - pad - 123, y - 44, 123, 40)
        else:
            self.enter.setGeometry(pad, y, bw, bh)
            self.retry.setGeometry(w - pad - 132, y - 48, 132, 42)
        self.dot.setGeometry(w - pad - 21, y, 21, bh)
        self.status.setGeometry(w - pad - 23 - sw, y, sw, bh)
        step = max(31, min(70, int(w * 0.039))) if small else max(42, min(72, int(w * 0.033)))
        start = pad if small else int(w / 2 - 1.5 * step)
        for j, b in enumerate(self.numbers):
            b.setFont(f)
            b.setGeometry(start + (2 - j) * step, y, step, bh)
        self.resizeTimer.start(100)

    def paintEvent(self, e):
        p = G.QPainter(self)
        p.setRenderHints(
            G.QPainter.Antialiasing | G.QPainter.SmoothPixmapTransform | G.QPainter.TextAntialiasing
        )
        w, h = self.width(), self.height()
        x = self.position
        i = int(x / 2)
        frac = x - 2 * i
        self.paintScene(p, i, min(frac, 1), 1)
        if frac > 1 and i < 2:
            self.paintScene(p, i + 1, 0, frac - 1)
        tone = self.scenes[self.current]["overlay"]
        p.setPen(G.QColor(tone["text"]))
        for j, b in enumerate(self.numbers):
            active = j == self.current
            width = b.width() * (0.85 if active else 0.46)
            col = tint(tone["accent"] if active else tone["text"], 1 if active else 0.6)
            p.fillRect(
                C.QRectF(
                    b.x() + (b.width() - width) / 2, b.y() + b.height() * 0.83, width, 3 if active else 1
                ),
                col,
            )
        if x < 0.9 and self.motion and w > 550 and h > 430:
            p.setOpacity(1 - x)
            p.setFont(font("IBMPlexSansArabic-SemiBold", 14))
            rect = C.QRectF(w / 2 - 107, h * 0.80 - 18, 214, 36)
            p.setBrush(tint("#251609", 0.76))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(rect, 18, 18)
            p.setPen(Qt.white)
            p.drawText(rect, Qt.AlignCenter, "مرّر للأسفل لإظهار العنوان  ↓")
        p.end()

    def paintScene(self, p, i, a, opacity):
        s = self.scenes[i]
        w, h = self.width(), self.height()
        c = s["overlay"]["gradient"]
        p.save()
        p.setOpacity(opacity)
        img = self.images.get(i)
        wide = w / h > 16 / 9
        narrow = self.narrow
        if not img or img[1].isNull() or wide:
            grad = G.QLinearGradient(0, 0, w, h)
            grad.setColorAt(0, G.QColor(c).darker(125))
            grad.setColorAt(1, G.QColor(c))
            p.fillRect(self.rect(), grad)
        if img and not img[1].isNull():
            pix = img[1]
            ih = h if not narrow else max(h * 0.80, w * 9 / 16)
            iw = ih * 16 / 9
            left = min(0, (w - iw) * (0.2 if narrow else s["focal"][0]))
            p.drawPixmap(C.QRectF(left, 0, iw, ih), pix, C.QRectF(pix.rect()))
            if wide:
                grad = G.QLinearGradient(iw * 0.58, 0, iw, 0)
                grad.setColorAt(0, tint(c, 0))
                grad.setColorAt(1, tint(c, 1))
                p.fillRect(C.QRectF(iw * 0.58, 0, w - iw * 0.58, h), grad)
        x, y = s["titleAnchor"]
        x, y = (w * 0.5, h * 0.64) if narrow else (w * x, h * y)
        if narrow or w < 760:
            grad = G.QLinearGradient(0, h * 0.42, 0, h * 0.8)
            grad.setColorAt(0, tint(c, 0))
            grad.setColorAt(1, tint(c, 1))
            p.fillRect(self.rect(), grad)
        else:
            glow(
                p,
                x,
                y,
                0.37 * w,
                0.44 * h,
                "#03191c" if i == 2 else "#ffedcb",
                (0.86 if i == 2 else 0.48) * a,
            )
            grad = G.QLinearGradient(0, h, 0, h * 0.77)
            grad.setColorAt(0, tint(c, 0.94))
            grad.setColorAt(0.35, tint(c, 0.62))
            grad.setColorAt(1, tint(c, 0))
            p.fillRect(self.rect(), grad)
        glow(p, w * 0.81, h * 0.97, w * 0.55, h * 0.21, c, 0.88)
        glow(p, w * 0.5, h * 0.936, w * 0.14, h * 0.14, c, 0.72)
        glow(p, w * 0.9, 0, w * 0.46, h * 0.23, c, 0.94 if i == 2 else 0.65)
        if narrow:
            glow(p, w * 0.5, h * 0.05, w * 0.52, h * 0.135, c, 0.98)
        pad = min(w, h) * 0.017
        p.setPen(tint(s["overlay"]["accent"], 0.24))
        p.drawRect(C.QRectF(pad, pad, w - 2 * pad, h - 2 * pad))
        brand = font("Amiri-Bold", max(20, min(w * 0.021, h * 0.055)))
        name = "المكتبة الشيعية الشاملة"
        label = G.QFontMetrics(brand).horizontalAdvance(name) + 6
        size = max(32, min(w * 0.031, h * 0.08))
        right = (w + label + size) / 2 if narrow else w * 0.966
        top = max(12, h * 0.041)
        self.logo.render(p, C.QRectF(right - size, top, size, size))
        p.setPen(G.QColor(s["overlay"]["text"]))
        p.setFont(brand)
        p.drawText(
            C.QRectF(right - size - 10 - label, top - size * 0.35, label, size * 1.7),
            Qt.AlignCenter,
            name,
        )
        if a:
            p.setOpacity(opacity * a)
            y += 16 * (1 - a)
            px = min(w * 0.091, h * 0.052) if narrow else min(w * (0.0534, 0.0488, 0.052)[i], h * 0.132)
            p.setFont(font("Amiri-Bold", px))
            rect = C.QRectF(x - w * 0.37, y - px * 1.3, w * 0.74, px * 2.6)
            p.setPen(tint("#000000" if i == 2 else "#ffebcf", 0.72))
            p.drawText(rect.translated(0, 2), Qt.AlignCenter, s["title"])
            p.setPen(G.QColor(s["textColor"]))
            p.drawText(rect, Qt.AlignCenter, s["title"])
            self.ornaments[i].render(p, C.QRectF(x - px * 0.65, y - px * 1.63, px * 1.3, px * 0.56))
            metal = s["overlay"]["accent"]
            p.translate(x, y + px * 1.35)
            p.setPen(tint(metal, 0.68))
            for side in [-1, 1]:
                p.drawLine(C.QPointF(side * px * 0.34, 0), C.QPointF(side * px * 1.62, 0))
            p.rotate(45)
            p.fillRect(C.QRectF(-px * 0.052, -px * 0.052, px * 0.104, px * 0.104), G.QColor(metal))
        p.restore()
