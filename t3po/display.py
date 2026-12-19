"""Format a translated copy without changing the input to translation or context."""

_DIVIDER = "➖➖➖➖➖"


def translated_text(original: str, english: str | None, *, show_original: bool = True) -> str:
    translation = (english or "").strip()
    if not translation or translation == original.strip():
        return original
    if not show_original or not original.strip():
        return translation
    return "\n".join((translation, _DIVIDER, original))


def show_original(db, scope) -> bool:
    """An existing pairing shows both versions until the owner opts out."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='display_preferences'").fetchone():
        return True
    row = db.execute("""SELECT show_original FROM display_preferences
                        WHERE (bot,owner,friend)=(?,?,?)""", scope).fetchone()
    return row is None or bool(row[0])


def save_show_original(db, scope, enabled: bool):
    # Keep the old preferences schema readable by earlier versions of the listener.
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS display_preferences (
            bot INTEGER, owner INTEGER, friend INTEGER, show_original INTEGER NOT NULL,
            PRIMARY KEY(bot,owner,friend))""")
        db.execute("""INSERT INTO display_preferences VALUES(?,?,?,?)
                      ON CONFLICT(bot,owner,friend) DO UPDATE SET show_original=excluded.show_original""",
                   (*scope, int(enabled)))
