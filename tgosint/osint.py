import json
import re

PHONE_RE = re.compile(r"(?:\+7|8)[\s\-()]*\d{3}[\s\-()]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}")
EMAIL_RE = re.compile(r"[\w.\-]+@[\w\-]+\.\w+")
AD_MARKERS = ["реклама", "по вопросам", "сотрудничеств", "прайс",
              "по рекламе", "размещен", "жарнама"]


def domain(url):
    u = re.sub(r"^https?://(www\.)?", "", url)
    return u.split("/")[0].lower()


def owner_signals(conn):
    out = {}
    channels = conn.execute("SELECT * FROM channels").fetchall()
    for ch in channels:
        username = ch["username"]
        urls, mentions = set(), set()
        texts = [ch["about"] or "", ch["pinned_text"] or ""]
        for r in conn.execute(
            "SELECT text,urls,mentions FROM posts WHERE channel=?", (username,)
        ).fetchall():
            if r["text"]:
                texts.append(r["text"])
            for u in json.loads(r["urls"] or "[]"):
                urls.add(u)
            for m in json.loads(r["mentions"] or "[]"):
                mentions.add(m.lower())

        phones, emails, ad_hits = set(), set(), 0
        for t in texts:
            phones.update(PHONE_RE.findall(t))
            emails.update(EMAIL_RE.findall(t))
            low = t.lower()
            if any(mk in low for mk in AD_MARKERS):
                ad_hits += 1

        bots = sorted(m for m in mentions if m.endswith("bot"))
        domains = sorted({domain(u) for u in urls if u})

        out[username] = {
            "title": ch["title"],
            "about": ch["about"] or "",
            "channel_type": ch["channel_type"] or "",
            "participants": ch["participants"],
            "linked_chat": ch["linked_chat"],
            "first_msg_date": ch["first_msg_date"],
            "domains": domains[:50],
            "mentions": sorted(mentions)[:50],
            "bots": bots,
            "phones": sorted(phones),
            "emails": sorted(emails),
            "ad_marker_hits": ad_hits,
        }
    return out
