"""Transient search sessions. Providers must reply on the GUI thread."""
from collections import namedtuple
from time import monotonic
import random
import unicodedata
from qtpy import QtCore as C, QtNetwork as N
from .transport import Client, inspect_reply

Ref = namedtuple("Ref", "source edition volume page")
Hit = namedtuple("Hit", "ref title printed snippet field")
Page = namedtuple("Page", "ref body foot previous following printed", defaults=("", None, None, ""))
Query = namedtuple("Query", "text mode cursor limit")
Capabilities = namedtuple(
    "Capabilities",
    "search read browse toc coverage modes",
    defaults=(False, False, False, False, "unknown", ("phrase",)),
)
NAMES = {"abl": "مكتبة أهل البيت", "eshia": "مدرسة الفقاهة"}
ERRORS = {
    "unverified": "لم يثبت الإذن أو إمكان الربط المباشر",
    "offline": "تعذّر الاتصال",
    "tls": "تعذّر التحقق من الشهادة",
    "rate": "بلغت الطلبات حدّ الخدمة",
    "blocked": "المصدر يمنع الطلب أو يشترط تسجيل الدخول",
    "schema": "استجابة غير مطابقة",
    "gone": "المرجع غير متاح. حدّث النتائج",
    "mode": "هذا النمط غير مدعوم",
    "cancelled": "أُلغي الطلب",
    "limit": "بلغت حد النتائج المعروضة. ضيّق نطاق البحث.",
}


class Restricted:
    """No approved API contract yet. No traffic, even to a home page."""

    def probe(self, request, reply):
        reply(None, "unverified")

    browse = search = read_page = toc = probe

    def cancel(self):
        pass


class Ahlulbayt(Restricted):
    name = "abl"


class Eshia(Restricted):
    name = "eshia"


def highlights(text, query, flexible=False):
    def normalized(s):
        chars, spans = [], []
        offset = 0
        for c in s:
            end = offset + (2 if ord(c) > 65535 else 1)
            if flexible and (unicodedata.category(c) in ("Mn", "Me") or c == "ـ"):
                if spans:
                    spans[-1][1] = end
            else:
                chars.append({"ک": "ك", "ی": "ي"}.get(c, c) if flexible else c)
                spans.append([offset, end])
            offset = end
        return "".join(chars), spans

    raw, spans = normalized(text)
    needle = normalized(query)[0]
    result = []
    pos = 0
    while needle and len(result) < 128:
        i = raw.find(needle, pos)
        if i < 0:
            break
        pos = i + len(needle)
        while pos < len(raw) and unicodedata.category(raw[pos]) in ("Mn", "Me"):
            pos += 1
        result.append((spans[i][0], spans[pos - 1][1]))
    return result


def valid_ref(ref, source):
    return (
        isinstance(ref, Ref)
        and ref.source == source
        and all(isinstance(x, str) and 0 < len(x) <= 160 and x.isprintable() for x in ref)
    )


def checked_page(page, ref):
    if not isinstance(page, Page) or page.ref != ref:
        return False
    for target in (page.previous, page.following):
        if target is not None and (not valid_ref(target, ref.source) or target.edition != ref.edition):
            return False
    return (
        all(isinstance(x, str) for x in (page.body, page.foot, page.printed))
        and len(page.printed) <= 48
        and 0 < len(page.body) + len(page.foot) <= 48000
        and not page.body.lstrip().lower().startswith(("%pdf", "<html", "<!doctype"))
    )


def batch(data, source):
    hits, cursor = data
    if cursor is not None and (not isinstance(cursor, str) or not 0 < len(cursor) <= 256):
        raise ValueError()
    if not isinstance(hits, (list, tuple)) or len(hits) > 15:
        raise ValueError()
    for hit in hits:
        if (
            not isinstance(hit, Hit)
            or not valid_ref(hit.ref, source)
            or hit.field not in ("body", "foot", "title")
            or not hit.title
            or not all(
                isinstance(x, str) and len(x) <= limit
                for x, limit in [(hit.title, 320), (hit.printed, 48), (hit.snippet, 560)]
            )
        ):
            raise ValueError()
    return hits, cursor


