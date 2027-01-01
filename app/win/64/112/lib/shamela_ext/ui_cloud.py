"""Isolated Qt search/reader. Native local widgets never receive cloud input."""
import os
from pathlib import Path
from qtpy import QtCore as C, QtWidgets as W, QtGui as G
from .cloud import Coordinator, Results, NAMES, ERRORS, highlights, Ref, batch
from . import ui_reader_icons as icons, ui_design_tokens as design

Qt = C.Qt
BOTH = "نصوص المكتبتين"
LOCAL = "المكتبة المحلية"


def label(text=""):
    widget = W.QLabel(text)
    widget.setTextFormat(Qt.PlainText)
    widget.setWordWrap(True)
    return widget


def button(text, fn):
    b = W.QPushButton(text)
    b.setAutoDefault(False)
    b.clicked.connect(lambda: fn())
    return b


def line():
    edit = W.QLineEdit()
    edit.setMaxLength(512)
    edit.setInputMethodHints(Qt.ImhNoPredictiveText)
    edit.setPlaceholderText(BOTH)
    edit.setAccessibleName(BOTH)
    edit.setDragEnabled(False)
    return edit


class Panel(W.QDialog):
    def __init__(self, coordinator, parent=None):
        super().__init__(parent)
        self.setWindowTitle("البحث والقراءة المباشرة")
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(915, 565)
        self.setFont(icons.plex_font(16))
        self.c = coordinator
        self.session = Results(self.c, self)
        self.tabs = W.QTabWidget()
        self.results, self.reader = W.QWidget(), W.QWidget()
        self.tabs.addTab(self.results, "نتائج البحث")
        self.tabs.addTab(self.reader, "قراءة الصفحة")
        self.tabs.setTabEnabled(1, False)
        root = W.QVBoxLayout(self)
        root.addWidget(self.tabs)
        layout = W.QVBoxLayout(self.results)
        layout.setContentsMargins(20, 18, 20, 16)
        form = W.QHBoxLayout()
        self.edit = line()
        self.edit.returnPressed.connect(self.run)
        self.scope = W.QComboBox()
        self.scope.addItems([BOTH] + list(NAMES.values()))
        self.scope.setAccessibleName("نطاق البحث")
        self.mode = W.QComboBox()
        for code, name in [
            ("phrase", "العبارة"),
            ("all", "كل الكلمات"),
            ("any", "أي كلمة"),
            ("exclude", "الاستبعاد"),
            ("foot", "الحاشية"),
            ("flex", "مطابقة مرنة"),
        ]:
            self.mode.addItem(name, code)
        self.mode.setAccessibleName("طريقة المطابقة")
        self.search_button = button("بحث", self.run)
        self.browse_button = button("تصفّح", self.browse)
        for w in (
            self.scope,
            self.mode,
            self.edit,
            self.search_button,
            self.browse_button,
        ):
            form.addWidget(w, 1 if w is self.edit else 0)
        layout.addLayout(form)
        self.info = {}
        self.actions = {}
        for k, title in NAMES.items():
            row = W.QHBoxLayout()
            name = label(title)
            name.setMinimumWidth(160)
            row.addWidget(name)
            self.info[k] = label()
            row.addWidget(self.info[k], 1)
            self.actions[k] = button("إلغاء", lambda k=k: self.action(k))
            row.addWidget(self.actions[k])
            layout.addLayout(row)
        self.summary = label()
        layout.addWidget(self.summary)
        self.list = W.QListWidget()
        self.list.setWordWrap(True)
        self.list.setSpacing(4)
        self.list.setAccessibleName("مواضع النتائج")
        self.list.itemActivated.connect(self.open_hit)
        layout.addWidget(self.list, 1)
        self.notice = W.QWidget()
        notice = W.QVBoxLayout(self.notice)
        notice.setAlignment(Qt.AlignCenter)
        mark = label()
        mark.setPixmap(G.QIcon(str(Path(__file__).parent / "branding" / "quill.png")).pixmap(64, 64))
        mark.setAlignment(Qt.AlignCenter)
        notice.addWidget(mark)
        self.empty = label()
        self.empty.setFont(icons.amiri_font(29))
        self.empty.setAlignment(Qt.AlignCenter)
        notice.addWidget(self.empty)
        desc = label("يمكنك البحث في كتبك المحفوظة. لن تنتقل عبارة البحث إلى السجل المحلي.")
        desc.setAlignment(Qt.AlignCenter)
        notice.addWidget(desc)
        local = button("الانتقال إلى البحث المحلي", self.use_local)
        local.setVisible(hasattr(parent, "_direct_access"))
        notice.addWidget(local, 0, Qt.AlignHCenter)
        layout.addWidget(self.notice, 1)
        foot = W.QHBoxLayout()
        self.coverage = label("نطاق التغطية غير مؤكّد")
        foot.addWidget(self.coverage, 1)
        self.more = button("نتائج أخرى", self.session.more)
        foot.addWidget(self.more)
        foot.addWidget(button("إغلاق", self.close))
        layout.addLayout(foot)
        read = W.QVBoxLayout(self.reader)
        self.citation = label()
        self.citation.setFont(icons.plex_font(17, 600))
        self.body = W.QPlainTextEdit()
        self.body.setReadOnly(True)
        self.body.setUndoRedoEnabled(False)
        self.body.setFont(icons.amiri_font(24))
        self.body.setAccessibleName("النص والحاشية")
        read.addWidget(self.citation)
        read.addWidget(self.body)
        nav = W.QHBoxLayout()
        self.back = button("العودة إلى النتائج", self.return_to_results)
        self.prev = button("السابق", lambda: self.read(self.session.page.previous))
        self.next = button("التالي", lambda: self.read(self.session.page.following))
        self.toc = button("الفهرس والأجزاء", self.show_toc)
        self.contents = W.QComboBox()
        self.contents.setMinimumContentsLength(12)
        self.contents.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.contents.activated.connect(self.select_toc)
        for w in (self.back, self.prev, self.next, self.toc, self.contents):
            nav.addWidget(w)
        read.addLayout(nav)
        self.contents.setVisible(False)
        self.session.changed.connect(self.render)
        self.destroyed.connect(self.session.close)
        self.c.changed.connect(self.status)
        self.scope.currentIndexChanged.connect(self.status)
        if design.is_design_layer_enabled():
            t = design.get_tokens(palette=self.palette())
            self.setStyleSheet(
                """
                QDialog,QTabWidget::pane { background:%(paper)s; border:none; }
                QLabel { color:%(ink)s; }
                QTabBar::tab {padding:10px 19px; color:%(secondary)s; background:%(app_bg)s;}
                QTabBar::tab:selected {color:%(accent)s; background:%(paper)s; border-bottom:3px solid %(accent)s;}
                QLineEdit, QComboBox, QListWidget, QPlainTextEdit {
                    padding:7px; background:%(paper)s; color:%(ink)s; border:1px solid %(border)s; border-radius:5px;
                }
                QLineEdit:focus, QComboBox:focus, QListWidget:focus {border:1px solid %(accent)s;}
                QListWidget::item {padding:10px; border-bottom:1px solid %(border)s;}
                QListWidget::item:selected {background:%(selection)s; color:%(ink)s;}
            """
                % t
            )
        for w in self.findChildren(W.QPushButton):
            design.style_push_button(
                w, variant="primary" if w in (local, self.search_button) else "secondary"
            )
        self.rendered = None
        self.title = ""
        self.ref = None
        self.render()

    def use_local(self):
        self.close()
        self.parentWidget()._direct_access.choose(3)

    def status(self, *_):
        r = self.session
        for k, text in self.info.items():
            caps = self.c.caps[k]
            err = r.errors.get(k) or self.c.errors.get(k)
            pending = k in r.pending
            msg = (
                "جارٍ البحث…"
                if pending
                else "جارٍ التحقق…"
                if k in self.c.pending
                else ERRORS.get(err, "غير متاح")
                if err
                else "البحث {} • القراءة {} • التصفّح {}".format(
                    *("متاح" if x else "غير مؤكد" for x in caps[:3])
                )
            )
            text.setText(msg)
            b = self.actions[k]
            b.setText(
                "إلغاء"
                if pending
                else "إعادة البحث"
                if k in r.errors and (caps.search or caps.browse)
                else "تحقّق"
            )
            b.setEnabled(
                pending
                or (
                    k not in self.c.pending
                    and err not in ("tls", "blocked", "schema", "rate", "unverified")
                )
            )
        i = self.scope.currentIndex()
        caps = [self.c.caps[list(NAMES)[i - 1]]] if i else list(self.c.caps.values())
        search = any(c.search for c in caps)
        browse = any(c.browse for c in caps)
        for w in (self.edit, self.mode, self.search_button):
            w.setEnabled(search)
        self.browse_button.setEnabled(browse)
        available = bool(search or browse or r.hits or r.pending)
        self.list.setVisible(available)
        self.summary.setVisible(available)
        self.more.setVisible(available)
        self.notice.setVisible(not available)
        self.empty.setText(
            "جارٍ التحقق من الخدمة" if self.c.pending else "البحث المباشر غير متاح حاليًا"
        )
        self.coverage.setText(
            "نطاق التغطية غير مؤكّد"
            if any(c.coverage != "complete" for c in self.c.caps.values())
            else "وفق جرد المصدرين"
        )

    def action(self, k):
        if k in self.session.pending:
            self.session.interrupt(k)
        elif k in self.session.errors and (self.c.caps[k].search or self.c.caps[k].browse):
            self.session.fetch(k)
            self.status()
        else:
            self.session.errors.pop(k, None)
            self.c.start([k])

    def run(self):
        self.submit(self.edit.text())

    def browse(self):
        self.submit("", browse=True)

    def submit(self, text, browse=False):
        self.edit.setText(text)
        self.list.clear()
        self.return_to_results()
        self.ref = None
        self.title = ""
        index = self.scope.currentIndex()
        keys = None if not index else [list(NAMES)[index - 1]]
        self.session.search(text, keys, self.mode.currentData(), browse)
        self.render()

    def open_hit(self, item):
        if item is None:
            return
        hit = self.session.hits[self.list.row(item)]
        self.title = hit.title
        self.read(hit.ref)

    def read(self, ref):
        if not ref:
            return
        self.session.cancel("toc")
        self.contents.hide()
        self.contents.clear()
        self.ref = ref
        self.rendered = None
        self.body.clear()
        self.tabs.setTabEnabled(1, True)
        self.tabs.setCurrentIndex(1)
        self.session.read(ref)

    def show_toc(self):
        ref = self.ref

        def received(data, error):
            try:
                entries, cursor = batch(data, ref.source)
                if error or any(x.ref.edition != ref.edition for x in entries):
                    raise ValueError()
            except (ValueError, TypeError, AttributeError):
                self.citation.setText("تعذّر التحقق من الفهرس")
                return
            self.contents.clear()
            for x in entries:
                self.contents.addItem("{} • {} • {}".format(x.title, x.ref.volume, x.printed), x.ref)
            self.contents.show()

        self.session.call("toc", self.c.sources[ref.source].toc, ref, received)

    def select_toc(self, index):
        target = self.contents.itemData(index)
        if target:
            self.read(Ref(*target))

    def return_to_results(self):
        self.session.cancel("page")
        self.session.cancel("toc")
        self.session.page = None
        self.session.page_error = None
        self.ref = self.rendered = None
        self.body.clear()
        self.contents.clear()
        self.citation.clear()
        self.tabs.setCurrentIndex(0)
        self.tabs.setTabEnabled(1, False)
        self.list.setFocus()

    def render(self):
        self.status()
        r = self.session
        self.summary.setText(
            ("وصلت {} صفحة • ".format(len(r.hits)) if r.hits else "")
            + (
                "في انتظار بقية النتائج"
                if r.pending
                else "لم يكتمل البحث في النطاق المختار"
                if r.errors
                else "لا توجد نتائج"
                if r.selected and not r.hits
                else ""
                if r.hits
                else "اكتب عبارة أو اختر التصفّح"
            )
        )
        self.more.setEnabled(
            len(r.hits) < 150
            and any(v and k not in r.errors and k not in r.pending for k, v in r.cursors.items())
        )
        for hit in r.hits[self.list.count() :]:
            ref = hit.ref
            item = W.QListWidgetItem(
                "{}  ·  {}  ·  الطبعة {}  ·  ج {}  ·  ص {}\n{}{}".format(
                    NAMES[ref.source],
                    hit.title,
                    ref.edition,
                    ref.volume,
                    hit.printed or ref.page,
                    "حاشية • " if hit.field == "foot" else "",
                    hit.snippet,
                )
            )
            self.list.addItem(item)
        if not self.ref:
            return
        p = r.page
        self.prev.setEnabled(bool(p and p.previous))
        self.next.setEnabled(bool(p and p.following))
        self.toc.setEnabled(bool(p and self.c.caps[self.ref.source].toc))
        if p is None:
            self.citation.setText(ERRORS.get(r.page_error, "جارٍ طلب الصفحة…"))
            return
        if self.rendered == p.ref:
            return
        ref = self.rendered = p.ref
        self.citation.setText(
            "{}   •   {}   •   الطبعة {}   •   الجزء {}   •   الصفحة {}   [{}]".format(
                NAMES[ref.source], self.title, ref.edition, ref.volume, p.printed or ref.page, ref.page
            )
        )
        self.body.setPlainText(p.body + ("\n\nالحاشية\n" + p.foot if p.foot else ""))
        selections = []
        if r.mode in ("phrase", "flex", "foot"):
            # Match only actual text. Exclude the injected footnote heading.
            ranges = []
            for prefix, content in (("", p.body), (p.body + "\n\nالحاشية\n", p.foot)):
                if not prefix and r.mode == "foot":
                    continue
                offset = len(prefix.replace("\r\n", "\n").encode("utf-16-le")) // 2
                ranges.extend(
                    (offset + a, offset + b)
                    for a, b in highlights(content.replace("\r\n", "\n"), r.query, r.mode == "flex")
                )
            for start, end in ranges:
                mark = W.QTextEdit.ExtraSelection()
                mark.cursor = self.body.textCursor()
                mark.cursor.setPosition(start)
                mark.cursor.setPosition(end, G.QTextCursor.KeepAnchor)
                mark.format.setBackground(G.QColor("#f8d689"))
                mark.format.setForeground(G.QColor("#241c0f"))
                selections.append(mark)
        self.body.setExtraSelections(selections)
        if selections:
            cursor = selections[0].cursor
            cursor.clearSelection()
            self.body.setTextCursor(cursor)
            self.body.centerCursor()

    def done(self, value):
        self.session.close()
        self.edit.setText("")
        self.list.clear()
        self.return_to_results()
        self.title = ""
        super().done(value)


