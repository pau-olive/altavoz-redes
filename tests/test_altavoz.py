"""Tests sin Instagram: plantillas, filtros, programador (simulación y real con driver falso), bloqueos, respuestas."""
from datetime import datetime, timedelta, timezone
import copy
import random
import shutil
import tempfile
import tomllib
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

from altavoz import templating
from altavoz.browser import Blocked, SendResult, detect_block, parse_followers, parse_inbox
from altavoz.config import Config
from altavoz.db import DB
from altavoz.scheduler import Engine, daily_cap, in_window

SRC = Path(__file__).resolve().parent.parent
MAD = ZoneInfo("Europe/Madrid")


def at(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=MAD).astimezone(timezone.utc)


class FakeDriver:
    def __init__(self, block_on=None):
        self.sent, self.block_on = [], block_on

    def send_dm(self, username, text, cps=None, user_id=None):
        if username == self.block_on:
            raise Blocked("texto:try again later")
        self.sent.append((username, text))
        return SendResult(True)


def make_env(live=False):
    tmp = Path(tempfile.mkdtemp())
    shutil.copytree(SRC / "templates", tmp / "templates")
    raw = tomllib.loads((SRC / "config.toml").read_text())
    raw["sending"]["skip_tick_probability"] = 0
    if live:
        raw["global"]["dry_run"] = False
        for a in raw["accounts"].values():
            a["enabled"] = True
        for p in (tmp / "templates").glob("*.toml"):
            p.write_text(p.read_text().replace("approved = false", "approved = true"))
        (tmp / "ENABLE_SENDING").touch()
    cfg = Config(raw, tmp)
    db = DB(tmp / "t.sqlite3")
    alerts = []
    eng = Engine(cfg, db, rng=random.Random(7), follow_counter=lambda c, a, n: (0, False),
                 alert=lambda a, m: alerts.append(m))
    eng.ext_pause = lambda c, a, n: ""
    from altavoz import replies
    replies.configure(cfg)
    return cfg, db, eng, alerts


def followers(n, prefix="u"):
    return [{"ig_user_id": str(i), "username": f"{prefix}{i}", "full_name": f"Nombre{i} Apellido", "is_private": False,
             "is_verified": False} for i in range(n)]


class TemplateTests(unittest.TestCase):
    def test_all_accounts_valid(self):
        for p in (SRC / "templates").glob("*.toml"):
            data = templating.load(p)
            self.assertLessEqual(len(data["initial"]["variants"]), 5)
            self.assertIn("approved", data)

    def test_guard_from_config_blocks_phone_and_brand(self):
        make_env()   # carga [guard] de config.toml
        for bad in ("Llámanos al 900 000 012", "tel 900000012", "90-000-00-12", "de Competidor Ficticio SL", "mira bit.ly/x"):
            self.assertTrue(templating.guard(bad), bad)
            with self.assertRaises(ValueError):
                templating.render(bad, {"username": "x"}, "Marca")
        self.assertFalse(templating.guard("Escríbenos al 911 222 333"))
        data = {"initial": {"variants": ["Hola, llama al 900 000 000"]}}
        self.assertTrue(templating.validate(data))

    def test_render_placeholders(self):
        self.assertEqual(templating.render("{saludo}! ¿qué tal @{username}?", {"first_name": "Marta", "username": "m"}, "A"),
                         "Hola Marta! ¿qué tal @m?")
        self.assertEqual(templating.render("{saludo}, gracias", {"first_name": "", "username": "m"}, "A"), "Hola, gracias")

    def test_first_name(self):
        f = templating.first_name_from
        self.assertEqual(f("marta lópez"), "Marta")
        self.assertEqual(f("José María *"), "José")
        self.assertEqual(f("Inmobiliaria Sol"), "")
        self.assertEqual(f("Capital Invest SL"), "")
        self.assertEqual(f("juan123"), "")
        self.assertEqual(f(""), "")
        self.assertEqual(f("ejemplo_academia", "ejemplo_academia"), "")
        self.assertEqual(f("NORTE LUX VALENCIA"), "")
        self.assertEqual(f("cocinafit.UE"), "")

    def test_opt_out(self):
        self.assertTrue(templating.is_opt_out("no me interesa, gracias"))
        self.assertTrue(templating.is_opt_out("BAJA"))
        self.assertFalse(templating.is_opt_out("me interesa, cuéntame"))


