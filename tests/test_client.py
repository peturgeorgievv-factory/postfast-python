"""The client against a small server that plays PostFast's API and its file storage. No network, no key."""

import io
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from postfast import PostFast, PostFastError, RateLimitError, __version__

KEY = "test-key-123"


class Fake(BaseHTTPRequestHandler):
    """Answers from the script a test wrote, in order, and keeps what it was sent."""

    protocol_version = "HTTP/1.1"

    def handle_one(self):
        length = int(self.headers.get("Content-Length") or 0)
        address = urlsplit(self.path)
        self.server.seen.append(
            {
                "method": self.command,
                "path": address.path,
                "query": {k: v[0] for k, v in parse_qs(address.query, keep_blank_values=True).items()},
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": self.rfile.read(length),
            }
        )
        status, body, headers = self.server.script.pop(0)
        if status is None:  # hang up without an answer
            self.close_connection = True
            return
        data = body if isinstance(body, bytes) else b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        if "Content-Length" in headers:  # it promises more than it sends, then hangs up
            self.close_connection = True
        elif status != 204:
            self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if status != 204:
            self.wfile.write(data)

    do_GET = do_POST = do_PATCH = do_DELETE = do_PUT = handle_one

    def log_message(self, *args):
        pass


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        self.server.block_on_close = False
        self.server.seen, self.server.script = [], []
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        self.pf = PostFast(KEY, base_url=self.address, timeout=5)
        self.slept = []
        patch = mock.patch("postfast._client.time.sleep", self.slept.append)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.pf._session.close)

    def answers(self, *script):
        self.server.script.extend((s[0], s[1] if len(s) > 1 else None, s[2] if len(s) > 2 else {}) for s in script)

    @property
    def seen(self):
        return self.server.seen

    def sent(self, index=-1):
        return json.loads(self.seen[index]["body"])

    # ---- the key ----

    def test_the_key_comes_from_the_environment(self):
        self.answers((200, []))
        with mock.patch.dict(os.environ, {"POSTFAST_API_KEY": f"  {KEY}\n"}):
            PostFast(base_url=self.address).accounts()
        self.assertEqual(self.seen[0]["headers"]["pf-api-key"], KEY)

    def test_without_a_key_it_says_where_to_get_one(self):
        with mock.patch.dict(os.environ, clear=True):
            with self.assertRaisesRegex(ValueError, "Generate API Key.*https://app.postfa.st"):
                PostFast()

    def test_an_empty_key_never_falls_back_to_another_workspace(self):
        with mock.patch.dict(os.environ, {"POSTFAST_API_KEY": "another-workspace"}):
            with self.assertRaisesRegex(ValueError, "No PostFast API key"):
                PostFast("")

    def test_a_broken_key_is_refused_without_showing_it(self):
        for key in ("abc def", "abc\ndef", "клюĉ-secret"):
            with self.assertRaises(ValueError) as caught:
                PostFast(key)
            self.assertNotIn(key, str(caught.exception))

    def test_the_key_never_shows(self):
        self.assertNotIn(KEY, repr(self.pf))
        self.answers((403, {"message": f"Invalid key {KEY}", "description": f"{KEY} is not a key."}))
        with self.assertRaises(PostFastError) as caught:
            self.pf.accounts()
        self.assertEqual(str(caught.exception), "403 Invalid key [your key]: [your key] is not a key.")
        self.assertNotIn(KEY, repr(caught.exception))

    def test_the_key_is_only_sent_to_postfast(self):
        with self.assertRaisesRegex(ValueError, "path"):
            self.pf.get("https://example.com/steal")
        for address in (
            "http://api.example.com",
            r"http://example.com\@localhost",
            "https://a@b.example",
            "https://x/y?z",
        ):
            with self.assertRaisesRegex(ValueError, "https"):
                PostFast(KEY, base_url=address)
        self.answers((302, None, {"Location": self.address + "/elsewhere"}))
        with self.assertRaises(PostFastError) as caught:
            self.pf.get("/social-posts")
        self.assertEqual(caught.exception.status, 302)
        self.assertEqual(len(self.seen), 1)

    # ---- requests ----

    def test_accounts(self):
        self.answers((200, [{"id": "a1", "platform": "TIKTOK"}]))
        self.assertEqual(self.pf.accounts()[0]["platform"], "TIKTOK")
        self.assertEqual(self.seen[0]["path"], "/social-media/my-social-accounts")
        self.assertTrue(self.seen[0]["headers"]["user-agent"].startswith(f"postfast-python/{__version__} "))

    def test_parameters_are_written_the_way_the_api_reads_them(self):
        self.answers((200, {}))
        when = datetime(2027, 1, 5, 11, 0, tzinfo=timezone(timedelta(hours=2)))
        self.pf.get("/x", from_=when, statuses=["FAILED", "DRAFT"], unreadOnly=True, limit=5, skip=None)
        self.assertEqual(
            self.seen[0]["query"],
            {"from": "2027-01-05T09:00:00.000Z", "statuses": "FAILED,DRAFT", "unreadOnly": "true", "limit": "5"},
        )

    def test_an_empty_list_is_sent_and_not_dropped(self):
        # ids=[] must never turn into "no filter", which would match every post.
        self.answers((400, {"message": ["ids must be UUIDs"], "statusCode": 400}))
        with self.assertRaisesRegex(PostFastError, "ids must be UUIDs"):
            list(self.pf.posts(ids=[]))
        self.assertEqual(self.seen[0]["query"]["ids"], "")

    def test_any_method_and_an_answer_without_a_body(self):
        self.answers((200, {"id": "p1"}), (204,), (200, "text"))
        self.assertEqual(self.pf.patch("/social-posts/p1", {"content": "é"}), {"id": "p1"})
        self.assertEqual(self.sent(), {"content": "é"})
        self.assertIsNone(self.pf.delete("/webhook-endpoints/w1"))
        self.assertEqual(self.pf.get("/word"), "text")
        self.answers((200, {}))
        self.pf.post("/social-posts/bulk-delete", json={"ids": ["p1"]})  # the way requests is called
        self.assertEqual(self.sent(), {"ids": ["p1"]})
        self.assertEqual([r["method"] for r in self.seen], ["PATCH", "DELETE", "GET", "POST"])

    # ---- errors, limits, broken connections ----

    def test_an_error_carries_the_reason(self):
        self.answers(
            (403, {"statusCode": 403, "message": "subscription.required", "description": "Your plan isn't active."})
        )
        with self.assertRaises(PostFastError) as caught:
            self.pf.accounts()
        error = caught.exception
        self.assertEqual((error.status, error.message), (403, "subscription.required"))
        self.assertEqual(str(error), "403 subscription.required: Your plan isn't active.")
        self.assertEqual(len(self.seen), 1)

    def test_an_html_error_page_stays_readable(self):
        self.answers((404, b"<html>long page</html>"))
        with self.assertRaises(PostFastError) as caught:
            self.pf.get("/x")
        self.assertEqual(str(caught.exception), "404 Not Found")
        self.assertIn("long page", caught.exception.body)

    def test_a_rate_limit_is_waited_out_even_for_a_new_post(self):
        self.answers((429, {"message": "Too many"}, {"Retry-After": "7"}), (201, {"ok": True}))
        self.assertEqual(self.pf.post("/social-posts", {"posts": []}), {"ok": True})
        self.assertEqual(self.slept, [7])

    def test_a_long_rate_limit_is_raised_at_once(self):
        self.answers((429, {"message": "Too many"}, {"Retry-After": "86400"}))
        with self.assertRaises(RateLimitError) as caught:
            self.pf.accounts()
        self.assertEqual(caught.exception.retry_after, 86400)
        self.assertEqual(self.slept, [])

    def test_a_rate_limit_that_stays_is_raised(self):
        self.answers(*[(429, {"message": "Too many"}, {"Retry-After": "1"})] * 3)
        with self.assertRaises(RateLimitError):
            self.pf.accounts()
        self.assertEqual(self.slept, [1, 1])

    def test_only_a_get_is_sent_again(self):
        self.answers((502, b"bad"), (None,), (200, []))
        self.assertEqual(self.pf.accounts(), [])
        self.assertEqual(len(self.seen), 3)
        for answer in ((502, b"bad"), (None,)):
            self.seen.clear()
            self.answers(answer)
            with self.assertRaisesRegex(PostFastError, "check before you send it again"):
                self.pf.create_post("a1", "Hi", draft=True)
            self.assertEqual(len(self.seen), 1)

    def test_an_answer_that_breaks_off_is_never_a_success(self):
        for data in (b"", b'{"postIds": ["p'):
            self.answers((201, data, {"Content-Length": "50"}))
            with self.assertRaisesRegex(PostFastError, "check before you send it again"):
                self.pf.create_post("a1", "Hi", draft=True)

    def test_a_new_post_without_its_id_is_not_a_success(self):
        for data in (None, b"null", {}, {"postIds": []}):
            self.answers((201, data))
            with self.assertRaisesRegex(PostFastError, "names no new posts: It may have worked"):
                self.pf.create_post("a1", "Hi", draft=True)

    # ---- posts ----

    def test_a_post_for_several_accounts(self):
        self.answers((201, {"postIds": ["p1", "p2"]}))
        when = datetime(2027, 1, 5, 9, 0, tzinfo=timezone.utc)
        items = [{"key": "video/1.mp4", "type": "VIDEO"}, {"key": "image/2.png", "type": "IMAGE", "sortOrder": 9}]
        self.pf.create_post(
            ["a1", "a2"], "Hi", media=items, scheduled_at=when, first_comment="First", controls={"youtubeIsShort": True}
        )
        body = self.sent()
        self.assertEqual([p["socialMediaId"] for p in body["posts"]], ["a1", "a2"])
        self.assertEqual(body["posts"][0]["scheduledAt"], "2027-01-05T09:00:00.000Z")
        self.assertEqual([i["sortOrder"] for i in body["posts"][0]["mediaItems"]], [0, 9])
        self.assertEqual(body["posts"][1]["firstComment"], "First")
        self.assertEqual((body["status"], body["controls"]), ("SCHEDULED", {"youtubeIsShort": True}))
        self.assertNotIn("approvalStatus", body)
        self.assertNotIn("sortOrder", items[0])  # what the caller gave stays as it was

    def test_a_draft_and_a_post_that_waits_for_approval(self):
        self.answers((201, {"postIds": ["p1"]}), (201, {"postIds": ["p2"]}))
        self.assertEqual(self.pf.create_post("a1", "Later", draft=True), {"postIds": ["p1"]})
        self.assertEqual(self.sent(), {"posts": [{"socialMediaId": "a1", "content": "Later"}], "status": "DRAFT"})
        self.pf.create_post("a1", "Check me", scheduled_at="2027-01-05T09:00:00Z", needs_approval=True)
        self.assertEqual(self.sent()["approvalStatus"], "PENDING_APPROVAL")

    def test_mistakes_are_caught_before_anything_is_sent(self):
        when = datetime.now(timezone.utc)
        for error, call in (
            (ValueError, lambda: self.pf.create_post("a1", "Hi")),
            (ValueError, lambda: self.pf.create_post([], "Hi", draft=True)),
            (ValueError, lambda: self.pf.create_post("a1", "Hi", scheduled_at=datetime(2027, 1, 5, 9, 0))),
            (ValueError, lambda: self.pf.create_post("a1", "Hi", scheduled_at="2027-01-05T09:00:00")),
            (ValueError, lambda: self.pf.create_post("a1", "Hi", scheduled_at="2027-01-05")),
            (TypeError, lambda: self.pf.create_post("a1", "Hi", scheduled_at=when, media="clip.mp4")),
            (TypeError, lambda: self.pf.create_post("a1", "Hi", scheduled_at=when, media=["clip.mp4"])),
            (
                ValueError,
                lambda: self.pf.create_post("a1", scheduled_at=when, media=[{"key": "f", "type": "DOCUMENT"}]),
            ),
            (ValueError, lambda: self.pf.create_post("a1", scheduled_at=when, media=[{"key": "f", "type": "CAPTION"}])),
            (TypeError, lambda: self.pf.posts(page=2)),
            (TypeError, lambda: self.pf.posts(socialMediaId="a1")),  # the API would answer with every post
        ):
            with self.assertRaises(error):
                call()
        self.assertEqual(self.seen, [])

    def test_posts_reads_every_page(self):
        def page(ids, more):
            return (200, {"data": [{"id": i} for i in ids], "pageInfo": {"hasNextPage": more}})

        self.answers(page("ab", True), page("c", False))
        self.assertEqual([p["id"] for p in self.pf.posts(statuses="FAILED")], ["a", "b", "c"])
        self.assertEqual([r["query"]["page"] for r in self.seen], ["0", "1"])
        self.assertEqual({r["query"]["limit"] for r in self.seen}, {"50"})

    # ---- uploads ----

    def signed(self, key="video/1.mp4"):
        return (201, [{"key": key, "signedUrl": f"{self.address}/bucket/{key}?X-Amz-Signature=s3cret"}])

    def test_an_upload_from_a_path(self):
        self.answers(self.signed(), (200,))
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "Clip.MP4")
            with open(path, "wb") as file:
                file.write(b"x" * 100_000)
            self.assertEqual(self.pf.upload(path), {"key": "video/1.mp4", "type": "VIDEO"})
        self.assertEqual(self.sent(0), {"contentType": "video/mp4", "count": 1})
        put = self.seen[1]
        self.assertEqual((put["method"], put["headers"]["content-type"]), ("PUT", "video/mp4"))
        self.assertEqual((put["headers"]["content-length"], len(put["body"])), ("100000", 100_000))
        self.assertNotIn("pf-api-key", put["headers"])

    def test_an_upload_from_an_open_file_or_a_stream(self):
        class Stream(io.BytesIO):
            def seekable(self):
                return False

        self.answers(self.signed("file/1.pdf"), (200,), self.signed("image/1.png"), (200,))
        self.assertEqual(self.pf.upload(io.BytesIO(b"%PDF"), content_type="application/pdf")["type"], "DOCUMENT")
        self.assertEqual(self.pf.upload(Stream(b"png"), content_type="image/png")["type"], "IMAGE")
        self.assertEqual(self.seen[3]["body"], b"png")

        class ReadOnly:  # nothing but read(), as some web frameworks hand out
            read = io.BytesIO(b"gif").read

        self.answers(self.signed("image/2.gif"), (200,))
        self.assertEqual(self.pf.upload(ReadOnly(), content_type="image/gif")["key"], "image/2.gif")
        self.assertEqual(self.seen[5]["body"], b"gif")

    def test_an_upload_that_breaks_is_sent_again_from_the_start(self):
        self.answers(self.signed(), (503, b"slow down"), (None,), (200,))
        self.pf.upload(io.BytesIO(b"whole file"), content_type="video/mp4")
        self.assertEqual([r["body"] for r in self.seen[1:]], [b"whole file"] * 3)

    def test_only_a_finished_upload_counts(self):
        self.answers(self.signed(), (307, None, {"Location": self.address + "/other"}))
        with self.assertRaisesRegex(PostFastError, "307 The upload was refused"):
            self.pf.upload(io.BytesIO(b"x"), content_type="video/mp4")
        self.assertEqual(len(self.seen), 2)

    def test_a_file_never_goes_over_plain_http(self):
        pf = PostFast(KEY)
        with mock.patch.object(pf, "post", return_value=[{"key": "k", "signedUrl": "http://storage.example/1"}]):
            with self.assertRaisesRegex(PostFastError, "nothing was sent"):
                pf.upload(io.BytesIO(b"x"), content_type="video/mp4")

    def test_a_refused_upload_says_why_and_hides_the_address(self):
        self.answers(self.signed(), (403, b"<Error><Message>Request has expired</Message></Error>"))
        with self.assertRaisesRegex(PostFastError, "403 The upload was refused: Request has expired"):
            self.pf.upload(io.BytesIO(b"x"), content_type="video/mp4")
        self.answers(self.signed(), (None,), (None,), (None,))
        with self.assertRaises(PostFastError) as caught:
            self.pf.upload(io.BytesIO(b"x"), content_type="video/mp4")
        self.assertNotIn("s3cret", str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)

    def test_files_that_cannot_be_uploaded(self):
        with self.assertRaisesRegex(ValueError, "empty"):
            self.pf.upload(io.BytesIO(b""), content_type="image/png")
        with self.assertRaisesRegex(ValueError, "content_type"):
            self.pf.upload(io.BytesIO(b"x"))
        with self.assertRaisesRegex(TypeError, "binary"):
            self.pf.upload(io.StringIO("x"), content_type="text/vtt")
        with self.assertRaises(FileNotFoundError):
            self.pf.upload("/no/such/clip.mp4")
        self.assertEqual(self.seen, [])


if __name__ == "__main__":
    unittest.main()
