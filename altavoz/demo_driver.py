"""Instagram simulado para el MODO DEMO: misma interfaz que `IGBrowser`, sin red ni navegador.

Seguidores, bandeja, publicaciones y comentarios son inventados y deterministas (semilla por cuenta).
Se activa con `backend = "demo"` en la cuenta o con la variable ALTAVOZ_BACKEND=demo.
Lo que "envía" se guarda en memoria (atributos `sent` y `replies`), nunca sale del equipo."""
import random
import time
import unicodedata

from .browser import SendResult

NOMBRES = ["Marta López", "Jordi Puig", "Laura García", "Pablo Ruiz", "Lucía Pérez", "Carlos Martín", "Nuria Soler",
           "Iván Torres", "Elena Navarro", "Sergio Gil", "Paula Romero", "Andrés Vidal", "Clara Ortega", "Hugo Serra",
           "Sara Molina", "Raúl Castro", "Inmobiliaria Sol", "TIENDA OUTLET", "", "Bea"]
COMENTARIOS = ["Info", "¿Cuánto hay que poner de entrada?", "Brutal", "@amiga mira esto", "me interesa",
               "follow back http://spam.example", "¿Esto se puede financiar?", "Muy buen vídeo, gracias por explicarlo"]
RESPUESTAS = ["¡Hola! Sí, me interesa, ¿qué tenéis por la costa?", "Ahora mismo no, gracias", "No me escribas más",
              "Busco algo para alquilar, presupuesto 150.000"]


def _ascii(text):
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))


class DemoDriver:
    instant = True

    def __init__(self, cfg, account):
        self.cfg, self.account = cfg, account
        self.rng = random.Random(f"altavoz-demo-{account}")
        self.uid = str(1000 + sum(map(ord, account)))
        self.username = cfg.accounts[account].get("handle") or f"demo_{account}"
        self.sent, self.replies = [], []
        self.followers = [{"pk": f"{self.uid}{i:03d}", "username": _ascii(f"{account[:4]}_{n.split()[0].lower() if n else 'user'}{i}"),
                           "full_name": n, "is_private": i % 7 == 0, "is_verified": i == 5}
                          for i, n in enumerate(self.rng.sample(NOMBRES, len(NOMBRES)) + self.rng.sample(NOMBRES, len(NOMBRES)))]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    # --- misma interfaz que IGBrowser
    def whoami(self):
        return self.uid, self.username

    def fetch_followers(self, own_user_id, limit, cursor=None, page_delay=(0, 0)):
        start = int(cursor or 0)
        page = self.followers[start:start + limit]
        nxt = start + len(page)
        users = [{"ig_user_id": u["pk"], "username": u["username"], "full_name": u["full_name"],
                  "is_private": u["is_private"], "is_verified": u["is_verified"]} for u in page]
        return users, (str(nxt) if nxt < len(self.followers) else None)

    def fetch_inbox(self, own_user_id):
        now_us = int(time.time() * 1e6)
        out = []
        for i, (username, _) in enumerate(self.sent[:3]):
            out.append({"username": username, "ig_user_id": "", "item_id": f"demo-{self.account}-{username}",
                        "timestamp_us": now_us, "text": RESPUESTAS[i % len(RESPUESTAS)]})
        return out

    def send_dm(self, username, text, cps=(4, 9), user_id=None):
        self.sent.append((username, text))
        return SendResult(True)

    def api(self, path):
        """Respuestas con la forma de la API web de Instagram para las rutas que usa `igposts`."""
        now = time.time()
        if path.startswith(f"/api/v1/feed/user/{self.uid}/"):
            items = [{"pk": f"{self.uid}9{i}", "code": f"DEMO{i}{self.account[:3]}",
                      "caption": {"text": cap}, "taken_at": now - 3600 * (i + 1) * 20, "comment_count": 4}
                     for i, cap in enumerate([
                         "Piso de ejemplo de 3 habitaciones para reformar. Comenta INFO y te mandamos la ficha.",
                         "Tres errores típicos al comprar tu primera vivienda para invertir."])]
            return {"items": items, "more_available": False}
        if "/comments/" in path and "child_comments" not in path:
            media = path.split("/media/")[1].split("/")[0]
            r = random.Random(media)
            texts = r.sample(COMENTARIOS, 4)
            return {"comments": [{"pk": f"{media}{j}", "text": t, "created_at": now - 600 * (4 - j),
                                  "child_comment_count": 0, "user": {"pk": f"88{j}{media[-2:]}",
                                                                     "username": f"seguidora_{j}{media[-2:]}",
                                                                     "full_name": NOMBRES[j]}}
                                 for j, t in enumerate(texts)]}
        if "child_comments" in path:
            return {"child_comments": []}
        return {}

    def reply_comment(self, media_id, comment_id, text):
        self.replies.append((comment_id, text))
        return f"demo-reply-{comment_id}"