class BrowserParsingTests(unittest.TestCase):
    def test_detect_block(self):
        self.assertTrue(detect_block("https://www.instagram.com/challenge/abc/"))
        self.assertTrue(detect_block("https://www.instagram.com/accounts/login/?next=/"))
        self.assertTrue(detect_block(text="Inténtalo de nuevo más tarde. Restringimos determinada actividad"))
        self.assertTrue(detect_block(text='{"message":"feedback_required"}'))
        self.assertTrue(detect_block(status=429))
        self.assertEqual(detect_block("https://www.instagram.com/marta/", "Seguir Enviar mensaje"), "")

    def test_parse_followers(self):
        users, cur = parse_followers({"users": [{"pk": 1, "username": "a", "full_name": "Ana", "is_private": True}], "next_max_id": "X"})
        self.assertEqual((users[0]["username"], users[0]["is_private"], cur), ("a", True, "X"))

    def test_parse_inbox(self):
        payload = {"inbox": {"threads": [
            {"users": [{"pk": 9, "username": "Ana"}], "items": [
                {"item_id": "1", "user_id": 9, "timestamp": 1_800_000_000_000_000, "text": "hola!"},
                {"item_id": "2", "user_id": 100, "timestamp": 1_799_000_000_000_000, "text": "nuestro mensaje"}]},
            {"users": [{"pk": 1}, {"pk": 2}], "items": [{"item_id": "3", "user_id": 1, "text": "grupo"}]}]}}
        items = parse_inbox(payload, own_user_id="100")
        self.assertEqual([(i["username"], i["text"]) for i in items], [("ana", "hola!")])


class SchedulerDryRunTests(unittest.TestCase):
    def setUp(self):
        self.cfg, self.db, self.eng, self.alerts = make_env(live=False)

    def test_discovery_filters_and_dedupe(self):
        users = followers(5) + [
            {"username": "inmo_costa", "full_name": "Inmobiliaria Costa"},
            {"username": "famoso", "full_name": "Famoso", "is_verified": True},
            {"username": "u1", "full_name": "duplicado"}]
        added, skipped = self.eng.discover("inversiones", at(2026, 11, 23, 10), users=users)
        self.assertEqual((added, skipped), (5, 2))
        self.assertEqual(self.eng.discover("inversiones", at(2026, 11, 23, 11), users=followers(5)), (0, 0))

    def test_window(self):
        self.assertFalse(in_window(self.cfg, at(2026, 11, 23, 8, 59)))
        self.assertTrue(in_window(self.cfg, at(2026, 11, 23, 9, 0)))
        self.assertTrue(in_window(self.cfg, at(2026, 11, 23, 20, 59)))
        self.assertFalse(in_window(self.cfg, at(2026, 11, 23, 21, 0)))

    def test_dry_run_never_uses_driver_and_keeps_leads_new(self):
        self.eng.discover("inversiones", at(2026, 11, 23, 9), users=followers(10))

        class Boom:
            def __getattr__(self, n):
                raise AssertionError("en simulación no se debe abrir el navegador")

        t, results = at(2026, 11, 23, 9), []
        while t < at(2026, 11, 23, 23):
            results.append(self.eng.try_send("inversiones", t, Boom()))
            t += timedelta(minutes=10)
        sims = [r for r in results if r.startswith("simulado")]
        self.assertEqual(len(sims), 5, results)                # rampa día 1 = 5
        self.assertIn("tope_diario(5/5)", results)
        self.assertTrue(any(r == "fuera_de_horario" for r in results))
        self.assertEqual(self.db.one("select count(*) n from leads where status='new'")["n"], 10)
        rows = self.db.q("select at from messages where dry_run=1 order by at")
        gaps = [(datetime.fromisoformat(b["at"]) - datetime.fromisoformat(a["at"])).total_seconds() / 60 for a, b in zip(rows, rows[1:])]
        self.assertTrue(all(g >= 9 for g in gaps), gaps)

    def test_kill_switch(self):
        self.eng.discover("inversiones", at(2026, 11, 23, 9), users=followers(3))
        (self.cfg.root / "KILL").touch()
        self.assertEqual(self.eng.try_send("inversiones", at(2026, 11, 23, 10), None), "kill")
        (self.cfg.root / "KILL").unlink()
        self.db.set_setting("kill", "1")
        self.assertEqual(self.eng.try_send("inversiones", at(2026, 11, 23, 10), None), "kill")

    def test_not_live_without_all_keys(self):
        self.assertFalse(self.eng.live("inversiones"))


