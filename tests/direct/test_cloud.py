import unittest
from unittest.mock import Mock
from test_gallery import app, wait, pause
from qtpy import QtCore as C
from shamela_ext.cloud import (
    Coordinator,
    Results,
    Hit,
    Page,
    Ref,
    Capabilities,
    inspect_reply,
    highlights,
)


class Source:
    def __init__(self, name):
        self.name = name
        self.calls = []
        self.jobs = []
        self.cancels = 0

    def send(self, request, reply):
        self.calls.append(request)
        self.jobs.append(reply)
        return self.stop

    probe = search = read_page = browse = toc = send

    def stop(self):
        self.cancels += 1

    def respond(self, data=None, error=None):
        self.jobs.pop(0)(data, error)

    def hit(self, page="p7", edition="ed1"):
        return Hit(Ref(self.name, edition, "v2", page), "عنوان واحد", "٧", "مثال", "body")


class Contract(unittest.TestCase):
    def start(self, ready=True, timeout=1000):
        self.a, self.b = Source("abl"), Source("eshia")
        self.c = Coordinator([self.a, self.b], timeout)
        self.addCleanup(self.c.stop)
        self.c.start()
        self.assertEqual(len(self.a.jobs), 1)
        self.assertEqual(len(self.b.jobs), 1)
        self.r = Results(self.c)
        self.addCleanup(self.r.close)
        if ready:
            for s in (self.a, self.b):
                s.respond(Capabilities(True, True, True, True))
            self.assertEqual(self.c.state, "ready")

    def test_T07_network_recovery(self):
        self.start()
        self.r.search("اختبار")
        for s in (self.a, self.b):
            s.respond(None, "offline")
        self.assertEqual(self.c.state, "offline")
        self.c.network_up()
        self.assertEqual(self.a.calls[-1], None)
        self.a.respond(Capabilities(True, False))
        self.b.respond(Capabilities(False, True))
        self.assertEqual(self.c.state, "partial")
        self.assertEqual(len(self.a.calls), 3)

    def test_T08_first_page_without_waiting(self):
        self.start()
        self.r.search("طلب العلم")
        self.a.respond(([self.a.hit()], None))
        self.assertEqual(len(self.r.hits), 1)
        self.assertIn("eshia", self.r.pending)
        self.b.respond(None, "blocked")
        self.assertEqual(self.c.state, "partial")
        self.assertEqual(len(self.r.hits), 1)

    def test_T09_no_catalogue_filter(self):
        self.start()
        self.r.search("پژوهش", browse=True)
        self.a.respond(([self.a.hit("xyz", "outside4823")], None))
        self.assertEqual(self.r.hits[0].ref.edition, "outside4823")

    def test_T10_stale(self):
        self.start()
        self.r.search("قديم")
        self.r.search("جديد")
        self.assertEqual(self.a.cancels, 1)
        self.a.respond(([self.a.hit()], None))
        self.assertFalse(self.r.hits)
        self.r.close()
        self.a.respond(([self.a.hit()], None))
        self.assertFalse(self.r.hits)
        self.assertFalse(self.r.query)

    def test_T12_offsets(self):
        self.assertEqual(highlights("😀 العِـلْم", "العلم", True), [(3, 11)])
        self.assertEqual(highlights("کتاب", "كتاب", False), [])
        self.assertEqual(highlights("کتاب", "كتاب", True), [(0, 4)])
        self.assertFalse(highlights("هدية", "هديه", True))
        self.assertEqual(highlights("العِلْم", "العِلْم", False), [(0, 7)])

    def test_T13_bad_responses(self):
        for kwargs in [
            dict(mime="application/pdf"),
            dict(size=10000000),
            dict(encoding="gzip"),
            dict(disposition="attachment"),
            dict(status=302),
        ]:
            self.assertIsNotNone(inspect_reply(**kwargs))
        self.start()
        self.r.search("طلب")
        self.a.respond(([self.b.hit()], None))
        self.assertFalse(self.r.hits)
        self.assertEqual(self.r.errors["abl"], "schema")

    def test_T16_no_coverage_inference(self):
        self.start()
        self.assertEqual(self.c.caps["abl"].coverage, "unknown")
        self.assertFalse(Capabilities().search)
        self.r.read(self.a.hit().ref)
        self.a.respond(Page(self.a.hit("no").ref, "wrong"))
        self.assertIsNone(self.r.page)

    def test_T17_no_blind_retry(self):
        for code, reason in [
            (401, "blocked"),
            (403, "blocked"),
            (404, "gone"),
            (429, "rate"),
            (502, "offline"),
        ]:
            self.assertEqual(inspect_reply(status=code), reason)
        self.start(False)
        self.a.respond(None, "tls")
        self.b.respond(None, "blocked")
        self.c.network_up()
        self.assertFalse(self.a.jobs or self.b.jobs)
        self.assertEqual(self.c.state, "unverified")

    def test_T22_pages(self):
        self.start()
        self.r.search("اختبار")
        self.b.respond(([self.b.hit()], None))
        self.a.respond(([self.a.hit()], "1"))
        for i in range(1, 8):
            self.r.more()
            self.assertEqual(self.a.calls[-1].cursor, str(i))
            self.a.respond(([self.a.hit(), self.a.hit(str(i))], str(i + 1)))
        self.assertEqual(len(self.r.hits), 9)
        self.assertEqual(self.r.hits[0].ref.source, "eshia")
        self.assertEqual(len(self.b.calls), 2)

    def test_T25_deadline_and_cancel(self):
        self.start(False, 40)
        wait(lambda: self.c.state != "checking")
        self.a.respond(Capabilities(True, True))
        self.assertNotEqual(self.c.state, "ready")
        self.assertEqual(self.a.cancels, 1)
        self.c.start()
        self.c.cancel_startup()
        self.b.respond(Capabilities(True, True))
        self.assertFalse(self.c.caps["eshia"].search)


