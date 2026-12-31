#!/usr/bin/env python3
"""Tests of the pictures on questions, notices and replies (D-428: pictures.py, the `pictures` table, the actions,
the dashboard's route and the page's links). Hermetic (testenv); the pictures are made up, byte by byte."""
import base64
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import actions  # noqa: E402
import inbox  # noqa: E402
import pictures  # noqa: E402
import store  # noqa: E402
import test_inbox as ti  # noqa: E402  (its DB, Served and CLI bases)
import test_proposals as tp  # noqa: E402  (its roles base)
import owner_text  # noqa: E402
import tools.node as node_tool  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, "quickview", "AFClaude.html")


def chunk(kind, body):
    return len(body).to_bytes(4, "big") + kind + body + zlib.crc32(kind + body).to_bytes(4, "big")


def png(*extra, tail=b"", size=(1, 1)):
    head = struct.pack(">IIBBBBB", *size, 8, 0, 0, 0, 0)
    return (pictures.PNG_SIG + chunk(b"IHDR", head) + b"".join(extra) + chunk(b"IDAT", zlib.compress(b"\0\0")) +
            chunk(b"IEND", b"") + tail)


def seg(marker, body):
    return bytes([0xff, marker]) + (len(body) + 2).to_bytes(2, "big") + body


def exif(orientation):
    return (b"Exif\0\0II*\0\x08\0\0\0\x01\0\x12\x01\x03\0\x01\0\0\0" + orientation.to_bytes(2, "little") +
            b"\0\0\0\0\0\0secret-gps")


def frame(width=1, height=1):
    return seg(0xc0, b"\x08" + struct.pack(">HH", height, width) + b"\x01\x01\x11\0")


def jpeg(*extra, tail=b"", size=(1, 1)):
    return (b"\xff\xd8" + seg(0xe0, b"JFIF\0") + b"".join(extra) + seg(0xdb, b"q") + frame(*size) + seg(0xda, b"s") +
            b"data\xff\x00\xff\xd0more" + b"\xff\xd9" + tail)


def webp(*chunks):
    body = b"WEBP" + b"".join(k + len(v).to_bytes(4, "little") + v + b"\0" * (len(v) % 2) for k, v in chunks)
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def vp8(width=1, height=1):
    return (b"VP8 ", b"\0\0\0\x9d\x01\x2a" + struct.pack("<HH", width, height))


def vp8l(width, height):
    return (b"VP8L", b"\x2f" + ((width - 1) | (height - 1) << 14).to_bytes(4, "little"))


