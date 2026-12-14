import argparse
import csv
import json
import random

from .common import DATA, GOLD, detect_language, settings
from .store import connect


POSTS_CSV = DATA / "gold_posts.csv"
EVENTS_CSV = DATA / "gold_events.csv"
GOLD_JSONL = GOLD / "gold_posts.jsonl"


def load_candidates(conn):
    labels = conn.execute(
        """SELECT l.*,p.text FROM labels l JOIN posts p
             ON p.channel=l.channel AND p.msg_id=l.msg_id
           WHERE l.valid=1 ORDER BY l.channel,l.msg_id"""
    ).fetchall()
    events = conn.execute(
        "SELECT * FROM criticism_events ORDER BY channel,msg_id,event_index"
    ).fetchall()
    by_post = {}
    for row in events:
        event = dict(row)
        event["techniques"] = json.loads(event["techniques"] or "[]")
        by_post.setdefault((row["channel"], row["msg_id"]), []).append(event)
    return labels, by_post


def hard_score(label, events):
    score = 0
    if label["post_origin"] != "own":
        score += 2
    if label["classification_confidence"] < 0.7:
        score += 3
    if len(events) > 1:
        score += 2
    if detect_language(label["text"]) == "kk":
        score += 1
    for event in events:
        if event["source_voice"] == "unclear" or event["channel_relation"] == "unclear":
            score += 3
        if event["channel_relation"] == "rejects":
            score += 2
        if "sarcasm" in event["techniques"]:
            score += 3
    return score


def balanced_random(rows, count, seed):
    rng = random.Random(seed)
    groups = {}
    for row in rows:
        key = (row["channel"], detect_language(row["text"]))
        groups.setdefault(key, []).append(row)
    for group in groups.values():
        rng.shuffle(group)

    selected = []
    strata = sorted(groups)
    while strata and len(selected) < count:
        next_strata = []
        for stratum in strata:
            if groups[stratum] and len(selected) < count:
                selected.append(groups[stratum].pop())
            if groups[stratum]:
                next_strata.append(stratum)
        strata = next_strata
    return selected


def select_sample(labels, events_by_post, cfg):
    hard_count = cfg["gold"]["hard_posts"]
    random_count = cfg["gold"]["random_posts"]
    ranked = sorted(
        labels,
        key=lambda row: (
            -hard_score(row, events_by_post.get((row["channel"], row["msg_id"]), [])),
            row["channel"],
            row["msg_id"],
        ),
    )
    hard = [row for row in ranked if hard_score(
        row, events_by_post.get((row["channel"], row["msg_id"]), [])
    ) > 0][:hard_count]
    hard_keys = {(row["channel"], row["msg_id"]) for row in hard}
    remaining = [row for row in labels if (row["channel"], row["msg_id"]) not in hard_keys]
    random_count += hard_count - len(hard)
    random_rows = balanced_random(remaining, random_count, cfg["gold"]["seed"])
    return random_rows + hard


