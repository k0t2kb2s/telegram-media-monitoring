import os

from telethon.sync import TelegramClient
from telethon.sessions import StringSession

from .common import ROOT, load_env


def save_session(session):
    path = ROOT / ".env"
    lines = path.read_text().splitlines() if path.exists() else []
    entry = f"TG_SESSION={session}"

    for index, line in enumerate(lines):
        if line.strip().startswith("TG_SESSION="):
            lines[index] = entry
            break
    else:
        lines.append(entry)

    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o600)


def main():
    load_env()
    api_id = os.environ.get("API_ID")
    api_hash = os.environ.get("API_HASH")
    if not api_id or not api_hash:
        raise SystemExit("Заполни API_ID и API_HASH в .env (my.telegram.org)")

    with TelegramClient(StringSession(), int(api_id), api_hash) as client:
        session = client.session.save()

    save_session(session)
    print("\nСессия создана и сохранена в .env")


if __name__ == "__main__":
    main()
