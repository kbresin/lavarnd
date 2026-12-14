# SPDX-License-Identifier: LGPL-2.1-only
"""Tests for the demos app; no lavapool needed.

    PYTHONPATH=../../python/src python3 -m unittest -v test_app
"""

import json
import os
import random
import tempfile
import unittest

import lavarnd
import lotto
from app import TALLY_FRAMES, Budget, create_app, load_tally


# Each demo page: its path, its heading, and its script (if any).
PAGES = (
    ("/lotto", b"LavaRnd lotto numbers", None),
    ("/dots", b"LavaRnd dot plot", "dots.js"),
    ("/walk", b"LavaRnd random walk", "walk.js"),
    ("/dist", b"LavaRnd distribution", "dist.js"),
    ("/tally", b"LavaRnd tally statistics", "tally.js"),
)


def source(seed=1):
    rng = random.Random(seed)
    return lambda n: rng.randbytes(n)


def unavailable(n):
    raise lavarnd.LavaRndError("connection refused")


class LottoTests(unittest.TestCase):
    def test_picks_are_distinct_sorted_and_in_range(self):
        rng = random.Random(5)
        for game in lotto.GAMES.values():
            for ticket in lotto.pick(rng, game, 3):
                self.assertEqual(len(ticket), len(game.drums))
                for drum, nums in zip(game.drums, ticket):
                    self.assertEqual(len(nums), drum.count)
                    self.assertEqual(len(set(nums)), drum.count)
                    self.assertEqual(nums, sorted(nums))
                    self.assertTrue(all(1 <= n <= drum.high for n in nums))

    def test_every_number_can_come_up(self):
        game = lotto.custom_game(2, 10)
        seen = {n for t in lotto.pick(random.Random(6), game, 10) for n in t[0]}
        seen |= {n for t in lotto.pick(random.Random(7), game, 10) for n in t[0]}
        self.assertEqual(seen, set(range(1, 11)))

    def test_state_pick_5(self):
        game = lotto.GAMES["statepick5"]
        self.assertEqual((game.name, game.rules), ("State Pick 5", "5 of 1–47"))

    def test_custom_limits(self):
        self.assertEqual(lotto.custom_game(6, 6).rules, "6 of 1–6")
        for count, high in ((0, 10), (11, 10), (21, 100), (1, 0), (1, 1001)):
            with self.assertRaises(lotto.LottoError, msg=(count, high)):
                lotto.custom_game(count, high)
        for tickets in (0, 11):
            with self.assertRaises(lotto.LottoError):
                lotto.pick(random.Random(1), lotto.GAMES["uklotto"], tickets)


class BudgetTests(unittest.TestCase):
    def test_refills_at_rate_up_to_burst(self):
        now = [0.0]
        b = Budget(1000, burst=2000, clock=lambda: now[0])
        self.assertEqual(b.take(1500), 0)
        self.assertAlmostEqual(b.take(1000), 0.5)   # 500 left, needs 500 more
        now[0] = 0.5
        self.assertEqual(b.take(1000), 0)
        now[0] = 100
        self.assertEqual(b.take(2000), 0)            # capped at the burst
        self.assertGreater(b.take(1), 0)


