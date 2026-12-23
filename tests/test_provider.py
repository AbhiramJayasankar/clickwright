"""Provider errors, retries and the request size cap, against a server on this machine.
No request leaves the computer and nothing sleeps: waits are recorded instead."""
import json
import socket
import struct
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from clickwright import llm
from clickwright.llm import ChatClient, ModelError
from support import FakeDesktop, ScriptedClient, call, live_images, png_of, profile, run_agent, window

KEY = "sk-secret-123"


def ok(content="ok", **message):
    return 200, {"choices": [{"message": {"content": content, **message}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


class Server:
    """Answers POSTs from a script: (status, body[, headers]), or 'drop', 'reset', 'short' or 'short 503'.
    The last entry repeats."""

    def __init__(self, *script):
        self.script, self.requests = list(script), []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.reply(404, {})

            def do_POST(self):
                outer.requests.append(self.rfile.read(int(self.headers["Content-Length"])))
                item = outer.script.pop(0) if len(outer.script) > 1 else outer.script[0]
                if item == "drop":         # closed without an answer
                    return
                if item == "reset":
                    linger = struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0)
                    self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
                    self.connection.close()
                    return
                if item in ("short", "short 503"):   # connection lost halfway through the body
                    self.send_response(503 if "503" in item else 200)
                    self.send_header("Content-Length", "1000")
                    self.end_headers()
                    self.wfile.write(b'{"choices": [')
                    return
                self.reply(*item)

            def reply(self, status, body, headers=None):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        class Quiet(HTTPServer):
            def handle_error(self, request, client_address):
                pass

        self.http = Quiet(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1"
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


class WithServer(unittest.TestCase):
    def setUp(self):
        self.waits = []

        def sleep(seconds):
            if seconds < 0:
                raise ValueError("sleep length must be non-negative")   # as time.sleep does
            self.waits.append(seconds)
        p = mock.patch.object(llm.time, "sleep", sleep)
        p.start()
        self.addCleanup(p.stop)

    def serve(self, *script, **kw):
        srv = Server(*script)
        self.addCleanup(srv.close)
        return srv, ChatClient(srv.url, KEY, "m", price_in=0, price_out=0, **kw)

    def ask(self, client):
        return client.complete([{"role": "user", "content": "hi"}])


class Retries(WithServer):
    def test_passing_errors_are_retried(self):
        for status in sorted(llm.RETRY_STATUS):
            with self.subTest(status):
                srv, c = self.serve((status, {"error": {"message": "busy"}}), ok())
                self.assertEqual(self.ask(c).attempts, 2)
                self.assertEqual(srv.requests[0], srv.requests[1])

    def test_errors_that_will_not_pass_are_not_retried(self):
        for status in (400, 401, 402, 403, 404, 413, 422):
            with self.subTest(status):
                srv, c = self.serve((status, {"error": {"message": "no"}}))
                with self.assertRaises(ModelError) as e:
                    self.ask(c)
                self.assertEqual((e.exception.status, e.exception.retryable), (status, False))
                self.assertEqual(str(e.exception), f"HTTP {status}: no")
                self.assertEqual(len(srv.requests), 1)
        self.assertEqual(self.waits, [])

    def test_gives_up_after_max_retries(self):
        srv, c = self.serve((503, {}), max_retries=3)
        self.assertRaises(ModelError, self.ask, c)
        self.assertEqual((len(srv.requests), len(self.waits)), (4, 3))
        self.assertEqual(c.total["calls"], 0)

    def test_lost_connections_are_retried(self):
        for how in ("drop", "reset", "short", "short 503"):
            with self.subTest(how):
                _, c = self.serve(how, ok())
                self.assertEqual(self.ask(c).attempts, 2)

    def test_useless_answers_are_retried(self):
        for body in (b"<html>bad gateway</html>", b"", b"\xff\xfe\x00", b"null", b"[]", {"choices": []},
                     {"error": {"message": "overloaded"}}):
            with self.subTest(body):
                _, c = self.serve((200, body), ok())
                self.assertEqual(self.ask(c).attempts, 2)

    def test_no_server_at_all(self):
        with socket.socket() as s:   # a port nothing listens on
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        c = ChatClient(f"http://127.0.0.1:{port}/v1", KEY, "m", max_retries=1, timeout=5)
        with self.assertRaises(ModelError) as e:
            self.ask(c)
        self.assertIn("network error", str(e.exception))

    def test_waits_as_long_as_the_server_asks(self):
        for header, low, high in (("7", 7, 7), ("0", 0, 0), ("3600", 60, 60), ("-5", 0, 0),
                                  ("Wed, 21 Oct 2026 07:28:00 GMT", 1.1, 1.9), (None, 1.1, 1.9)):
            with self.subTest(header):
                self.waits.clear()
                _, c = self.serve((429, {}, {"Retry-After": header} if header else {}), ok())
                self.ask(c)
                self.assertEqual(len(self.waits), 1)
                self.assertGreaterEqual(self.waits[0], low)
                self.assertLessEqual(self.waits[0], high)

    def test_waits_grow_and_stay_bounded(self):
        waits = [llm._backoff(n) for n in range(1, 12)]
        self.assertTrue(all(0 < w <= 37.5 for w in waits))
        self.assertGreater(waits[5], waits[0])


class Answers(WithServer):
    def test_content_parts_reasoning_and_missing_fields(self):
        _, c = self.serve(ok([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}], reasoning="why"),
                          (200, {"choices": [{"message": {"content": None, "tool_calls": None}}], "usage": None}))
        r = self.ask(c)
        self.assertEqual((r.content, r.reasoning), ("ab", "why"))
        r = self.ask(c)
        self.assertEqual((r.content, r.tool_calls, r.finish_reason, r.prompt_tokens), ("", [], "", 0))

    def test_cost_with_cached_tokens(self):
        c = ChatClient("http://127.0.0.1:1/v1", KEY, "m")
        r = llm.Completion("", [], "", "", {"prompt_tokens": 1000, "completion_tokens": 100,
                                            "prompt_tokens_details": {"cached_tokens": 600}}, 0, 1)
        with mock.patch.object(c, "price", return_value=(2.0, 10.0, 0.5)):
            self.assertAlmostEqual(c.cost_of(r), (400 * 2 + 600 * 0.5 + 100 * 10) / 1e6)
        with mock.patch.object(c, "price", return_value=None):
            self.assertIsNone(c.cost_of(r))

    def test_a_useless_price_list_does_not_break_the_call(self):
        for listing in (None, [], [None, {"id": "m"}], [{"id": "m", "pricing": {"prompt": "0.1"}}]):
            with self.subTest(listing):
                llm._PRICE_CACHE.clear()
                srv, _ = self.serve(ok())
                c = ChatClient(srv.url, KEY, "m")
                with mock.patch.object(c, "models", return_value=listing):
                    self.assertIsNone(self.ask(c).cost)

    def test_missing_settings_are_named(self):
        self.assertRaisesRegex(ModelError, "api_base", ChatClient, "", KEY, "m")
        self.assertRaisesRegex(ModelError, "api_key", ChatClient, "http://x", "", "m")

    def test_the_key_is_not_in_errors_or_saved_settings(self):
        _, c = self.serve((401, {"error": {"message": "invalid key"}}))
        with self.assertRaises(ModelError) as e:
            self.ask(c)
        self.assertNotIn(KEY, str(e.exception) + str(e.exception.body))
        self.assertNotIn(KEY, json.dumps(profile(api_key=KEY).public_dict()))


class InTheLoop(WithServer):
    def run_against(self, *script, **kw):
        srv, c = self.serve(*script, max_retries=2)
        d = FakeDesktop([window("a.exe")], noise_bytes=20_000)
        _, res = run_agent(d, c, profile(**kw))
        return srv, res

    def test_a_rejected_key_ends_the_run_with_the_reason(self):
        srv, res = self.run_against((401, {"error": {"message": "invalid key"}}))
        self.assertEqual((res.status, len(srv.requests)), ("error", 1))
        self.assertIn("HTTP 401: invalid key", res.reason)

    def test_an_outage_ends_the_run_after_the_retries(self):
        srv, res = self.run_against((503, {"error": "down"}))
        self.assertEqual((res.status, len(srv.requests)), ("error", 3))
        self.assertIn("HTTP 503: down", res.reason)

    def test_a_connection_lost_mid_answer_does_not_end_the_run(self):
        _, res = self.run_against("short", ok(tool_calls=[call("answer", {"text": "fine"})]))
        self.assertEqual((res.status, res.answer), ("done", "fine"))

    def test_413_twice_ends_the_run(self):
        srv, res = self.run_against((413, {"error": {"message": "too large"}}))
        self.assertEqual((res.status, len(srv.requests)), ("error", 2))

    def test_413_drops_every_screenshot_but_the_newest(self):
        look = ok(tool_calls=[call("screenshot", {})])
        srv, res = self.run_against(look, look, (413, {}), ok(tool_calls=[call("answer", {"text": "x"})]),
                                    keep_screenshots=5)
        self.assertEqual(res.status, "done")
        self.assertEqual([len(live_images(json.loads(r)["messages"])) for r in srv.requests], [1, 2, 3, 1])


class SizeCap(WithServer):
    """max_request_mb: old screenshots go first, and the newest always stays."""

    def requests(self, steps, texts=None, **kw):
        texts = texts or ["looking"] * steps
        replies = [ok(t, tool_calls=[call("screenshot", {})]) for t in texts]
        srv, c = self.serve(*replies, ok(tool_calls=[call("answer", {"text": "x"})]))
        d = FakeDesktop([window("a.exe")], noise_bytes=60_000)   # about 80 KB as base64
        shots, plain = [], d.observe

        def observe(*a, **k):    # a different picture each time, so the newest can be told apart
            obs = plain(*a, **k)
            obs.png += bytes([len(shots)])
            shots.append(obs.png)
            return obs
        d.observe = observe
        _, res = run_agent(d, c, profile(**kw), max_steps=steps + 1)
        self.assertEqual(res.status, "done")
        return srv.requests, shots

    def test_every_request_stays_under_the_cap(self):
        for cap in (0.1, 0.2, 0.3, 0.5):
            with self.subTest(cap):
                sent, shots = self.requests(8, keep_screenshots=20, max_request_mb=cap)
                for body, newest in zip(sent, shots):
                    self.assertLessEqual(len(body), cap * 1_000_000)
                    self.assertEqual(png_of(live_images(json.loads(body)["messages"])[-1]), newest)
                # as many as fit, not just one
                self.assertEqual(len(live_images(json.loads(sent[-1])["messages"])), int(cap * 950_000 // 81_000))

    def test_text_outside_ascii_counts_at_its_sent_size(self):
        # Requests are sent as ASCII JSON: one CJK letter is 6 bytes on the wire, not 3.
        cap = 0.3
        sent, _ = self.requests(6, ["\u753b\u9762" * 2500] * 6, keep_screenshots=20, max_request_mb=cap)
        for body in sent:
            self.assertLessEqual(len(body), cap * 1_000_000)

    def test_one_screenshot_larger_than_the_cap_is_still_sent(self):
        sent, _ = self.requests(2, max_request_mb=0.01)
        self.assertEqual([len(live_images(json.loads(b)["messages"])) for b in sent], [1, 1, 1])

    def test_without_a_cap_old_screenshots_leave_in_batches(self):
        sent, _ = self.requests(8, keep_screenshots=2, evict_batch=3)
        counts = [len(live_images(json.loads(b)["messages"])) for b in sent]
        self.assertEqual(counts, [1, 2, 3, 4, 2, 3, 4, 2, 3])
        self.assertIn("[screenshot evicted]", sent[-1].decode())


if __name__ == "__main__":
    unittest.main()
