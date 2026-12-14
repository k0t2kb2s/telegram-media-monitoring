import hashlib
import re

from .common import settings
from .store import connect

WORD_RE = re.compile(r"\w+", re.UNICODE)
SPACE_RE = re.compile(r"\s+")


def norm_key(text):
    return SPACE_RE.sub(" ", (text or "").lower()).strip()


def shingles(text, n=3):
    words = WORD_RE.findall(text.lower())
    if len(words) < n:
        return set(words)
    return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}


def simhash(text, bits=64):
    vector = [0] * bits
    toks = shingles(text)
    if not toks:
        return 0
    for tok in toks:
        h = int(hashlib.blake2b(tok.encode(), digest_size=8).hexdigest(), 16)
        for i in range(bits):
            vector[i] += 1 if (h >> i) & 1 else -1
    out = 0
    for i in range(bits):
        if vector[i] > 0:
            out |= 1 << i
    return out


def hamming(a, b):
    return bin(a ^ b).count("1")


def bands(h, parts=4, width=16):
    return [(i, (h >> (i * width)) & ((1 << width) - 1)) for i in range(parts)]


def main():
    cfg = settings()
    max_dist = cfg["dedup"]["hamming"]
    conn = connect()
    rows = conn.execute(
        "SELECT channel,msg_id,text FROM posts WHERE length(text) >= 15"
    ).fetchall()

    items = [(r["channel"], r["msg_id"], simhash(r["text"] or ""), norm_key(r["text"]))
             for r in rows]

    parent = list(range(len(items)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    # Точные совпадения (дословные репосты) склеиваем всегда.
    exact = {}
    for idx, item in enumerate(items):
        exact.setdefault(item[3], []).append(idx)
    for members in exact.values():
        for other in members[1:]:
            union(members[0], other)

    # Банды как LSH: для near-дублей сравниваем только делящих банду.
    buckets = {}
    for idx, item in enumerate(items):
        for band in bands(item[2]):
            buckets.setdefault(band, []).append(idx)

    for members in buckets.values():
        if len(members) < 2:
            continue
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                if hamming(items[a][2], items[b][2]) <= max_dist:
                    union(a, b)

    groups = 0
    for idx, (channel, msg_id, _, _) in enumerate(items):
        root = find(idx)
        group_id = f"g{root}"
        if root == idx:
            groups += 1
        conn.execute(
            """INSERT INTO post_meta(channel,msg_id,dup_group) VALUES(?,?,?)
               ON CONFLICT(channel,msg_id) DO UPDATE SET dup_group=excluded.dup_group""",
            (channel, msg_id, group_id),
        )
    conn.commit()
    conn.close()
    print(f"групп: {groups} из {len(items)} постов")


if __name__ == "__main__":
    main()