def vp8x(flags=0, width=1, height=1):
    return (b"VP8X", bytes([flags, 0, 0, 0]) + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little"))


def item(data=None, caption=None):
    return {"data": base64.b64encode(data if data is not None else png()).decode(), "caption": caption}


def clean(data):
    return pictures.prepare([item(data)])[0]["data"]


class Checks(unittest.TestCase):
    def refused(self, items, word):
        with self.assertRaisesRegex(pictures.PictureError, word):
            pictures.prepare(items)

    def test_content_decides_the_type(self):
        self.assertEqual([p["mime"] for p in pictures.prepare(
            [item(png()), item(jpeg()), item(webp(vp8()))])], ["image/png", "image/jpeg", "image/webp"])
        for data in (b"GIF89a....", b"<svg onload=alert(1)>", b"<html>", b"", b"RIFF\0\0\0\0WAVE"):
            self.refused([item(data)], "not a png, jpeg or webp")

    def test_limits(self):
        self.refused([item()] * (pictures.MAX_COUNT + 1), "too many")
        self.assertEqual(len(pictures.prepare([item()] * pictures.MAX_COUNT)), pictures.MAX_COUNT)
        self.refused([item(png(chunk(b"teXt", b"x" * pictures.MAX_BYTES)))], "too big")
        self.refused([item(caption="x" * (pictures.CAPTION_MAX + 1))], "caption is too long")
        self.refused([item(caption=3)], "caption must be text")
        self.refused([{"data": "not base64!"}], "base64")
        self.refused([{"data": "", "name": "x"}], "must be")
        self.refused("a.png", "must be a list")
        self.assertEqual(pictures.prepare([item(caption=" A:\n  one ")])[0]["caption"], "A: one")
        self.assertEqual(pictures.prepare(None), [])

    def test_png_metadata_goes(self):
        dirty = png(chunk(b"tEXt", b"secret"), chunk(b"eXIf", b"secret"), chunk(b"tIME", b"secret"), tail=b"secret")
        self.assertEqual(clean(dirty), png())
        for bad in (png()[:-20], pictures.PNG_SIG + chunk(b"IEND", b""), png(chunk(b"XXXX", b""))):
            self.refused([item(bad)], "broken png")

    def test_jpeg_metadata_goes_the_orientation_stays(self):
        dirty = jpeg(seg(0xe1, exif(1)), seg(0xfe, b"secret"), seg(0xed, b"secret"), tail=b"secret")
        self.assertEqual(clean(dirty), jpeg())
        turned = clean(jpeg(seg(0xe1, exif(6))))
        self.assertNotIn(b"secret", turned)
        self.assertEqual(pictures._orientation(turned[turned.index(b"Exif"):]), 6)
        self.assertIn(b"data\xff\x00\xff\xd0more", turned)
        for bad in (b"\xff\xd8\xff\xd9", jpeg()[:-2], b"\xff\xd8\xff\xe0\xff\xff"):
            self.refused([item(bad)], "broken jpeg")

    def test_webp_metadata_goes(self):
        dirty = webp(vp8x(0x0c), vp8(), (b"EXIF", b"secret"), (b"XMP ", b"secret"))
        self.assertEqual(clean(dirty + b"secret"), webp(vp8x(), vp8()))
        for bad in (webp((b"EXIF", b"x")), webp(vp8())[:-2], webp((b"VP8 ", b"abc")), webp((b"VP8X", b""), vp8())):
            self.refused([item(bad)], "broken webp")

    def test_huge_dimensions_are_refused(self):
        side, wide = pictures.MAX_SIDE, 8000
        for make in (lambda w, h: png(size=(w, h)), lambda w, h: jpeg(size=(w, h)),
                     lambda w, h: webp(vp8(w, h)), lambda w, h: webp(vp8l(w, h)),
                     lambda w, h: webp(vp8x(width=w, height=h), vp8())):
            self.assertEqual(len(pictures.prepare([item(make(wide, 5000))])), 1)       # 40 megapixels
            self.refused([item(make(wide, 5001))], "is not accepted")
        for data in (png(size=(side + 1, 1)), png(size=(0, 1)), jpeg(size=(side + 1, 1)), jpeg(size=(1, 0))):
            self.refused([item(data)], "is not accepted")
        self.refused([item(jpeg().replace(frame(), b""))], "no image data")

    def test_jpeg_keeps_only_the_known_app_segments(self):
        dirty = jpeg(seg(0xe0, b"JFXX\0\x10secret"), seg(0xee, b"secret"), seg(0xe2, b"MPF\0secret"))
        self.assertEqual(clean(dirty), jpeg())

    def test_from_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "shot.txt")          # the name says nothing
            with open(path, "wb") as f:
                f.write(png())
            self.assertEqual(pictures.from_file(path, "A"), item(png(), "A"))
            with open(path, "wb") as f:
                f.write(b"\0" * (pictures.MAX_BYTES + 1))
            for bad, word in ((path, "too big"), (d, "not a file"), (path + "x", "No such file")):
                with self.assertRaisesRegex(pictures.PictureError, word):
                    pictures.from_file(bad)

    def test_redact(self):
        out = pictures.redact({"title": "t", "pictures": [item(caption="A")]})
        self.assertEqual((out["title"], out["pictures"][0]["caption"]), ("t", "A"))
        self.assertNotIn(item()["data"], json.dumps(out))


