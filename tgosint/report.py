import json
from collections import Counter, defaultdict
from datetime import datetime, timezone

from .common import DATA, detect_language
from .store import connect


def percent(part, total):
    return f"{part / total * 100:.1f}%" if total else "0.0%"


def safe(value):
    return str(value or "—").replace("|", "\\|").replace("\n", " ")


def channel_rows(conn):
    rows = conn.execute(
        """SELECT l.channel,c.title,COUNT(*) analyzed,
                  SUM(l.valid=1) valid,
                  SUM(l.valid=1 AND l.criticism_present=1) criticism_valid,
                  SUM(l.valid=1 AND l.criticism_present=1
                      AND l.review_status IN ('not_required','approved')
                      AND EXISTS(SELECT 1 FROM criticism_events e
                                 WHERE e.channel=l.channel AND e.msg_id=l.msg_id))
                      criticism_confirmed,
                  SUM(l.valid=1 AND l.criticism_present=1
                      AND l.review_status='pending') criticism_pending,
                  SUM(l.valid=1 AND l.review_status IN ('not_required','approved')
                      AND EXISTS(SELECT 1 FROM criticism_events e
                                 WHERE e.channel=l.channel AND e.msg_id=l.msg_id
                                   AND (e.source_voice='channel'
                                        OR e.channel_relation='endorses')))
                      own_criticism
           FROM labels l
           JOIN channels c ON c.username=l.channel
           GROUP BY l.channel,c.title
           ORDER BY criticism_confirmed DESC,own_criticism DESC"""
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["share_own"] = (
            item["own_criticism"] / item["valid"] if item["valid"] else 0.0
        )
        result.append(item)
    return result


def promotion_rows(conn):
    rows = conn.execute(
        """SELECT channel,
                  SUM(valid=1 AND promotion_label='explicit_ad') explicit_ad,
                  SUM(valid=1 AND promotion_label='likely_promotional') likely,
                  SUM(valid=1 AND promotion_label='possible_promotional') possible
           FROM labels GROUP BY channel
           ORDER BY explicit_ad+likely+possible DESC"""
    ).fetchall()
    return [dict(row) for row in rows]


def language_rows(conn):
    counts = defaultdict(Counter)
    rows = conn.execute(
        """SELECT p.text,l.valid,l.criticism_present
           FROM labels l JOIN posts p
             ON p.channel=l.channel AND p.msg_id=l.msg_id"""
    ).fetchall()
    for row in rows:
        language = detect_language(row["text"])
        counts[language]["analyzed"] += 1
        counts[language]["valid"] += row["valid"]
        counts[language]["criticism"] += row["criticism_present"]
    return counts


def top_targets(conn, limit=15, confirmed=True):
    rows = conn.execute(
        """SELECT e.channel,e.msg_id,e.target_raw,e.target_id
           FROM criticism_events e
           JOIN labels l ON l.channel=e.channel AND l.msg_id=e.msg_id
           WHERE l.valid=1 AND l.review_status IN ('not_required','approved')"""
        if confirmed
        else """SELECT e.channel,e.msg_id,e.target_raw,e.target_id
                FROM criticism_events e
                JOIN labels l ON l.channel=e.channel AND l.msg_id=e.msg_id
                WHERE l.valid=1 AND l.review_status='pending'"""
    ).fetchall()
    posts = defaultdict(set)
    labels = {}
    for row in rows:
        raw = (row["target_raw"] or "").strip()
        if not raw:
            continue
        key = (row["target_id"] or raw).strip().lower()
        posts[key].add((row["channel"], row["msg_id"]))
        labels.setdefault(key, raw)
    ordered = sorted(posts.items(), key=lambda item: -len(item[1]))
    return [(labels[key], len(items)) for key, items in ordered[:limit]]


def build_report(conn):
    total_posts = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    text_posts = conn.execute(
        "SELECT COUNT(*) FROM posts WHERE length(trim(text))>=15"
    ).fetchone()[0]
    date_start, date_end = conn.execute(
        "SELECT MIN(date),MAX(date) FROM posts"
    ).fetchone()
    quality = conn.execute(
        """SELECT COUNT(*) analyzed,SUM(valid=1) valid,SUM(valid=0) invalid,
                  SUM(review_status='pending') pending,
                  SUM(criticism_present=1) criticism_detected,
                  SUM(valid=1 AND criticism_present=1) criticism_valid,
                  SUM(valid=1 AND criticism_present=1 AND review_status='pending')
                      criticism_pending,
                  SUM(valid=1 AND review_status IN ('not_required','approved')) accepted,
                  SUM(promotion_label IN
                      ('explicit_ad','likely_promotional','possible_promotional'))
                      promotion_all
           FROM labels"""
    ).fetchone()
    promotion = conn.execute(
        """SELECT SUM(valid=1 AND promotion_label='explicit_ad') explicit_ad,
                  SUM(valid=1 AND promotion_label='likely_promotional') likely,
                  SUM(valid=1 AND promotion_label='possible_promotional') possible
           FROM labels"""
    ).fetchone()
    channels = channel_rows(conn)
    promotions = promotion_rows(conn)
    languages = language_rows(conn)
    confirmed_criticism = sum(row["criticism_confirmed"] for row in channels)
    targets = top_targets(conn, confirmed=True)
    pending_targets = top_targets(conn, limit=5, confirmed=False)

    analysis_path = DATA / "analysis.json"
    coordination = {}
    if analysis_path.exists():
        coordination = json.loads(analysis_path.read_text(encoding="utf-8")).get(
            "coordination", {}
        )

    lines = [
        "# Отчёт по пилотному мониторингу Telegram-каналов",
        "",
        f"Сформирован: {datetime.now(timezone.utc).strftime('%d.%m.%Y %H:%M UTC')}",
        "",
        "## Выборка",
        "",
        f"- Каналов: **{len(channels)}**.",
        f"- Публикаций в базе: **{total_posts}**.",
        f"- Проанализировано текстов и подписей: **{text_posts}**.",
        f"- Период публикаций: **{safe(date_start)[:10]} — {safe(date_end)[:10]}**.",
        f"- Без текстового содержимого: **{total_posts - text_posts}**; OCR и распознавание аудио/видео не применялись.",
        "",
        "![Обзор](report-assets/overview-viewport.jpg)",
        "",
        "## Качество обработки",
        "",
        f"- Валидные результаты: **{quality['valid']} из {quality['analyzed']}** ({percent(quality['valid'], quality['analyzed'])}).",
        f"- Отклонено валидатором: **{quality['invalid']}**.",
        f"- Требуют ручной проверки: **{quality['pending']}**.",
        f"- Без замечаний валидатора и review-флагов: **{quality['accepted']}**.",
        "",
        "Результат считается предварительным до ручной проверки контрольной выборки. Невалидные ответы не входят в итоговые агрегаты.",
        "",
        "### Языки",
        "",
        "| Язык | Проанализировано | Валидно | Найдена критика |",
        "|---|---:|---:|---:|",
    ]
    for language in ("ru", "kk"):
        row = languages[language]
        lines.append(
            f"| {language.upper()} | {row['analyzed']} | {row['valid']} | {row['criticism']} |"
        )

    lines.extend([
        "",
        "## Критика",
        "",
        f"Критика обнаружена в **{quality['criticism_detected']}** публикациях. "
        f"Структурную проверку прошли **{quality['criticism_valid']}**; из них "
        f"**{confirmed_criticism}** подтверждены и вошли в агрегаты, "
        f"**{quality['criticism_pending']}** ожидают ручной проверки.",
        "",
        "| Канал | Валидно | Найдено критики | Подтверждено | На проверке | Своя позиция |",
        "|---|---:|---:|---:|---:|---:|",
    ])
    for row in channels:
        lines.append(
            f"| @{safe(row['channel'])} | {row['valid']} | {row['criticism_valid']} | "
            f"{row['criticism_confirmed']} | {row['criticism_pending']} | "
            f"{row['own_criticism']} ({percent(row['own_criticism'], row['valid'])}) |"
        )

    lines.extend([
        "",
        "В подтверждённых событиях цель указана в исходной формулировке модели; "
        "варианты написания автоматически не объединены.",
        "",
        "| Цель в подтверждённых событиях | Событий |",
        "|---|---:|",
    ])
    for target, count in targets:
        lines.append(f"| {safe(target)} | {count} |")
    if pending_targets:
        pending_text = ", ".join(
            f"{safe(target)} ({count})" for target, count in pending_targets
        )
        lines.extend([
            "",
            f"В очереди проверки чаще встречаются: {pending_text}. "
            "Эти события не входят в подтверждённые агрегаты до ручной проверки.",
        ])

    lines.extend([
        "",
        "![Кто кого и почему](report-assets/criticism.jpg)",
        "",
        "## Рекламные признаки",
        "",
        f"- Прямая маркировка рекламы или партнёрского материала: **{promotion['explicit_ad'] or 0}**.",
        f"- Вероятно рекламный материал по двум и более признакам: **{promotion['likely'] or 0}**.",
        f"- Возможные рекламные признаки: **{promotion['possible'] or 0}**.",
        "",
        f"Учтены только валидные результаты; ещё **{(quality['promotion_all'] or 0) - ((promotion['explicit_ad'] or 0) + (promotion['likely'] or 0) + (promotion['possible'] or 0))}** находок отклонены валидатором или ожидают проверки.",
        "",
        "Категории «вероятно» и «возможно» не доказывают оплату публикации. Они означают только наличие формальных признаков и требуют ручной проверки.",
        "",
        "| Канал | Маркированная реклама | Вероятно | Возможно |",
        "|---|---:|---:|---:|",
    ])
    for row in promotions:
        lines.append(
            f"| @{safe(row['channel'])} | {row['explicit_ad'] or 0} | "
            f"{row['likely'] or 0} | {row['possible'] or 0} |"
        )

    lines.extend([
        "",
        "![Рекламные признаки](report-assets/promotions.jpg)",
        "",
        "## Координация публикаций",
        "",
    ])
    forward_edges = coordination.get("forward_graph", [])
    synchronized = coordination.get("synchronized_pairs", [])
    if forward_edges:
        for edge in forward_edges:
            lines.append(
                f"- Зафиксирована связь пересылок: **@{safe(edge['source'])} → @{safe(edge['target'])}**, публикаций: **{edge['count']}**."
            )
    else:
        lines.append("- Устойчивые связи пересылок в выборке не выявлены.")
    lines.append(
        f"- Синхронных пар, прошедших текущий порог: **{len(synchronized)}**."
    )

    lines.extend([
        "",
        "## Ограничения",
        "",
        "- Итоговые показатели описывают только семь пилотных каналов и выбранный период.",
        "- Изображения, видео, аудио и комментарии не анализировались.",
        "- Автоматическая оценка не устанавливает факт оплаты, координации или редакционного умысла.",
        "- Перед внешним использованием выводов нужно вручную проверить очередь и контрольную выборку из 100 публикаций.",
        "",
        "![Очередь ручной проверки](report-assets/review.jpg)",
        "",
        "## Файлы",
        "",
        "- `analysis.json` — сводные данные дашборда.",
        "- `channels.csv` — показатели по каналам.",
        "- `matrix.csv` — канал и цель критики.",
        "- `review_queue.csv` — очередь ручной проверки.",
        "- `labeled_sample.csv` — публикации с критикой и события.",
    ])
    return "\n".join(lines) + "\n"


def main():
    conn = connect()
    try:
        report = build_report(conn)
    finally:
        conn.close()
    path = DATA / "report.md"
    path.write_text(report, encoding="utf-8")
    print(f"отчёт: {path}")


if __name__ == "__main__":
    main()
