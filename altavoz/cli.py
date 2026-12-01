"""CLI: bin/altavoz <comando>. Ejecuta `bin/altavoz help`."""
from datetime import timedelta
import os
import smtplib
import subprocess
import sys
from email.message import EmailMessage

from . import config as config_mod, templating
from .browser import IGBrowser, NotLoggedIn, Blocked
from .db import DB, iso, parse, utcnow
from .scheduler import Engine, in_window

HELP = """Uso: bin/altavoz <comando> [cuenta]
  status                 estado de cuentas, modo (simulación/real), topes de hoy
  check                  valida plantillas y configuración (sin tocar Instagram)
  preview <cuenta>       muestra todas las variantes renderizadas con un nombre de ejemplo
  login <cuenta>         abre Chrome con el perfil de la cuenta para que una persona inicie sesión
  whoami <cuenta>        comprueba la sesión y guarda el @usuario e id propios
  discover <cuenta>      lee seguidores de la cuenta y los guarda como leads
  inbox <cuenta>         lee respuestas del inbox de Instagram
  tick                   un paso del programador (lo llama cron cada 10 min)
  replies [--seco] [--cuenta X] [--comentario ID] [--forzar]
                         responde comentarios de nuestras publicaciones (lo llama cron cada 10 min)
  replies-status         últimas respuestas a comentarios
  kill on|off            interruptor general (on = nada se mueve; también para las respuestas)
  pause|resume <cuenta>  pausa o reanuda una cuenta
  demo [leads|pipeline]  rellena una base de DEMO con seguidores ficticios (necesita ALTAVOZ_DB con "demo" en la ruta)
  tiktok ...             Login Kit y Content Posting API de TikTok (bin/altavoz tiktok help)
"""


def alert(cfg, db):
    def _send(account, msg):
        log = cfg.root / "data" / "alerts.log"
        with log.open("a") as fh:
            fh.write(f"{iso(utcnow())} {msg}\n")
        to = cfg.g.get("alert_email")
        if to:
            try:
                em = EmailMessage()
                em["From"], em["To"], em["Subject"] = cfg.g.get("alert_from", "altavoz@example.com"), to, f"[Altavoz] {msg[:80]}"
                em.set_content(msg)
                with smtplib.SMTP("127.0.0.1", 25, timeout=15) as s:
                    s.send_message(em)
            except Exception as e:  # la alerta ya está en el log y en el panel
                db.event(account, "warn", "alerta_email_fallida", str(e))
    return _send


def make_driver(cfg, account, headless=False):
    backend = cfg.accounts[account].get("backend") or os.environ.get("ALTAVOZ_BACKEND")
    if backend == "demo":
        from .demo_driver import DemoDriver
        return DemoDriver(cfg, account)
    return IGBrowser(cfg, account, headless=headless)


class LazyDriver:
    """Solo abre Chrome si de verdad hace falta (en simulación nunca)."""

    def __init__(self, cfg, account):
        self.cfg, self.account, self.b = cfg, account, None

    def __getattr__(self, name):
        if self.b is None:
            self.b = make_driver(self.cfg, self.account).__enter__()
        return getattr(self.b, name)

    def close(self):
        if self.b is not None:
            self.b.__exit__(None, None, None)


def need(args, n=1):
    if len(args) < n:
        sys.exit(HELP)


