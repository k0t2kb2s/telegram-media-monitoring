import json
import os
import re
import tomllib
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
DATA = ROOT / "data"
GOLD = ROOT / "gold"

DEFAULTS = {
    "collect": {
        "max_posts": 500,
        "months": 6,
        "sleep_between_channels": 3.0,
        "retry_count": 3,
        "max_flood_wait": 900,
    },
    "gate": {
        "threshold": 2.0,
    },
    "dedup": {"hamming": 6},
    "analyze": {
        "max_tokens": 12000,
        "max_posts": 2000,
        "min_text_length": 15,
        "use_gate": False,
        "prompt_version": "v6-criticism-promotion",
        "request_batch_size": 5,
        "timeout_seconds": 300,
        "max_retries": 3,
        "retry_seconds": 5,
    },
    "gold": {"random_posts": 80, "hard_posts": 20, "seed": 42},
    "coordination": {"window_hours": 6},
}


def load_env():
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        os.environ.setdefault(key, val)


def settings():
    cfg = {k: dict(v) for k, v in DEFAULTS.items()}
    path = CONFIG / "settings.toml"
    if path.exists():
        with path.open("rb") as f:
            user = tomllib.load(f)
        for section, values in user.items():
            cfg.setdefault(section, {}).update(values)
    return cfg


def norm_channel(raw):
    s = raw.strip()
    s = re.sub(r"^https?://t\.me/", "", s)
    s = s.lstrip("@").strip("/")
    return s.lower()


def read_channels():
    path = CONFIG / "channels.txt"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        ctype = ""
        if "|" in line:
            line, ctype = [p.strip() for p in line.split("|", 1)]
        out.append((norm_channel(line), ctype))
    return out


URL_RE = re.compile(r"https?://[^\s)]+")
MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z]\w{3,31})")
HASHTAG_RE = re.compile(r"#(\w+)")
KAZAKH_RE = re.compile(r"[ӘәҒғҚқҢңӨөҰұҮүҺһІі]")


def extract_links(text):
    if not text:
        return [], [], []
    urls = URL_RE.findall(text)
    mentions = MENTION_RE.findall(text)
    tags = HASHTAG_RE.findall(text)
    return urls, mentions, tags


def detect_language(text):
    return "kk" if KAZAKH_RE.search(text or "") else "ru"


@lru_cache(maxsize=1)
def entity_labels():
    path = CONFIG / "entities_kz.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        item["canonical_id"]: item.get("name") or item["canonical_id"]
        for item in data.get("entities", [])
        if item.get("canonical_id")
    }
