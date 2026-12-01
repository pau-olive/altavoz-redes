"""Rellena una base de DEMO (nunca la real) con seguidores ficticios para probar panel, programador y respuestas.

Uso:
  ALTAVOZ_DB=data/demo.sqlite3 bin/altavoz demo            # descubre seguidores ficticios (simulación)
  ALTAVOZ_DB=data/demo.sqlite3 bin/altavoz demo pipeline   # además simula 4 días de envíos, respuestas y comentarios
Todo pasa por el motor real (Engine, Replier) con el Instagram simulado de demo_driver.py."""
from datetime import datetime, timedelta, timezone
import os
import random

from . import config
from .db import DB
from .demo_driver import DemoDriver
from .scheduler import Engine

RESPUESTAS = ["¡Hola! Sí, me interesa, ¿qué tenéis por la costa?", "Ahora mismo no, gracias",
              "Busco algo para alquilar, unos 150.000", "No me escribas más, gracias"]


def main(args=()):
    if "demo" not in os.environ.get("ALTAVOZ_DB", ""):
        print("Por seguridad, la demo solo escribe en una base cuya ruta contenga 'demo'. Ejemplo:\n"
              "  ALTAVOZ_DB=data/demo.sqlite3 bin/altavoz demo pipeline")
        return 2
    mode = args[0] if args else "leads"
    cfg = config.load()
    cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
    db = DB(cfg.db_path)
    eng = Engine(cfg, db, rng=random.Random(3), follow_counter=lambda c, a, n: (0, False))
    now = datetime.now(timezone.utc)
    for a in cfg.accounts:
        drv = DemoDriver(cfg, a)
        uid, user = drv.whoami()
        db.set_state(a, own_user_id=uid, own_username=user)
        users, _ = drv.fetch_followers(uid, 50)
        print(a, "descubrimiento (nuevos, descartados):", eng.discover(a, now, users=users))
    if mode != "pipeline":
        return 0
    # envíos "reales" contra el Instagram simulado: estados, variantes A/B, seguimientos, bandeja
    eng.live = lambda a: True
    for i, a in enumerate(cfg.accounts):
        drv = DemoDriver(cfg, a)
        t = (now - timedelta(days=4)).replace(hour=9, minute=5)
        for step in range(4 * 30):
            local = t.astimezone(cfg.tz)
            if 9 <= local.hour < 21:
                eng.try_send(a, t, drv)
            t += timedelta(minutes=47)
            if step == 30:   # tras el primer día llegan algunas respuestas: dejan de recibir seguimientos
                leads = db.q("select * from leads where account=? and status='contacted' order by id limit 3", a)
                for j, lead in enumerate(leads):
                    at = datetime.fromisoformat(lead["contacted_at"]) + timedelta(hours=2 + j)
                    eng.ingest_inbox(a, [{"username": lead["username"], "item_id": f"demo{lead['id']}",
                                          "timestamp_us": int(at.timestamp() * 1e6),
                                          "text": RESPUESTAS[(i + j) % len(RESPUESTAS)]}], at)
                if leads:
                    db.update_lead(leads[0]["id"], t, status="interested", notes="Quiere ver opciones en la costa (demo)")
    # respuestas a comentarios en modo seco (sin publicar), con el driver de demo
    from .replies import Replier
    cfg.raw.setdefault("replies", {})["window_start"] = "00:00"
    cfg.raw["replies"]["window_end"] = "23:59"
    r = Replier(cfg, db, lambda c, a: DemoDriver(c, a), real=False, log=lambda *x: None)
    print("respuestas a comentarios (simuladas):", r.run(force=True))
    print("Listo. Panel: ALTAVOZ_DB=%s bin/altavoz-panel" % os.environ["ALTAVOZ_DB"])
    return 0
