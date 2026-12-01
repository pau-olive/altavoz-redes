"""Panel web mínimo (solo 127.0.0.1 + usuario/contraseña). python -m altavoz.dashboard"""
from base64 import b64decode
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse
import hmac
import os
import secrets

from . import config as config_mod, templating
from .db import DB, STATUSES, utcnow
from .scheduler import Engine, daily_cap, in_window

LABELS = {"new": "nuevo", "contacted": "contactado", "replied": "respondió", "interested": "interesado",
          "call_booked": "llamada agendada", "closed": "cerrado", "not_interested": "no interesado",
          "do_not_contact": "no contactar", "skipped": "descartado"}
CSS = """body{font:14px Inter,system-ui,sans-serif;margin:0;background:#f6f7f9;color:#1d2433}
header{background:#0f172a;color:#fff;padding:12px 20px;display:flex;gap:18px;align-items:center}
header b{color:#38bdf8}header a{color:#cbd5e1;text-decoration:none}main{padding:20px;max-width:1200px}
table{border-collapse:collapse;width:100%;background:#fff}td,th{border-bottom:1px solid #e3e6eb;padding:6px 8px;text-align:left;vertical-align:top}
.badge{padding:2px 8px;border-radius:10px;background:#e8eef6;font-size:12px}.warn{background:#ffe9c7}.bad{background:#ffd6d6}.ok{background:#d9f5df}
.card{background:#fff;border:1px solid #e3e6eb;border-radius:8px;padding:12px;margin-bottom:12px}.msg-in{background:#eef7ee}.msg-out{background:#f0f4fb}
pre{white-space:pre-wrap;margin:0;font:inherit}
.badge-ok,.badge-bad{padding:2px 8px;border-radius:10px;font-size:12px}.badge-ok{background:#d9f5df}.badge-bad{background:#ffd6d6}"""


def make_fmt(cfg):
    from datetime import datetime
    def fmt(value):
        return datetime.fromisoformat(value).astimezone(cfg.tz).strftime("%d/%m/%Y %H:%M") if value else ""
    return fmt


def password(cfg):
    if os.environ.get("ALTAVOZ_PANEL_PASSWORD"):
        return os.environ["ALTAVOZ_PANEL_PASSWORD"]
    path = cfg.db_path.parent / "panel_password"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(secrets.token_urlsafe(18))
        path.chmod(0o600)
    return path.read_text().strip()


def page(title, body):
    nav = "".join(f'<a href="{h}">{t}</a>' for h, t in
                  (("/", "Resumen"), ("/inbox", "Bandeja"), ("/leads", "Leads"), ("/comments", "Comentarios"),
                   ("/templates", "Plantillas"), ("/tiktok", "TikTok"), ("/events", "Registro")))
    return (f"<!doctype html><html lang=es><meta charset=utf-8><title>{escape(title)} · Altavoz</title>"
            f"<style>{CSS}</style><header><b>Altavoz</b>{nav}</header><main><h2>{escape(title)}</h2>{body}</main></html>")


