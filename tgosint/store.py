import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .common import DATA


BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    username TEXT PRIMARY KEY,
    title TEXT,
    about TEXT,
    participants INTEGER,
    linked_chat TEXT,
    pinned_text TEXT,
    first_msg_date TEXT,
    channel_type TEXT,
    collected_at TEXT
);

CREATE TABLE IF NOT EXISTS posts (
    channel TEXT,
    msg_id INTEGER,
    date TEXT,
    text TEXT,
    views INTEGER,
    forwards INTEGER,
    reactions TEXT,
    replies INTEGER,
    media_type TEXT,
    fwd_from_channel TEXT,
    fwd_from_msg INTEGER,
    urls TEXT,
    mentions TEXT,
    hashtags TEXT,
    PRIMARY KEY (channel, msg_id)
);

CREATE TABLE IF NOT EXISTS post_meta (
    channel TEXT,
    msg_id INTEGER,
    dup_group TEXT,
    is_candidate INTEGER,
    gate_score REAL,
    PRIMARY KEY (channel, msg_id)
);

CREATE TABLE IF NOT EXISTS analysis_runs (
    run_id TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    status TEXT NOT NULL,
    requested INTEGER NOT NULL DEFAULT 0,
    succeeded INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_posts_channel ON posts(channel);
CREATE INDEX IF NOT EXISTS idx_meta_group ON post_meta(dup_group);
"""


LABEL_SCHEMA = """
CREATE TABLE IF NOT EXISTS labels (
    channel TEXT,
    msg_id INTEGER,
    run_id TEXT NOT NULL,
    criticism_present INTEGER NOT NULL,
    post_origin TEXT NOT NULL,
    classification_confidence REAL NOT NULL,
    promotion_label TEXT NOT NULL DEFAULT 'not_assessed',
    promotion_subject_raw TEXT NOT NULL DEFAULT '',
    promotion_reason TEXT NOT NULL DEFAULT '',
    promotion_evidence_quote TEXT NOT NULL DEFAULT '',
    promotion_confidence REAL NOT NULL DEFAULT 0,
    promotion_signals TEXT NOT NULL DEFAULT '[]',
    valid INTEGER NOT NULL,
    validation_errors TEXT NOT NULL DEFAULT '[]',
    review_status TEXT NOT NULL,
    review_reasons TEXT NOT NULL DEFAULT '[]',
    raw_output TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    labeled_at TEXT NOT NULL,
    PRIMARY KEY (channel, msg_id)
);

CREATE TABLE IF NOT EXISTS criticism_events (
    channel TEXT,
    msg_id INTEGER,
    event_index INTEGER,
    critic_raw TEXT NOT NULL DEFAULT '',
    target_raw TEXT NOT NULL,
    target_id TEXT,
    target_type TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    source_voice TEXT NOT NULL,
    channel_relation TEXT NOT NULL,
    polarity TEXT NOT NULL,
    strength REAL NOT NULL,
    evidence_quote TEXT NOT NULL,
    confidence REAL NOT NULL,
    techniques TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (channel, msg_id, event_index),
    FOREIGN KEY (channel, msg_id) REFERENCES labels(channel, msg_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_labels_valid_v2 ON labels(valid, review_status);
CREATE INDEX IF NOT EXISTS idx_events_target_v2 ON criticism_events(target_id, target_raw);
"""


def table_columns(conn, table):
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def migrate_legacy_labels(conn):
    columns = table_columns(conn, "labels")
    if not columns or "criticism_present" in columns:
        return

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    legacy_name = f"labels_legacy_{stamp}"
    conn.execute(f"ALTER TABLE labels RENAME TO {legacy_name}")


def add_missing_label_columns(conn):
    columns = table_columns(conn, "labels")
    if "review_reasons" not in columns:
        conn.execute("ALTER TABLE labels ADD COLUMN review_reasons TEXT NOT NULL DEFAULT '[]'")
    additions = {
        "promotion_label": "TEXT NOT NULL DEFAULT 'not_assessed'",
        "promotion_subject_raw": "TEXT NOT NULL DEFAULT ''",
        "promotion_reason": "TEXT NOT NULL DEFAULT ''",
        "promotion_evidence_quote": "TEXT NOT NULL DEFAULT ''",
        "promotion_confidence": "REAL NOT NULL DEFAULT 0",
        "promotion_signals": "TEXT NOT NULL DEFAULT '[]'",
    }
    for name, definition in additions.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE labels ADD COLUMN {name} {definition}")


def add_missing_event_columns(conn):
    columns = table_columns(conn, "criticism_events")
    if "critic_raw" not in columns:
        conn.execute("ALTER TABLE criticism_events ADD COLUMN critic_raw TEXT NOT NULL DEFAULT ''")
    if "reason" not in columns:
        conn.execute("ALTER TABLE criticism_events ADD COLUMN reason TEXT NOT NULL DEFAULT ''")


def connect(path=None):
    db_path = Path(path) if path else DATA / "posts.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(BASE_SCHEMA)
    migrate_legacy_labels(conn)
    conn.executescript(LABEL_SCHEMA)
    add_missing_label_columns(conn)
    add_missing_event_columns(conn)
    conn.commit()
    return conn
