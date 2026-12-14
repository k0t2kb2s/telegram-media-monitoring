import json

from .common import CONFIG, settings
from .store import connect

CRITIQUE = [
    "критик", "обвин", "провал", "позор", "скандал", "коррупц", "вранье", "враньё",
    "ложь", "лжет", "лжёт", "беспредел", "бездар", "некомпетент", "виноват", "вина",
    "ответит", "саботаж", "развал", "кризис", "преступ", "мошен", "откат", "хищен",
    "деградац", "разворов", "бесполезн", "никчем", "позорищ", "бардак", "хаос",
    "возмущ", "недовол", "требуют отставки", "отставк", "почему молч", "доколе",
    "сынак", "ұят", "сорақы", "жемқор", "масқара",
]
NEGATION = ["не ", "нельзя", "против", "нет никак"]


def surface_forms():
    path = CONFIG / "entities_kz.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    forms = []
    for ent in data.get("entities", []):
        forms.append(ent.get("name", "").lower())
        forms += [a.lower() for a in ent.get("aliases", [])]
    return [f for f in forms if len(f) > 2]


def lexicon_score(text, forms):
    low = text.lower()
    score = 0.0
    for marker in CRITIQUE:
        if marker in low:
            score += 1.0
    for marker in NEGATION:
        if marker in low:
            score += 0.3
    if any(f in low for f in forms):
        score += 1.0
    return score


def main():
    cfg = settings()
    conn = connect()
    forms = surface_forms()

    rows = conn.execute("SELECT channel,msg_id,text FROM posts").fetchall()
    threshold = cfg["gate"]["threshold"]
    cand = 0
    for row in rows:
        text = row["text"] or ""
        if len(text) < 15:
            score, is_cand = 0.0, 0
        else:
            score = lexicon_score(text, forms)
            is_cand = 1 if score >= threshold else 0
        cand += is_cand
        conn.execute(
            """INSERT INTO post_meta(channel,msg_id,gate_score,is_candidate)
               VALUES(?,?,?,?)
               ON CONFLICT(channel,msg_id) DO UPDATE SET
                   gate_score=excluded.gate_score, is_candidate=excluded.is_candidate""",
            (row["channel"], row["msg_id"], score, is_cand),
        )
    conn.commit()
    conn.close()
    print(f"кандидатов: {cand}/{len(rows)}")


if __name__ == "__main__":
    main()
