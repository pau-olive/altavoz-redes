"""Tests de la integración con TikTok contra la API simulada (modo demo): sin red ni credenciales."""
import os
import tempfile
import unittest
import urllib.parse
from pathlib import Path

os.environ.pop("TIKTOK_CLIENT_KEY", None)
os.environ.pop("TIKTOK_CLIENT_SECRET", None)

from altavoz import tiktok  # noqa: E402
from altavoz.db import DB  # noqa: E402


def connected_db():
    db = DB(Path(tempfile.mkdtemp()) / "t.sqlite3")
    url = tiktok.authorize_url(db)
    state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
    tiktok.exchange_code(db, "demo-code", state)
    return db


GOOD = {"privacy": "PUBLIC_TO_EVERYONE", "accept": True}


class LoginKitTests(unittest.TestCase):
    def test_authorize_url_has_scopes_and_state(self):
        db = DB(Path(tempfile.mkdtemp()) / "t.sqlite3")
        q = urllib.parse.parse_qs(urllib.parse.urlparse(tiktok.authorize_url(db)).query)
        self.assertEqual(q["scope"][0], "user.info.basic,video.upload,video.publish")
        self.assertEqual(q["response_type"][0], "code")
        self.assertGreater(len(q["state"][0]), 30)

    def test_state_is_single_use(self):
        db = DB(Path(tempfile.mkdtemp()) / "t.sqlite3")
        state = urllib.parse.parse_qs(urllib.parse.urlparse(tiktok.authorize_url(db)).query)["state"][0]
        tiktok.exchange_code(db, "c", state)
        with self.assertRaises(tiktok.TikTokError):
            tiktok.exchange_code(db, "c", state)
        with self.assertRaises(tiktok.TikTokError):
            tiktok.exchange_code(db, "c", "inventado")

    def test_token_refresh_when_expiring(self):
        db = connected_db()
        old = tiktok.live_token(db)
        db.x("update tiktok_account set expires_at=0 where id=1")
        new = tiktok.live_token(db)
        self.assertNotEqual(old, new)
        self.assertGreater(tiktok.account(db)["expires_at"], 1e9)


class OptionsTests(unittest.TestCase):
    def test_privacy_has_no_default(self):
        with self.assertRaises(ValueError):
            tiktok.validate_options({"accept": True})

    def test_music_confirmation_required(self):
        with self.assertRaises(ValueError):
            tiktok.validate_options({"privacy": "SELF_ONLY"})

    def test_commercial_rules(self):
        with self.assertRaises(ValueError):
            tiktok.validate_options({**GOOD, "commercial": True})
        with self.assertRaises(ValueError):
            tiktok.validate_options({"privacy": "SELF_ONLY", "accept": True, "commercial": True, "branded_content": True})
        o = tiktok.validate_options({**GOOD, "commercial": True, "your_brand": True})
        self.assertTrue(o["your_brand"])
        self.assertFalse(o["branded_content"])

    def test_interactions_off_unless_chosen(self):
        o = tiktok.validate_options(GOOD)
        self.assertEqual((o["comments"], o["duet"], o["stitch"]), (False, False, False))

    def test_draft_mode_needs_nothing_else(self):
        self.assertEqual(tiktok.validate_options({"mode": "draft"}), {"mode": "draft"})


class PostingTests(unittest.TestCase):
    def test_direct_post(self):
        db = connected_db()
        r = tiktok.publish(db, "https://example.com/video.mp4", "Vídeo de prueba", {**GOOD, "comments": True})
        self.assertEqual(r["status"], "publicada")
        self.assertIn("tiktok.com/@cuenta.demo/video/", r["url"])
        row = db.one("select * from tiktok_posts")
        self.assertEqual((row["mode"], row["status"], row["simulated"]), ("direct", "publicada", 1))

    def test_privacy_not_offered_by_creator(self):
        db = connected_db()
        with self.assertRaises(tiktok.TikTokError):
            tiktok.publish(db, "https://example.com/v.mp4", "x", {"privacy": "FOLLOWER_OF_CREATOR", "accept": True})

    def test_known_error_is_translated_and_recorded(self):
        db = connected_db()
        tiktok._DEMO.fail_next = "spam_risk_too_many_posts"
        with self.assertRaises(tiktok.TikTokError) as cm:
            tiktok.publish(db, "https://example.com/v.mp4", "x", GOOD)
        self.assertIn("mucho hoy", str(cm.exception))
        self.assertEqual(db.one("select status from tiktok_posts")["status"], "error")

    def test_draft(self):
        db = connected_db()
        self.assertEqual(tiktok.send_draft(db, "https://example.com/v.mp4")["status"], "en_bandeja")

    def test_panel_form(self):
        db = connected_db()
        html = tiktok.panel_html(None, db)
        self.assertIn("Elige...", html)
        self.assertIn("music-usage-confirmation", html)
        msg = tiktok.handle_form(db, {"video": "https://example.com/v.mp4", "title": "t", "privacy": "SELF_ONLY",
                                      "accept": "on", "mode": "direct"})
        self.assertTrue(msg.startswith("Hecho"), msg)
        self.assertIn("No se ha publicado", tiktok.handle_form(db, {"video": "https://example.com/v.mp4", "mode": "direct"}))


if __name__ == "__main__":
    unittest.main()
