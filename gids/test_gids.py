"""Tests voor de AI-103 gids. Kosten niets: er gaat geen enkele aanroep naar Azure.

    python -m unittest test_gids -v            # snelle tests, zonder browser
    set GIDS_E2E=1 & python -m unittest test_gids -v   # ook browsertests op Microsoft Learn (headless)
"""
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

import gids


class TourTests(unittest.TestCase):
    def test_alle_65_vragen_hebben_een_rondleiding(self):
        self.assertEqual(len(gids.QUESTIONS), 65)
        for n, q in gids.QUESTIONS.items():
            with self.subTest(vraag=n):
                steps = gids.build_tour(q)
                self.assertGreaterEqual(len(steps), 3)
                self.assertTrue(any(s.get("ans") for s in steps), "geen antwoordstap")
                self.assertTrue(steps[-1]["ans"], "laatste stap moet het antwoord tonen")

    def test_blokken_bestaan(self):
        for n, q in gids.QUESTIONS.items():
            for it in q["steps"]:
                if isinstance(it, str) and it.startswith("@"):
                    self.assertIn(it[1:], gids.BLOCKS, f"vraag {n}: blok {it} ontbreekt")

    def test_gids_klikt_nooit_op_knoppen_die_iets_aanmaken(self):
        for term in ("Create", "Review + create", "Deploy", "Save", "Submit", "Delete", "Assign",
                     "Review + assign", "Add connection", "Run analysis", "Run Workflow", "Add control"):
            self.assertFalse(gids.can_click(term), term)
        for term in ("Create a resource", "Build", "Guardrails", "Models", "Discover", "Deploy models"):
            self.assertTrue(gids.can_click(term), term)

    def test_project_en_schakelaar_herkend(self):
        steps = gids.build_tour(gids.QUESTIONS[14])
        acts = [s.get("action") for s in steps]
        self.assertIn("project", acts)
        self.assertIn("toggle", acts)
        proj = next(s for s in steps if s.get("action") == "project")
        self.assertIn(gids.PROJECT, proj["text"])

    def test_alleen_bekende_sites(self):
        for q in gids.QUESTIONS.values():
            for s in gids.build_tour(q):
                if s.get("url"):
                    self.assertTrue(any(h in s["url"] for h in gids.GO_HOSTS) or "learn.microsoft.com" in s["url"], s["url"])


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), gids.Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def get(self, path):
        return urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5).read().decode("utf-8")

    def test_bedieningsvenster_toont_alle_vragen(self):
        html = self.get("/")
        for n in (1, 33, 65):
            self.assertIn(f'"n": {n}', html)

    def test_start_link_zet_vraag_in_de_wachtrij(self):
        while not gids.cmds.empty():
            gids.cmds.get_nowait()
        self.assertIn("vraag 7", self.get("/start?n=7"))
        self.assertEqual(gids.cmds.get_nowait(), ("tour", 7))
        self.assertIn("Onbekende", self.get("/start?n=999"))

    def test_status_is_json(self):
        self.assertIn("text", json.loads(self.get("/status")))


@unittest.skipUnless(os.environ.get("GIDS_E2E") == "1", "zet GIDS_E2E=1 voor de browsertests")
class BrowserTests(unittest.TestCase):
    """Loopt code-vragen echt door in een onzichtbare Edge, alleen op Microsoft Learn (gratis)."""

    def run_tour(self, n):
        from playwright.sync_api import sync_playwright
        log = []

        class Auto(gids.Guide):
            def wait_choice(self, **kw):
                log.append((self.state["k"], self.page.url, self.state["note"]))
                return "next"

        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(tempfile.mkdtemp(), channel="msedge", headless=True,
                                                        viewport={"width": 1280, "height": 800}, bypass_csp=True)
            g = Auto(ctx)
            g.run(n)
            ctx.close()
        return log

    def test_wacht_op_inloggen_en_slaat_niets_over(self):
        """Niet ingelogd: de gids blijft bij stap 2 staan (geen stappen overslaan) tot je inlogt."""
        import time
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(tempfile.mkdtemp(), channel="msedge", headless=True,
                                                        viewport={"width": 1280, "height": 800}, bypass_csp=True)
            g = gids.Guide(ctx)
            while not gids.cmds.empty():
                gids.cmds.get_nowait()
            gids.cmds.put(("next",))  # stap 1 (intro) door
            t = threading.Timer(45, lambda: gids.cmds.put(("stop",)))
            t.start()
            t0 = time.time()
            seen = []
            orig = g.show

            def spy(note, **kw):
                seen.append((kw.get("k"), note))
                orig(note, **kw)
            g.show = spy
            g.run(14)
            t.cancel()
            ctx.close()
        self.assertGreater(time.time() - t0, 40, "gids mag niet doorlopen zonder inloggen")
        self.assertLessEqual(max(k for k, _ in seen), 2, "gids sprong verder terwijl je niet was ingelogd")
        self.assertTrue(any("inlog" in (n or "").lower() or "sign in" in (n or "").lower() for _, n in seen))

    def test_code_vragen_lopen_door_en_markeren_de_bron(self):
        for n in (41, 42, 50):  # pure code-vragen: alleen Microsoft Learn
            with self.subTest(vraag=n):
                log = self.run_tour(n)
                steps = gids.build_tour(gids.QUESTIONS[n])
                self.assertEqual(len(log), len(steps), "elke stap moet getoond worden")
                self.assertTrue(all("learn.microsoft.com" in url for _, url, _ in log))
                self.assertEqual([k for k, _, _ in log], list(range(1, len(steps) + 1)), "teller moet kloppen")
                self.assertIn(f"Vraag {n} is klaar", gids.status["text"])


if __name__ == "__main__":
    unittest.main()
