"""Link parsing tests: python3 test_server.py"""
import unittest

import server


class ParseYouTube(unittest.TestCase):
    def check(self, url, vid, list_id=None, start=None):
        self.assertEqual(server.parse_youtube(url), (vid, list_id, start))

    def test_forms(self):
        self.check("https://www.youtube.com/watch?v=aqz-KE-bpKQ", "aqz-KE-bpKQ")
        self.check("https://www.youtube.com/watch?v=aqz-KE-bpKQ&pp=ugUHEgVlbi1VUw%3D%3D", "aqz-KE-bpKQ")
        self.check("https://m.youtube.com/watch?v=aqz-KE-bpKQ&t=1m30s", "aqz-KE-bpKQ", start=90)
        self.check("https://youtu.be/aqz-KE-bpKQ?t=42", "aqz-KE-bpKQ", start=42)
        self.check("https://www.youtube.com/shorts/R6MlUcmOul8", "R6MlUcmOul8")
        self.check("https://www.youtube.com/live/Z4C82eyhwgU?si=abc", "Z4C82eyhwgU")
        self.check("https://www.youtube.com/embed/aqz-KE-bpKQ?start=10", "aqz-KE-bpKQ", start=10)
        self.check("https://music.youtube.com/watch?v=aqz-KE-bpKQ&list=PL1234567890", "aqz-KE-bpKQ", "PL1234567890")
        self.check("https://www.youtube.com/playlist?list=PL1234567890", None, "PL1234567890")
        self.check("youtube.com/watch?v=aqz-KE-bpKQ&t=1h2m3s", "aqz-KE-bpKQ", start=3723)

    def test_rejects(self):
        for bad in ["", "https://vimeo.com/123", "https://www.youtube.com/", "https://www.youtube.com/watch?v=short",
                    "https://www.youtube.com/watch?v=aqz-KE-bpKQ';reboot;'", "https://evil.com/youtube.com/watch?v=aqz-KE-bpKQ"]:
            with self.assertRaises(server.UserError, msg=bad):
                server.parse_youtube(bad)

    def test_deep_link(self):
        self.assertEqual(server.deep_link("aqz-KE-bpKQ", None, 95), "https://youtu.be/aqz-KE-bpKQ?t=95")
        self.assertEqual(server.deep_link("aqz-KE-bpKQ", "PL1234567890", None),
                         "https://youtu.be/aqz-KE-bpKQ?list=PL1234567890")
        self.assertEqual(server.deep_link("aqz-KE-bpKQ", None, None), "https://youtu.be/aqz-KE-bpKQ")


class ExtractVideos(unittest.TestCase):
    def test_messy_paste(self):
        text = """My list:
1. https://www.youtube.com/watch?v=aqz-KE-bpKQ&pp=ugUHEgVlbi1VUw%3D%3D
2. youtu.be/eRsGyueVLvQ?t=30, and https://www.youtube.com/shorts/R6MlUcmOul8.
- https://m.youtube.com/watch?v=aqz-KE-bpKQ (repeat)
<a href="https://www.youtube.com/watch?v=mN0zPOpADL4">llamas</a>
https://www.youtube.com/@BlenderStudio  https://vimeo.com/12345  https://www.youtube.com/playlist?list=PL1234567890
[markdown](https://youtu.be/WhWc3b3KhnY)|https://www.youtube.com/watch?v=SkVqJ1SGeL0"""
        ids, skipped = server.extract_videos(text)
        self.assertEqual(ids, ["aqz-KE-bpKQ", "eRsGyueVLvQ", "R6MlUcmOul8", "mN0zPOpADL4", "WhWc3b3KhnY", "SkVqJ1SGeL0"])
        self.assertEqual(skipped, 3)  # channel page, vimeo, playlist page

    def test_nothing(self):
        self.assertEqual(server.extract_videos("no links here"), ([], 0))


