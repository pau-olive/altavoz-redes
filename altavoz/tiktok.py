"""TikTok: Login Kit (OAuth v2) y Content Posting API (publicación directa y envío como borrador).

Flujo:
  1. `authorize_url()` -> el dueño de la cuenta autoriza user.info.basic, video.upload y video.publish.
  2. `exchange_code()` canjea el code por tokens (se guardan cifrados con Fernet en la base SQLite).
  3. Antes de cada publicación se pide `creator_info` (lo exigen las normas de TikTok) y se valida lo que el usuario
     ha elegido: privacidad SIN valor por defecto, interacciones desmarcadas, divulgación de contenido comercial y
     confirmación de uso de música.
  4. `publish()` (video.publish) o `send_draft()` (video.upload, llega a la bandeja del creador); se consulta el estado
     hasta PUBLISH_COMPLETE / SEND_TO_USER_INBOX / FAILED.
  5. El access token dura 24 h y se renueva solo con el refresh token (1 año).

MODO DEMO: si faltan TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET, todas las llamadas van a una API simulada en memoria
con las mismas formas de respuesta, para ver el flujo completo sin cuenta de desarrollador.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html import escape
from pathlib import Path

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = os.environ.get("TIKTOK_API_BASE", "https://open.tiktokapis.com")
SCOPES = "user.info.basic,video.upload,video.publish"
PRIVACY_LEVELS = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY")
PRIVACY_LABELS = {"PUBLIC_TO_EVERYONE": "Todo el mundo", "MUTUAL_FOLLOW_FRIENDS": "Amigos",
                  "FOLLOWER_OF_CREATOR": "Seguidores", "SELF_ONLY": "Solo yo"}
MUSIC_URL = "https://www.tiktok.com/legal/page/global/music-usage-confirmation/es"
BRANDED_URL = "https://www.tiktok.com/legal/page/global/bc-policy/es"
ERRORS = {
    "spam_risk_too_many_posts": "Se ha publicado mucho hoy. TikTok no deja publicar más por ahora: inténtalo más tarde.",
    "spam_risk_user_banned_from_posting": "TikTok no permite publicar desde esta cuenta ahora mismo.",
    "reached_active_user_cap": "La app ha llegado a su límite diario de publicaciones en TikTok. Inténtalo mañana.",
    "unaudited_client_can_only_post_to_private_accounts":
        "Mientras TikTok no haya auditado la app, solo deja publicar en cuentas privadas (o con privacidad «Solo yo»).",
    "privacy_level_option_mismatch": "Esa privacidad no está disponible para esta cuenta de TikTok. Elige otra.",
}
SCHEMA = """
create table if not exists tiktok_account(id integer primary key check(id = 1), open_id text, display_name text,
  access_token text not null, refresh_token text, expires_at real, refresh_expires_at real, connected_at real not null);
create table if not exists tiktok_states(state text primary key, created real not null);
create table if not exists tiktok_posts(id integer primary key, mode text not null, title text, privacy text, options text,
  source text, status text not null, publish_id text, url text, error text, simulated integer not null default 0,
  created real not null, done real);
