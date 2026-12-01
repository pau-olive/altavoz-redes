"""Carga de configuración y de las llaves de seguridad (dry-run, kill switch)."""
from dataclasses import dataclass
from pathlib import Path
import os
import tomllib
from zoneinfo import ZoneInfo

ROOT = Path(os.environ.get("ALTAVOZ_ROOT", Path(__file__).resolve().parent.parent))


@dataclass
class Config:
    raw: dict
    root: Path

    def __post_init__(self):
        from . import templating
        templating.set_forbidden(self.raw.get("guard", {}).get("forbidden", []))

    @property
    def g(self):
        return self.raw["global"]

    @property
    def sending(self):
        return self.raw["sending"]

    @property
    def discovery(self):
        return self.raw["discovery"]

    @property
    def accounts(self):
        return self.raw["accounts"]

    @property
    def coordination(self):
        return self.raw.get("coordination", {})

    @property
    def tz(self):
        return ZoneInfo(self.g.get("timezone", "Europe/Madrid"))

    @property
    def db_path(self):
        return Path(os.environ.get("ALTAVOZ_DB", self.root / "data" / "altavoz.sqlite3"))

    def profile_dir(self, account):
        return self.root / "profiles" / account

    def killed(self, db=None):
        if (self.root / "KILL").exists():
            return True
        return bool(db and db.setting("kill") == "1")

    def live(self, account, templates):
        """True solo si las 4 llaves están puestas. Si no, todo es simulación."""
        return (
            not self.g.get("dry_run", True)
            and bool(self.accounts[account].get("enabled"))
            and bool(templates.get("approved"))
            and (self.root / "ENABLE_SENDING").exists()
        )


def load(path=None):
    root = ROOT
    path = Path(path or os.environ.get("ALTAVOZ_CONFIG", root / "config.toml"))
    with path.open("rb") as fh:
        return Config(tomllib.load(fh), root)
