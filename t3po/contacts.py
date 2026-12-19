"""Display labels are private preferences. Only numeric IDs determine routing."""

import re
import unicodedata

from tools.inspect_export import self_destruct_notice, unprotected_messages


def clean_name(value: object) -> str | None:
    """Accept a short, single-line name that is safe to display in a terminal."""
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not 1 <= len(name) <= 80:
        return None
    # Ignore joiners and variation marks for comparison while preserving emoji in the label.
    visible = "".join(c for c in unicodedata.normalize("NFKC", name)
                      if unicodedata.category(c) not in ("Cf", "Mn", "Me"))
    if (visible.strip().casefold() in ("", "you")
            or any(not c.isprintable() and c != "\u200d" for c in name)
            or re.search(r"[0-9]+:[A-Za-z0-9_-]{20,}", name)):
        return None
    return name


def suggested_name(chat: dict) -> str:
    name = clean_name(chat.get("name"))
    if name:
        return name
    sender = f"user{chat['id']}"
    for item in unprotected_messages(chat):
        if item.get("from_id") == sender and not self_destruct_notice(item):
            name = clean_name(item.get("from"))
            if name:
                return name
    return "Friend"


def saved_label(db, scope) -> str | None:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='contact_labels'").fetchone():
        return None
    row = db.execute("SELECT name FROM contact_labels WHERE (bot, owner, friend) = (?, ?, ?)",
                     scope).fetchone()
    return clean_name(row[0]) if row else None


def save_label(db, scope, name):
    name = clean_name(name)
    if not name:
        raise ValueError("Invalid contact label.")
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS contact_labels (
            bot INTEGER, owner INTEGER, friend INTEGER, name TEXT NOT NULL,
            PRIMARY KEY(bot, owner, friend))""")
        db.execute("""INSERT INTO contact_labels VALUES (?, ?, ?, ?)
                      ON CONFLICT(bot,owner,friend) DO UPDATE SET name=excluded.name""",
                   (*scope, name))
