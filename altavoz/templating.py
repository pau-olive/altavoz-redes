"""Plantillas: variantes A/B, placeholders y filtro de seguridad del texto."""
import random
import re
import tomllib
import unicodedata

PLACEHOLDERS = {"saludo", "first_name", "username", "full_name", "cuenta"}
# Siempre prohibido: enlaces acortados. El resto de vetos (teléfonos internos, marcas...) va en [guard] de config.toml.
BASE_FORBIDDEN = [(re.compile(r"bit\.ly|tinyurl|t\.co/", re.I), "enlace acortado")]
FORBIDDEN = list(BASE_FORBIDDEN)


def set_forbidden(pairs):
    """Carga los vetos de [guard] forbidden = [[patrón, motivo], ...]."""
    FORBIDDEN[:] = BASE_FORBIDDEN + [(re.compile(rx, re.I), why) for rx, why in (pairs or [])]
NOT_A_NAME = re.compile(r"\d|inmo|real ?estate|invest|capital|grupo|group|s\.?l\.?$|shop|store|oficial|official", re.I)
OPT_OUT = re.compile(r"\b(no me (interesa|escribas|molestes)|baja|stop|para ya|no gracias|spam|dejad de)\b", re.I)


def load(path):
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    problems = validate(data)
    if problems:
        raise ValueError(f"{path}: " + "; ".join(problems))
    return data


def validate(data):
    problems = []
    initial = data.get("initial", {}).get("variants", [])
    if not 1 <= len(initial) <= 5:
        problems.append("initial necesita entre 1 y 5 variantes")
    fups = data.get("followups", [])
    if len(fups) > 2:
        problems.append("máximo 2 seguimientos")
    for i, f in enumerate(fups):
        if not 1 <= len(f.get("variants", [])) <= 5:
            problems.append(f"followup {i+1}: entre 1 y 5 variantes")
        if int(f.get("after_days", 0)) < 1:
            problems.append(f"followup {i+1}: after_days >= 1")
    for text in all_texts(data):
        problems += [f"{why}: {text[:40]}…" for why in guard(text)]
        for name in re.findall(r"\{(\w+)\}", text):
            if name not in PLACEHOLDERS:
                problems.append(f"placeholder desconocido {{{name}}}")
        if len(text) > 400:
            problems.append(f"demasiado largo ({len(text)}): {text[:40]}…")
    return problems


def all_texts(data):
    yield from data.get("initial", {}).get("variants", [])
    for f in data.get("followups", []):
        yield from f.get("variants", [])


def guard(text):
    return [why for rx, why in FORBIDDEN if rx.search(text)]


def first_name_from(full_name, username=""):
    if not full_name:
        return ""
    cleaned = "".join(ch for ch in full_name if unicodedata.category(ch)[0] in "LZ" or ch in "-'")
    words = cleaned.split()
    if not words or NOT_A_NAME.search(full_name) or len(words) > 4:
        return ""
    if full_name.isupper() and len(words) > 1:
        return ""
    if len(words) == 1 and re.sub(r"[^a-z]", "", full_name.lower()) == re.sub(r"[^a-z]", "", (username or "").lower()):
        return ""
    if re.search(r"[._]", full_name.split()[0]):
        return ""
    word = words[0].strip("-'")
    if not 2 <= len(word) <= 15 or word.isupper() and len(word) > 3 and len(words) == 1:
        return ""
    return word[:1].upper() + word[1:].lower()


def render(text, lead, account_label):
    first = lead.get("first_name") or ""
    values = {
        "first_name": first,
        "saludo": f"Hola {first}" if first else "Hola",
        "username": lead.get("username", ""),
        "full_name": lead.get("full_name") or "",
        "cuenta": account_label,
    }
    out = re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), text)
    out = re.sub(r"[ \t]+", " ", out).strip()
    problems = guard(out)
    if problems:
        raise ValueError("texto bloqueado: " + ", ".join(problems))
    return out


def pick(data, kind, step=0, rng=random):
    """kind='initial' o 'followup'. Devuelve (texto, etiqueta_variante)."""
    variants = data["initial"]["variants"] if kind == "initial" else data["followups"][step]["variants"]
    i = rng.randrange(len(variants))
    label = ("I" if kind == "initial" else f"F{step+1}") + "ABCDE"[i]
    return variants[i], label


def is_opt_out(text):
    return bool(OPT_OUT.search(text or ""))