def make_handler(cfg):
    pw = password(cfg)
    panel_user = os.environ.get("ALTAVOZ_PANEL_USER", "admin")
    fmt = make_fmt(cfg)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def authed(self):
            h = self.headers.get("Authorization", "")
            if h.startswith("Basic "):
                user, _, given = b64decode(h[6:]).decode(errors="ignore").partition(":")
                if hmac.compare_digest(user, panel_user) and hmac.compare_digest(given, pw):
                    return True
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Altavoz"')
            self.end_headers()
            return False

        def send(self, html, code=200):
            data = html.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self.authed():
                return
            db = DB(cfg.db_path)
            eng = Engine(cfg, db)
            url = urlparse(self.path)
            qs = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                route = {"/": self.home, "/inbox": self.inbox, "/leads": self.leads, "/comments": self.comments,
                         "/templates": self.templates, "/tiktok": self.tiktok, "/events": self.events}.get(url.path)
                if route:
                    return self.send(route(db, eng, qs))
                if url.path.startswith("/lead/"):
                    return self.send(self.lead(db, int(url.path.split("/")[2])))
                self.send(page("No encontrado", ""), 404)
            finally:
                db.con.close()

        def do_POST(self):
            if not self.authed():
                return
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host"):
                return self.send(page("Origen no permitido", ""), 403)
            parts = self.path.split("/")
            n = int(self.headers.get("Content-Length", 0))
            form = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode()).items()}
            if self.path == "/tiktok/publish":
                from . import tiktok
                db = DB(cfg.db_path)
                try:
                    msg = tiktok.handle_form(db, form)
                finally:
                    db.con.close()
                self.send_response(303)
                self.send_header("Location", "/tiktok?" + urlencode({"msg": msg}))
                return self.end_headers()
            if len(parts) == 4 and parts[1] == "lead" and parts[3] == "status" and form.get("status") in STATUSES:
                db = DB(cfg.db_path)
                db.update_lead(int(parts[2]), status=form["status"], notes=form.get("notes", "")[:2000],
                               **({"next_followup_at": None} if form["status"] != "contacted" else {}))
                db.event(None, "info", "estado_manual", f"lead {parts[2]} -> {form['status']}")
                db.con.close()
                self.send_response(303)
                self.send_header("Location", f"/lead/{parts[2]}")
                return self.end_headers()
            self.send(page("Petición no válida", ""), 400)

        # ---- vistas
        def home(self, db, eng, qs):
            now = utcnow()
            killed = cfg.killed(db)
            top = (f'<div class=card>Interruptor general: <span class="badge {"bad" if killed else "ok"}">{"PARADO (kill ON)" if killed else "libre"}</span> · '
                   f'Modo global: <span class="badge {"ok" if cfg.g.get("dry_run", True) else "warn"}">{"SIMULACIÓN (no se envía nada)" if cfg.g.get("dry_run", True) else "real"}</span> · '
                   f'Horario {cfg.g["window_start"]}–{cfg.g["window_end"]} ({escape(cfg.g.get("timezone", "Europe/Madrid"))}, {"dentro" if in_window(cfg, now) else "fuera"})</div>')
            rows = []
            for a, acc in cfg.accounts.items():
                st = db.state(a)
                live = eng.live(a)
                c = {r["status"]: r["n"] for r in db.q("select status, count(*) n from leads where account=? group by status", a)}
                rows.append(f"<tr><td><b>{escape(acc['label'])}</b><br>@{escape(st['own_username'] or acc.get('handle') or '¿sin confirmar?')}</td>"
                            f"<td><span class='badge {'warn' if live else 'ok'}'>{'REAL' if live else 'simulación'}</span></td>"
                            f"<td>{'<span class=badge-ok>sí</span>' if st['own_user_id'] else '<span class=badge-bad>falta login</span>'}</td>"
                            f"<td>{'<span class=badge-bad>PAUSADA</span> ' + escape(st['pause_reason'] or '') if st['paused'] else 'activa'}</td>"
                            f"<td>{eng.sent_today(a, now, live)} / {daily_cap(cfg, st['first_send_date'], now)}</td>"
                            + "".join(f"<td>{c.get(s, 0)}</td>" for s in ("new", "contacted", "replied", "interested", "call_booked", "closed"))
                            + "</tr>")
            head = "<tr><th>Cuenta</th><th>Modo</th><th>Sesión</th><th>Estado</th><th>Hoy</th>" + "".join(
                f"<th>{LABELS[s]}</th>" for s in ("new", "contacted", "replied", "interested", "call_booked", "closed")) + "</tr>"
            return page("Resumen", top + f"<table>{head}{''.join(rows)}</table>")

        def inbox(self, db, eng, qs):
            rows = db.q("""select m.*, l.username, l.status, l.id lid from messages m join leads l on l.id=m.lead_id
                           where m.direction='in' order by m.at desc limit 200""")
            body = "".join(f"<div class='card msg-in'><b>{escape(cfg.accounts.get(r['account'], {}).get('label', r['account']))}</b> · "
                           f"<a href='/lead/{r['lid']}'>@{escape(r['username'])}</a> · {fmt(r['at'])} · "
                           f"<span class=badge>{LABELS.get(r['status'], r['status'])}</span><pre>{escape(r['body'])}</pre></div>" for r in rows)
            return page("Bandeja unificada (respuestas)", body or "<p>Todavía no hay respuestas.</p>")

        def leads(self, db, eng, qs):
            where, args = ["1=1"], []
            for k in ("account", "status"):
                if qs.get(k):
                    where.append(f"{k}=?")
                    args.append(qs[k])
            rows = db.q(f"select * from leads where {' and '.join(where)} order by updated_at desc limit 500", *args)
            opts = lambda name, vals, lab: f"<select name={name}><option value=''>{lab}</option>" + "".join(
                f"<option value='{v}' {'selected' if qs.get(name) == v else ''}>{escape(t)}</option>" for v, t in vals) + "</select>"
            form = (f"<form class=card>{opts('account', [(a, c['label']) for a, c in cfg.accounts.items()], 'todas las cuentas')} "
                    f"{opts('status', LABELS.items(), 'todos los estados')} <button>Filtrar</button></form>")
            trs = "".join(f"<tr><td><a href='/lead/{r['id']}'>@{escape(r['username'])}</a></td><td>{escape(r['full_name'] or '')}</td>"
                          f"<td>{escape(r['account'])}</td><td><span class=badge>{LABELS.get(r['status'], r['status'])}</span> {escape(r['skip_reason'] or '')}</td>"
                          f"<td>{escape(r['variant'] or '')}</td><td>{r['followups_sent']}</td><td>{fmt(r['contacted_at'])}</td></tr>" for r in rows)
            return page("Leads", form + f"<table><tr><th>Usuario</th><th>Nombre</th><th>Cuenta</th><th>Estado</th><th>Variante</th><th>Seguim.</th><th>Contactado</th></tr>{trs}</table>")

        def lead(self, db, lead_id):
            l = db.one("select * from leads where id=?", lead_id)
            if not l:
                return page("Lead no encontrado", "")
            msgs = db.q("select * from messages where lead_id=? order by at", lead_id)
            conv = "".join(f"<div class='card msg-{m['direction']}'>{'&larr; respuesta' if m['direction'] == 'in' else '&rarr; ' + escape(m['kind']) + ' ' + escape(m['variant'] or '')}"
                           f"{' <span class=badge-ok>simulado</span>' if m['dry_run'] else ''} · {fmt(m['at'])}<pre>{escape(m['body'])}</pre></div>" for m in msgs)
            sel = "".join(f"<option value='{s}' {'selected' if s == l['status'] else ''}>{LABELS[s]}</option>" for s in STATUSES)
            form = (f"<form method=post action='/lead/{lead_id}/status' class=card>Estado: <select name=status>{sel}</select> "
                    f"<input name=notes size=60 placeholder='notas' value='{escape(l['notes'] or '')}'> <button>Guardar</button></form>")
            info = (f"<div class=card><a href='https://www.instagram.com/{escape(l['username'])}/' target=_blank rel=noopener>@{escape(l['username'])}</a> · "
                    f"{escape(l['full_name'] or '')} · cuenta {escape(l['account'])} · nombre usado: {escape(l['first_name'] or '—')}</div>")
            return page(f"Lead @{l['username']}", info + form + (conv or "<p>Sin mensajes.</p>"))

        def templates(self, db, eng, qs):
            out = []
            for a, acc in cfg.accounts.items():
                try:
                    tpl = eng.templates(a)
                except ValueError as e:
                    out.append(f"<div class='card bad'>{escape(acc['label'])}: {escape(str(e))}</div>")
                    continue
                lead = {"first_name": "Marta", "username": "marta.casa"}
                items = [(f"I{'ABCDE'[i]}", v) for i, v in enumerate(tpl["initial"]["variants"])]
                for s, f in enumerate(tpl.get("followups", [])):
                    items += [(f"F{s+1}{'ABCDE'[i]} (día +{f['after_days']})", v) for i, v in enumerate(f["variants"])]
                lis = "".join(f"<tr><td>{escape(k)}</td><td>{escape(templating.render(v, lead, acc['label']))}</td></tr>" for k, v in items)
                out.append(f"<div class=card><b>{escape(acc['label'])}</b> · aprobadas: <span class='badge {'ok' if tpl.get('approved') else 'warn'}'>"
                           f"{'sí' if tpl.get('approved') else 'NO (pendiente de revisión)'}</span><table>{lis}</table></div>")
            return page("Plantillas (ejemplo con «Marta»)", "".join(out))

        def comments(self, db, eng, qs):
            try:
                rows = db.q("select * from comment_replies order by at desc limit 200")
            except Exception:
                rows = []
            trs = "".join(f"<tr><td>{fmt(r['at'])}</td><td>{escape(r['account'])}</td><td>@{escape(r['username'] or '')}</td>"
                          f"<td>{escape(r['comment_text'] or '')}</td><td><span class=badge>{escape(r['category'] or '')}</span></td>"
                          f"<td>{escape(r['reply_text'] or '')}</td><td>{escape(r['dm_status'] or '')}</td>"
                          f"<td><span class='badge {'ok' if r['status'] in ('respondido', 'simulado') else ''}'>{escape(r['status'])}</span></td></tr>"
                          for r in rows)
            head = "<tr><th>Fecha</th><th>Cuenta</th><th>Usuario</th><th>Comentario</th><th>Tipo</th><th>Respuesta pública</th><th>DM</th><th>Estado</th></tr>"
            return page("Respuestas a comentarios", f"<table>{head}{trs}</table>" if rows else "<p>Todavía no hay comentarios atendidos.</p>")

        def tiktok(self, db, eng, qs):
            from . import tiktok
            msg = f"<div class='card warn'>{escape(qs['msg'])}</div>" if qs.get("msg") else ""
            return page("TikTok: Login Kit y Content Posting API", msg + tiktok.panel_html(cfg, db))

        def events(self, db, eng, qs):
            rows = db.q("select * from events order by id desc limit 300")
            trs = "".join(f"<tr><td>{fmt(r['at'])}</td><td>{escape(r['account'] or '')}</td><td><span class='badge {'bad' if r['level'] in ('alert', 'error') else ''}'>{r['level']}</span></td>"
                          f"<td>{escape(r['kind'])}</td><td>{escape(r['detail'] or '')}</td></tr>" for r in rows)
            return page("Registro", f"<table>{trs}</table>")

    return H


def main():
    cfg = config_mod.load()
    (cfg.root / "data").mkdir(exist_ok=True)
    DB(cfg.db_path).con.close()
    srv = ThreadingHTTPServer((cfg.g.get("dashboard_host", "127.0.0.1"), int(os.environ.get("ALTAVOZ_PORT") or cfg.g.get("dashboard_port", 8797))), make_handler(cfg))
    print("panel en", srv.server_address)
    srv.serve_forever()


if __name__ == "__main__":
    main()
