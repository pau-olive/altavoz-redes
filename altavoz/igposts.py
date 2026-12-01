"""Publicaciones propias, sus comentarios y respuesta a un comentario.

Funciona con cualquier driver que tenga `api(path)` (GET a la API web de Instagram desde la sesión ya iniciada):
el navegador real (`IGBrowser`) y el simulado (`DemoDriver`). Todo en el formato JSON crudo de Instagram."""
import random
import re
import time
import urllib.parse

from .browser import ORIGIN


def _get(d, path, params=None):
    qs = ("?" + urllib.parse.urlencode(params)) if params else ""
    return d.api(f"/api/v1/{path}{qs}")


def own_posts(d, user_id, days=14, max_pages=3, username=None):
    out, max_id = [], ""
    cutoff = time.time() - days * 86400
    for _ in range(max_pages):
        params = {"count": 12}
        if max_id:
            params["max_id"] = max_id
        data = _get(d, f"feed/user/{user_id}/", params)
        stop = False
        for it in data.get("items", []):
            ts = float(it.get("taken_at") or 0)
            if ts < cutoff:
                if not (it.get("timeline_pinned_user_ids") or it.get("clips_tab_pinned_user_ids")):
                    stop = True
                continue
            out.append({"media_id": str(it.get("pk") or str(it.get("id", "")).split("_")[0]), "code": it.get("code"),
                        "caption": ((it.get("caption") or {}).get("text") or ""), "taken_at": ts,
                        "comment_count": int(it.get("comment_count") or 0),
                        "comments_disabled": bool(it.get("comments_disabled"))})
        max_id = data.get("next_max_id") or ""
        if stop or not max_id or not data.get("more_available"):
            break
        time.sleep(random.uniform(2, 5) if not getattr(d, "instant", False) else 0)
    return out


def comments(d, media_id, pages=5):
    out, cursor = [], ""
    for _ in range(pages):
        params = {"can_support_threading": "true", "permalink_enabled": "false"}
        if cursor:
            params["min_id"] = cursor
        data = _get(d, f"media/{media_id}/comments/", params)
        out += data.get("comments", [])
        cursor = data.get("next_min_id") or ""
        if not cursor or not data.get("has_more_headload_comments", data.get("has_more_comments")):
            break
        time.sleep(0 if getattr(d, "instant", False) else random.uniform(1.5, 3.5))
    return out


def child_comments(d, media_id, comment_id):
    data = _get(d, f"media/{media_id}/comments/{comment_id}/child_comments/", {"max_id": ""})
    return data.get("child_comments", [])


def our_reply_exists(d, media_id, c, own_user_id, text=None):
    kids = c.get("preview_child_comments") or []
    if int(c.get("child_comment_count") or 0) > len(kids):
        kids = child_comments(d, media_id, c["pk"])
    for k in kids:
        if str((k.get("user") or {}).get("pk") or k.get("user_id")) == str(own_user_id):
            body = re.sub(r"^@[\w.]+\s*", "", k.get("text", "")).strip()
            if text is None or body == text.strip() or k.get("text", "").strip() == text.strip():
                return True
    return False


CLICK_REPLY = """([user, snippet]) => {
  const prof = (el) => new Set([...el.querySelectorAll('a[href]')].map(x => x.getAttribute('href'))
                        .filter(h => /^\\/[A-Za-z0-9._]+\\/$/.test(h)));
  for (const a of document.querySelectorAll('a[href="/' + user + '/"]')) {
    let el = a;
    for (let i = 0; i < 10 && el.parentElement; i++) {
      el = el.parentElement;
      const users = prof(el);
      if (users.size > 1) break;                       // nos salimos del comentario
      if (!(el.innerText || '').includes(snippet)) continue;
      const b = [...el.querySelectorAll('[role=button], button, span')].find(x => /^(Reply|Responder)$/.test((x.innerText || '').trim()));
      if (b) { b.scrollIntoView({block: 'center'}); b.click(); return true; }
    }
  }
  return false;
}"""


def _web_reply(d, code, username, comment_text, text, dry=False):
    pg = d.page
    d.goto(f"{ORIGIN}/p/{code}/")
    pg.wait_for_timeout(random.randint(3000, 5000))
    snippet = (comment_text or "").strip()[:30]
    if not pg.evaluate(CLICK_REPLY, [username, snippet]):
        return None
    pg.wait_for_timeout(random.randint(900, 1600))
    box = pg.locator('textarea[aria-label*="comment" i], textarea[placeholder*="comment" i], textarea[aria-label*="comentario" i], '
                     'textarea[placeholder*="comentario" i]').first
    box.wait_for(state="visible", timeout=15000)
    if not (box.input_value() or "").lower().startswith("@" + username.lower()):
        box.fill("")                                  # la web no ha marcado la respuesta a ESTE comentario: no publicamos
        return None
    if dry:
        box.fill("")
        return "dry"
    box.click()
    pg.keyboard.press("End")
    pg.wait_for_timeout(random.randint(400, 900))
    if not (box.input_value() or "").endswith(" "):
        pg.keyboard.type(" ")                        # que la mención no se pegue al texto
    box.press_sequentially(text, delay=random.randint(40, 80), timeout=90000)
    pg.wait_for_timeout(random.randint(600, 1200))
    post = pg.get_by_role("button", name=re.compile(r"^(Post|Publicar)$"))
    if post.count():
        post.first.click()
    else:
        box.press("Enter")
    pg.wait_for_timeout(5000)
    d.check_block()
    return "web-ui"


def reply(d, media_id, comment_id, text, code=None, username=None, comment_text=None):
    """Publica `text` como respuesta en el hilo del comentario. Devuelve un id, 'web-ui' o None.
    Si el driver sabe responder por sí mismo (`reply_comment`), se usa; si no, se hace como una persona en la web."""
    if hasattr(d, "reply_comment"):
        return d.reply_comment(media_id, comment_id, text)
    return _web_reply(d, code, username, comment_text, text)