"""


class TikTokError(Exception):
    def __init__(self, msg, reconnect=False):
        super().__init__(msg)
        self.reconnect = reconnect


def demo_mode() -> bool:
    return not (os.environ.get("TIKTOK_CLIENT_KEY") and os.environ.get("TIKTOK_CLIENT_SECRET"))


def init(db) -> None:
    db.con.executescript(SCHEMA)
    db.con.commit()


# ---------------------------------------------------------------- cifrado de tokens
def _fernet(db):
    from cryptography.fernet import Fernet
    key = os.environ.get("TIKTOK_TOKEN_KEY")
    if not key:
        path = Path(db.path).parent / "tiktok.key"
        if not path.exists():
            path.write_text(Fernet.generate_key().decode())
            path.chmod(0o600)
        key = path.read_text().strip()
    return Fernet(key.encode())


def _enc(db, value):
    if value is None:
        return None
    if demo_mode():
        return "demo:" + value
    return _fernet(db).encrypt(value.encode()).decode()


def _dec(db, value):
    if not value:
        return ""
    if value.startswith("demo:"):
        return value[5:]
    return _fernet(db).decrypt(value.encode()).decode()


# ---------------------------------------------------------------- HTTP (real o simulado)
def _http(method, url, data=None, headers=None, form="form", timeout=60):
    if demo_mode():
        return _DEMO.handle(method, url, data or {}, headers or {})
    headers = {"user-agent": "Altavoz/1.0", **(headers or {})}
    body = None
    if data is not None and method != "GET":
        if form == "json":
            body = json.dumps(data).encode()
            headers["content-type"] = "application/json; charset=UTF-8"
        else:
            body = urllib.parse.urlencode(data).encode()
            headers["content-type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        txt = e.read()[:2000].decode("utf8", "replace")
        try:
            err = json.loads(txt).get("error") or {}
        except ValueError:
            err = {}
        code = err.get("code", "") if isinstance(err, dict) else ""
        msg = (err.get("message") if isinstance(err, dict) else "") or txt[:300]
        raise TikTokError(f"{e.code} {code}: {msg}".strip(), reconnect=e.code == 401) from None


class _DemoAPI:
    """Imita las respuestas de open.tiktokapis.com para el modo demo y los tests."""

    def __init__(self):
        self.posts, self.fail_next = {}, None

    def handle(self, method, url, data, headers):
        path = urllib.parse.urlparse(url).path
        if path == "/v2/oauth/token/":
            return {"access_token": "demo-access-" + secrets.token_hex(4), "refresh_token": "demo-refresh",
                    "open_id": "demo-open-id", "scope": SCOPES, "expires_in": 86400, "refresh_expires_in": 31536000}
        if path == "/v2/user/info/":
            return {"data": {"user": {"open_id": "demo-open-id", "display_name": "Cuenta de demo"}}}
        if path == "/v2/post/publish/creator_info/query/":
            return {"data": {"creator_nickname": "Cuenta de demo", "creator_username": "cuenta.demo",
                             "privacy_level_options": ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"],
                             "comment_disabled": False, "duet_disabled": False, "stitch_disabled": True,
                             "max_video_post_duration_sec": 600}, "error": {"code": "ok"}}
        if path in ("/v2/post/publish/video/init/", "/v2/post/publish/inbox/video/init/"):
            if self.fail_next:
                code, self.fail_next = self.fail_next, None
                raise TikTokError(f"403 {code}: simulated")
            pid = "v_pub_demo~" + secrets.token_hex(6)
            self.posts[pid] = "inbox" if "inbox" in path else "direct"
            return {"data": {"publish_id": pid, "upload_url": "https://upload.example/demo"}, "error": {"code": "ok"}}
        if path == "/v2/post/publish/status/fetch/":
            kind = self.posts.get(data.get("publish_id"))
            if kind == "inbox":
                return {"data": {"status": "SEND_TO_USER_INBOX"}}
            return {"data": {"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [7000000000000000001]}}
        raise TikTokError(f"404 demo: ruta no simulada {path}")


_DEMO = _DemoAPI()


# ---------------------------------------------------------------- Login Kit
def redirect_uri():
    return os.environ.get("TIKTOK_REDIRECT_URI", "https://example.com/auth/tiktok/callback")


def authorize_url(db) -> str:
    init(db)
    state = secrets.token_urlsafe(32)
    db.x("delete from tiktok_states where created < ?", time.time() - 600)
    db.x("insert into tiktok_states values (?, ?)", hashlib.sha256(state.encode()).hexdigest(), time.time())
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_key": os.environ.get("TIKTOK_CLIENT_KEY", "demo-client-key"), "redirect_uri": redirect_uri(),
        "state": state, "response_type": "code", "scope": SCOPES, "disable_auto_auth": "1"})


def exchange_code(db, code: str, state: str) -> dict:
    """Canjea el code del callback. El state debe venir de authorize_url (10 min de validez, un solo uso)."""
    init(db)
    h = hashlib.sha256(state.encode()).hexdigest()
    row = db.one("select * from tiktok_states where state=?", h)
    db.x("delete from tiktok_states where state=?", h)
    if not row or time.time() - row["created"] > 600:
        raise TikTokError("state no válido o caducado: vuelve a empezar la conexión")
    t = _http("POST", API + "/v2/oauth/token/", {
        "client_key": os.environ.get("TIKTOK_CLIENT_KEY", ""), "client_secret": os.environ.get("TIKTOK_CLIENT_SECRET", ""),
        "code": code, "grant_type": "authorization_code", "redirect_uri": redirect_uri()})
    if not t.get("access_token"):
        raise TikTokError(f"TikTok no dio token: {t.get('error_description') or t.get('error')}")
    if "video.publish" not in (t.get("scope") or ""):
        raise TikTokError("Falta el permiso video.publish: hay que aceptarlo en la pantalla de TikTok")
    info = _http("GET", API + "/v2/user/info/?fields=open_id,display_name,avatar_url",
                 headers={"authorization": f"Bearer {t['access_token']}"})
    user = (info.get("data") or {}).get("user") or {}
    now = time.time()
    db.x("insert or replace into tiktok_account values (1,?,?,?,?,?,?,?)", t.get("open_id") or user.get("open_id"),
         user.get("display_name") or "TikTok", _enc(db, t["access_token"]), _enc(db, t.get("refresh_token")),
         now + int(t.get("expires_in") or 86400), now + int(t.get("refresh_expires_in") or 31536000), now)
    return {"open_id": t.get("open_id"), "display_name": user.get("display_name")}


def account(db):
    init(db)
    row = db.one("select * from tiktok_account where id=1")
    return dict(row) if row else None


def live_token(db) -> str:
    """Access token vigente; si caduca en menos de 5 minutos se renueva con el refresh token."""
    acc = account(db)
    if not acc:
        raise TikTokError("No hay cuenta de TikTok conectada", reconnect=True)
    if acc["expires_at"] - time.time() > 300:
        return _dec(db, acc["access_token"])
    refresh = _dec(db, acc["refresh_token"])
    if not refresh:
        raise TikTokError("La conexión ha caducado. Vuelve a conectar TikTok.", reconnect=True)
    t = _http("POST", API + "/v2/oauth/token/", {
        "client_key": os.environ.get("TIKTOK_CLIENT_KEY", ""), "client_secret": os.environ.get("TIKTOK_CLIENT_SECRET", ""),
        "grant_type": "refresh_token", "refresh_token": refresh})
    if not t.get("access_token"):
        raise TikTokError("TikTok no renovó la conexión. Vuelve a conectarla.", reconnect=True)
    now = time.time()
    db.x("update tiktok_account set access_token=?, refresh_token=?, expires_at=?, refresh_expires_at=? where id=1",
         _enc(db, t["access_token"]), _enc(db, t.get("refresh_token") or refresh),
         now + int(t.get("expires_in") or 86400), now + int(t.get("refresh_expires_in") or 31536000))
    return t["access_token"]


# ---------------------------------------------------------------- Content Posting API
def _known_error(e) -> str:
    return next((k for k in ERRORS if k in str(e)), "")


def creator_info(db) -> dict:
    """Con quién se publica y qué permite ESA cuenta ahora. Se pide cada vez que se abre la ventana de publicar."""
    auth = {"authorization": f"Bearer {live_token(db)}"}
    try:
        info = _http("POST", API + "/v2/post/publish/creator_info/query/", {}, auth, form="json", timeout=20)
    except TikTokError as e:
        if (code := _known_error(e)):
            return {"can_post": False, "reason": ERRORS[code]}
        raise
    code = (info.get("error") or {}).get("code") or "ok"
    if code != "ok":
        return {"can_post": False, "reason": ERRORS.get(code, f"TikTok no deja publicar ahora ({code}).")}
    d = info.get("data") or {}
    return {"can_post": True, "nickname": d.get("creator_nickname") or "", "username": d.get("creator_username") or "",
            "privacy_options": [p for p in (d.get("privacy_level_options") or []) if p in PRIVACY_LEVELS],
            "comment_disabled": bool(d.get("comment_disabled")), "duet_disabled": bool(d.get("duet_disabled")),
            "stitch_disabled": bool(d.get("stitch_disabled")), "max_seconds": d.get("max_video_post_duration_sec") or 0}


def validate_options(o: dict) -> dict:
    """Valida lo elegido por el usuario según las normas de UX de la Content Posting API. Nada va por defecto."""
    o = o if isinstance(o, dict) else {}
    if o.get("mode") == "draft":
        return {"mode": "draft"}
    privacy = str(o.get("privacy") or "")
    if privacy not in PRIVACY_LEVELS:
        raise ValueError("Elige quién puede ver el vídeo en TikTok (no hay valor por defecto).")
    commercial, own, third = bool(o.get("commercial")), bool(o.get("your_brand")), bool(o.get("branded_content"))
    if commercial and not (own or third):
        raise ValueError("Indica si el contenido te promociona a ti, a un tercero o a ambos.")
    if commercial and third and privacy == "SELF_ONLY":
        raise ValueError("El contenido de marca no puede publicarse con privacidad «Solo yo».")
    if not o.get("accept"):
        raise ValueError("Hay que aceptar la Confirmación de uso de música de TikTok para publicar.")
    return {"mode": "direct", "privacy": privacy, "comments": bool(o.get("comments")), "duet": bool(o.get("duet")),
            "stitch": bool(o.get("stitch")), "your_brand": commercial and own, "branded_content": commercial and third}


def _source(video: str) -> dict:
    """URL https (PULL_FROM_URL, el dominio debe estar verificado en TikTok) o fichero local (FILE_UPLOAD, 1 trozo)."""
    if video.startswith("https://"):
        return {"source": "PULL_FROM_URL", "video_url": video}
    size = Path(video).stat().st_size if not demo_mode() else 1_000_000
    return {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": size, "total_chunk_count": 1}


def _upload_file(upload_url: str, video: str) -> None:
    if demo_mode() or not upload_url:
        return
    data = Path(video).read_bytes()
    req = urllib.request.Request(upload_url, data=data, method="PUT", headers={
        "content-type": "video/mp4", "content-length": str(len(data)),
        "content-range": f"bytes 0-{len(data) - 1}/{len(data)}"})
    urllib.request.urlopen(req, timeout=600).close()


def _wait(db, auth, publish_id, done_states, polls=40, every=6):
    for _ in range(polls):
        if not demo_mode():
            time.sleep(every)
        s = _http("POST", API + "/v2/post/publish/status/fetch/", {"publish_id": publish_id}, auth, form="json")
        d = s.get("data") or {}
        if d.get("status") in done_states:
            return d
        if d.get("status") == "FAILED":
            raise TikTokError(f"TikTok rechazó el vídeo: {d.get('fail_reason')}")
    return {}


def _record(db, mode, title, opts, video, **f):
    init(db)
    cur = db.x("insert into tiktok_posts(mode,title,privacy,options,source,status,simulated,created) values(?,?,?,?,?,?,?,?)",
               mode, title, opts.get("privacy"), json.dumps(opts), video, "publicando", int(demo_mode()), time.time())
    return cur.lastrowid


def _finish(db, pid, **f):
    f["done"] = time.time()
    db.x(f"update tiktok_posts set {', '.join(k + '=?' for k in f)} where id=?", *f.values(), pid)


def publish(db, video: str, title: str, options: dict, is_aigc: bool = False) -> dict:
    """Publicación directa (video.publish) con las opciones validadas y contrastadas con creator_info."""
    opts = validate_options(options)
    if opts["mode"] == "draft":
        return send_draft(db, video)
    creator = creator_info(db)
    if not creator["can_post"]:
        raise TikTokError(creator["reason"])
    if opts["privacy"] not in creator["privacy_options"]:
        raise TikTokError(ERRORS["privacy_level_option_mismatch"])
    row = _record(db, "direct", title, opts, video)
    auth = {"authorization": f"Bearer {live_token(db)}"}
    try:
        r = _http("POST", API + "/v2/post/publish/video/init/", {
            "post_info": {"title": title[:2200], "privacy_level": opts["privacy"],
                          "disable_comment": creator["comment_disabled"] or not opts["comments"],
                          "disable_duet": creator["duet_disabled"] or not opts["duet"],
                          "disable_stitch": creator["stitch_disabled"] or not opts["stitch"],
                          "brand_organic_toggle": opts["your_brand"], "brand_content_toggle": opts["branded_content"],
                          "is_aigc": bool(is_aigc)},
            "source_info": _source(video)}, auth, form="json")
        d = r.get("data") or {}
        _upload_file(d.get("upload_url"), video) if not video.startswith("https://") else None
        st = _wait(db, auth, d.get("publish_id", ""), ("PUBLISH_COMPLETE",))
        ids = st.get("publicaly_available_post_id") or []   # (sic) así se llama el campo en la API
        url = f"https://www.tiktok.com/@{creator['username']}/video/{ids[0]}" if ids and creator["username"] else ""
        _finish(db, row, status="publicada" if st else "procesando", publish_id=d.get("publish_id"), url=url)
        return {"publish_id": d.get("publish_id"), "url": url, "status": "publicada" if st else "procesando"}
    except TikTokError as e:
        msg = ERRORS.get(_known_error(e)) or str(e)
        _finish(db, row, status="error", error=msg)
        raise TikTokError(msg) from None


def send_draft(db, video: str) -> dict:
    """video.upload: el vídeo llega a la bandeja de TikTok del creador; lo edita y publica desde la app."""
    row = _record(db, "draft", "", {"mode": "draft"}, video)
    auth = {"authorization": f"Bearer {live_token(db)}"}
    try:
        r = _http("POST", API + "/v2/post/publish/inbox/video/init/", {"source_info": _source(video)}, auth, form="json")
        d = r.get("data") or {}
        _upload_file(d.get("upload_url"), video) if not video.startswith("https://") else None
        st = _wait(db, auth, d.get("publish_id", ""), ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"))
        _finish(db, row, status="en_bandeja" if st else "procesando", publish_id=d.get("publish_id"))
        return {"publish_id": d.get("publish_id"), "status": "en_bandeja" if st else "procesando"}
    except TikTokError as e:
        msg = ERRORS.get(_known_error(e)) or str(e)
        _finish(db, row, status="error", error=msg)
        raise TikTokError(msg) from None


# ---------------------------------------------------------------- panel
def panel_html(cfg, db) -> str:
    init(db)
    acc = account(db)
    mode = ("<span class='badge ok'>DEMO: API simulada, no se publica nada</span>" if demo_mode()
            else "<span class='badge warn'>REAL: credenciales de TikTok configuradas</span>")
    out = [f"<div class=card>Modo: {mode}</div>"]
    if not acc:
        out.append("<div class=card>No hay cuenta conectada. Conéctala con <code>bin/altavoz tiktok connect</code> "
                   "(en demo se conecta una cuenta simulada).</div>")
    else:
        out.append(f"<div class=card>Cuenta conectada: <b>{escape(acc['display_name'] or '')}</b> · token renovable hasta "
                   f"{time.strftime('%d/%m/%Y', time.localtime(acc['refresh_expires_at']))}</div>")
        try:
            c = creator_info(db)
        except TikTokError as e:
            c = {"can_post": False, "reason": str(e)}
        if not c["can_post"]:
            out.append(f"<div class='card bad'>{escape(c['reason'])}</div>")
        else:
            opts = "".join(f"<option value='{p}'>{PRIVACY_LABELS[p]}</option>" for p in c["privacy_options"])
            chk = lambda n, t, off: (f"<label><input type=checkbox name={n} {'disabled' if off else ''}> {t}"
                                     f"{' <small>(desactivado en esta cuenta)</small>' if off else ''}</label><br>")
            out.append(
                "<form method=post action='/tiktok/publish' class=card>"
                f"<b>Publicar como @{escape(c['username'])}</b> ({escape(c['nickname'])}) · vídeos de hasta {c['max_seconds']} s<br><br>"
                "Vídeo (URL https de un dominio verificado o ruta local): <input name=video size=50 required><br><br>"
                "Texto: <input name=title size=70 maxlength=2200><br><br>"
                f"Quién puede verlo: <select name=privacy required><option value='' selected disabled>Elige...</option>{opts}</select><br><br>"
                + chk("comments", "Permitir comentarios", c["comment_disabled"])
                + chk("duet", "Permitir dúos", c["duet_disabled"])
                + chk("stitch", "Permitir stitch", c["stitch_disabled"])
                + "<br><label><input type=checkbox name=commercial> Divulgar contenido comercial</label>"
                "<div style='margin-left:20px'><label><input type=checkbox name=your_brand> Tu marca</label> · "
                "<label><input type=checkbox name=branded_content> Contenido de marca (tercero)</label></div><br>"
                f"<label><input type=checkbox name=accept required> Acepto la <a href='{MUSIC_URL}' target=_blank rel=noopener>"
                "Confirmación de uso de música</a> (y, si es contenido de marca, la "
                f"<a href='{BRANDED_URL}' target=_blank rel=noopener>Política de contenido de marca</a>) de TikTok</label><br><br>"
                "<button name=mode value=direct>Publicar</button> <button name=mode value=draft formnovalidate>Enviar como borrador</button>"
                "</form>")
    rows = db.q("select * from tiktok_posts order by id desc limit 20")
    if rows:
        trs = "".join(f"<tr><td>{time.strftime('%d/%m %H:%M', time.localtime(r['created']))}</td><td>{escape(r['mode'])}</td>"
                      f"<td>{escape(r['title'] or '')}</td><td>{escape(PRIVACY_LABELS.get(r['privacy'] or '', '-'))}</td>"
                      f"<td><span class='badge {'bad' if r['status'] == 'error' else 'ok'}'>{escape(r['status'])}</span>"
                      f"{' simulada' if r['simulated'] else ''}</td><td>{escape(r['error'] or r['url'] or '')}</td></tr>" for r in rows)
        out.append("<h3>Publicaciones</h3><table><tr><th>Fecha</th><th>Modo</th><th>Texto</th><th>Privacidad</th>"
                   f"<th>Estado</th><th>Detalle</th></tr>{trs}</table>")
    return "".join(out)


def handle_form(db, form: dict) -> str:
    """POST /tiktok/publish del panel. Devuelve un mensaje para mostrar."""
    video = (form.get("video") or "").strip()
    if not video:
        return "Falta el vídeo."
    opts = {k: form.get(k) == "on" for k in ("comments", "duet", "stitch", "commercial", "your_brand", "branded_content", "accept")}
    opts.update(privacy=form.get("privacy", ""), mode=form.get("mode", "direct"))
    try:
        r = publish(db, video, form.get("title", ""), opts)
        return f"Hecho: {r['status']} {r.get('url') or ''}"
    except (ValueError, TikTokError) as e:
        return f"No se ha publicado: {e}"


# ---------------------------------------------------------------- CLI
HELP = """Uso: bin/altavoz tiktok <comando>
  status                          modo (demo/real) y cuenta conectada
  connect                         imprime la URL de autorización (en demo conecta una cuenta simulada)
  code <code> <state>             canjea el code que TikTok devuelve al redirect URI
  creator                         creator_info: privacidades y opciones permitidas ahora
  publish <video> --privacy P --title T [--comments] [--duet] [--stitch] [--accept-music]
                                  publicación directa (P: PUBLIC_TO_EVERYONE, MUTUAL_FOLLOW_FRIENDS, FOLLOWER_OF_CREATOR, SELF_ONLY)
  draft <video>                   envía el vídeo a la bandeja de TikTok del creador
  list                            últimas publicaciones
