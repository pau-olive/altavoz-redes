"""Instagram vía sesión real de navegador (Chrome + perfil persistente por cuenta).

Nunca escribe contraseñas: el login lo hace una persona en la ventana que abre `login`.
Todas las llamadas a la API web se hacen DESDE la página ya logueada (como haría el
propio instagram.com), con pausas humanas.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import json
import random
import re
import time

APP_ID = "936619743392459"
ORIGIN = "https://www.instagram.com"
BLOCK_URL = re.compile(r"/challenge|/checkpoint|/accounts/suspended|/accounts/disabled|/accounts/login", re.I)
BLOCK_TEXT = re.compile(
    r"try again later|int[ée]ntalo de nuevo m[áa]s tarde|we restrict certain activity|restringimos determinad[ao]s? actividad|"
    r"action blocked|acci[óo]n bloqueada|feedback_required|challenge_required|checkpoint_required|"
    r"confirm (it'?s|that it'?s) you|confirma que eres t[úu]|account (has been )?suspended|cuenta (ha sido )?suspendida|"
    r"please wait a few minutes|espera unos minutos|we limit how often|limitamos la frecuencia",
    re.I,
)


class Blocked(Exception):
    """Instagram ha puesto un bloqueo/challenge: la cuenta se pausa sola."""


class NotLoggedIn(Exception):
    pass


@dataclass
class SendResult:
    ok: bool
    reason: str = ""


def detect_block(url="", text="", status=200):
    if url and BLOCK_URL.search(url):
        return "url:" + BLOCK_URL.search(url).group().strip("/")
    if status == 429:
        return "http_429"
    m = BLOCK_TEXT.search(text or "")
    return ("texto:" + m.group().lower()) if m else ""


def parse_followers(payload):
    """Respuesta de /friendships/<id>/followers/ -> (lista de dicts, siguiente cursor)."""
    users = []
    for u in payload.get("users", []):
        users.append({
            "ig_user_id": str(u.get("pk") or u.get("pk_id") or u.get("id") or ""),
            "username": u.get("username", ""),
            "full_name": u.get("full_name") or "",
            "is_private": bool(u.get("is_private")),
            "is_verified": bool(u.get("is_verified")),
        })
    return users, payload.get("next_max_id")


def parse_inbox(payload, own_user_id):
    """Respuesta de /direct_v2/inbox/ -> lista de mensajes entrantes por usuario."""
    out = []
    for thread in payload.get("inbox", {}).get("threads", []):
        users = thread.get("users", [])
        if len(users) != 1:
            continue  # solo conversaciones 1 a 1
        other = users[0]
        for item in thread.get("items", []):
            if str(item.get("user_id")) == str(own_user_id):
                continue
            text = item.get("text") or (item.get("item_type") and f"[{item.get('item_type')}]") or ""
            out.append({
                "username": other.get("username", "").lower(),
                "ig_user_id": str(other.get("pk", "")),
                "item_id": str(item.get("item_id")),
                "timestamp_us": int(item.get("timestamp", 0)),
                "text": text,
            })
    return out


@contextmanager
def account_lock(cfg, account):
    path = cfg.root / "data" / f"{account}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(f"la cuenta {account} ya está en uso por otro proceso (¿ventana de login abierta?)")
        yield


class IGBrowser:
    """Driver real. Requiere que la persona haya iniciado sesión antes con `altavoz login <cuenta>`."""

    def __init__(self, cfg, account, headless=False):
        self.cfg, self.account, self.headless = cfg, account, headless
        self._lock = self._pw = self.ctx = self.page = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._lock = account_lock(self.cfg, self.account)
        self._lock.__enter__()
        self._pw = sync_playwright().start()
        profile = self.cfg.profile_dir(self.account)
        profile.mkdir(parents=True, exist_ok=True)
        profile.chmod(0o700)
        self.ctx = self._pw.chromium.launch_persistent_context(
            str(profile), channel="chrome", headless=self.headless, locale="es-ES",
            timezone_id=self.cfg.g.get("timezone", "Europe/Madrid"), viewport={"width": 1280, "height": 860},
            args=["--no-first-run", "--no-default-browser-check", "--disable-features=Translate"])
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        return self

    def __exit__(self, *exc):
        try:
            self.ctx and self.ctx.close()
        finally:
            self._pw and self._pw.stop()
            self._lock.__exit__(*exc)

    # --- utilidades
    def pause(self, a=1.5, b=4.0):
        time.sleep(random.uniform(a, b))

    def check_block(self, status=200, text=None):
        body = text if text is not None else self.page.inner_text("body", timeout=5000)
        reason = detect_block(self.page.url, body[:20000], status)
        if reason:
            raise Blocked(reason)

    def goto(self, url):
        self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        self.pause(2.5, 5)
        self.dismiss_popups()
        self.check_block()

    def dismiss_popups(self):
        for name in ("Ahora no", "Not Now", "Not now", "Permitir todas las cookies", "Allow all cookies"):
            btn = self.page.get_by_role("button", name=name, exact=True)
            if btn.count():
                try:
                    btn.first.click(timeout=4000)
                    self.pause(0.8, 1.6)
                except Exception:
                    pass

    def api(self, path):
        res = self.page.evaluate(
            """async ([url, appId]) => {
                const csrf = (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || "";
                const r = await fetch(url, {credentials: "include", headers: {
                    "x-ig-app-id": appId, "x-csrftoken": csrf, "x-requested-with": "XMLHttpRequest"}});
                return {status: r.status, url: r.url, text: await r.text()};
            }""", [ORIGIN + path, APP_ID])
        reason = detect_block(res["url"], res["text"][:4000], res["status"])
        if reason:
            raise Blocked(reason)
        if res["status"] != 200:
            raise RuntimeError(f"HTTP {res['status']} en {path}")
        return json.loads(res["text"])

    # --- operaciones
    def whoami(self):
        self.page.goto(ORIGIN + "/", wait_until="domcontentloaded", timeout=45000)
        self.pause(2.5, 5)
        uid = next((c["value"] for c in self.ctx.cookies(ORIGIN) if c["name"] == "ds_user_id"), None)
        if not uid:
            raise NotLoggedIn(self.account)
        self.dismiss_popups()
        self.check_block()
        info = self.api(f"/api/v1/users/{uid}/info/")
        return uid, info["user"]["username"]

    def fetch_followers(self, own_user_id, limit, cursor=None, page_delay=(4, 9)):
        got, pages = [], 0
        while len(got) < limit:
            qs = f"?count=25&search_surface=follow_list_page" + (f"&max_id={cursor}" if cursor else "")
            users, cursor = parse_followers(self.api(f"/api/v1/friendships/{own_user_id}/followers/{qs}"))
            got += users
            pages += 1
            if not cursor:
                break
            time.sleep(random.uniform(*page_delay))
        return got[:limit], cursor

    def fetch_inbox(self, own_user_id):
        if "/direct/" not in self.page.url:
            self.goto(ORIGIN + "/direct/inbox/")
        return parse_inbox(self.api("/api/v1/direct_v2/inbox/?persistentBadging=true&folder=&limit=20&thread_message_limit=10"), own_user_id)

    def open_new_chat(self, username):
        """Abre un chat nuevo desde Mensajes > Nuevo mensaje (sirve aunque su perfil no muestre 'Mensaje')."""
        self.goto(f"{ORIGIN}/direct/inbox/")
        self.pause(2, 4)
        self.dismiss_popups()
        opener = self.page.get_by_role("button", name=re.compile(r"^(Send message|Enviar mensaje)$", re.I))
        if not opener.count():
            opener = self.page.locator('svg[aria-label="New message"], svg[aria-label="Nuevo mensaje"]').locator("xpath=..")
        if not opener.count():
            return False
        opener.first.click()
        self.pause(1.5, 3)
        dlg = self.page.get_by_role("dialog").last
        search = dlg.locator("input").first
        try:
            search.wait_for(timeout=15000)
        except Exception:
            return False
        search.click()
        for ch in username:
            self.page.keyboard.type(ch)
            time.sleep(random.uniform(0.08, 0.2))
        self.pause(3, 4.5)
        row = dlg.get_by_text(username, exact=True).first
        try:
            row.wait_for(timeout=12000)
        except Exception:
            return False
        row.click()
        self.pause(1, 2)
        go = dlg.get_by_role("button", name=re.compile(r"^(Chat|Chatear|Next|Siguiente)$", re.I))
        if not go.count():
            return False
        go.first.click()
        self.pause(3, 5)
        return True

    def send_dm(self, username, text, cps=(4, 9), user_id=None):
        self.goto(f"{ORIGIN}/{username}/")
        if self.page.get_by_text(re.compile(r"Sorry, this page isn't available|Esta página no está disponible", re.I)).count():
            return SendResult(False, "perfil_no_existe")
        btn = self.page.get_by_role("button", name=re.compile(r"^(Enviar mensaje|Mensaje|Message)$", re.I))
        if not btn.count():
            btn = self.page.get_by_role("link", name=re.compile(r"^(Enviar mensaje|Mensaje|Message)$", re.I))
        if btn.count():
            self.pause(1, 3)
            btn.first.click()
            self.pause(3, 6)
        elif not self.open_new_chat(username):   # sin botón (p. ej. no le seguimos): Mensajes > Nuevo mensaje
            return SendResult(False, "sin_boton_mensaje")
        self.dismiss_popups()
        self.check_block()
        box = self.page.locator('div[role="textbox"][contenteditable="true"], textarea[placeholder]').first
        box.wait_for(timeout=20000)
        box.click()
        self.pause(0.8, 2)
        for i, line in enumerate(text.split("\n")):
            if i:
                self.page.keyboard.press("Shift+Enter")
            for ch in line:
                self.page.keyboard.type(ch)
                time.sleep(random.uniform(1 / cps[1], 1 / cps[0]))
        self.pause(0.8, 2.5)
        self.page.keyboard.press("Enter")
        self.pause(3, 5)
        self.check_block()
        probe = text.split("\n")[0][:25]
        if not self.page.get_by_text(probe, exact=False).count():
            return SendResult(False, "no_confirmado")
        return SendResult(True)