class Queue(unittest.TestCase):
    """Playlist storage and changes, in dry-run mode with YouTube faked."""

    def setUp(self):
        import tempfile
        self.dir = tempfile.TemporaryDirectory()
        self.saved = (server.DRY_RUN, server.QUEUE_FILE, server.oembed, server.make_playlist)
        server.DRY_RUN = True
        server.QUEUE_FILE = f"{self.dir.name}/queue.json"
        self.lookups = []

        def fake_oembed(vid):
            self.lookups.append(vid)
            return {"id": vid, "title": f"Title {vid}", "channel": "Chan"}
        server.oembed = fake_oembed
        server.make_playlist = lambda ids: "TL" + "".join(i[:2] for i in ids)

    def tearDown(self):
        server.DRY_RUN, server.QUEUE_FILE, server.oembed, server.make_playlist = self.saved
        self.dir.cleanup()

    A, B, C, D = "aqz-KE-bpKQ", "eRsGyueVLvQ", "mN0zPOpADL4", "WhWc3b3KhnY"

    def ids(self):
        return [it["id"] for it in server.load_queue()["items"]]

    def test_replace_add_reorder_remove_clear(self):
        r = server.playlist({"text": f"https://youtu.be/{self.A} https://youtu.be/{self.B} https://youtu.be/{self.C}"})
        self.assertEqual((r["count"], r["action"], r["listId"]), (3, "play", "TLaqeRmN"))
        self.assertEqual(self.ids(), [self.A, self.B, self.C])
        self.assertEqual(server.load_queue()["items"][1], {"id": self.B, "title": f"Title {self.B}", "channel": "Chan"})

        r = server.playlist({"text": f"https://youtu.be/{self.B} https://youtu.be/{self.D}", "mode": "add"})
        self.assertEqual((r["added"], r["count"], r["action"]), (1, 4, "saved"))
        self.assertEqual(self.ids(), [self.A, self.B, self.C, self.D])
        # Titles are reused, not fetched again (lookups run in parallel, so any order).
        self.assertCountEqual(self.lookups, [self.A, self.B, self.C, self.D])

        with self.assertRaises(server.UserError):
            server.playlist({"text": f"https://youtu.be/{self.A}", "mode": "add"})

        server.queue_apply({"ids": [self.D, self.A, self.C]})  # reorder + remove B
        self.assertEqual(self.ids(), [self.D, self.A, self.C])
        self.assertEqual(server.load_queue()["listId"], "TLWhaqmN")

        with self.assertRaises(server.UserError):
            server.queue_apply({"ids": ["not-an-id"]})
        self.assertEqual(server.queue_play({"index": 1})["link"], f"https://youtu.be/{self.A}?list=TLWhaqmN")
        with self.assertRaises(server.UserError):
            server.queue_play({"index": 9})

        server.queue_apply({"ids": []})
        self.assertEqual(server.load_queue()["items"], [])

    def test_index_by_title(self):
        q = {"items": [{"id": self.A, "title": "Big Buck  Bunny 60fps 4K"}, {"id": self.B, "title": "Other"}]}
        self.assertEqual(server.queue_index(q, "big buck bunny 60fps 4k"), 0)
        self.assertIsNone(server.queue_index(q, "Something else"))
        self.assertIsNone(server.queue_index(q, None))

    def test_seek_validation(self):
        with self.assertRaises(server.UserError):
            server.control({"action": "seek"})
        with self.assertRaises(server.UserError):
            server.control({"action": "seek", "position": "soon"})
        self.assertTrue(server.control({"action": "seek", "delta": -10})["ok"])
        with self.assertRaises(server.UserError):
            server.control({"action": "warp"})


class MediaSession(unittest.TestCase):
    SAMPLE = """MEDIA SESSION SERVICE (dumpsys media_session)

Sessions Stack - have 2 sessions:
    MediaSession com.google.android.youtube.tv/MediaSession (userId=0)
      ownerPid=123, ownerUid=10100, userId=0
      package=com.google.android.youtube.tv
      active=true
      state=PlaybackState {state=PLAYING(3), position=61234, buffered position=90000, speed=1.0, updated=33522}
      metadata: size=5, description=Big Buck Bunny, Blender, null
    BluetoothMediaBrowserService com.google.android.bluetooth/Bt (userId=0)
      package=com.google.android.bluetooth
      active=false
      state=PlaybackState {state=ERROR(7), position=0, buffered position=0, speed=0.0, updated=33649}
"""

    def test_parse(self):
        original = server.shell
        server.shell = lambda serial, cmd, timeout=15: (0, self.SAMPLE, "")
        try:
            got = server.youtube_media("x")
        finally:
            server.shell = original
        self.assertEqual(got, {"state": "playing", "position": 61, "title": "Big Buck Bunny"})


if __name__ == "__main__":
    unittest.main()