class Reader(unittest.TestCase):
    start = Contract.start

    def test_T11_reference_and_return(self):
        from shamela_ext.ui_cloud import Panel

        self.start()
        panel = Panel(self.c)
        panel.show()
        panel.submit("مثال")
        self.a.respond(([self.a.hit(), self.a.hit(edition="ed2")], None))
        self.b.respond(([], None))
        self.assertEqual(panel.list.count(), 2)
        panel.list.setCurrentRow(1)
        panel.open_hit(panel.list.currentItem())
        self.assertEqual(self.a.calls[-1].edition, "ed2")
        self.a.respond(Page(self.a.hit(edition="ed2").ref, "😀 مثال", "حاشية", printed="٧"))
        self.assertIn("ed2", panel.citation.text())
        self.assertTrue(panel.body.extraSelections())
        panel.back.click()
        self.assertEqual(panel.list.currentRow(), 1)
        panel.close()
        self.assertFalse(panel.session.hits)


class Transport(unittest.TestCase):
    def test_T13_capped_reply(self):
        from shamela_ext.cloud.transport import Client, N
        from qtpy import QtCore as C

        class Reply(C.QBuffer):
            metaDataChanged = C.Signal()
            finished = C.Signal()
            sslErrors = C.Signal(list)

            def url(self):
                return C.QUrl("https://approved.invalid/page")

            def setReadBufferSize(self, n):
                self.cap = n

            def attribute(self, key):
                return 200

            def rawHeader(self, key):
                return {b"Content-Type": b"application/json"}.get(key, b"")

            def isRunning(self):
                return True

            def abort(self):
                self.aborted = True

            def error(self):
                return N.QNetworkReply.NoError

        for body, expected in [(b"%PDF-1.4", "schema"), (b"{" + b"x" * 140000, "schema"), (b"{}", None)]:
            client = Client("approved.invalid", {"read_page": "/page"})
            self.assertIsNone(client.net.cache())
            fake = Reply()
            fake.setData(body)
            fake.open(C.QIODevice.ReadOnly)
            client.net = Mock()
            client.net.get.return_value = fake
            answer = Mock()
            client.send("read_page", None, answer)
            req = client.net.get.call_args[0][0]
            R = N.QNetworkRequest
            self.assertFalse(req.attribute(R.CacheSaveControlAttribute))
            self.assertEqual(int(req.attribute(R.CacheLoadControlAttribute)), int(R.AlwaysNetwork))
            fake.readyRead.emit()
            fake.finished.emit()
            answer.assert_called_once_with(body if not expected else None, expected)
            self.assertLessEqual(fake.pos(), 131073)

    def test_T17_rate_and_permission(self):
        from shamela_ext.cloud.transport import Client, retry_delay

        c = Client("approved.invalid", {})
        c.net = Mock()
        reply = Mock()
        c.send("search", None, reply)
        reply.assert_called_once_with(None, "unverified")
        self.assertFalse(c.net.method_calls)
        self.assertEqual(retry_delay("400"), 400)