def process():
    app = W.QApplication.instance()
    if app is None:
        return
    if not hasattr(app, "_direct"):
        c = app._direct = Coordinator(parent=app)
        app.aboutToQuit.connect(c.stop)
        if os.environ.get("SHAMELA_DISABLE_CLOUD") == "1":
            c.stop()
            c.state = "unverified"
        else:
            c.start()
    return app._direct


class Access(C.QObject):
    def __init__(self, win, c):
        super().__init__(win)
        self.win, self.c = win, c
        self.gallery = None
        self.panel = None
        self.scope = 0
        self.local = win.searchLine
        self.field = line()
        self.field.setFont(self.local.font())
        self.field.setStyleSheet(self.local.styleSheet())
        self.field.setFixedHeight(max(36, self.local.minimumHeight()))
        self.field.returnPressed.connect(self.submit)
        self.field.addAction(
            icons.make_icon("search", "#9aad9e", 16), W.QLineEdit.LeadingPosition
        ).triggered.connect(self.submit)
        self.stack = W.QStackedWidget()
        # Keep the native single-line toolbar geometry in either search mode.
        self.stack.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Fixed)
        self.stack.setFixedHeight(self.field.height())
        parent = self.local.parentWidget()
        if parent.layout().replaceWidget(self.local, self.stack) is None:
            raise RuntimeError("missing search layout")
        self.stack.addWidget(self.field)
        self.stack.addWidget(self.local)
        self.local.installEventFilter(self)
        self.stack.setMaximumWidth(max(150, self.local.maximumWidth()))
        self.stack.setMinimumWidth(100)
        menu = win.searchModeButton.menu()
        if menu is None:
            menu = W.QMenu(win.searchModeButton)
            win.searchModeButton.setMenu(menu)
        for action in menu.actions():
            if not action.isSeparator():
                action.triggered.connect(lambda: self.choose(3))
        menu.addSeparator()
        for i, name in enumerate([BOTH] + list(NAMES.values()) + [LOCAL]):
            menu.addAction(name).triggered.connect(lambda checked=False, i=i: self.choose(i))
        menu.addAction("تصفّح المكتبتين").triggered.connect(lambda: self.show_panel("", True))
        menu.addAction("تنزيل يدوي").triggered.connect(lambda: win._showAhlulbaytDownloader())
        menu.addMenu("مساعدة").addAction("إعادة عرض الافتتاح").triggered.connect(self.replay)
        win._cloud_open_book = self.from_catalog
        self.choose(0 if not c.sleeping else 3)

    def eventFilter(self, obj, e):
        if obj is self.local and e.type() == C.QEvent.Resize:
            self.stack.setMaximumWidth(max(150, self.local.maximumWidth()))
        return False

    def choose(self, i):
        self.scope = i
        self.field.setText("")
        self.stack.setCurrentWidget(self.local if i == 3 else self.field)
        if i != 3:
            self.field.setPlaceholderText(([BOTH] + list(NAMES.values()))[i])
        self.stack.currentWidget().setFocus()

    def submit(self):
        text = self.field.text()
        self.field.setText("")
        self.show_panel(text)

    def show_panel(self, text, browse=False):
        if self.panel is None:
            self.panel = Panel(self.c, self.win)
        p = self.panel
        p.scope.setCurrentIndex(self.scope if self.scope < 3 else 0)
        p.show()
        p.raise_()
        p.activateWindow()
        p.submit(text, browse)
        return p

    def from_catalog(self, row):
        src = self.c.sources.get(row["source"])
        resolve = getattr(src, "resolve_catalog", None)
        if not resolve or not self.c.caps[src.name].read:
            return False
        ref = resolve(row["primary_sid"], row["volume_ids"])
        if not ref or ref.source != src.name:
            return False
        panel = self.show_panel("")
        panel.title = row["title"]
        panel.read(ref)
        return True

    def replay(self):
        self.opening(False)

    def opening(self, first):
        from .ui_startup_gallery import Gallery

        if self.gallery is not None:
            return

        def leave():
            self.gallery = None
            if first and self.c.pending:
                self.c.cancel_startup()
                self.choose(3)
            elif first and self.c.state == "offline":
                self.choose(3)
            self.stack.currentWidget().setFocus()

        g = self.gallery = Gallery(self.win, leave, self.c.start)
        self.c.changed.connect(g.state)
        g.state(self.c.state)
        g.show()


def install(win):
    c = process()
    win._direct_access = access = Access(win, c)
    if not getattr(c, "opened", False):
        c.opened = True
        if os.environ.get("SHAMELA_DISABLE_GALLERY") != "1":
            access.opening(True)
