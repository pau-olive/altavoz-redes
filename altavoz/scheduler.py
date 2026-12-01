"""Cerebro: descubre seguidores, decide a quién escribir, respeta límites, detecta respuestas."""
from datetime import datetime, timedelta, time as dtime
import random

from . import templating
from .browser import Blocked, NotLoggedIn
from .db import iso, parse


def local_now(cfg, now):
    return now.astimezone(cfg.tz)


def in_window(cfg, now):
    t = local_now(cfg, now).time()
    start = dtime.fromisoformat(cfg.g.get("window_start", "09:00"))
    end = dtime.fromisoformat(cfg.g.get("window_end", "21:00"))
    return start <= t < end


def day_bounds(cfg, now):
    d = local_now(cfg, now).date()
    start = datetime.combine(d, dtime(0), cfg.tz)
    return iso(start), iso(start + timedelta(days=1))


def daily_cap(cfg, first_send_date, now):
    """Rampa de calentamiento según días desde el primer envío real."""
    ramp = cfg.raw.get("warmup", {}).get("ramp", [[1, 5]])
    ceiling = int(cfg.sending.get("max_per_day", 20))
    day = 1
    if first_send_date:
        day = (local_now(cfg, now).date() - datetime.fromisoformat(first_send_date).date()).days + 1
    cap = ramp[0][1]
    for start_day, value in ramp:
        if day >= start_day:
            cap = value
    return min(cap, ceiling)


def step_back(cfg, db, account, now):
    """Incidente: la rampa baja un escalón (se mueve first_send_date para que hoy cuente como el inicio del escalón anterior)."""
    st = db.state(account)
    if not st["first_send_date"]:
        return
    ramp = cfg.raw.get("warmup", {}).get("ramp", [[1, 5]])
    today = local_now(cfg, now).date()
    day = (today - datetime.fromisoformat(st["first_send_date"]).date()).days + 1
    starts = [d for d, _ in ramp if d <= day]
    target = starts[-2] if len(starts) >= 2 else 1
    db.set_state(account, first_send_date=(today - timedelta(days=target - 1)).isoformat())
    db.event(account, "warn", "rampa_atras", f"día {day} -> día {target}", now)


def _coord_state(cfg, account):
    """Estado que publica otro automatismo que comparte la cuenta (opcional, ver [coordination] en config.toml)."""
    import json
    from pathlib import Path
    path = cfg.coordination.get("state_file")
    if not path:
        return None
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = cfg.root / p
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text()).get(account, {})
    except Exception:
        return None


def external_actions_today(cfg, account, now):
    """(acciones de hoy del otro automatismo, si ha registrado una pausa hoy). Sin fichero: (0, False).
    Si el fichero existe pero no se puede leer, se asume lo peor (20 acciones)."""
    if not cfg.coordination.get("state_file"):
        return 0, False
    st = _coord_state(cfg, account)
    if st is None:
        return 20, False
    return int(st.get("actions_today", 0)), bool(st.get("paused_today"))


def external_pause(cfg, account, now):
    """Si el otro automatismo tiene la misma cuenta en pausa o con login bloqueado, los DMs también esperan."""
    st = _coord_state(cfg, account) or {}
    if st.get("login_blocked"):
        return "login_bloqueado"
    if now.timestamp() < st.get("pause_until", 0):
        return "pausa_hasta_" + str(st["pause_until"])
    return ""