class AppTests(unittest.TestCase):
    def make(self, src=None, **kw):
        kw.setdefault("bytes_per_sec", 100_000)
        app = create_app(src or source(), **kw)
        return app, app.config["TALLY"], app.test_client()

    def test_pages(self):
        _, _, client = self.make()
        index = client.get("/").data
        self.assertIn(b"LavaRnd demos", index)
        self.assertIn(b'"/api/bytes"', index)
        for path, heading, script in PAGES:
            resp = client.get(path)
            self.assertEqual(resp.status_code, 200, path)
            self.assertIn(heading, resp.data, path)
            self.assertIn(b'href="' + path.encode() + b'"', index)
            if script:
                self.assertIn(b"/static/" + script.encode(), resp.data, path)
        scripts = tuple(script for _, _, script in PAGES if script)
        for name in ("style.css", "common.js") + scripts:
            with client.get("/static/" + name) as resp:
                self.assertEqual(resp.status_code, 200, name)

    def test_lotto_page(self):
        _, _, client = self.make()
        self.assertNotIn(b'class="ball', client.get("/lotto").data)
        resp = client.get("/lotto?game=powerball&tickets=2")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data.count(b'class="ball extra"'), 2)
        self.assertEqual(resp.data.count(b'class="ball"'), 10)
        resp = client.get("/lotto?game=custom&count=3&high=9")
        self.assertIn(b"Pick 3 of 9", resp.data)

    def test_lotto_errors_are_escaped(self):
        _, _, client = self.make()
        resp = client.get("/lotto?game=<b>x</b>")
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn(b"<b>x</b>", resp.data)
        self.assertIn(b"&lt;b&gt;x&lt;/b&gt;", resp.data)
        self.assertEqual(client.get("/lotto?game=uklotto&tickets=x").status_code, 400)

    def test_lotto_api(self):
        _, _, client = self.make()
        data = client.get("/api/lotto?game=euromillions&tickets=3").get_json()
        self.assertEqual((data["game"], data["drums"], data["source"]),
                         ("euromillions", ["main numbers", "Lucky Stars"], "lavarnd"))
        self.assertEqual([len(t[0]) for t in data["tickets"]], [5, 5, 5])
        self.assertEqual(client.get("/api/lotto?game=nope").status_code, 400)

    def test_bytes_api(self):
        _, _, client = self.make()
        resp = client.get("/api/bytes?n=4096")
        self.assertEqual((resp.status_code, len(resp.data)), (200, 4096))
        self.assertEqual(resp.mimetype, "application/octet-stream")
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        self.assertEqual(len(client.get("/api/bytes").data), 1024)
        for n in ("0", "4097", "x"):
            self.assertEqual(client.get("/api/bytes?n=" + n).status_code, 400, n)

    def test_bytes_budget_is_shared(self):
        _, _, client = self.make(bytes_per_sec=1000)  # burst: 8192 bytes
        self.assertEqual(client.get("/api/bytes?n=4096").status_code, 200)
        self.assertEqual(client.get("/api/bytes?n=4096").status_code, 200)
        resp = client.get("/api/bytes?n=4096")
        self.assertEqual(resp.status_code, 429)
        self.assertGreaterEqual(int(resp.headers["Retry-After"]), 1)

    def test_lavapool_down_is_503_not_a_fallback(self):
        _, _, client = self.make(unavailable)
        self.assertEqual(client.get("/api/bytes?n=16").status_code, 503)
        self.assertEqual(client.get("/api/lotto").status_code, 503)
        resp = client.get("/lotto?game=powerball")
        self.assertEqual(resp.status_code, 503)
        self.assertIn(b"LavaRnd is unavailable", resp.data)

    def test_frames_api(self):
        _, saved, client = self.make()
        resp = client.get("/api/frames")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data, saved)
        frames, pool = data["frames"], data["pool_size"]
        self.assertGreaterEqual(len(frames), 2)
        for f in frames:
            self.assertEqual(sum(f["tally256"]), pool)
            self.assertEqual(sum(f["tally16"]), 2 * pool)
        nums = [f["frame"] for f in frames]
        self.assertEqual(nums, list(range(nums[0], nums[0] + len(nums))))
        page = client.get("/tally").data
        self.assertIn(f"{nums[0]}–{nums[-1]}".encode(), page)

    def test_lavapool_down_tally_still_plays(self):
        _, _, client = self.make(unavailable)
        self.assertEqual(client.get("/api/frames").status_code, 200)
        self.assertEqual(client.get("/tally").status_code, 200)

    def test_links_follow_proxy_prefix(self):
        _, _, client = self.make(proxied=True)
        resp = client.get("/tally", headers={"X-Forwarded-Prefix": "/demos"})
        self.assertIn(b'"/demos/api/frames"', resp.data)
        self.assertIn(b"/demos/static/tally.js", resp.data)
        self.assertIn(b'href="/demos/"', resp.data)
        _, _, client = self.make()
        resp = client.get("/tally", headers={"X-Forwarded-Prefix": "/demos"})
        self.assertIn(b'"/api/frames"', resp.data)

    def test_rejects_incomplete_frames(self):
        with open(TALLY_FRAMES) as fh:
            good = json.load(fh)
        bad = (dict(good, frames=[]), dict(good, filled=0), dict(good, error="down"),
               {k: v for k, v in good.items() if k != "interval"})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "frames.json")
            for data in bad:
                with open(path, "w") as fh:
                    json.dump(data, fh)
                with self.assertRaises(ValueError):
                    load_tally(path)
                with self.assertRaises(ValueError):
                    create_app(source(), tally_frames=path)

if __name__ == "__main__":
    unittest.main()