def main(argv=None):
    args = list(argv if argv is not None else sys.argv[1:])
    if not args or args[0] in ("help", "-h", "--help"):
        print(HELP)
        return 0
    if args[0] == "tiktok":
        from .tiktok import cli as tiktok_cli
        return tiktok_cli(args[1:])
    if args[0] == "demo":
        from .demo import main as demo_main
        return demo_main(args[1:])
    cfg = config_mod.load()
    cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg.db_path.parent, 0o700)
    db = DB(cfg.db_path)
    eng = Engine(cfg, db, alert=alert(cfg, db))
    cmd, rest = args[0], args[1:]
    accounts = list(cfg.accounts)
    if rest and cmd not in ("kill", "replies") and rest[0] not in accounts:
        sys.exit(f"cuenta desconocida {rest[0]}; usa una de {accounts}")
    now = utcnow()

    if cmd == "check":
        bad = 0
        for a in accounts:
            try:
                eng.templates(a)
                print(f"OK   {a}: plantillas válidas")
            except ValueError as e:
                bad += 1
                print(f"MAL  {a}: {e}")
        return 1 if bad else 0

    if cmd == "status":
        print(f"kill={'ON' if cfg.killed(db) else 'off'}  dry_run={cfg.g.get('dry_run')}  "
              f"ENABLE_SENDING={'sí' if (cfg.root / 'ENABLE_SENDING').exists() else 'no'}  "
              f"horario={'dentro' if in_window(cfg, now) else 'fuera'}")
        for a in accounts:
            st, live = db.state(a), eng.live(a)
            from .scheduler import daily_cap
            counts = {r["status"]: r["n"] for r in db.q("select status, count(*) n from leads where account=? group by status", a)}
            print(f"- {a:9} @{st['own_username'] or cfg.accounts[a].get('handle') or '?'}  modo={'REAL' if live else 'simulación'}  "
                  f"pausada={st['paused']} {st['pause_reason'] or ''}  hoy={eng.sent_today(a, now, live)}/{daily_cap(cfg, st['first_send_date'], now)}  leads={counts}")
        return 0

    if cmd == "preview":
        need(rest)
        a = rest[0]
        tpl = eng.templates(a)
        for lead in ({"first_name": "Marta", "username": "marta.casa"}, {"first_name": "", "username": "user_123"}):
            print(f"--- lead de ejemplo: {lead}")
            for i, v in enumerate(tpl["initial"]["variants"]):
                print(f"[I{'ABCDE'[i]}] {templating.render(v, lead, cfg.accounts[a]['label'])}")
            for s, f in enumerate(tpl.get("followups", [])):
                for i, v in enumerate(f["variants"]):
                    print(f"[F{s+1}{'ABCDE'[i]} día+{f['after_days']}] {templating.render(v, lead, cfg.accounts[a]['label'])}")
        return 0

    if cmd == "kill":
        need(rest)
        db.set_setting("kill", "1" if rest[0] == "on" else "0")
        (cfg.root / "KILL").touch() if rest[0] == "on" else (cfg.root / "KILL").unlink(missing_ok=True)
        db.event(None, "warn", "kill", rest[0])
        print("kill", rest[0])
        return 0

    if cmd in ("pause", "resume"):
        need(rest)
        db.set_state(rest[0], paused=int(cmd == "pause"), pause_reason="manual" if cmd == "pause" else None)
        db.event(rest[0], "info", cmd, "manual")
        print(rest[0], cmd)
        return 0

    if cmd == "login":
        need(rest)
        a = rest[0]
        display = os.environ.get("DISPLAY") or ":0"
        os.environ["DISPLAY"] = display
        print(f"Abriendo Chrome para {a} en el escritorio {display}. Inicia sesión en Instagram y cierra la ventana al acabar.")
        with IGBrowser(cfg, a, headless=False) as b:
            b.page.goto("https://www.instagram.com/accounts/login/", wait_until="domcontentloaded")
            b.page.bring_to_front()
            b.ctx.wait_for_event("close", timeout=0)
        db.event(a, "info", "login_ventana_cerrada", display)
        print("Ventana cerrada. Ahora: bin/altavoz whoami", a)
        return 0

    if cmd in ("whoami", "discover", "inbox"):
        need(rest)
        a = rest[0]
        try:
            with make_driver(cfg, a) as b:
                if cmd == "whoami":
                    uid, user = b.whoami()
                    db.set_state(a, own_user_id=uid, own_username=user)
                    expected = cfg.accounts[a].get("handle")
                    warn = f"  ¡OJO! config espera @{expected}" if expected and expected != user else ""
                    print(f"{a}: sesión OK como @{user} (id {uid}){warn}")
                elif cmd == "discover":
                    print(eng.discover(a, now, driver=b))
                else:
                    st = db.state(a)
                    print("respuestas nuevas:", eng.ingest_inbox(a, b.fetch_inbox(st["own_user_id"]), now))
        except NotLoggedIn:
            sys.exit(f"{a}: no hay sesión. Ejecuta primero `bin/altavoz login {a}`.")
        except Blocked as e:
            eng.pause_account(a, str(e), now)
            sys.exit(f"{a}: BLOQUEO de Instagram ({e}); cuenta pausada.")
        return 0

    if cmd == "replies":
        from .replies import Replier
        def opt(name):
            return rest[rest.index(name) + 1] if name in rest else None
        acc = opt("--cuenta")
        r = Replier(cfg, db, make_driver, alert=alert(cfg, db), real="--seco" not in rest)
        res = r.run([acc] if acc else None, only_comment=opt("--comentario"), force="--forzar" in rest)
        print(iso(now), res)
        return 0

    if cmd == "replies-status":
        from .replies import Replier
        Replier(cfg, db, make_driver)
        for row in db.q("select * from comment_replies order by at desc limit 30"):
            print(f"{row['at'][:16]} {row['account']:9} @{row['username']} [{row['category']}] {row['status']} "
                  f"«{(row['comment_text'] or '')[:40]}» -> «{(row['reply_text'] or '')[:70]}» dm={row['dm_status']}")
        for row in db.q("select * from replies_state"):
            print(dict(row))
        return 0

    if cmd == "tick":
        if cfg.killed(db):
            print("kill ON: no se hace nada")
            return 0
        for a in accounts:
            drv = LazyDriver(cfg, a) if eng.live(a) else None
            try:
                st = db.state(a)
                if drv and not st["paused"] and in_window(cfg, now):
                    last = parse(st["last_inbox_check"])
                    if not last or now - last >= timedelta(minutes=cfg.sending.get("inbox_check_minutes", 40)):
                        eng.ingest_inbox(a, drv.fetch_inbox(st["own_user_id"]), now)
                    last_d = parse(st["last_discovery"])
                    if not last_d or now - last_d >= timedelta(hours=20):
                        eng.discover(a, now, driver=drv)
                print(a, eng.try_send(a, now, drv))
            except Blocked as e:
                eng.pause_account(a, str(e), now)
                print(a, "bloqueo", e)
            except Exception as e:
                db.event(a, "error", "tick", repr(e)[:500], now)
                print(a, "error", repr(e)[:200])
            finally:
                if drv:
                    drv.close()
        return 0

    print(HELP)
    return 1
