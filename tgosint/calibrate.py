import json
from collections import Counter

from .common import DATA, GOLD
from .store import connect
from .validation import event_is_own


THRESHOLDS = {
    "own_f1": 0.80,
    "own_recall": 0.85,
    "voice_accuracy": 0.85,
    "target_f1": 0.75,
    "quote_validity": 1.0,
}


def binary_metrics(pairs):
    true_positive = false_positive = false_negative = true_negative = 0
    for gold, predicted in pairs:
        if gold and predicted:
            true_positive += 1
        elif predicted:
            false_positive += 1
        elif gold:
            false_negative += 1
        else:
            true_negative += 1
    precision = true_positive / (true_positive + false_positive) if true_positive + false_positive else 0.0
    recall = true_positive / (true_positive + false_negative) if true_positive + false_negative else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "tp": true_positive,
        "fp": false_positive,
        "fn": false_negative,
        "tn": true_negative,
    }


def target_key(event):
    return (event.get("target_id") or event.get("target_raw", "")).strip().lower()


def target_metrics(gold_items, predicted_items):
    true_positive = false_positive = false_negative = 0
    for key, gold in gold_items.items():
        gold_targets = {target_key(event) for event in gold["gold"]["criticism_events"] if target_key(event)}
        predicted_targets = {
            target_key(event) for event in predicted_items.get(key, {}).get("events", [])
            if target_key(event)
        }
        true_positive += len(gold_targets & predicted_targets)
        false_positive += len(predicted_targets - gold_targets)
        false_negative += len(gold_targets - predicted_targets)
    precision = true_positive / (true_positive + false_positive) if true_positive + false_positive else 0.0
    recall = true_positive / (true_positive + false_negative) if true_positive + false_negative else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


def voice_accuracy(gold_items, predicted_items):
    correct = total = 0
    for key, gold in gold_items.items():
        predicted_events = predicted_items.get(key, {}).get("events", [])
        gold_counts = Counter(
            (target_key(event), event["source_voice"])
            for event in gold["gold"]["criticism_events"]
        )
        predicted_counts = Counter(
            (target_key(event), event["source_voice"])
            for event in predicted_events
        )
        total += sum(gold_counts.values())
        correct += sum(
            min(count, predicted_counts[pair])
            for pair, count in gold_counts.items()
        )
    return correct / total if total else 0.0, total


def load_gold():
    path = GOLD / "gold_posts.jsonl"
    if not path.exists():
        raise SystemExit("Нет gold/gold_posts.jsonl; сначала python -m tgosint.gold import")
    items = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        items[(item["channel"], item["msg_id"])] = item
    return items


def load_predictions(conn, keys):
    predictions = {}
    for channel, msg_id in keys:
        label = conn.execute(
            "SELECT * FROM labels WHERE channel=? AND msg_id=? AND valid=1",
            (channel, msg_id),
        ).fetchone()
        if not label:
            continue
        events = [
            dict(row) for row in conn.execute(
                """SELECT * FROM criticism_events
                   WHERE channel=? AND msg_id=? ORDER BY event_index""",
                (channel, msg_id),
            )
        ]
        predictions[(channel, msg_id)] = {"label": dict(label), "events": events}
    return predictions


def evaluate(gold_items, predicted_items):
    criticism_pairs = []
    own_pairs = []
    by_language = {}
    origin_correct = 0
    quote_total = quote_valid = 0

    for key, item in gold_items.items():
        prediction = predicted_items.get(key)
        if not prediction:
            predicted_criticism = False
            predicted_events = []
            predicted_origin = None
        else:
            predicted_criticism = bool(prediction["label"]["criticism_present"])
            predicted_events = prediction["events"]
            predicted_origin = prediction["label"]["post_origin"]

        gold_events = item["gold"]["criticism_events"]
        gold_criticism = bool(item["gold"]["criticism_present"])
        gold_own = any(event_is_own(event) for event in gold_events)
        predicted_own = any(event_is_own(event) for event in predicted_events)
        criticism_pairs.append((gold_criticism, predicted_criticism))
        own_pairs.append((gold_own, predicted_own))
        by_language.setdefault(item.get("language", "unknown"), []).append((gold_own, predicted_own))
        if predicted_origin == item["gold"]["post_origin"]:
            origin_correct += 1

        for event in predicted_events:
            quote_total += 1
            if event["evidence_quote"] and event["evidence_quote"] in item["text"]:
                quote_valid += 1

    criticism = binary_metrics(criticism_pairs)
    own = binary_metrics(own_pairs)
    targets = target_metrics(gold_items, predicted_items)
    voice, voice_count = voice_accuracy(gold_items, predicted_items)
    result = {
        "posts": len(gold_items),
        "missing_predictions": len(gold_items) - len(predicted_items),
        "criticism_present": criticism,
        "own_criticism": own,
        "post_origin_accuracy": origin_correct / len(gold_items) if gold_items else 0.0,
        "target": targets,
        "source_voice_accuracy": voice,
        "source_voice_compared": voice_count,
        "quote_validity": quote_valid / quote_total if quote_total else 1.0,
        "languages": {language: binary_metrics(pairs) for language, pairs in by_language.items()},
    }
    result["acceptance"] = {
        "own_f1": own["f1"] >= THRESHOLDS["own_f1"],
        "own_recall": own["recall"] >= THRESHOLDS["own_recall"],
        "voice_accuracy": voice >= THRESHOLDS["voice_accuracy"],
        "target_f1": targets["f1"] >= THRESHOLDS["target_f1"],
        "quote_validity": result["quote_validity"] >= THRESHOLDS["quote_validity"],
        "complete_predictions": result["missing_predictions"] == 0,
    }
    result["ready"] = all(result["acceptance"].values())
    return result


def print_metrics(result):
    criticism = result["criticism_present"]
    own = result["own_criticism"]
    target = result["target"]
    print(f"постов: {result['posts']}, без предсказания: {result['missing_predictions']}")
    print(
        f"критика в тексте: precision={criticism['precision']:.2f} "
        f"recall={criticism['recall']:.2f} f1={criticism['f1']:.2f}"
    )
    print(
        f"собственная критика: precision={own['precision']:.2f} "
        f"recall={own['recall']:.2f} f1={own['f1']:.2f}"
    )
    print(f"происхождение поста: accuracy={result['post_origin_accuracy']:.2f}")
    print(
        f"цели: precision={target['precision']:.2f} "
        f"recall={target['recall']:.2f} f1={target['f1']:.2f}"
    )
    print(
        f"источник голоса: accuracy={result['source_voice_accuracy']:.2f} "
        f"(по {result['source_voice_compared']} событиям)"
    )
    print(f"валидность цитат: {result['quote_validity']:.2f}")
    for language, metrics in sorted(result["languages"].items()):
        print(
            f"{language}: own precision={metrics['precision']:.2f} "
            f"recall={metrics['recall']:.2f} f1={metrics['f1']:.2f}"
        )
    print("готово к масштабу: " + ("да" if result["ready"] else "нет"))
    for name, passed in result["acceptance"].items():
        print(f"  {name}: {'OK' if passed else 'FAIL'}")


def main():
    gold_items = load_gold()
    conn = connect()
    predicted_items = load_predictions(conn, gold_items)
    conn.close()
    result = evaluate(gold_items, predicted_items)
    DATA.mkdir(exist_ok=True)
    (DATA / "calibration.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print_metrics(result)


if __name__ == "__main__":
    main()