class SchedulerLiveFakeDriverTests(unittest.TestCase):
    def setUp(self):
        self.cfg, self.db, self.eng, self.alerts = make_env(live=True)

    def run_day(self, account, day, drv):
        t, out = at(2026, 11, day, 8), []
        while t < at(2026, 11, day, 22):
            out.append(self.eng.try_send(account, t, drv))
            t += timedelta(minutes=10)
        return out

    def test_warmup_followups_and_replies(self):
        self.assertTrue(self.eng.live("inversiones"))
        self.eng.discover("inversiones", at(2026, 11, 23, 9), users=followers(40))
        drv = FakeDriver()
        self.run_day("inversiones", 23, drv)
        self.assertEqual(len(drv.sent), 5)                     # día 1: 5
        self.run_day("inversiones", 26, drv)                      # día 4: 8 (rampa 22/11), incluye seguimientos del día+3
        self.assertEqual(len(drv.sent), 5 + 8)
        fu = self.db.q("select * from messages where kind='followup'")
        self.assertEqual(len(fu), 5)
        self.assertTrue(all(m["variant"].startswith("F1") for m in fu))
        # respuesta de u0 -> deja de recibir seguimientos
        lead = self.db.one("select * from leads where username='u0'")
        ts = int(datetime.fromisoformat(lead["contacted_at"]).timestamp() * 1e6) + 3_600_000_000
        n = self.eng.ingest_inbox("inversiones", [{"username": "u0", "item_id": "a1", "timestamp_us": ts, "text": "Sí, cuéntame"}],
                                  at(2026, 11, 26, 22))
        self.assertEqual(n, 1)
        self.assertEqual(self.eng.ingest_inbox("inversiones", [{"username": "u0", "item_id": "a1", "timestamp_us": ts, "text": "Sí"}],
                                               at(2026, 11, 26, 22)), 0)  # idempotente
        self.assertEqual(self.db.one("select status from leads where username='u0'")["status"], "replied")
        self.eng.ingest_inbox("inversiones", [{"username": "u1", "item_id": "a2", "timestamp_us": ts, "text": "no me interesa"}],
                              at(2026, 11, 26, 22))
        self.assertEqual(self.db.one("select status from leads where username='u1'")["status"], "do_not_contact")
        self.run_day("inversiones", 30, drv)                      # día 8: 15/día; F2 para u2..u4 pero no u0/u1
        f2 = {r["username"] for r in self.db.q("select l.username from messages m join leads l on l.id=m.lead_id where m.variant like 'F2%'")}
        self.assertEqual(f2, {"u2", "u3", "u4"})
        self.assertEqual(daily_cap(self.cfg, "2026-11-23", at(2026, 12, 10, 10)), 30)   # día 18: techo 30

    def test_block_pauses_and_alerts(self):
        self.eng.discover("academia", at(2026, 11, 23, 9), users=followers(3))
        drv = FakeDriver(block_on="u0")
        r = self.eng.try_send("academia", at(2026, 11, 23, 10), drv)
        self.assertTrue(r.startswith("bloqueo"))
        self.assertEqual(self.db.state("academia")["paused"], 1)
        self.assertTrue(self.alerts)
        self.assertEqual(self.eng.try_send("academia", at(2026, 11, 23, 12), drv), "pausada")
        self.assertEqual(drv.sent, [])

    def test_combined_cap_with_other_bot(self):
        self.cfg.raw["global"]["combined_action_cap"] = 35
        self.eng.follow_counter = lambda c, a, n: (35, False)
        self.eng.discover("academia", at(2026, 11, 23, 9), users=followers(3))
        self.assertTrue(self.eng.try_send("academia", at(2026, 11, 23, 10), FakeDriver()).startswith("tope_combinado"))
        self.eng.follow_counter = lambda c, a, n: (0, True)
        self.assertEqual(self.eng.try_send("academia", at(2026, 11, 23, 10), FakeDriver()), "pausada")

    def test_external_pause_blocks_dms(self):
        self.eng.discover("academia", at(2026, 11, 23, 9), users=followers(2))
        self.eng.ext_pause = lambda c, a, n: "login_bloqueado"
        self.assertTrue(self.eng.try_send("academia", at(2026, 11, 23, 10), FakeDriver()).startswith("espera_externa"))

    def test_coordination_file(self):
        import json
        from altavoz.scheduler import external_actions_today, external_pause
        path = self.cfg.root / "coord.json"
        self.cfg.raw["coordination"] = {"state_file": str(path)}
        now = at(2026, 11, 23, 10)
        self.assertEqual(external_actions_today(self.cfg, "academia", now), (20, False))   # ilegible: lo peor
        path.write_text(json.dumps({"academia": {"actions_today": 7, "paused_today": True, "login_blocked": True}}))
        self.assertEqual(external_actions_today(self.cfg, "academia", now), (7, True))
        self.assertEqual(external_pause(self.cfg, "academia", now), "login_bloqueado")
        self.cfg.raw["coordination"] = {"state_file": ""}
        self.assertEqual(external_actions_today(self.cfg, "academia", now), (0, False))

    def test_no_double_contact_across_accounts(self):
        self.eng.discover("inversiones", at(2026, 11, 23, 9), users=followers(1, "x"))
        self.eng.discover("subastas", at(2026, 11, 23, 9), users=followers(1, "x"))
        drv = FakeDriver()
        self.eng.try_send("inversiones", at(2026, 11, 23, 10), drv)
        self.assertEqual(self.eng.try_send("subastas", at(2026, 11, 23, 10), drv), "sin_leads")
        self.assertEqual(len(drv.sent), 1)