class Calls(C.QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.jobs = {}

    def cancel(self, key=None):
        for k in list(self.jobs):
            if key is None or key == k:
                timer, _, abort = self.jobs.pop(k)
                self.killTimer(timer)
                if callable(abort):
                    abort()

    def timerEvent(self, event):
        for key, (timer, receive, _) in list(self.jobs.items()):
            if event.timerId() == timer:
                self.cancel(key)
                receive(None, "offline")
                return
        super().timerEvent(event)

    def call(self, key, send, request, receive, ms=15500):
        self.cancel(key)
        job = [self.startTimer(ms, C.Qt.PreciseTimer), receive, None]
        self.jobs[key] = job

        def answer(data=None, error=None):
            if self.jobs.get(key) is not job:
                return
            job[2] = None
            self.cancel(key)
            receive(data, error)

        try:
            abort = send(request, answer)
            if self.jobs.get(key) is job:
                job[2] = abort
        except Exception:
            answer(None, "schema")


class Coordinator(Calls):
    changed = C.Signal(str)

    def __init__(self, sources=None, timeout=8000, parent=None):
        super().__init__(parent)
        self.sources = {s.name: s for s in (sources or [Ahlulbayt(), Eshia()])}
        self.timeout = timeout
        self.caps = {k: Capabilities() for k in self.sources}
        self.errors = {}
        self.pending = set()
        self.state = "checking"
        self.retry = C.QTimer(self)
        self.retry.setSingleShot(True)
        self.retry.timeout.connect(self.network_up)
        self.attempt = 0
        self.sleeping = False
        self.monitor = None

    def start(self, keys=None):
        if self.sleeping:
            return
        self.retry.stop()
        keys = set(self.sources if keys is None else keys)
        self.pending.update(keys)
        self.update()
        for k in sorted(keys):
            self.call(
                k,
                self.sources[k].probe,
                None,
                lambda data, error, k=k: self.probed(k, data, error),
                self.timeout,
            )

    def probed(self, k, data, error):
        self.pending.discard(k)
        valid = (
            isinstance(data, Capabilities)
            and all(type(x) is bool for x in data[:4])
            and isinstance(data.modes, tuple)
        )
        self.caps[k] = data if valid and not error else Capabilities()
        self.errors[k] = error or (None if valid else "unverified")
        self.update()

    def problem(self, k, error):
        if error in ("offline", "tls", "blocked", "rate", "schema"):
            self.cancel(k)
            self.probed(k, None, error)

    def update(self):
        n = sum(x.search for x in self.caps.values())
        retryable = [k for k in self.sources if self.errors.get(k) in ("offline", "rate")]
        self.state = (
            "checking"
            if self.pending
            else "ready"
            if n == 2
            else "partial"
            if n
            else "offline"
            if all(self.errors.get(k) == "offline" for k in self.sources)
            else "unverified"
        )
        if not self.pending and retryable and not self.sleeping:
            if self.monitor is None:
                self.monitor = N.QNetworkConfigurationManager(self)
                self.monitor.onlineStateChanged.connect(self.network_up)
            delay = [5, 15, 30, 60, 120][min(4, self.attempt)]
            if self.attempt >= 4:
                delay += random.randint(0, 10)
            until = max(getattr(self.sources[k], "until", 0) for k in retryable)
            self.retry.start(int(min(2100000, max(delay, until - monotonic())) * 1000))
            self.attempt += 1
        elif not retryable:
            self.attempt = 0
            self.retry.stop()
        self.changed.emit(self.state)

    def network_up(self, online=True):
        if online and not self.pending and not self.sleeping:
            keys = [
                k
                for k in self.sources
                if self.errors.get(k) in ("offline", "rate")
                and monotonic() >= getattr(self.sources[k], "until", 0)
            ]
            if keys:
                self.start(keys)

    def cancel_startup(self):
        self.cancel()
        self.pending.clear()
        self.update()

    def stop(self):
        self.sleeping = True
        self.cancel()
        self.pending.clear()
        self.retry.stop()


class Results(Calls):
    changed = C.Signal()

    def __init__(self, coordinator, parent=None):
        super().__init__(parent)
        self.c = coordinator
        self.clear()

    def clear(self):
        self.cancel()
        self.hits = []
        self.query = ""
        self.pending = set()
        self.errors = {}
        self.cursors = {}
        self.seen = set()
        self.page = None
        self.page_error = None
        self.selected = ()
        self.mode = "phrase"
        self.browsing = False

    def close(self):
        self.clear()

    def search(self, text, keys=None, mode="phrase", browse=False):
        self.clear()
        if (not browse and not text.strip()) or len(text) > 512:
            self.changed.emit()
            return
        self.query = text
        self.mode = mode
        self.browsing = browse
        self.selected = tuple(keys or self.c.sources)
        self.pending = set(self.selected)
        for k in self.selected:
            self.fetch(k)
        self.changed.emit()

    def fetch(self, k):
        src = self.c.sources[k]
        caps = self.c.caps[k]
        self.pending.add(k)
        self.errors.pop(k, None)
        if not (caps.browse if self.browsing else caps.search):
            self.arrived(k, None, self.c.errors.get(k) or "unverified")
        elif not self.browsing and self.mode not in caps.modes:
            self.arrived(k, None, "mode")
        else:
            self.call(
                k,
                src.browse if self.browsing else src.search,
                Query(self.query, self.mode, self.cursors.get(k), 15),
                lambda data, err: self.arrived(k, data, err),
            )

    def arrived(self, k, data, err):
        self.pending.discard(k)
        if not err:
            try:
                hits, cursor = batch(data, k)
                if cursor and cursor == self.cursors.get(k):
                    raise ValueError()
                for hit in hits:
                    if len(self.seen) >= 150:
                        err = "limit"
                        break
                    if hit.ref not in self.seen:
                        self.hits.append(hit)
                        self.seen.add(hit.ref)
                self.cursors[k] = cursor
            except (ValueError, TypeError, AttributeError):
                err = "schema"
        if err:
            self.errors[k] = err
            self.c.problem(k, err)
        self.changed.emit()

    def more(self):
        for k, cursor in list(self.cursors.items()):
            if cursor and k not in self.pending and k not in self.errors and len(self.hits) < 150:
                self.fetch(k)
        self.changed.emit()

    def interrupt(self, k):
        self.cancel(k)
        self.pending.discard(k)
        self.errors[k] = "cancelled"
        self.changed.emit()

    def read(self, ref):
        self.cancel("page")
        self.page = None
        self.page_error = None
        k = ref.source
        if k not in self.c.sources or not valid_ref(ref, k) or not self.c.caps[k].read:
            self.page_error = self.c.errors.get(k) or "unverified"
        else:

            def receive(data, error):
                if not error and checked_page(data, ref):
                    self.page = data
                else:
                    self.page_error = error or "schema"
                    self.c.problem(k, self.page_error)
                self.changed.emit()

            self.call("page", self.c.sources[k].read_page, ref, receive)
        self.changed.emit()
