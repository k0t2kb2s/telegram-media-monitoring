from datetime import datetime


def _parse(dt):
    if not dt:
        return None
    try:
        return datetime.fromisoformat(dt)
    except ValueError:
        return None


def forward_edges(conn):
    edges = {}
    rows = conn.execute(
        "SELECT channel, fwd_from_channel FROM posts WHERE fwd_from_channel IS NOT NULL"
    ).fetchall()
    for r in rows:
        key = (r["channel"], r["fwd_from_channel"])
        edges[key] = edges.get(key, 0) + 1
    return [{"source": s, "target": t, "count": c}
            for (s, t), c in sorted(edges.items(), key=lambda x: -x[1])]


def synchronized(conn, window_hours):
    rows = conn.execute(
        """SELECT m.dup_group AS g, p.channel AS ch, MIN(p.date) AS first_date
           FROM post_meta m JOIN posts p
             ON p.channel=m.channel AND p.msg_id=m.msg_id
           WHERE m.dup_group IS NOT NULL
           GROUP BY m.dup_group, p.channel"""
    ).fetchall()

    groups = {}
    for r in rows:
        groups.setdefault(r["g"], []).append((r["ch"], _parse(r["first_date"])))

    pair_counts = {}
    led = {}
    span = window_hours * 3600
    for members in groups.values():
        channels = {c for c, _ in members}
        if len(channels) < 2:
            continue
        dated = sorted((m for m in members if m[1]), key=lambda x: x[1])
        if dated:
            if (dated[-1][1] - dated[0][1]).total_seconds() > span:
                continue
            led[dated[0][0]] = led.get(dated[0][0], 0) + 1
        ordered = sorted(channels)
        for i in range(len(ordered)):
            for j in range(i + 1, len(ordered)):
                key = (ordered[i], ordered[j])
                pair_counts[key] = pair_counts.get(key, 0) + 1

    pairs = [{"a": a, "b": b, "shared": c}
             for (a, b), c in sorted(pair_counts.items(), key=lambda x: -x[1]) if c >= 2]
    leaders = [{"channel": k, "led": v}
               for k, v in sorted(led.items(), key=lambda x: -x[1])]
    return pairs, leaders


def coordination(conn, window_hours):
    pairs, leaders = synchronized(conn, window_hours)
    return {
        "forward_graph": forward_edges(conn),
        "synchronized_pairs": pairs,
        "originators": leaders,
    }
