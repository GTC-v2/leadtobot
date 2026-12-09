"""Create a separate configuration for a new bot without changing old data."""
from datetime import datetime, timezone
from getpass import getpass
from pathlib import Path
import re
import uuid


def create_config(root, token, name="leadagent212bot", admin_ids=""):
    root = Path(root)
    token = token.strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError("Invalid token format. Copy the complete token from BotFather.")
    name = " ".join(name.split()).strip("\"'")[:80].rstrip(".") or "leadagent212bot"
    ids = [part.strip() for part in admin_ids.split(",") if part.strip()]
    if any(not part.isascii() or not part.isdecimal() or int(part) <= 0 for part in ids):
        raise ValueError("Admin IDs must be positive numeric Telegram user IDs separated by commas.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    database = f"data/crypto-leads-{stamp}-{uuid.uuid4().hex[:12]}.sqlite3"
    if (root / database).exists():
        raise ValueError("Generated database path already exists. Run setup again.")
    config = root / ".env.crypto"
    # Exclusive creation: never overwrite a token/configuration already in use.
    with config.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("# New bot configuration. Keep this file private.\n")
        handle.write(f"BOT_TOKEN={token}\nBOT_DISPLAY_NAME={name}\nADMIN_IDS={','.join(ids)}\n")
        handle.write(f"DATABASE_PATH={database}\nTEAM_TIMEZONE=Europe/London\nDEFAULT_COUNTRY_CODE=1\n")
    return config, database


def main():
    root = Path(__file__).resolve().parent
    if (root / ".env.crypto").exists():
        raise SystemExit(".env.crypto already exists. Edit that file to continue; nothing overwritten.")
    print("Create a NEW bot using your current Telegram account in @BotFather first.")
    print("This setup creates a fresh lead database path. Old configuration and data are retained.")
    try:
        token = getpass("New BotFather token (hidden): ")
        name = input("Welcome name [leadagent212bot]: ").strip() or "leadagent212bot"
        admins = input("New Telegram admin ID(s), or Enter to obtain your ID after startup: ")
        config, database = create_config(root, token, name, admins)
    except (ValueError, OSError) as exc:
        raise SystemExit(f"Setup stopped: {exc}") from None
    except (KeyboardInterrupt, EOFError):
        raise SystemExit("Setup cancelled.") from None
    print(f"Created {config.name}. New database: {database}")
    print(r"Start: .\.venv\Scripts\python.exe bot.py --env-file .env.crypto")
    print("Privately send /id. If ADMIN_IDS is blank, stop the bot, add your ID to .env.crypto, then restart.")
    print("Add the new bot to your new group as admin, then send /bindgroup@YourNewBotUsername there.")


if __name__ == "__main__":
    main()
