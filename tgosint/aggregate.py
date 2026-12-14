import csv
import json
from datetime import datetime, timezone

from .common import DATA, entity_labels, settings
from .coordination import coordination
from .osint import owner_signals
from .store import connect
from .validation import event_is_own


def target_key(event):
    return (event.get("target_id") or event.get("target_raw", "")).strip().lower()


def load_valid_labels(conn):
    labels = conn.execute(
        """SELECT l.*, p.views
           FROM labels l JOIN posts p
             ON p.channel=l.channel AND p.msg_id=l.msg_id
           WHERE l.valid=1 AND l.review_status IN ('not_required','approved')"""
    ).fetchall()
    events = conn.execute(
        """SELECT e.* FROM criticism_events e JOIN labels l
             ON l.channel=e.channel AND l.msg_id=e.msg_id
           WHERE l.valid=1 AND l.review_status IN ('not_required','approved')
           ORDER BY e.channel,e.msg_id,e.event_index"""
    ).fetchall()
    by_post = {}
    for row in events:
        event = dict(row)
        event["techniques"] = json.loads(event["techniques"] or "[]")
        by_post.setdefault((row["channel"], row["msg_id"]), []).append(event)
    return labels, by_post


def build(conn, cfg):
    channels = conn.execute("SELECT * FROM channels").fetchall()
    totals = {
        row["channel"]: row["n"]
        for row in conn.execute("SELECT channel,COUNT(*) n FROM posts GROUP BY channel")
    }
    candidates = {
        row["channel"]: row["n"]
        for row in conn.execute(
            "SELECT channel,COUNT(*) n FROM post_meta WHERE is_candidate=1 GROUP BY channel"
        )
    }
    labels, events_by_post = load_valid_labels(conn)

    stats = {}
    matrix = {}
    overall_targets = {}
    views_own = {}
    views_other = {}

    for label in labels:
        channel = label["channel"]
        post_key = (channel, label["msg_id"])
        events = events_by_post.get(post_key, [])
        channel_stats = stats.setdefault(channel, {
            "labeled_valid": 0,
            "criticism_any": 0,
            "criticism_own": 0,
            "reported_only": 0,
            "rejected": 0,
            "targets": {},
            "all_targets": {},
            "techniques": {},
        })
        channel_stats["labeled_valid"] += 1

        has_any = bool(label["criticism_present"] and events)
        own_events = [event for event in events if event_is_own(event)]
        if has_any:
            channel_stats["criticism_any"] += 1
        if has_any and not own_events:
            channel_stats["reported_only"] += 1
        if any(event["channel_relation"] == "rejects" for event in events):
            channel_stats["rejected"] += 1
        if own_events:
            channel_stats["criticism_own"] += 1
            views_own.setdefault(channel, []).append(label["views"] or 0)
        else:
            views_other.setdefault(channel, []).append(label["views"] or 0)

        all_seen = set()
        for event in events:
            key = target_key(event)
            if not key or key in all_seen:
                continue
            all_seen.add(key)
            record = channel_stats["all_targets"].setdefault(
                key, {"count": 0, "type": event["target_type"]}
            )
            record["count"] += 1
            overall_targets[key] = overall_targets.get(key, 0) + 1

        own_seen = set()
        for event in own_events:
            key = target_key(event)
            if not key or key in own_seen:
                continue
            own_seen.add(key)
            record = channel_stats["targets"].setdefault(
                key, {"count": 0, "type": event["target_type"]}
            )
            record["count"] += 1
            matrix.setdefault(channel, {}).setdefault(key, 0)
            matrix[channel][key] += 1
            for technique in event["techniques"]:
                channel_stats["techniques"][technique] = (
                    channel_stats["techniques"].get(technique, 0) + 1
                )

    def average(values):
        return round(sum(values) / len(values), 1) if values else 0.0

    channel_output = []
    names = entity_labels()
    for channel in channels:
        name = channel["username"]
        current = stats.get(name, {
            "labeled_valid": 0,
            "criticism_any": 0,
            "criticism_own": 0,
            "reported_only": 0,
            "rejected": 0,
            "targets": {},
            "all_targets": {},
            "techniques": {},
        })
        total = totals.get(name, 0)
        labeled = current["labeled_valid"]
        channel_output.append({
            "channel": name,
            "title": channel["title"],
            "type": channel["channel_type"] or "",
            "total": total,
            "labeled_valid": labeled,
            "gate_candidates": candidates.get(name, 0),
            "criticism_any": current["criticism_any"],
            "criticism_own": current["criticism_own"],
            "reported_only": current["reported_only"],
            "rejected": current["rejected"],
            "share_criticism_any": round(current["criticism_any"] / labeled, 3) if labeled else 0.0,
            "share_criticism_own": round(current["criticism_own"] / labeled, 3) if labeled else 0.0,
            "top_targets": sorted(
                ({"target": names.get(key, key), **value} for key, value in current["targets"].items()),
                key=lambda item: -item["count"],
            )[:10],
            "all_mentioned_targets": sorted(
                ({"target": names.get(key, key), **value} for key, value in current["all_targets"].items()),
                key=lambda item: -item["count"],
            )[:10],
            "techniques": sorted(
                ({"name": key, "count": value} for key, value in current["techniques"].items()),
                key=lambda item: -item["count"],
            ),
            "avg_views_own_criticism": average(views_own.get(name, [])),
            "avg_views_other": average(views_other.get(name, [])),
        })

    quality = conn.execute(
        """SELECT COUNT(*) total,
                  SUM(CASE WHEN valid=0 THEN 1 ELSE 0 END) invalid,
                  SUM(CASE WHEN review_status='pending' THEN 1 ELSE 0 END) pending,
                  SUM(CASE WHEN criticism_present=1 THEN 1 ELSE 0 END) criticism_detected,
                  SUM(CASE WHEN criticism_present=1 AND review_status='pending'
                           THEN 1 ELSE 0 END) criticism_pending,
                  SUM(CASE WHEN promotion_label!='not_assessed' THEN 1 ELSE 0 END)
                      promotion_assessed,
                  SUM(CASE WHEN valid=1 AND promotion_label IN
                      ('explicit_ad','likely_promotional','possible_promotional')
                      THEN 1 ELSE 0 END) promotion_flagged,
                  SUM(CASE WHEN valid=1 AND review_status IN ('not_required','approved')
                           THEN 1 ELSE 0 END) accepted
           FROM labels"""
    ).fetchone()
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "quality": {
            "labels": quality["total"] or 0,
            "invalid": quality["invalid"] or 0,
            "pending_review": quality["pending"] or 0,
            "criticism_detected": quality["criticism_detected"] or 0,
            "criticism_pending": quality["criticism_pending"] or 0,
            "promotion_assessed": quality["promotion_assessed"] or 0,
            "promotion_flagged": quality["promotion_flagged"] or 0,
            "accepted": quality["accepted"] or 0,
        },
        "channels": channel_output,
        "matrix": matrix,
        "targets_overall": sorted(
            ({"target": names.get(key, key), "count": value}
             for key, value in overall_targets.items()),
            key=lambda item: -item["count"],
        ),
        "coordination": coordination(conn, cfg["coordination"]["window_hours"]),
        "owner_signals": owner_signals(conn),
    }


