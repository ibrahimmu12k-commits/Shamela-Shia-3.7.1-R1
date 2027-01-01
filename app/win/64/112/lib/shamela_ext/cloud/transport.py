"""One approved route per operation. No disk cache, redirects, auth or compression."""
from time import monotonic, time
from email.utils import parsedate_to_datetime
from qtpy import QtCore as C, QtNetwork as N

LIMIT = 128 * 1024


def inspect_reply(status=200, mime="application/json", size=0, encoding="", disposition=""):
    if status in (401, 403):
        return "blocked"
    if status in (404, 410):
        return "gone"
    if status == 429:
        return "rate"
    if status >= 500 or status in (0, 408):
        return "offline"
    if (
        status != 200
        or mime.partition(";")[0].strip().lower() != "application/json"
        or size < 0
        or size > LIMIT
        or encoding.lower() not in ("", "identity")
        or disposition
    ):
        return "schema"
    return None


def retry_delay(value):
    try:
        n = int(value)
    except ValueError:
        try:
            n = parsedate_to_datetime(value).timestamp() - time()
        except (ValueError, TypeError, OverflowError, OSError):
            n = 120
    return max(5, n)


class Client(C.QObject):
    def __init__(self, host, routes, parent=None):
        super().__init__(parent)
        self.host, self.routes = host, dict(routes)
        self.net = N.QNetworkAccessManager(self)
        self.until = 0

    def send(self, operation, payload, reply):
        # No user-controlled URLs. Routes must be reviewed before they enter the build.
        path = self.routes.get(operation)
        if not path or not path.startswith("/") or "download" in path.lower():
            reply(None, "unverified")
            return
        url = C.QUrl("https://" + self.host + path)
        if not url.isValid() or url.host() != self.host or url.hasQuery() or url.hasFragment():
            reply(None, "blocked")
            return
        if monotonic() < self.until:
            reply(None, "rate")
            return
        R = N.QNetworkRequest
        req = R(url)
        for k, v in [
            (R.CacheLoadControlAttribute, R.AlwaysNetwork),
            (R.CacheSaveControlAttribute, False),
            (R.CookieLoadControlAttribute, R.Manual),
            (R.CookieSaveControlAttribute, R.Manual),
            (R.AuthenticationReuseAttribute, R.Manual),
            (R.RedirectPolicyAttribute, R.ManualRedirectPolicy),
        ]:
            req.setAttribute(k, v)
        req.setRawHeader(b"Accept", b"application/json")
        req.setRawHeader(b"Accept-Encoding", b"identity")
        req.setRawHeader(b"Cache-Control", b"no-store")
        req.setHeader(R.ContentTypeHeader, "application/json")
        self.until = monotonic() + 0.25
        r = self.net.get(req) if payload is None else self.net.post(req, C.QByteArray(payload))
        r.setReadBufferSize(8192)
        buf = bytearray()
        timer = C.QTimer(r)
        timer.setSingleShot(True)
        active = [True]

        def header(key):
            return bytes(r.rawHeader(key)).decode("latin1").strip()

        def finish(error=None, silent=False):
            if not active[0]:
                return
            active[0] = False
            timer.stop()
            if r.isRunning():
                r.abort()
            r.deleteLater()
            data = bytes(buf) if not error else None
            buf.clear()
            if not silent:
                reply(data, error)

        def receive():
            if not active[0]:
                return
            status = r.attribute(R.HttpStatusCodeAttribute) or 0
            if status == 429:
                self.until = monotonic() + retry_delay(header(b"Retry-After"))
            length = header(b"Content-Length")
            try:
                error = inspect_reply(
                    int(status),
                    header(b"Content-Type"),
                    int(length or 0),
                    header(b"Content-Encoding"),
                    header(b"Content-Disposition"),
                )
            except (TypeError, ValueError):
                error = "schema"
            if r.url() != url or error:
                finish(error or "schema")
                return
            while r.bytesAvailable():
                chunk = bytes(r.read(min(8192, LIMIT + 1 - len(buf))))
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > LIMIT or (len(buf) >= 5 and not buf.lstrip().startswith(b"{")):
                    finish("schema")
                    return

        def completed():
            if not active[0]:
                return
            receive()
            if active[0]:
                finish(
                    "offline"
                    if r.error() != N.QNetworkReply.NoError
                    else None
                    if buf.startswith(b"{")
                    else "schema"
                )

        r.sslErrors.connect(lambda *_: finish("tls"))
        r.metaDataChanged.connect(receive)
        r.readyRead.connect(receive)
        r.finished.connect(completed)
        timer.timeout.connect(lambda: finish("offline"))
        timer.start(15000)
        return lambda: finish("cancelled", True)
