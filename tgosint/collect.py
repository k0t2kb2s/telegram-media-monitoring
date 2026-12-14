import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

from telethon import TelegramClient, functions
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError

from .common import load_env, settings, read_channels, extract_links
from .store import connect


def reactions_to_dict(msg):
    out = {}
    r = getattr(msg, "reactions", None)
    if not r or not getattr(r, "results", None):
        return out
    for item in r.results:
        emo = getattr(item.reaction, "emoticon", None)
        if emo is None:
            emo = str(getattr(item.reaction, "document_id", "custom"))
        out[emo] = item.count
    return out


async def channel_info(client, entity):
    about = ""
    participants = None
    linked = None
    pinned_text = ""
    try:
        full = await client(functions.channels.GetFullChannelRequest(entity))
        fc = full.full_chat
        about = fc.about or ""
        participants = getattr(fc, "participants_count", None)
        linked = getattr(fc, "linked_chat_id", None)
        pinned_id = getattr(fc, "pinned_msg_id", None)
        if pinned_id:
            pin = await client.get_messages(entity, ids=pinned_id)
            if pin and pin.message:
                pinned_text = pin.message
    except Exception:
        pass
    return about, participants, (str(linked) if linked else None), pinned_text


async def first_date(client, entity):
    try:
        msgs = await client.get_messages(entity, limit=1, reverse=True)
        if msgs:
            return msgs[0].date.isoformat()
    except Exception:
        pass
    return None


async def collect_channel(client, conn, username, ctype, cfg):
    entity = await client.get_entity(username)
    about, participants, linked, pinned_text = await channel_info(client, entity)
    first = await first_date(client, entity)

    conn.execute(
        """INSERT INTO channels(username,title,about,participants,linked_chat,
               pinned_text,first_msg_date,channel_type,collected_at)
           VALUES(?,?,?,?,?,?,?,?,?)
           ON CONFLICT(username) DO UPDATE SET title=excluded.title,about=excluded.about,
               participants=excluded.participants,linked_chat=excluded.linked_chat,
               pinned_text=excluded.pinned_text,first_msg_date=excluded.first_msg_date,
               channel_type=excluded.channel_type,collected_at=excluded.collected_at""",
        (username, getattr(entity, "title", username), about, participants, linked,
         pinned_text, first, ctype, datetime.now(timezone.utc).isoformat()),
    )

    since = datetime.now(timezone.utc) - timedelta(days=30 * cfg["collect"]["months"])
    limit = cfg["collect"]["max_posts"]
    saved = 0

    async for msg in client.iter_messages(entity, limit=limit):
        if msg.date and msg.date < since:
            break
        text = msg.message or ""
        urls, mentions, tags = extract_links(text)
        fwd_channel = None
        fwd_msg = None
        try:
            if msg.forward and msg.forward.chat:
                forward_chat = msg.forward.chat
                fwd_channel = getattr(forward_chat, "username", None)
                if not fwd_channel:
                    forward_id = getattr(forward_chat, "id", None)
                    fwd_channel = str(forward_id) if forward_id else None
                fwd_msg = getattr(msg.forward, "channel_post", None)
        except Exception:
            pass

        conn.execute(
            """INSERT OR REPLACE INTO posts(channel,msg_id,date,text,views,forwards,
                   reactions,replies,media_type,fwd_from_channel,fwd_from_msg,
                   urls,mentions,hashtags)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (username, msg.id, msg.date.isoformat() if msg.date else None, text,
             msg.views, msg.forwards, json.dumps(reactions_to_dict(msg), ensure_ascii=False),
             msg.replies.replies if msg.replies else None,
             type(msg.media).__name__ if msg.media else None,
             fwd_channel, fwd_msg,
             json.dumps(urls, ensure_ascii=False),
             json.dumps(mentions, ensure_ascii=False),
             json.dumps(tags, ensure_ascii=False)),
        )
        saved += 1

    conn.commit()
    return saved


async def run():
    load_env()
    cfg = settings()
    api_id = os.environ.get("API_ID")
    api_hash = os.environ.get("API_HASH")
    session = os.environ.get("TG_SESSION")
    if not (api_id and api_hash and session):
        raise SystemExit("Нужны API_ID, API_HASH, TG_SESSION в .env (сначала python -m tgosint.login)")

    channels = read_channels()
    if not channels:
        raise SystemExit("Пустой config/channels.txt")

    conn = connect()
    client = TelegramClient(StringSession(session), int(api_id), api_hash)
    await client.connect()
    failures = []
    try:
        if not await client.is_user_authorized():
            raise SystemExit("TG_SESSION недействительна; заново запусти python -m tgosint.login")

        for username, ctype in channels:
            for attempt in range(cfg["collect"]["retry_count"] + 1):
                try:
                    n = await collect_channel(client, conn, username, ctype, cfg)
                    print(f"{username}: {n}")
                    break
                except FloodWaitError as error:
                    conn.rollback()
                    if error.seconds > cfg["collect"]["max_flood_wait"]:
                        failures.append((username, f"flood wait {error.seconds}s"))
                        break
                    print(f"{username}: flood wait {error.seconds}s")
                    await asyncio.sleep(error.seconds + 5)
                except Exception as error:
                    conn.rollback()
                    if attempt >= cfg["collect"]["retry_count"]:
                        failures.append((username, str(error)))
                        break
                    delay = min(60, 5 * (2 ** attempt))
                    print(f"{username}: повтор через {delay}s ({error})")
                    await asyncio.sleep(delay)
            await asyncio.sleep(cfg["collect"]["sleep_between_channels"])
    finally:
        await client.disconnect()
        conn.close()

    if failures:
        details = "; ".join(f"{channel}: {error}" for channel, error in failures)
        raise SystemExit(f"не собрано каналов: {len(failures)}; {details}")


def main():
    asyncio.run(run())


if __name__ == "__main__":
    main()