class Stored(ti.DB):
    def setUp(self):
        testenv.fresh_db(self)
        super().setUp()

    def act(self, _name, **params):
        return actions.perform(self.conn, _name, params, actor="cli", via="cli")

    def ask(self, caption="A"):
        return self.act("task.ask", question="Which one?", pictures=[item(caption=caption)])

    def notice(self):
        return self.act("notice.post", title="Ready to try", text="The view can be tried.", pictures=[item()])

    def count(self):
        return self.conn.execute("SELECT COUNT(*) FROM pictures").fetchone()[0]

    def age(self):
        """Run the prune as if every date in the DB lay a year back."""
        old = "2000-01-01T00:00:00Z"
        with store.transaction(self.conn):
            self.conn.execute("UPDATE tasks SET done_at=? WHERE done_at IS NOT NULL", (old,))
            self.conn.execute("UPDATE tasks SET answered_at=? WHERE answered_at IS NOT NULL", (old,))
            self.conn.execute("UPDATE tasks SET updated_at=?", (old,))
            self.conn.execute("UPDATE notices SET dismissed_at=? WHERE dismissed_at IS NOT NULL", (old,))
            self.conn.execute("UPDATE inbox_messages SET created_at=?", (old,))
            self.conn.execute("UPDATE inbox_messages SET answered_at=? WHERE answered_at IS NOT NULL", (old,))
            self.conn.execute("UPDATE inbox_messages SET dismissed_at=? WHERE dismissed_at IS NOT NULL", (old,))
        return actions.perform(self.conn, "picture.prune", {}, actor="runner:retention", via="runner")["removed"]

    def test_attached_shown_and_not_in_the_audit_log(self):
        q, n, m = self.ask(), self.notice(), self.post("Show me")
        self.act("inbox.reply", message_id=m["id"], answer="One.", pictures=[item(caption="first")])
        self.act("inbox.reply", message_id=m["id"], answer="Two.", needs_input=True, pictures=[item(caption="second")])
        v = inbox.view(self.conn)
        self.assertEqual([p["caption"] for x in v["questions"] if x["id"] == q["id"] for p in x["pictures"]], ["A"])
        self.assertEqual([len(x["pictures"]) for x in v["notices"] if x["id"] == n["id"]], [1])
        replies = v["threads"][0]["rows"][0]["replies"]
        self.assertEqual([r["pictures"][0]["caption"] for r in replies], ["first", "second"])
        log = json.dumps([tuple(r) for r in self.conn.execute("SELECT * FROM audit_log")], default=str)
        self.assertNotIn(item()["data"], log)

    def test_a_bad_picture_stores_nothing(self):
        with self.assertRaises(pictures.PictureError):
            self.act("task.ask", question="Which?", pictures=[item(), item(b"<svg>")])
        self.assertEqual((self.count(), [t for t in store.list_tasks(self.conn) if t["kind"] == "question"]), (0, []))

    def test_past_items_keep_them(self):
        self.addCleanup(testenv.managed_project("pictures", testenv.SID))     # the answer goes to its task-manager
        q = self.act("task.ask", question="Which one?", project="pictures", pictures=[item(caption="A")])
        actions.perform(self.conn, "question.answer", {"task_id": q["id"], "answer": "The first"}, actor="owner",
                        via="dashboard")
        mid = self.conn.execute("SELECT id FROM inbox_messages WHERE question_id=?", (q["id"],)).fetchone()[0]
        self.act("inbox.reply", message_id=mid, answer="Noted.")
        shown = inbox.view(self.conn)["threads"][0]["question"]              # D-304: the thread after the answer
        self.assertEqual([p["caption"] for p in shown["pictures"]], ["A"])
        self.assertEqual(self.age(), 0)
        actions.perform(self.conn, "inbox.dismiss", {"message_id": mid}, actor="owner", via="dashboard")
        found = [p["caption"] for x in inbox.past(self.conn)["items"] for part in x.get("parts", [x])
                 for p in part.get("pictures", [])]
        self.assertEqual(found, ["A"])
        self.assertEqual(self.age(), 1)

    def test_prune_only_what_is_closed_long_enough(self):
        q, n = self.ask(), self.notice()
        self.assertEqual((self.age(), self.count()), (0, 2))             # open and shown: kept, however old
        self.act("question.close", task_id=q["id"], reason="no longer needed")
        self.act("notice.dismiss", notice_id=n["id"])
        removed = actions.perform(self.conn, "picture.prune", {}, actor="runner:retention", via="runner")["removed"]
        self.assertEqual((removed, self.count()), (0, 2))                # just closed
        self.assertEqual((self.age(), self.count()), (2, 0))

    def test_prune_keeps_a_thread_that_came_back(self):
        m = self.post("Show me")
        self.act("inbox.reply", message_id=m["id"], answer="Here.", pictures=[item()])
        self.act("inbox.dismiss", message_id=m["id"])
        more = actions.perform(self.conn, "inbox.post", {"text": "And now?", "parent": m["id"]}, actor="owner",
                               via="dashboard")

        def back():        # all of it years old; the follow-up and its replies came after the dismissal
            with store.transaction(self.conn):
                self.conn.execute("UPDATE inbox_messages SET created_at='2000-01-01T00:00:00Z', answered_at="
                                  "CASE WHEN answered_at IS NULL THEN NULL ELSE '2000-01-01T00:00:00Z' END")
                self.conn.execute("UPDATE inbox_messages SET dismissed_at='1999-01-01T00:00:00Z' WHERE id=?",
                                  (m["id"],))
            return actions.perform(self.conn, "picture.prune", {}, actor="runner:retention", via="runner")["removed"]

        self.assertEqual(back(), 0)                                      # waiting for its reply
        self.assertEqual([t["id"] for t in inbox.view(self.conn)["threads"]], [m["id"]])
        self.act("inbox.reply", message_id=more["id"], answer="Yes.")
        self.assertEqual(back(), 0)                                      # replied, not dismissed again
        self.act("inbox.dismiss", message_id=m["id"])
        self.assertEqual(self.age(), 1)

    def test_prune_waits_for_the_thread(self):
        m = self.post("Show me")
        self.act("inbox.reply", message_id=m["id"], answer="Here.", pictures=[item()])
        self.assertEqual(self.age(), 0)                                  # the thread card is still shown
        self.act("inbox.dismiss", message_id=m["id"])
        self.assertEqual(self.age(), 1)