def export_sample():
    cfg = settings()
    conn = connect()
    labels, events_by_post = load_candidates(conn)
    selected = select_sample(labels, events_by_post, cfg)
    conn.close()
    DATA.mkdir(exist_ok=True)

    with POSTS_CSV.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow([
            "sample_id", "channel", "msg_id", "link", "language", "text",
            "model_criticism_present", "model_post_origin", "model_confidence",
            "gold_criticism_present", "gold_post_origin", "gold_notes",
        ])
        for index, row in enumerate(selected, start=1):
            sample_id = f"s{index:03d}"
            writer.writerow([
                sample_id,
                row["channel"],
                row["msg_id"],
                f"https://t.me/{row['channel']}/{row['msg_id']}",
                detect_language(row["text"]),
                row["text"],
                bool(row["criticism_present"]),
                row["post_origin"],
                row["classification_confidence"],
                "",
                "",
                "",
            ])

    selected_ids = {
        (row["channel"], row["msg_id"]): f"s{index:03d}"
        for index, row in enumerate(selected, start=1)
    }
    with EVENTS_CSV.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow([
            "sample_id", "event_index", "model_critic_raw", "model_target_raw",
            "model_target_id", "model_target_type", "model_reason",
            "model_source_voice", "model_channel_relation", "model_polarity",
            "model_strength", "model_evidence_quote", "model_confidence",
            "gold_critic_raw", "gold_target_raw", "gold_target_id", "gold_target_type",
            "gold_reason", "gold_source_voice", "gold_channel_relation", "gold_polarity",
            "gold_strength", "gold_evidence_quote", "gold_confidence",
        ])
        for key, sample_id in selected_ids.items():
            for event in events_by_post.get(key, []):
                writer.writerow([
                    sample_id,
                    event["event_index"],
                    event["critic_raw"],
                    event["target_raw"],
                    event["target_id"] or "",
                    event["target_type"],
                    event["reason"],
                    event["source_voice"],
                    event["channel_relation"],
                    event["polarity"],
                    event["strength"],
                    event["evidence_quote"],
                    event["confidence"],
                    "", "", "", "", "", "", "", "", "", "", "",
                ])
    print(f"выборка: {len(selected)} постов -> {POSTS_CSV.name}, {EVENTS_CSV.name}")


def parse_bool(value):
    normalized = str(value).strip().lower()
    if normalized in {"true", "1", "yes", "да"}:
        return True
    if normalized in {"false", "0", "no", "нет"}:
        return False
    raise ValueError(f"неверное логическое значение: {value}")


def parse_float(value, default=1.0):
    return float(value) if str(value).strip() else default


def import_sample():
    posts = {}
    with POSTS_CSV.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            if not row["gold_criticism_present"].strip():
                continue
            sample_id = row["sample_id"]
            posts[sample_id] = {
                "channel": row["channel"],
                "msg_id": int(row["msg_id"]),
                "text": row["text"],
                "language": row["language"],
                "gold": {
                    "criticism_present": parse_bool(row["gold_criticism_present"]),
                    "post_origin": row["gold_post_origin"].strip(),
                    "criticism_events": [],
                },
            }

    with EVENTS_CSV.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            sample_id = row["sample_id"]
            if sample_id not in posts or not row["gold_target_raw"].strip():
                continue
            posts[sample_id]["gold"]["criticism_events"].append({
                "critic_raw": row["gold_critic_raw"].strip(),
                "target_raw": row["gold_target_raw"].strip(),
                "target_id": row["gold_target_id"].strip() or None,
                "target_type": row["gold_target_type"].strip(),
                "reason": row["gold_reason"].strip(),
                "source_voice": row["gold_source_voice"].strip(),
                "channel_relation": row["gold_channel_relation"].strip(),
                "polarity": row["gold_polarity"].strip(),
                "strength": parse_float(row["gold_strength"]),
                "evidence_quote": row["gold_evidence_quote"].strip(),
                "confidence": parse_float(row["gold_confidence"]),
            })

    errors = []
    for sample_id, item in posts.items():
        gold = item["gold"]
        if gold["post_origin"] not in {"own", "forward", "mixed"}:
            errors.append(f"{sample_id}: неверный gold_post_origin")
        if gold["criticism_present"] and not gold["criticism_events"]:
            errors.append(f"{sample_id}: критика без gold-событий")
    if errors:
        raise SystemExit("\n".join(errors))

    GOLD.mkdir(exist_ok=True)
    with GOLD_JSONL.open("w", encoding="utf-8") as file:
        for sample_id in sorted(posts):
            file.write(json.dumps(posts[sample_id], ensure_ascii=False) + "\n")
    print(f"импортировано: {len(posts)} -> {GOLD_JSONL}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["export", "import"])
    args = parser.parse_args()
    if args.action == "export":
        export_sample()
    else:
        import_sample()


if __name__ == "__main__":
    main()