"""


def cli(args) -> int:
    from . import config as config_mod
    from .db import DB
    if not args or args[0] in ("help", "-h", "--help"):
        print(HELP)
        return 0
    cfg = config_mod.load()
    cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
    db = DB(cfg.db_path)
    init(db)
    cmd, rest = args[0], args[1:]
    try:
        if cmd == "status":
            acc = account(db)
            print("modo:", "DEMO (API simulada)" if demo_mode() else "REAL")
            print("cuenta:", acc["display_name"] if acc else "sin conectar")
        elif cmd == "connect":
            url = authorize_url(db)
            print("Abre esta URL, autoriza y copia el code y el state del redirect:\n" + url)
            if demo_mode():
                state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
                print("Demo:", exchange_code(db, "demo-code", state))
        elif cmd == "code":
            print(exchange_code(db, rest[0], rest[1]))
        elif cmd == "creator":
            print(json.dumps(creator_info(db), ensure_ascii=False, indent=2))
        elif cmd in ("publish", "draft"):
            if not rest:
                print(HELP)
                return 1
            video = rest[0]
            if cmd == "draft":
                print(send_draft(db, video))
            else:
                opt = lambda n: rest[rest.index(n) + 1] if n in rest else ""
                print(publish(db, video, opt("--title"), {
                    "privacy": opt("--privacy"), "comments": "--comments" in rest, "duet": "--duet" in rest,
                    "stitch": "--stitch" in rest, "accept": "--accept-music" in rest}))
        elif cmd == "list":
            for r in db.q("select * from tiktok_posts order by id desc limit 20"):
                print(dict(r))
        else:
            print(HELP)
            return 1
    except (TikTokError, ValueError) as e:
        print("error:", e, file=sys.stderr)
        return 1
    return 0