class Roles(tp.Proposals):
    """Who may attach: an agent's write that becomes a proposal can't carry pictures; nothing is left behind."""

    def rows_of(self, table):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_refused_when_it_would_be_a_proposal(self):
        before = [self.rows_of(t) for t in ("tasks", "agent_proposals", "pictures")]
        with self.assertRaisesRegex(actions.Forbidden, "can't carry pictures"):
            self.as_agent("task.ask", question="Which?", project="alpha", pictures=[item()])
        self.assertEqual([self.rows_of(t) for t in ("tasks", "agent_proposals", "pictures")], before)
        log = json.dumps([tuple(r) for r in self.conn.execute("SELECT * FROM audit_log")], default=str)
        self.assertNotIn(item()["data"], log)


class Route(ti.Served):
    def get(self, path, key=ti.Served.KEY, method="GET"):
        c = ti.UnixHTTP(self.sock)
        c.request(method, "/afclaude/api/inbox/picture/" + path, headers={"X-AFClaude-Key": key} if key else {})
        r = c.getresponse()
        out = (r.status, r.read(), dict((k.lower(), v) for k, v in r.getheaders()))
        c.close()
        return out

    def test_picture(self):
        actions.perform(self.conn, "notice.post", {"title": "T", "text": "Try it.", "pictures": [item(jpeg())]},
                        actor="cli", via="cli")
        pid = self.conn.execute("SELECT MAX(id) FROM pictures").fetchone()[0]
        status, body, headers = self.get(str(pid))
        self.assertEqual((status, body, headers["content-type"], headers["x-content-type-options"],
                          headers["cache-control"]), (200, jpeg(), "image/jpeg", "nosniff", "no-store"))
        self.assertIn("sandbox", headers["content-security-policy"])
        self.assertEqual([self.get(str(pid), key=k)[0] for k in (None, "wrong")], [401, 401])
        self.assertEqual(self.get(str(pid), method="POST")[0] in (405, 415), True)
        self.assertEqual([self.get(p)[0] for p in ("999999", "x", "../1", "1" * 30)], [404] * 4)


