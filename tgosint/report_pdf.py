import json
from datetime import datetime, timezone
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .common import DATA, ROOT
from .report import (
    channel_rows,
    date_range,
    language_rows,
    percent,
    promotion_rows,
    top_targets,
)
from .store import connect


OUTPUT = ROOT / "output" / "pdf" / "telegram_media_monitoring_report.pdf"
ASSETS = DATA / "report-assets"
FONT_REGULAR = "/usr/share/fonts/liberation-sans-fonts/LiberationSans-Regular.ttf"
FONT_BOLD = "/usr/share/fonts/liberation-sans-fonts/LiberationSans-Bold.ttf"


def paragraph(value, style):
    return Paragraph(escape(str(value or "—")), style)


def report_image(path, max_width=170 * mm, max_height=112 * mm):
    item = Image(str(path))
    scale = min(max_width / item.imageWidth, max_height / item.imageHeight)
    item.drawWidth = item.imageWidth * scale
    item.drawHeight = item.imageHeight * scale
    return item


def report_table(data, widths, header=True, font_size=8):
    item = Table(data, colWidths=widths, repeatRows=1 if header else 0, hAlign="LEFT")
    commands = [
        ("FONTNAME", (0, 0), (-1, -1), "ReportRegular"),
        ("FONTSIZE", (0, 0), (-1, -1), font_size),
        ("LEADING", (0, 0), (-1, -1), font_size + 2),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d7dcd7")),
        ("ROWBACKGROUNDS", (0, 1 if header else 0), (-1, -1), [colors.white, colors.HexColor("#f7f8f6")]),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    if header:
        commands.extend([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#10241e")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "ReportBold"),
        ])
    item.setStyle(TableStyle(commands))
    return item


def footer(canvas, document):
    canvas.saveState()
    canvas.setFont("ReportRegular", 8)
    canvas.setFillColor(colors.HexColor("#63706b"))
    canvas.drawString(20 * mm, 12 * mm, "Мониторинг публичных Telegram-каналов")
    canvas.drawRightString(190 * mm, 12 * mm, str(document.page))
    canvas.restoreState()


def build_pdf(conn, path=OUTPUT):
    pdfmetrics.registerFont(TTFont("ReportRegular", FONT_REGULAR))
    pdfmetrics.registerFont(TTFont("ReportBold", FONT_BOLD))
    path.parent.mkdir(parents=True, exist_ok=True)

    styles = getSampleStyleSheet()
    title = ParagraphStyle(
        "ReportTitle", parent=styles["Title"], fontName="ReportBold",
        fontSize=24, leading=29, textColor=colors.HexColor("#10241e"),
        alignment=TA_CENTER, spaceAfter=10,
    )
    heading = ParagraphStyle(
        "ReportHeading", parent=styles["Heading1"], fontName="ReportBold",
        fontSize=16, leading=20, textColor=colors.HexColor("#10241e"),
        spaceBefore=8, spaceAfter=10,
    )
    subheading = ParagraphStyle(
        "ReportSubheading", parent=styles["Heading2"], fontName="ReportBold",
        fontSize=11, leading=14, textColor=colors.HexColor("#0f7355"),
        spaceBefore=8, spaceAfter=6,
    )
    body = ParagraphStyle(
        "ReportBody", parent=styles["BodyText"], fontName="ReportRegular",
        fontSize=9.5, leading=13, textColor=colors.HexColor("#17201d"),
        spaceAfter=6,
    )
    note = ParagraphStyle(
        "ReportNote", parent=body, leftIndent=8, borderColor=colors.HexColor("#a75b10"),
        borderWidth=0, borderLeftWidth=2, borderPadding=7,
        backColor=colors.HexColor("#fff7e9"), textColor=colors.HexColor("#6d450f"),
    )
    caption = ParagraphStyle(
        "ReportCaption", parent=body, fontSize=8, leading=10,
        textColor=colors.HexColor("#63706b"), alignment=TA_CENTER,
    )

    total_posts = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    text_posts = conn.execute(
        "SELECT COUNT(*) FROM posts WHERE length(trim(text))>=15"
    ).fetchone()[0]
    date_start, date_end = conn.execute("SELECT MIN(date),MAX(date) FROM posts").fetchone()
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
    targets = top_targets(conn, 5, confirmed=True)
    pending_targets = top_targets(conn, 5, confirmed=False)
    analysis = json.loads((DATA / "analysis.json").read_text(encoding="utf-8"))
    coordination = analysis.get("coordination", {})

    story = [
        Spacer(1, 14 * mm),
        Paragraph("Мониторинг Telegram-СМИ Казахстана", title),
        Paragraph(
            f"Пилот: 7 каналов · {date_range(date_start, date_end)} · {total_posts} постов<br/>"
            f"Отчёт от {datetime.now(timezone.utc).strftime('%d.%m.%Y')}",
            caption,
        ),
        Spacer(1, 10 * mm),
        report_table([
            ["Каналы", "Посты", "Разобрано", "Критика", "Реклама"],
            [str(len(channels)), str(total_posts), str(text_posts),
             str(quality["criticism_detected"]),
             str((promotion["explicit_ad"] or 0) + (promotion["likely"] or 0) + (promotion["possible"] or 0))],
        ], [34 * mm] * 5, font_size=9),
        Spacer(1, 8 * mm),
    ]
    overview = ASSETS / "overview-viewport.jpg"
    if overview.exists():
        story.extend([report_image(overview), Paragraph("Дашборд, вкладка «Обзор».", caption)])

    story.extend([
        PageBreak(),
        Paragraph("1. Что собрали", heading),
        Paragraph(
            f"{total_posts} постов из семи каналов за пять недель. Разобрали {text_posts} текстов "
            f"и подписей. {total_posts - text_posts} поста без текста — фото и видео, их не трогали.",
            body,
        ),
        report_table([
            ["Показатель", "Количество", "Доля"],
            ["Разобрано", str(quality["analyzed"]), "100%"],
            ["Валидно", str(quality["valid"]), percent(quality["valid"], quality["analyzed"])],
            ["Подтверждено", str(quality["accepted"]), percent(quality["accepted"], quality["analyzed"])],
            ["На проверке", str(quality["pending"]), percent(quality["pending"], quality["analyzed"])],
            ["Отклонено", str(quality["invalid"]), percent(quality["invalid"], quality["analyzed"])],
        ], [95 * mm, 35 * mm, 35 * mm]),
        Spacer(1, 6 * mm),
        Paragraph(
            f"{quality['pending']} ответов ждут ручной проверки. Пока их не разобрали, "
            "цифры ниже — предварительные.",
            note,
        ),
        Paragraph("Языки", subheading),
        report_table([
            ["Язык", "Разобрано", "Валидно", "Критика"],
            ["RU", str(languages["ru"]["analyzed"]), str(languages["ru"]["valid"]), str(languages["ru"]["criticism"])],
            ["KK", str(languages["kk"]["analyzed"]), str(languages["kk"]["valid"]), str(languages["kk"]["criticism"])],
        ], [35 * mm, 45 * mm, 40 * mm, 45 * mm]),
        Paragraph("2. Критика", heading),
        Paragraph(
            f"Критика есть в {quality['criticism_detected']} постах. Проверку на цель и цитату "
            f"прошли {quality['criticism_valid']}, подтверждено {confirmed_criticism}, "
            f"ещё {quality['criticism_pending']} ждут проверки. Причина перекоса — глоссарий: "
            "393 из 627 проверок упираются в новые цели, которых нет в config/entities_kz.json.",
            body,
        ),
    ])

    channel_data = [["Канал", "Валидно", "Найдено", "Подтверждено", "На проверке", "Своя позиция"]]
    for row in channels:
        channel_data.append([
            paragraph("@" + row["channel"], body), str(row["valid"]),
            str(row["criticism_valid"]), str(row["criticism_confirmed"]),
            str(row["criticism_pending"]),
            f"{row['own_criticism']} ({percent(row['own_criticism'], row['valid'])})",
        ])
    story.extend([
        report_table(channel_data, [42 * mm, 21 * mm, 22 * mm, 27 * mm, 25 * mm, 33 * mm]),
        Paragraph("Подтверждённые цели", subheading),
        report_table(
            [["Цель", "Событий"]] + [[paragraph(target, body), str(count)] for target, count in targets],
            [135 * mm, 35 * mm],
        ),
    ])
    pending_note = None
    if pending_targets:
        pending_text = "; ".join(
            f"{escape(target)} — {count}" for target, count in pending_targets
        )
        pending_note = (
            "В очереди чаще всего: " + pending_text +
            ". Это заметные сигналы, но в агрегаты они не входят до проверки."
        )
    story.append(PageBreak())
    criticism_image = ASSETS / "criticism.jpg"
    if criticism_image.exists():
        story.extend([
            Paragraph("Цели критики", heading),
            report_image(criticism_image, max_height=190 * mm),
            Paragraph("В таблице видны и подтверждённые, и ожидающие проверки события — каждое со статусом.", caption),
        ])
        if pending_note:
            story.append(Paragraph(pending_note, note))
        story.append(PageBreak())

    story.extend([
        Paragraph("3. Реклама", heading),
        Paragraph(
            f"{((promotion['explicit_ad'] or 0) + (promotion['likely'] or 0) + (promotion['possible'] or 0))} "
            f"валидных поста с признаками рекламы: {promotion['explicit_ad'] or 0} с прямой маркировкой, "
            f"{promotion['likely'] or 0} — вероятная реклама, {promotion['possible'] or 0} — слабые сигналы. "
            f"Ещё {(quality['promotion_all'] or 0) - ((promotion['explicit_ad'] or 0) + (promotion['likely'] or 0) + (promotion['possible'] or 0))} "
            "находок отсечены валидатором или ждут проверки.",
            body,
        ),
        report_table([
            ["Категория", "Количество"],
            ["Прямая маркировка", str(promotion["explicit_ad"] or 0)],
            ["Вероятно: два и более признака", str(promotion["likely"] or 0)],
            ["Возможные признаки", str(promotion["possible"] or 0)],
        ], [135 * mm, 35 * mm]),
        Paragraph(
            "«Маркировка» и «вероятно» — рабочие сигналы. «Возможно» — только повод посмотреть руками.",
            note,
        ),
    ])
    promotion_data = [["Канал", "Маркировка", "Вероятно", "Возможно"]]
    for row in promotions:
        promotion_data.append([
            "@" + row["channel"], str(row["explicit_ad"] or 0),
            str(row["likely"] or 0), str(row["possible"] or 0),
        ])
    story.extend([
        Spacer(1, 5 * mm),
        KeepTogether([
            report_table(promotion_data, [65 * mm, 35 * mm, 35 * mm, 35 * mm]),
        ]),
        Spacer(1, 7 * mm),
    ])
    promotion_image = ASSETS / "promotions.jpg"
    if promotion_image.exists():
        story.extend([
            Spacer(1, 6 * mm),
            report_image(promotion_image, max_height=98 * mm),
            Paragraph("Дашборд, вкладка «Рекламные признаки»: выгодоприобретатель, причина, доказательство и сигналы.", caption),
        ])

    story.extend([
        Spacer(1, 6 * mm),
        Paragraph("4. Координация и ограничения", heading),
    ])
    forward_edges = coordination.get("forward_graph", [])
    if forward_edges:
        edge = forward_edges[0]
        story.append(Paragraph(
            f"Один след: @{escape(edge['source'])} → "
            f"@{escape(edge['target'])}, постов: {edge['count']}.", body,
        ))
    else:
        story.append(Paragraph("Следов пересылок в выборке нет.", body))
    story.extend([
        Paragraph(
            f"Синхронных пар выше порога: "
            f"{len(coordination.get('synchronized_pairs', []))}. Для вывода о сетке этого мало.", body,
        ),
        Paragraph("Ограничения", subheading),
        Paragraph("• Пилот: 7 каналов из 40.<br/>"
                  "• Посты без текста (фото и видео) не разбирали: OCR и распознавание видео не подключали.<br/>"
                  "• Контрольную выборку вручную не размечали, поэтому F1 не считали. Качество пока подтверждено только структурной проверкой.<br/>"
                  "• Автоматическая разметка не доказывает оплату или сговор. Это материал для проверки, а не вывод.", body),
        Paragraph("Что дальше", subheading),
        Paragraph("1. Расширить config/entities_kz.json — это снимет около 390 проверок.<br/>"
                  "2. Разметить 50–100 постов вручную и посчитать F1.<br/>"
                  "3. Включить остальные каналы из channels.txt и пересобрать матрицу.", body),
    ])
    review_image = ASSETS / "review.jpg"
    if review_image.exists():
        story.extend([
            Spacer(1, 5 * mm),
            report_image(review_image, max_height=145 * mm),
            Paragraph("Очередь: ссылка на пост, причина и уверенность.", caption),
        ])

    document = SimpleDocTemplate(
        str(path), pagesize=A4, rightMargin=20 * mm, leftMargin=20 * mm,
        topMargin=18 * mm, bottomMargin=20 * mm,
        title="Мониторинг Telegram-СМИ Казахстана: пилот",
        author="",
    )
    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return path


def main():
    conn = connect()
    try:
        path = build_pdf(conn)
    finally:
        conn.close()
    print(f"PDF: {path}")


if __name__ == "__main__":
    main()