def write_channels_csv(analysis):
    with (DATA / "channels.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow([
            "channel", "title", "type", "total", "labeled_valid", "criticism_any",
            "criticism_own", "reported_only", "rejected", "share_criticism_any",
            "share_criticism_own", "avg_views_own_criticism", "avg_views_other",
            "top_targets",
        ])
        for channel in analysis["channels"]:
            targets = "; ".join(
                f"{target['target']}({target['count']})" for target in channel["top_targets"][:5]
            )
            writer.writerow([
                channel["channel"], channel["title"], channel["type"], channel["total"],
                channel["labeled_valid"], channel["criticism_any"], channel["criticism_own"],
                channel["reported_only"], channel["rejected"], channel["share_criticism_any"],
                channel["share_criticism_own"], channel["avg_views_own_criticism"],
                channel["avg_views_other"], targets,
            ])


def write_matrix_csv(analysis):
    with (DATA / "matrix.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["channel", "target", "own_criticism_posts"])
        for channel, targets in analysis["matrix"].items():
            for target, count in sorted(targets.items(), key=lambda item: -item[1]):
                writer.writerow([channel, target, count])


def write_owner_csv(analysis):
    with (DATA / "owner_signals.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow([
            "channel", "type", "participants", "linked_chat", "first_msg_date",
            "domains", "mentions", "bots", "phones", "emails", "ad_marker_hits",
        ])
        for channel, signals in analysis["owner_signals"].items():
            writer.writerow([
                channel, signals["channel_type"], signals["participants"],
                signals["linked_chat"], signals["first_msg_date"],
                " ".join(signals["domains"]), " ".join(signals["mentions"]),
                " ".join(signals["bots"]), " ".join(signals["phones"]),
                " ".join(signals["emails"]), signals["ad_marker_hits"],
            ])


def write_label_csvs(conn):
    rows = conn.execute(
        """SELECT l.*,p.text FROM labels l JOIN posts p
             ON p.channel=l.channel AND p.msg_id=l.msg_id
           ORDER BY l.channel,l.msg_id"""
    ).fetchall()
    events = conn.execute(
        "SELECT * FROM criticism_events ORDER BY channel,msg_id,event_index"
    ).fetchall()
    by_post = {}
    for event in events:
        by_post.setdefault((event["channel"], event["msg_id"]), []).append(dict(event))

    with (DATA / "labeled_sample.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow([
            "channel", "msg_id", "link", "criticism_present", "post_origin",
            "classification_confidence", "valid", "review_status", "events_json",
        ])
        for row in rows:
            if not row["criticism_present"]:
                continue
            post_events = by_post.get((row["channel"], row["msg_id"]), [])
            writer.writerow([
                row["channel"], row["msg_id"],
                f"https://t.me/{row['channel']}/{row['msg_id']}",
                row["criticism_present"], row["post_origin"],
                row["classification_confidence"], row["valid"], row["review_status"],
                json.dumps(post_events, ensure_ascii=False),
            ])

    with (DATA / "review_queue.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow([
            "channel", "msg_id", "link", "valid", "review_status", "confidence",
            "review_reasons", "validation_errors", "events_json", "text",
        ])
        for row in rows:
            if row["valid"] and row["review_status"] != "pending":
                continue
            post_events = by_post.get((row["channel"], row["msg_id"]), [])
            writer.writerow([
                row["channel"], row["msg_id"],
                f"https://t.me/{row['channel']}/{row['msg_id']}",
                row["valid"], row["review_status"], row["classification_confidence"],
                row["review_reasons"], row["validation_errors"],
                json.dumps(post_events, ensure_ascii=False),
                (row["text"] or "").replace("\n", " "),
            ])


def write_csvs(conn, analysis):
    write_channels_csv(analysis)
    write_matrix_csv(analysis)
    write_owner_csv(analysis)
    write_label_csvs(conn)


def main():
    cfg = settings()
    conn = connect()
    analysis = build(conn, cfg)
    (DATA / "analysis.json").write_text(
        json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_csvs(conn, analysis)
    conn.close()
    print(
        f"каналов: {len(analysis['channels'])}, "
        f"целей: {len(analysis['targets_overall'])} -> data/analysis.json + csv"
    )


if __name__ == "__main__":
    main()