class Command(ti.CLI):
    def test_image_and_caption(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.png"), os.path.join(d, "b.jpg")
            for path, data in ((a, png()), (b, jpeg())):
                with open(path, "wb") as f:
                    f.write(data)
            rc, out = self.cli("question", "ask", "Which?", "--image", a, "--caption", "A", "--image", b,
                               "--image", a, "--caption", "C")
            self.assertEqual(rc, 0, out)
            self.assertEqual([tuple(r) for r in self.conn.execute("SELECT mime, caption FROM pictures ORDER BY id")],
                             [("image/png", "A"), ("image/jpeg", None), ("image/png", "C")])
            rc, out = self.cli("notice", "post", "--title", "T", "--text", "Try it.", "--image", a)
            self.assertEqual(rc, 0, out)
            m = self.post("Show me")
            rc, out = self.cli("inbox", "reply", str(m["id"]), "Here.", "--image", b)
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM pictures").fetchone()[0], 5)
            self.assertNotEqual(self.cli("question", "ask", "Which?", "--image", d)[0], 0)


class PageLinks(unittest.TestCase):
    """The page's own link maker for plain text, run with the pinned Node (as test_dashboard_web)."""

    def run_js(self, expression):
        try:
            node = node_tool.ensure()
        except node_tool.NodeSetupError as e:
            if os.environ.get("AFCLAUDE_REQUIRE_NODE") == "1":
                raise
            self.skipTest(f"no pinned Node: {e}")
        with open(PAGE) as f:
            page = f.read()
        src = page[page.index("  function esc(s) {"):page.index("  // copies exactly the box's text")]
        p = subprocess.run([os.path.join(node.bin_dir, "node"), "-e", src + f"process.stdout.write({expression})"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def links(self, text):
        return self.run_js(f"linkify({json.dumps(text)})")

    def test_web_links_only(self):
        a = '<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>'
        self.assertEqual(self.links("see https://e.org/x?a=1&b=2."),
                         "see " + a.format("https://e.org/x?a=1&amp;b=2", "https://e.org/x?a=1&amp;b=2") + ".")
        self.assertEqual(self.links("(http://e.org/a_(b))"),
                         "(" + a.format("http://e.org/a_(b)", "http://e.org/a_(b)") + ")")
        self.assertEqual(self.links("[<i>notes</i>](https://e.org/n)"),
                         a.format("https://e.org/n", "&lt;i&gt;notes&lt;/i&gt;"))
        for hostile in ("[x](javascript:alert(1))", "javascript:alert(1)", "[x](data:text/html,<script>)",
                        "<img src=x onerror=alert(1)>", "//e.org", "www.e.org"):
            out = self.links(hostile)
            self.assertNotIn("<", out, hostile)
        out = self.links('https://e.org/"onmouseover="alert(1)')
        self.assertIn('href="https://e.org/"', out)
        self.assertNotIn('"onmouseover="', out)

    def test_a_block_to_copy_is_a_box_with_its_text_escaped(self):
        """D-680: the same blocks as owner_text.BLOCK; the box holds exactly the text, never markup."""
        cmd = "a <b>x</b> && c --y='z'"
        out = self.run_js(f"rich({json.dumps('Run:' + chr(10) + '  ```sh' + chr(10) + '  ' + cmd + chr(10) + '  ```' + chr(10) + 'then')}, linkify)")
        self.assertIn("<pre><code>a &lt;b&gt;x&lt;/b&gt; &amp;&amp; c --y=&#39;z&#39;</code></pre>", out)
        self.assertEqual(out.count('class="cp-btn"'), 1)
        self.assertNotIn("```", out)
        self.assertNotIn("<b>", out)
        self.assertTrue(out.startswith("Run:<div") and out.endswith("then"), out)
        for text in ("```\nnever closed", "no ``` block here"):
            self.assertNotIn("cp-btn", self.run_js(f"rich({json.dumps(text)}, linkify)"), text)
        two = "a\n```\none\n```\nb\n```\ntwo\nlines\n```"
        self.assertEqual(self.run_js(f"rich({json.dumps(two)}, linkify)").count('class="cp-btn"'), len(owner_text.BLOCK.findall(two)))

    def test_the_markdown_renderer_is_the_safe_one(self):
        with open(PAGE) as f:
            page = f.read()
        self.assertIn("html: function (html) { return esc(html); }", page)
        self.assertIn('FORBID_TAGS: ["img", "style", "form"]', page)


if __name__ == "__main__":
    unittest.main()
