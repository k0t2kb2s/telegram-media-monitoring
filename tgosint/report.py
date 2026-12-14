import json
from collections import Counter, defaultdict
from datetime import datetime, timezone

from .common import DATA, detect_language, entity_labels
from .store import connect


def percent(part, total):
    return f"{part / total * 100:.1f}%" if total else "0.0%"


def short_date(value):
    text = str(value or "")
    return f"{text[8:10]}.{text[5:7]}.{text[:4]}" if len(text) >= 10 else text


def date_range(start, end):
    first, last = short_date(start), short_date(end)
    if first[-4:] == last[-4:]:
        first = first[:5]
    return f"{first} — {last}"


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
    names = entity_labels()
    for row in rows:
        raw = (row["target_raw"] or "").strip()
        if not raw:
            continue
        key = (row["target_id"] or raw).strip().lower()
        posts[key].add((row["channel"], row["msg_id"]))
        labels.setdefault(key, names.get(key, raw))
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
        "# Мониторинг Telegram-СМИ Казахстана: пилот",
        "",
        f"Отчёт от {datetime.now(timezone.utc).strftime('%d.%m.%Y')}",
        "",
        f"Семь каналов, {total_posts} постов за {date_range(date_start, date_end)}. "
        "Разметка автоматическая, с проверкой цели и цитаты по тексту. "
        "Критики много, но подтверждено пока четыре поста — остальное ждёт ручной проверки.",
        "",
        "## Цифры",
        "",
        "| Показатель | Значение |",
        "|---|---:|",
        f"| Каналы | {len(channels)} |",
        f"| Посты | {total_posts} |",
        f"| Разобрано | {quality['analyzed']} |",
        f"| Без текста (фото, видео) | {total_posts - text_posts} |",
        f"| Валидные ответы | {quality['valid']} ({percent(quality['valid'], quality['analyzed'])}) |",
        f"| Подтверждено | {quality['accepted']} |",
        f"| На проверке | {quality['pending']} |",
        f"| Отклонено валидатором | {quality['invalid']} |",
        "",
        "![Обзор](report-assets/overview-viewport.jpg)",
        "",
        "## Языки",
        "",
        "| Язык | Разобрано | Валидно | Критика |",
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
        f"Критика есть в **{quality['criticism_detected']}** постах. Проверку на цель и цитату "
        f"прошли **{quality['criticism_valid']}**, подтверждено **{confirmed_criticism}**. "
        f"Остальные **{quality['criticism_pending']}** ждут ручной проверки.",
        "",
        "| Канал | Валидно | Найдено | Подтверждено | На проверке | Своя позиция |",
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
        "Перекос в очередь — из-за глоссария. В `config/entities_kz.json` восемь сущностей, "
        "а модель чаще всего находит Турлова и Freedom, «Самрук-Қазыну», суды, Минобороны "
        "и акиматы в разных написаниях. Из 627 проверок 393 — новые цели. Пока их нет в словаре, "
        "матрица «кто кого» остаётся почти пустой.",
        "",
        "| Подтверждённая цель | Событий |",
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
            f"В очереди чаще всего: {pending_text}. Это заметные сигналы, "
            "но в агрегаты они не входят до проверки.",
        ])

    lines.extend([
        "",
        "![Кто кого и почему](report-assets/criticism.jpg)",
        "",
        "## Реклама",
        "",
        f"{((promotion['explicit_ad'] or 0) + (promotion['likely'] or 0) + (promotion['possible'] or 0))} валидных поста с рекламными признаками: "
        f"{promotion['explicit_ad'] or 0} с прямой маркировкой, "
        f"{promotion['likely'] or 0} — вероятная реклама, "
        f"{promotion['possible'] or 0} — слабые сигналы. "
        f"Ещё {(quality['promotion_all'] or 0) - ((promotion['explicit_ad'] or 0) + (promotion['likely'] or 0) + (promotion['possible'] or 0))} находок отсечены валидатором или ждут проверки.",
        "",
        "«Маркировка» и «вероятно» — рабочие сигналы. «Возможно» — только повод посмотреть руками.",
        "",
        "| Канал | Маркировка | Вероятно | Возможно |",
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
        "## Координация",
        "",
    ])
    forward_edges = coordination.get("forward_graph", [])
    synchronized = coordination.get("synchronized_pairs", [])
    if forward_edges:
        for edge in forward_edges:
            lines.append(
                f"Один след: **@{safe(edge['source'])} → @{safe(edge['target'])}**, постов: **{edge['count']}**."
            )
    else:
        lines.append("Следов пересылок в выборке нет.")
    lines.append(
        f"Синхронных пар выше порога: **{len(synchronized)}**. Для вывода о сетке этого мало."
    )

    lines.extend([
        "",
        "## Ограничения",
        "",
        "- Пилот: 7 каналов из 40.",
        f"- {total_posts - text_posts} поста без текста (фото и видео) не разбирали: OCR и распознавание видео не подключали.",
        "- Контрольную выборку вручную не размечали, поэтому F1 не считали. Качество пока подтверждено только структурной проверкой.",
        "- Автоматическая разметка не доказывает оплату или сговор. Это материал для проверки, а не вывод.",
        "",
        "## Что дальше",
        "",
        "1. Расширить `config/entities_kz.json` — это снимет около 390 проверок.",
        "2. Разметить 50–100 постов вручную и посчитать F1.",
        "3. Включить остальные каналы из `channels.txt` и пересобрать матрицу.",
        "",
        "![Очередь ручной проверки](report-assets/review.jpg)",
        "",
        "## Файлы",
        "",
        "- `analysis.json` — данные дашборда.",
        "- `channels.csv` — показатели по каналам.",
        "- `matrix.csv` — канал и цель критики.",
        "- `review_queue.csv` — очередь ручной проверки.",
        "- `labeled_sample.csv` — примеры разметки.",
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
