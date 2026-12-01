"""SQLite: leads, mensajes, estado por cuenta, eventos/alertas."""
from datetime import datetime, timezone
import sqlite3

STATUSES = ("new", "contacted", "replied", "interested", "call_booked", "closed",
            "not_interested", "do_not_contact", "skipped")

SCHEMA = """
create table if not exists accounts_state(
  account text primary key, paused integer not null default 0, pause_reason text, paused_at text,
  first_send_date text, next_send_at text, last_inbox_check text, last_discovery text,
  own_user_id text, own_username text, followers_cursor text);
create table if not exists leads(
  id integer primary key, account text not null, ig_user_id text, username text not null,
  full_name text, first_name text, is_private integer, is_verified integer,
  source text not null default 'followers', status text not null default 'new', skip_reason text,
  variant text, contacted_at text, last_out_at text, followups_sent integer not null default 0,
  next_followup_at text, replied_at text, last_preview_at text, notes text,
  created_at text not null, updated_at text not null, unique(account, username));
create index if not exists leads_status on leads(account, status);
create table if not exists messages(
  id integer primary key, lead_id integer references leads(id), account text not null,
  direction text not null check(direction in ('out','in')), kind text not null, variant text,
  body text not null, dry_run integer not null default 0, at text not null, ig_item_id text,
  unique(account, ig_item_id));
create table if not exists events(
  id integer primary key, account text, level text not null, kind text not null, detail text, at text not null);
create table if not exists settings(key text primary key, value text);
"""


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None


def parse(value):
    return datetime.fromisoformat(value) if value else None


class DB:
    def __init__(self, path):
        self.path = str(path)
        self.con = sqlite3.connect(self.path, timeout=30)
        self.con.row_factory = sqlite3.Row
        self.con.execute("pragma journal_mode=wal")
        self.con.execute("pragma synchronous=normal")  # en WAL sigue siendo seguro ante caídas de la app
        self.con.execute("pragma foreign_keys=on")
        self.con.executescript(SCHEMA)
        cols = {r[1] for r in self.con.execute("pragma table_info(accounts_state)")}
        if "pause_until" not in cols:
            self.con.execute("alter table accounts_state add column pause_until text")
        self.con.commit()

    def q(self, sql, *args):
        return self.con.execute(sql, args).fetchall()

    def one(self, sql, *args):
        return self.con.execute(sql, args).fetchone()

    def x(self, sql, *args):
        cur = self.con.execute(sql, args)
        self.con.commit()
        return cur

    # settings / events
    def setting(self, key, default=None):
        row = self.one("select value from settings where key=?", key)
        return row["value"] if row else default

    def set_setting(self, key, value):
        self.x("insert into settings(key,value) values(?,?) on conflict(key) do update set value=excluded.value", key, str(value))

    def event(self, account, level, kind, detail="", now=None):
        self.x("insert into events(account,level,kind,detail,at) values(?,?,?,?,?)",
               account, level, kind, detail, iso(now or utcnow()))

    # account state
    def state(self, account):
        self.x("insert or ignore into accounts_state(account) values(?)", account)
        return dict(self.one("select * from accounts_state where account=?", account))

    def set_state(self, account, **fields):
        self.state(account)
        cols = ", ".join(f"{k}=?" for k in fields)
        self.x(f"update accounts_state set {cols} where account=?", *fields.values(), account)

    # leads
    def upsert_lead(self, account, now=None, **f):
        ts = iso(now or utcnow())
        cur = self.x(
            """insert into leads(account, ig_user_id, username, full_name, first_name, is_private, is_verified,
                                 source, status, skip_reason, created_at, updated_at)
               values(?,?,?,?,?,?,?,?,?,?,?,?) on conflict(account, username) do nothing""",
            account, f.get("ig_user_id"), f["username"].lower(), f.get("full_name"), f.get("first_name"),
            int(bool(f.get("is_private"))), int(bool(f.get("is_verified"))), f.get("source", "followers"),
            f.get("status", "new"), f.get("skip_reason"), ts, ts)
        return cur.rowcount == 1

    def update_lead(self, lead_id, now=None, **fields):
        fields["updated_at"] = iso(now or utcnow())
        cols = ", ".join(f"{k}=?" for k in fields)
        self.x(f"update leads set {cols} where id=?", *fields.values(), lead_id)

    def add_message(self, lead_id, account, direction, kind, body, variant=None, dry_run=False, now=None, ig_item_id=None):
        try:
            self.x("""insert into messages(lead_id,account,direction,kind,variant,body,dry_run,at,ig_item_id)
                      values(?,?,?,?,?,?,?,?,?)""", lead_id, account, direction, kind, variant, body,
                   int(dry_run), iso(now or utcnow()), ig_item_id)
            return True
        except sqlite3.IntegrityError:
            return False
