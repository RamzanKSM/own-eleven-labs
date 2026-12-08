"""Ready-made voices described in words: every studio starts with them, visible to everyone.

They belong to nobody (owner_id is null). Only the admin can edit or delete them. They are
created once: a preset the admin deleted does not come back on the next start.
"""

from __future__ import annotations

from .db import Database, now

PRESETS_KEY = "preset_voices_v1"

PRESET_VOICES: list[tuple[str, str]] = [
    ("Рассказчик", "зрелый мужской голос, низкий и тёплый, спокойный размеренный темп, как у чтеца аудиокниг"),
    ("Тёплый женский", "мягкий тёплый женский голос средней высоты, дружелюбный и неторопливый"),
    ("Мягкий мужской", "молодой мужской голос, мягкий и негромкий, доверительная интонация"),
    ("Ведущая", "бодрый уверенный женский голос, чёткая дикция, живой темп, как у радиоведущей"),
    ("Ведущий", "энергичный мужской голос, ясный и уверенный, с улыбкой в голосе"),
    ("Сказочница", "пожилая женщина, ласковый негромкий голос, напевная сказочная интонация"),
    ("Сказочник", "пожилой мужчина, глубокий бархатный голос, медленная загадочная манера"),
    ("Шёпот", "тихий доверительный шёпот близко к микрофону, мягкое дыхание"),
    ("Диктор", "нейтральный дикторский мужской голос, ровный и чёткий, без лишних эмоций"),
    ("Звонкий женский", "молодой светлый звонкий женский голос, лёгкий и радостный"),
]


def seed_preset_voices(db: Database) -> int:
    """Create the ready-made voices once. Returns how many were added."""
    with db.tx() as c:
        if c.execute("select 1 from meta where key=?", (PRESETS_KEY,)).fetchone():
            return 0
        t = now()
        for name, description in PRESET_VOICES:
            c.execute("insert into voices(owner_id,kind,name,language,description,shared,status,created_at)"
                      " values(null,'design',?,'ru',?,1,'ready',?)", (name, description, t))
        c.execute("insert into meta(key,value) values(?,?)", (PRESETS_KEY, str(t)))
    return len(PRESET_VOICES)