class RepliesTests(unittest.TestCase):
    def test_classify(self):
        from altavoz.replies import classify
        make_env()
        cases = {"Info": "palabra_clave", "Dossier": "palabra_clave", "Me interesa": "palabra_clave", "brutal": "apoyo",
                 "@amiga": "etiqueta", "¿Cuánto hay que poner de entrada?": "pregunta", "Estafadores": "ruido",
                 "follow back http://x.y": "ruido"}
        for text, want in cases.items():
            self.assertEqual(classify(text), want, text)

    def test_filters_and_fallback_dm(self):
        make_env()
        from altavoz.replies import safe_public, safe_dm, draft_dm, too_similar
        self.assertFalse(safe_public("Llámanos al 900 000 010"))
        self.assertFalse(safe_public("Mira https://otra.web"))
        self.assertTrue(safe_public("¡Gracias por comentar!"))
        dm = draft_dm("subastas", "Marta", "Info", "", "https://example.com/oportunidades/x", [])
        self.assertIn("https://example.com/oportunidades/x", dm)
        self.assertTrue(safe_dm(dm))
        self.assertTrue(too_similar("¡Gracias por el apoyo!", ["Gracias por el apoyo"]))
        self.assertFalse(too_similar("Te lo mandamos por privado", ["¡Gracias por el apoyo!"]))


class DemoReplierTests(unittest.TestCase):
    def test_dry_replies_with_demo_driver(self):
        from altavoz.demo_driver import DemoDriver
        from altavoz.replies import Replier
        cfg, db, eng, alerts = make_env()
        cfg.raw["replies"]["window_start"], cfg.raw["replies"]["window_end"] = "00:00", "23:59"
        for a in cfg.accounts:
            uid, user = DemoDriver(cfg, a).whoami()
            db.set_state(a, own_user_id=uid, own_username=user)
        out = Replier(cfg, db, lambda c, a: DemoDriver(c, a), real=False, log=lambda *x: None).run(force=True)
        self.assertTrue(all(v.endswith("respondidos") for v in out.values()), out)
        rows = db.q("select * from comment_replies")
        self.assertTrue(rows)
        self.assertTrue({"simulado", "ignorado"} >= {r["status"] for r in rows})
        self.assertTrue(any(r["category"] == "ruido" and r["status"] == "ignorado" for r in rows))


class PauseRampTests(unittest.TestCase):
    def test_auto_pause_steps_back_and_resumes(self):
        cfg, db, eng, alerts = make_env(live=True)
        db.set_state("inversiones", first_send_date="2026-11-13")          # día 11 -> tope 20
        now = at(2026, 11, 23, 10)
        from altavoz.scheduler import daily_cap
        self.assertEqual(daily_cap(cfg, "2026-11-13", now), 20)
        eng.pause_account("inversiones", "challenge", now)
        st = db.state("inversiones")
        self.assertEqual(st["paused"], 1)
        self.assertEqual(daily_cap(cfg, st["first_send_date"], now), 16)  # un escalón atrás
        self.assertEqual(eng.try_send("inversiones", now + timedelta(hours=12), None), "pausada")
        eng.discover("inversiones", now, users=followers(3))
        r = eng.try_send("inversiones", now + timedelta(hours=49), FakeDriver())
        self.assertNotEqual(r, "pausada")
        self.assertEqual(db.state("inversiones")["paused"], 0)

if __name__ == "__main__":
    unittest.main()