class Engine:
    def __init__(self, cfg, db, driver_factory=None, rng=None, follow_counter=external_actions_today, alert=None):
        self.cfg, self.db = cfg, db
        self.driver_factory = driver_factory
        self.rng = rng or random.Random()
        self.follow_counter = follow_counter
        self.alert = alert or (lambda account, msg: None)
        self._templates = {}
        self.ext_pause = external_pause

    def templates(self, account):
        if account not in self._templates:
            self._templates[account] = templating.load(self.cfg.root / self.cfg.accounts[account]["templates"])
        return self._templates[account]

    def live(self, account):
        return self.cfg.live(account, self.templates(account))

    def pause_account(self, account, reason, now):
        """Pausa automática 24-48 h (vuelve sola) y un escalón atrás en la rampa."""
        hours = self.rng.uniform(*self.cfg.raw.get("warmup", {}).get("pause_hours", [24, 48]))
        step_back(self.cfg, self.db, account, now)
        self.db.set_state(account, paused=1, pause_reason=f"auto:{reason}", paused_at=iso(now),
                          pause_until=iso(now + timedelta(hours=hours)))
        self.db.event(account, "alert", "pausa_automatica", reason, now)
        self.alert(account, f"Cuenta {account} PAUSADA automáticamente: {reason}")

    # ---------- descubrimiento
    def discover(self, account, now, users=None, driver=None):
        """Guarda seguidores nuevos. `users` permite inyectar datos (tests); si no, usa el navegador."""
        d = self.cfg.discovery
        st = self.db.state(account)
        cursor = st.get("followers_cursor")
        if users is None:
            if not st.get("own_user_id"):
                raise NotLoggedIn(f"{account}: falta `altavoz whoami {account}` tras el login")
            users, cursor = driver.fetch_followers(st["own_user_id"], int(d.get("max_new_per_run", 150)), cursor,
                                                   tuple(d.get("page_delay_seconds", [4, 9])))
        added = skipped = 0
        kw = [k.lower() for k in d.get("skip_keywords", [])]
        for u in users:
            if not u.get("username"):
                continue
            reason = None
            hay = (u["username"] + " " + (u.get("full_name") or "")).lower()
            if u["username"].lower() in {x.lower() for x in d.get("exclude_usernames", [])}:
                reason = "cuenta_propia_o_excluida"
            elif d.get("skip_private") and u.get("is_private"):
                reason = "privado"
            elif d.get("skip_verified") and u.get("is_verified"):
                reason = "verificado"
            elif d.get("skip_no_name") and not u.get("full_name"):
                reason = "sin_nombre"
            elif any(k in hay for k in kw):
                reason = "palabra_clave"
            if self.db.one("select 1 from leads where username=? and status not in ('new','skipped')", u["username"].lower()):
                reason = reason or "ya_contactado_otra_cuenta"
            first = templating.first_name_from(u.get("full_name"), u["username"])
            new = self.db.upsert_lead(account, now, ig_user_id=u.get("ig_user_id"), username=u["username"],
                                      full_name=u.get("full_name"), first_name=first, is_private=u.get("is_private"),
                                      is_verified=u.get("is_verified"), status="skipped" if reason else "new",
                                      skip_reason=reason)
            added += new and not reason
            skipped += new and bool(reason)
        self.db.set_state(account, last_discovery=iso(now), followers_cursor=cursor)
        self.db.event(account, "info", "descubrimiento", f"{len(users)} leídos, {added} nuevos, {skipped} descartados", now)
        return added, skipped

    # ---------- envío
    def next_job(self, account, now, live):
        if live:
            row = self.db.one("""select * from leads where account=? and status='contacted' and next_followup_at is not null
                                 and next_followup_at<=? order by next_followup_at limit 1""", account, iso(now))
            if row:
                return dict(row), "followup"
            row = self.db.one("""select * from leads where account=? and status='new' and username not in
                                 (select username from leads where account<>? and status not in ('new','skipped'))
                                 order by id limit 1""", account, account)
            return (dict(row), "initial") if row else (None, None)
        # simulación: rota leads nuevos sin tocar su estado
        row = self.db.one("""select * from leads where account=? and status='new'
                             order by last_preview_at is not null, last_preview_at, id limit 1""", account)
        return (dict(row), "initial") if row else (None, None)

    def sent_today(self, account, now, live):
        start, end = day_bounds(self.cfg, now)
        return self.db.one("""select count(*) n from messages where account=? and direction='out' and dry_run=?
                              and at>=? and at<?""", account, 0 if live else 1, start, end)["n"]

    def try_send(self, account, now, driver=None):
        """Un paso de envío para una cuenta. Devuelve una cadena con lo que ha pasado."""
        st = self.db.state(account)
        if self.cfg.killed(self.db):
            return "kill"
        if st["paused"]:
            until = parse(st.get("pause_until"))
            if not (until and now >= until and (st["pause_reason"] or "").startswith("auto:")):
                return "pausada"
            self.db.set_state(account, paused=0, pause_reason=None, pause_until=None)
            self.db.event(account, "info", "reanudada_auto", "fin de la pausa automática", now)
        if (why := self.ext_pause(self.cfg, account, now)):
            return f"espera_externa({why})"
        if not in_window(self.cfg, now):
            return "fuera_de_horario"
        if st["next_send_at"] and parse(st["next_send_at"]) > now:
            return "esperando_pausa"
        live = self.live(account)
        cap = daily_cap(self.cfg, st["first_send_date"], now)
        done = self.sent_today(account, now, live)
        if done >= cap:
            return f"tope_diario({done}/{cap})"
        if live:
            follows, follow_paused = self.follow_counter(self.cfg, account, now)
            if follow_paused:
                self.pause_account(account, "el otro automatismo de la cuenta registró una pausa hoy", now)
                return "pausada"
            joint = int(self.cfg.g.get("combined_action_cap", 0))  # 0 = DMs se cuentan aparte
            if joint and done + follows >= joint:
                return f"tope_combinado({done}+{follows})"
        gap = lambda: now + timedelta(minutes=self.rng.uniform(self.cfg.sending["min_gap_minutes"], self.cfg.sending["max_gap_minutes"]))
        if self.rng.random() < float(self.cfg.sending.get("skip_tick_probability", 0)):
            self.db.set_state(account, next_send_at=iso(now + timedelta(minutes=self.rng.uniform(3, 12))))
            return "salto_aleatorio"
        lead, kind = self.next_job(account, now, live)
        if not lead:
            return "sin_leads"
        tpl = self.templates(account)
        step = lead["followups_sent"] if kind == "followup" else 0
        raw, variant = templating.pick(tpl, kind, step, self.rng)
        body = templating.render(raw, lead, self.cfg.accounts[account]["label"])
        if not live:
            self.db.add_message(lead["id"], account, "out", kind, body, variant, dry_run=True, now=now)
            self.db.update_lead(lead["id"], now, last_preview_at=iso(now))
            self.db.set_state(account, next_send_at=iso(gap()))
            self.db.event(account, "info", "simulado", f"@{lead['username']} [{variant}] {body}", now)
            return f"simulado:@{lead['username']}:{variant}"
        try:
            res = driver.send_dm(lead["username"], body, (self.cfg.sending["typing_cps_min"], self.cfg.sending["typing_cps_max"]),
                                 user_id=lead["ig_user_id"])
        except Blocked as e:
            self.pause_account(account, str(e), now)
            return f"bloqueo:{e}"
        if not res.ok:
            self.db.update_lead(lead["id"], now, status="skipped", skip_reason=res.reason)
            self.db.set_state(account, next_send_at=iso(now + timedelta(minutes=self.rng.uniform(2, 6))))
            self.db.event(account, "warn", "no_enviado", f"@{lead['username']}: {res.reason}", now)
            return f"no_enviado:{res.reason}"
        self.db.add_message(lead["id"], account, "out", kind, body, variant, dry_run=False, now=now)
        fups = tpl.get("followups", [])
        sent_fups = lead["followups_sent"] + (1 if kind == "followup" else 0)
        base = now if kind == "initial" else parse(lead["contacted_at"])
        nxt = None
        if sent_fups < len(fups):  # after_days cuenta desde el primer mensaje, y nunca antes de 1 día tras el último
            nxt = iso(max(base + timedelta(days=fups[sent_fups]["after_days"]), now + timedelta(days=1)))
        if kind == "initial":
            self.db.update_lead(lead["id"], now, status="contacted", contacted_at=iso(now), variant=variant,
                                last_out_at=iso(now), next_followup_at=nxt)
        else:
            self.db.update_lead(lead["id"], now, followups_sent=sent_fups, last_out_at=iso(now), next_followup_at=nxt)
        if not st["first_send_date"]:
            self.db.set_state(account, first_send_date=local_now(self.cfg, now).date().isoformat())
        self.db.set_state(account, next_send_at=iso(gap()))
        self.db.event(account, "info", "enviado", f"@{lead['username']} [{variant}]", now)
        return f"enviado:@{lead['username']}:{variant}"

    # ---------- respuestas
    def ingest_inbox(self, account, items, now):
        new_replies = 0
        for it in items:
            lead = self.db.one("select * from leads where account=? and username=?", account, it["username"])
            if not lead or not lead["contacted_at"]:
                continue
            at = datetime.fromtimestamp(it["timestamp_us"] / 1e6, tz=now.tzinfo) if it["timestamp_us"] else now
            if at < parse(lead["contacted_at"]):
                continue
            if not self.db.add_message(lead["id"], account, "in", "reply", it["text"], now=at, ig_item_id=it["item_id"]):
                continue
            new_replies += 1
            if templating.is_opt_out(it["text"]):
                self.db.update_lead(lead["id"], now, status="do_not_contact", next_followup_at=None, replied_at=iso(at))
            elif lead["status"] == "contacted":
                self.db.update_lead(lead["id"], now, status="replied", next_followup_at=None, replied_at=iso(at))
            self.db.event(account, "info", "respuesta", f"@{it['username']}: {it['text'][:120]}", now)
        self.db.set_state(account, last_inbox_check=iso(now))
        return new_replies
