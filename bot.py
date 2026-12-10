"""Telegram lead bot: long polling, durable updates and notification outbox."""
import argparse
import concurrent.futures
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import queue
from pathlib import Path
import sqlite3
import threading
import time
import urllib.error
import urllib.request

from access_control import AccessControl
from lead_lists import AutoRebalance

from store import Store, RuleError, HOME, keyboard, team, agent_label, parse_csv

LOG = logging.getLogger("leadbot")
BOT_VERSION = "Telegram Lead Desk 1.14.5-startup-retry"
SHIFT_HEADING = "🎯 Shift started — time to run it up!"


class InstanceLock:
    """Prevent two pollers using the same database on this host."""
    def __init__(self, path):
        self.file = open(str(path) + ".lock", "a+b")

    def __enter__(self):
        try:
            if os.name == "nt":
                import msvcrt
                self.file.seek(0)
                self.file.write(b"0")
                self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise SystemExit("Another bot process is already using this database") from None
        return self

    def __exit__(self, *args):
        self.file.close()


def load_env(path=".env", override=False):
    if Path(path).exists():
        for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                key, value = key.strip(), value.strip().strip('"').strip("'")
                if override:
                    os.environ[key] = value
                else:
                    os.environ.setdefault(key, value)


class ApiError(Exception):
    def __init__(self, code=0, retry_after=0, reason="unspecified"):
        self.code, self.retry_after, self.reason = code, retry_after, reason
        # Never include request URLs: Telegram tokens are embedded in them.
        super().__init__(f"Telegram request failed (code {code})")


class Telegram:
    def __init__(self, token):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.file_base = f"https://api.telegram.org/file/bot{token}/"

    def call(self, method, **payload):
        req = urllib.request.Request(self.base + method, json.dumps(payload).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=3 if method == "answerCallbackQuery" else 8) as response:
                result = json.load(response)
        except urllib.error.HTTPError as e:
            try:
                result = json.loads(e.read())
            except (ValueError, OSError):
                raise ApiError(e.code) from None
        except (OSError, ValueError) as e:
            cause = getattr(e, "reason", e)
            # Log only exception types: exception messages may contain token URLs.
            raise ApiError(reason=f"{method}/{type(cause).__name__}") from None
        if not result.get("ok"):
            raise ApiError(result.get("error_code", 0), result.get("parameters", {}).get("retry_after", 0))
        return result["result"]

    def download_csv(self, document):
        if not document.get("file_name", "").lower().endswith(".csv"):
            raise RuleError("Upload a .csv file. Export Excel as CSV UTF-8 first.")
        if document.get("file_size", 0) > 5 * 1024 * 1024:
            raise RuleError("Maximum upload is 5 MB")
        info = self.call("getFile", file_id=document["file_id"])
        try:
            with urllib.request.urlopen(self.file_base + info["file_path"], timeout=30) as response:
                data = response.read(5 * 1024 * 1024 + 1)
        except OSError:
            raise ApiError() from None
        return data


HELP = """Lead desk
/next — get a lead (or show your current lead)
/current — show your current lead
/phone — get your current lead's phone contact for calling
/back — view previous lead, without changing it
/undo — reopen your latest outcome when no lead is active
/callbacks — your scheduled callbacks
/queue — return to your lead menu
/cancel — cancel note entry
/id — your Telegram ID
/login PASSWORD — unlock approved access
/logout — lock your lead access
/lead NUMBER [page] — your lead details and full notes

Tap Answered when the person answers: this starts a manual timer. Tap End call when finished, or Transfer to senior at handoff to save the time before transfer. Transfer to senior records the outcome; it does not transfer the telephone call itself. End & callback / End & do not contact are also available. The timer measures your taps, not telephone-provider events. No answer and Invalid number can be recorded without a timer. Finish the current lead before moving on.

Group activity is a short status with your username and lead number. Notes are shared in full with the main group. Full contact details stay private. /lead shows your own records; configured admins can inspect any lead. You can add notes during or after a call.

Callback choices: 1 hour, 2 hours, 4–8 hours (choose exact hour), or next day at the same local time. All displayed times use the configured team timezone.

Get next lead uses only your personal queue. Due callbacks take priority after you finish your current lead. Ask your admin for a distribution if your queue is empty.
"""

ADMIN_HELP = """
Admin commands (private chat):
/users [page] — identity directory and approval state
/approve @username — approve a member (or use USER-123)
/revoke @username — remove access; leads stay reserved
/who @username — identify one member
/lead NUMBER [page] — view any lead and its full notes privately
/stats — lead and notification counts
/import — show CSV instructions, then upload the file
/lists [page] — list uploaded lead lists (admins only)
/use NUMBER — activate a list and automatically balance untouched leads
/distribute [@usernames] — split all unassigned leads evenly
/rebalance — evenly share untouched leads across all eligible callers
/queues [page] — see each member's reserved lead counts
/retrylogs — retry failed main-group notifications
/pause — pause caller access; progress retained
/resume — resume caller access
/botstatus — show pause state and worker capacity
/setpassword @username PASSWORD — set an individual password (minimum 5 characters)
/setpassword all PASSWORD — switch to a shared team password
/lock @username — require a fresh login
/sessionpolicy daily|persistent — 24-hour sessions or login until reset

In the intended main group: /bindgroup@YourBotUsername
Add the bot as a group admin so it can verify membership.
Approve callers before distributing. /distribute excludes configured bot admins, main-group admins/owners and all bot accounts. Only approved human group members receive leads. To choose callers, use /distribute @caller1 @caller2; the same exclusions apply. New imports wait for this command. /distribute keeps existing allocations. /rebalance moves only untouched leads across all eligible callers; active calls, callbacks and worked leads keep their owners.
"""


class Bot:
    def __init__(self, store, api, admins, country="1"):
        self.s, self.api, self.admins, self.country = store, api, set(admins), country
        self.display_name = " ".join(os.getenv("BOT_DISPLAY_NAME", "leadgenerationalbot").split())[:80].rstrip(".") or "leadgenerationalbot"
        self.caller_workers = 16
        self.delivery_workers = 16
        self.access = AccessControl(self)
        self.auto_rebalance = AutoRebalance(self)
        self.last_send = {}
        self.membership_cache = {}
        self.membership_lock = threading.Lock()
        self.delivery_wakeup = threading.Event()
        self.request_wakeup = threading.Event()
        self.ack_queue = queue.Queue(maxsize=256)
        self.delivery_pause_until = 0
        self.delivery_pause_lock = threading.Lock()

    def membership(self, group, uid):
        if not group:
            return False
        key = (str(group), uid)
        now = time.monotonic()
        with self.membership_lock:
            cached = self.membership_cache.get(key)
            if cached and cached[0] > now:
                return cached[1]
        result = self.api.call("getChatMember", chat_id=int(group), user_id=uid)
        allowed = (result["status"] in {"creator", "administrator", "member"}
                   or result["status"] == "restricted" and result.get("is_member", False))
        with self.membership_lock:
            self.membership_cache[key] = (time.monotonic() + 5, allowed)
        return allowed

    def distribution_exclusion(self, group, uid):
        if uid in self.admins:
            return "configured bot admin"
        result = self.api.call("getChatMember", chat_id=int(group), user_id=uid)
        if result.get("user", {}).get("is_bot", False):
            return "bot account"
        if result["status"] in {"creator", "administrator"}:
            return "main-group admin/owner"
        if not (result["status"] == "member" or
                result["status"] == "restricted" and result.get("is_member", False)):
            return "not in main group"
        return None

    def process(self, update):
        if '_access' not in update:
            update = self.access.prepare(update)
        access_proof = self.access.proof(update) if '_access' in update else {}
        msg = update.get("message")
        query = update.get("callback_query")
        if query:
            msg = query.get("message")
        if not msg or not msg.get("from") or msg.get("sender_chat"):
            self.mark_ignored(update["update_id"])
            return
        actor = query["from"] if query else msg["from"]
        uid, chat = actor["id"], msg["chat"]
        private = chat["type"] == "private"
        is_admin = uid in self.admins
        text = msg.get("text", "") if not query else ""
        command = text.split(maxsplit=1)[0].split("@")[0].lower() if text.startswith("/") else ""
        arg = text.split(maxsplit=1)[1].strip() if " " in text else ""
        with self.s.read() as db:
            if db.execute("SELECT 1 FROM updates WHERE id=?", (update["update_id"],)).fetchone():
                return
            group = self.s.setting(db, "group")
            known = db.execute("SELECT * FROM users WHERE telegram_id=?", (uid,)).fetchone()
            unlocked = self.access.unlocked(db, known)
            paused = self.s.setting(db, "bot_paused", "0") == "1"
            selected_list_id = self.s.active_list(db)['id']
        # Network checks precede the transaction; failures leave the update unacknowledged.
        member = False
        admin_action = is_admin and command in {"/users", "/who", "/lead", "/approve", "/revoke", "/stats", "/import", "/lists", "/use", "/distribute", "/rebalance", "/queues", "/retrylogs", "/pause", "/resume", "/botstatus", "/setpassword", "/lock", "/sessionpolicy", "/help", "/start", "/id"}
        if private and group and unlocked and not paused and not admin_action and command not in {"/login", "/logout", "/start", "/help", "/id"}:
            member = self.membership(group, uid)
        csv_result = None
        csv_error = None
        if private and is_admin and msg.get("document") and not query:
            try:
                csv_result = parse_csv(self.api.download_csv(msg["document"]), self.country)
            except RuleError as e:
                csv_error = str(e)
        distribution = None
        distribution_error = None
        if private and is_admin and command in {"/distribute", "/rebalance"}:
            try:
                if command == "/rebalance" and arg:
                    raise RuleError("Use /rebalance without IDs: it balances all eligible callers. No leads changed.")
                if not group:
                    raise RuleError("Connect the main group before distributing leads.")
                with self.s.read() as db:
                    candidates = ([self.find_user(db, value) for value in arg.split()] if arg else
                                  db.execute("SELECT * FROM users WHERE approved=1 ORDER BY id").fetchall())
                    for candidate in candidates:
                        self.s.require(db, candidate["id"])
                eligible, skipped = [], []
                for candidate in {u["id"]: u for u in candidates}.values():
                    reason = self.distribution_exclusion(group, candidate["telegram_id"])
                    if reason is None:
                        eligible.append(candidate["id"])
                    elif arg:
                        raise RuleError(f"{agent_label(candidate)} is excluded: {reason}. No distribution made. Select only approved non-admin callers.")
                    else:
                        skipped.append((candidate["id"], reason))
                if not eligible:
                    raise RuleError(f"No eligible callers. Approve at least one non-admin human member of the main group, then run {command}. No leads changed.")
                distribution = (group, eligible, skipped, selected_list_id)
            except RuleError as e:
                distribution_error = str(e)
        bind_ok = False
        if not private and is_admin and command == "/bindgroup":
            status = self.api.call("getChatMember", chat_id=chat["id"], user_id=uid)["status"]
            me = self.api.call("getMe")
            bot_status = self.api.call("getChatMember", chat_id=chat["id"], user_id=me["id"])["status"]
            bind_ok = status in {"creator", "administrator"} and bot_status == "administrator"
        with self.s.tx() as db:
            if db.execute("SELECT 1 FROM updates WHERE id=?", (update["update_id"],)).fetchone():
                return
            # A rejected action cannot leave partially changed workflow state.
            if private and member:
                # Release membership holds, preserving network/rate-limit backoffs.
                # Zero attempts also covers holds from pre-1.12 installations.
                db.execute("UPDATE outbox SET membership_hold=0,next_try=0 WHERE chat_id=? AND guard_user IS NOT NULL AND sent IS NULL AND dead=0 AND (membership_hold=1 OR (attempts=0 AND next_try>?))", (chat['id'], time.time()))
            db.execute("SAVEPOINT action")
            try:
                self.route(db, actor, chat, msg, query, command, arg, member, bind_ok, csv_result, csv_error, distribution, distribution_error, access_proof)
            except RuleError as e:
                db.execute("ROLLBACK TO action")
                self.s.send(db, chat["id"], str(e))
            db.execute("RELEASE action")
            db.execute("INSERT INTO updates VALUES(?,?)", (update["update_id"], time.time()))
            self.s.put(db, "offset", max(int(self.s.setting(db, "offset", "0")), update["update_id"] + 1))
        self.delivery_wakeup.set()

    def mark_ignored(self, update_id):
        with self.s.tx() as db:
            db.execute("INSERT OR IGNORE INTO updates VALUES(?,?)", (update_id, time.time()))
            self.s.put(db, "offset", max(int(self.s.setting(db, "offset", "0")), update_id + 1))

    def route(self, db, actor, chat, msg, query, command, arg, member, bind_ok, csv_result, csv_error, distribution=None, distribution_error=None, access_proof=None):
        uid, cid = actor["id"], chat["id"]
        admin = uid in self.admins
        if chat["type"] != "private":
            old_group = self.s.setting(db, "group")
            if msg.get("migrate_to_chat_id") and old_group == str(cid):
                new_id = msg["migrate_to_chat_id"]
                self.s.put(db, "group", new_id)
                db.execute("UPDATE outbox SET chat_id=? WHERE chat_id=? AND sent IS NULL", (new_id, cid))
            if command == "/bindgroup" and admin:
                if not bind_ok:
                    raise RuleError("Both you and the bot must be admins of this group")
                if old_group and old_group != str(cid):
                    raise RuleError("A main group is already configured. Change it with the documented offline procedure.")
                self.s.put(db, "group", cid)
                self.s.send(db, cid, "Lead activity log connected. Open the bot privately and press Start to request access.")
            elif command == "/id" and admin:
                self.s.send(db, cid, f"Group ID: {cid}")
            return
        if command == "/id":
            self.s.send(db, cid, f"Your Telegram user ID: {uid}")
            return
        if not self.admins:
            self.s.send(db, cid, f"Setup mode. Your Telegram ID is {uid}. Add it to ADMIN_IDS in .env and restart.")
            return
        user, new = self.s.register(db, actor, admin)
        if self.access.route(db, user, cid, admin, command, arg, access_proof or {}):
            return
        if new and not admin:
            for aid in self.admins:
                self.s.send(db, aid, f"Access request · USER-{user['id']}\nName: {user['name']}\n"
                            f"Username: @{user['username'] or '(none)'}\nTelegram ID: {uid}",
                            keyboard([("Approve", f"approve:{user['id']}"), ("Revoke / deny", f"revoke:{user['id']}")]))
        if command == "/help":
            self.s.send(db, cid, HELP + (ADMIN_HELP if admin else ""))
            return
        if command == "/start":
            db.execute("UPDATE outbox SET dead=0,next_try=0 WHERE chat_id=? AND dead=1 AND sent IS NULL", (cid,))
            state = "Approved" if user["approved"] else "Awaiting admin approval"
            authenticated = self.access.unlocked(db, user)
            heading = SHIFT_HEADING + "\n\n" if authenticated and not admin else ""
            self.s.send(db, cid, heading + f"Welcome to {self.display_name}.\nYour account: {agent_label(user)}\n{state}.\n"
                        "You must also be a member of the main group to access leads.\nSend /login YOUR_PASSWORD before accessing leads. Use /help for commands."
                        + (ADMIN_HELP if admin else ""), HOME if authenticated else None, bold_first_line=bool(heading))
            return
        if admin and query and query.get("data", "").split(":")[0] in {"approve", "revoke"}:
            verb, number = query["data"].split(":", 1)
            self.change_access(db, user, number, verb == "approve", internal=True)
            return
        if admin and command in {"/approve", "/revoke"}:
            self.change_access(db, user, arg, command == "/approve")
            return
        if admin and command in {"/pause", "/resume", "/botstatus"}:
            if command != "/botstatus":
                paused = command == "/pause"
                self.s.put(db, "bot_paused", int(paused))
                if paused:
                    # Retire private lead cards before confirming the pause.
                    db.execute("UPDATE outbox SET dead=2 WHERE sent IS NULL AND guard_user IS NOT NULL")
                else:
                    db.execute("UPDATE leads SET notified=0 WHERE status='callback'")
            paused = self.s.setting(db, "bot_paused", "0") == "1"
            self.s.send(db, cid, ("⏸ Caller access paused." if paused else "▶️ Caller access running.")
                        + " Progress and reservations retained.\nUse /resume or /pause."
                        + f"\nCaller workers: {self.caller_workers} · Delivery workers: {self.delivery_workers}")
            return
        if admin and command == "/who":
            target = self.find_user(db, arg)
            self.s.send(db, cid, self.identity(target))
            return
        if admin and command == "/lead":
            self.access.require(db, user)
            self.lead_details(db, user, arg)
            return
        if admin and command == '/lists':
            try:
                page = max(1, int(arg or '1'))
            except ValueError:
                raise RuleError('Use /lists or /lists 2.')
            active = self.s.active_list(db)
            rows = db.execute('''SELECT p.id,p.name,COUNT(l.id) total,
                    SUM(CASE WHEN l.status='available' THEN 1 ELSE 0 END) available,
                    SUM(CASE WHEN l.status='queued' THEN 1 ELSE 0 END) queued
                FROM lead_lists p LEFT JOIN leads l ON l.list_id=p.id GROUP BY p.id
                ORDER BY p.id LIMIT 8 OFFSET ?''', ((page-1)*8,)).fetchall()
            text = f"Lead lists · page {page}\nActive: {active['id']} · {active['name']}\n"
            for row in rows:
                text += f"\n{row['id']} · {row['name']}\nTotal: {row['total']:,} · Unassigned: {row['available']:,} · Queued: {row['queued']:,}\n"
            text += f'\nSelect: /use NUMBER\nNext page: /lists {page+1}'
            self.s.send(db, cid, text)
            return
        if admin and command == '/use':
            selected = self.s.select_list(db, arg)
            self.s.request_rebalance(db, user['id'])
            self.s.send(db, cid, f"Active list: {selected['id']} · {selected['name']}\n"
                        'Automatic balancing scheduled. Finish current leads first; next leads come from this list. Callbacks from other lists are paused with progress saved. '
                        'If paused, balancing waits for /resume. No group connection means it waits for /bindgroup.')
            return
        if admin and command in {"/distribute", "/rebalance"}:
            if distribution_error:
                raise RuleError(distribution_error)
            if not distribution or distribution[0] != self.s.setting(db, "group"):
                raise RuleError(f"Main group changed. Run {command} again.")
            if len(distribution) > 3 and distribution[3] != self.s.active_list(db)['id']:
                raise RuleError(f'Active list changed. Run {command} again.')
            if command == "/rebalance":
                allocations, changed = self.s.rebalance(db, distribution[1], user['id'])
                total = sum(count for _, count in allocations)
                text = f"Rebalance complete: {total:,} untouched leads across {len(allocations)} callers. {changed:,} reservations changed.\n"
                text += "\n".join(f"{agent_label(u)}: {count:,} untouched ready" for u, count in allocations)
                text += "\nActive calls, callbacks and worked leads kept their owners. Use /queues to check."
                if distribution[2]:
                    text += "\nExcluded: " + ", ".join(f"{self.s.team_label(db, uid)} ({reason})" for uid, reason in distribution[2])
                self.s.send(db, cid, text)
                return
            allocations = self.s.distribute(db, distribution[1])
            total = sum(count for _, count in allocations)
            text = f"Distribution complete: {total:,} leads across {len(allocations)} callers.\n"
            text += "\n".join(f"{agent_label(u)}: +{count:,} · ready {self.s.queue_counts(db, u['id'])['ready']:,}" for u, count in allocations)
            text += "\nExisting ownership retained. Use /queues to check allocations."
            if distribution[2]:
                text += "\nExcluded: " + ", ".join(f"{self.s.team_label(db, uid)} ({reason})" for uid, reason in distribution[2])
            self.s.send(db, cid, text)
            for recipient, count in allocations:
                if count:
                    self.s.send(db, recipient["telegram_id"], SHIFT_HEADING + "\n\nTap Get next lead to begin. Good luck! 💪",
                                HOME, guard_user=recipient["id"], bold_first_line=True)
            return
        if admin and command == "/queues":
            try:
                page = max(1, int(arg or "1"))
            except ValueError:
                raise RuleError("Use /queues or /queues 2")
            selected = self.s.active_list(db)
            unassigned = db.execute("SELECT COUNT(*) FROM leads WHERE status='available' AND owner IS NULL AND list_id=?", (selected['id'],)).fetchone()[0]
            rows = db.execute("SELECT * FROM users ORDER BY id LIMIT 8 OFFSET ?", ((page - 1) * 8,)).fetchall()
            text = f"Personal queues · page {page}\nActive list: {selected['name']}\nUnassigned: {unassigned:,}\n"
            for recipient in rows:
                c = self.s.queue_counts(db, recipient["id"])
                text += (f"\n{agent_label(recipient)} · {recipient['name']} · {'approved' if recipient['approved'] else 'not approved'}\n"
                         f"Ready: {c['ready']:,} · Active: {c['active']} · Callbacks: {c['callbacks']:,} · Total owned: {c['total']:,}\n")
            text += f"\nReady counts are for the active list. Active calls, callbacks and total owned include all lists. Next page: /queues {page + 1}"
            self.s.send(db, cid, text)
            return
        if admin and command == "/users":
            try:
                page = max(1, int(arg or "1"))
            except ValueError:
                raise RuleError("Use /users or /users 2")
            rows = db.execute("SELECT * FROM users ORDER BY id LIMIT 8 OFFSET ?", ((page - 1) * 8,)).fetchall()
            self.s.send(db, cid, f"Member directory · page {page}\n\n" +
                        ("\n\n".join(self.identity(u) for u in rows) or "No members on this page.") +
                        f"\n\nNext page: /users {page + 1}")
            return
        if admin and command == "/stats":
            counts = db.execute("SELECT status,COUNT(*) n FROM leads GROUP BY status").fetchall()
            pending = db.execute("SELECT COUNT(*) FROM outbox WHERE sent IS NULL AND dead=0").fetchone()[0]
            requests = db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0]
            failed = db.execute("SELECT COUNT(*) FROM outbox WHERE sent IS NULL AND dead=1").fetchone()[0]
            cooldowns = ''
            for key, label in (('telegram_contact_pause_until', 'Phone contacts paused until'), ('telegram_send_pause_until', 'All delivery paused until')):
                until = float(self.s.setting(db, key, '0'))
                if until > time.time():
                    cooldowns += f'\n{label}: {self.s.stamp(until)}'
            self.s.send(db, cid, "Lead totals\n" + "\n".join(f"{r['status']}: {r['n']}" for r in counts)
                        + f"\nQueued notifications: {pending}\nFailed notifications: {failed}\nPending requests: {requests}\nCaller workers: {self.caller_workers} · Delivery workers: {self.delivery_workers}" + cooldowns)
            return
        if admin and command == "/retrylogs":
            group = self.s.setting(db, "group")
            count = db.execute("UPDATE outbox SET dead=0,next_try=0,attempts=0 WHERE chat_id=? AND dead=1 AND sent IS NULL", (group,)).rowcount
            self.s.send(db, cid, f"Requeued {count} failed group notifications.")
            return
        if admin and command == "/import":
            self.s.send(db, cid, "Send the normalized CSV UTF-8 file here. Add a caption to name the list; otherwise its filename is used.\nStandard columns:\n"
                        "full_name,phone,email,address\n"
                        "Separate first_name/last_name and optional business_name are also supported.\n"
                        "Only phone is required. Business and personal leads can share one file. Blank emails stay blank.\n"
                        "Use international phone numbers beginning with +. Multiple phones use | or ;.\n"
                        "Maximum 5 MB / 20,000 rows. Invalid rows and any row sharing an existing phone are skipped; a summary is returned.\n"
                        "After import, use /lists then /use NUMBER to select and balance that list. Approval of a new eligible caller automatically rebalances untouched leads in the active list.")
            return
        if msg.get("document") and not query:
            if not admin:
                raise RuleError("Only configured admins may import lead files")
            if csv_error:
                raise RuleError(csv_error)
            rows, errors = csv_result
            list_name = msg.get('caption', '').strip() or Path(msg['document'].get('file_name', 'Imported leads.csv')).stem
            lead_list = self.s.get_or_create_list(db, list_name)
            added, duplicates = self.s.import_rows(db, rows, lead_list['id'])
            self.s.send(db, cid, f"Import complete\nAdded: {added}\nDuplicate rows skipped: {len(duplicates)}\nInvalid rows: {len(errors)}\n"
                        + (f"Duplicate row numbers (first 30): {duplicates[:30]}\n" if duplicates else "")
                        + "\n".join(errors[:12])
                        + f"\nSaved to list {lead_list['id']}: {lead_list['name']}. New leads are unassigned.\n"
                        + f"Use /use {lead_list['id']} to activate and balance this list. Duplicates are checked across all lists.")
            group = self.s.setting(db, "group")
            if group:
                self.s.send(db, int(group), f"📥 {agent_label(user)} imported {added} leads.")
            return
        self.s.require(db, user["id"])
        if self.s.setting(db, "bot_paused", "0") == "1":
            raise RuleError("⏸ Your admin has paused lead access. Your progress is saved.")
        self.access.require(db, user)
        if not self.s.setting(db, "group"):
            raise RuleError("Admin must connect the main group using /bindgroup there first")
        if not member:
            raise RuleError("You need membership of the main group to use leads. Ask your admin to add you.")
        if query:
            self.button(db, user, query.get("data", ""))
        elif command in {"/next", "/current"}:
            if command == "/next":
                lead = self.s.next(db, user)
            else:
                lead = self.s.current(db, user)
                if not lead:
                    raise RuleError("No active lead. Use /next.")
            self.s.card(db, user, lead)
        elif command == "/phone":
            lead = self.s.current(db, user)
            if not lead:
                raise RuleError("No active lead. Use /next.")
            self.s.phone_contact(db, user, lead, 0)
        elif command == "/undo":
            self.s.card(db, user, self.s.undo(db, user))
        elif command == "/back":
            self.history(db, user)
        elif command == "/callbacks":
            self.callbacks(db, user)
        elif command == "/queue":
            self.s.send(db, cid, "Tap Get next lead to continue, or use /current to return to your active lead.\n"
                        "Use /help for commands.", HOME, guard_user=user["id"])
        elif command == "/lead":
            self.lead_details(db, user, arg)
        elif command == "/cancel":
            db.execute("UPDATE users SET note_lead=NULL,note_version=NULL WHERE id=?", (user["id"],))
            self.s.send(db, cid, "Note entry cancelled. Use /current to return to your lead.", HOME)
        elif command:
            raise RuleError("Unknown command. Use /help.")
        elif msg.get("text"):
            self.s.note(db, user, msg["text"])
        else:
            raise RuleError("Use the buttons or send a text note. Use /help for commands.")

    def find_user(self, db, value, internal=False):
        value = str(value).strip()
        if value.startswith("@"):
            matches = db.execute("SELECT * FROM users WHERE lower(username)=lower(?)", (value[1:],)).fetchall()
            if len(matches) != 1:
                raise RuleError("Username not found or ambiguous. Ask them to send /start, or use their USER reference from /users.")
            return matches[0]
        value = value.upper()
        if value.startswith("USER-"):
            internal = True
            value = value.removeprefix("USER-")
        try:
            number = int(value.upper().removeprefix("TEAM-"))
        except (ValueError, AttributeError):
            raise RuleError("Specify @username or a request reference such as USER-123")
        column = "id" if internal else "team_number"
        user = db.execute(f"SELECT * FROM users WHERE {column}=?", (number,)).fetchone()
        if not user:
            raise RuleError("Member not found. They must press Start in the bot first.")
        return user

    @staticmethod
    def identity(user):
        return (f"{agent_label(user)} · {'approved' if user['approved'] else 'not approved'}\n"
                f"Request reference: USER-{user['id']}\n"
                f"Name: {user['name']}\nUsername: @{user['username'] or '(none)'}\nTelegram ID: {user['telegram_id']}")

    def change_access(self, db, admin, number, approve, internal=False):
        target = self.find_user(db, number, internal=internal)
        newly_approved = approve and not target['approved']
        if target["telegram_id"] in self.admins and not approve:
            raise RuleError("Remove configured administrators from ADMIN_IDS and restart before revoking them")
        if approve:
            self.s.assign_team_number(db, target["id"])
            target = db.execute("SELECT * FROM users WHERE id=?", (target["id"],)).fetchone()
        db.execute("UPDATE users SET approved=?,note_lead=NULL,note_version=NULL WHERE id=?", (int(approve), target["id"]))
        db.execute('INSERT OR IGNORE INTO access_credentials(user_id) VALUES(?)', (target['id'],))
        db.execute("UPDATE access_credentials SET session_key='',expires=0,epoch=epoch+1 WHERE user_id=?", (target['id'],))
        if approve:
            db.execute("UPDATE leads SET notified=0 WHERE owner=? AND status='callback'", (target["id"],))
        if newly_approved:
            self.s.request_rebalance(db, admin['id'])
        suffix = 'Automatic balancing scheduled for untouched leads in the active list.' if newly_approved else 'Existing reservations retained.'
        self.s.send(db, admin["telegram_id"], f"{agent_label(target)}: {'approved' if approve else 'revoked'}. {suffix}")
        self.s.send(db, target["telegram_id"], (SHIFT_HEADING + f"\n\nYour access has been approved.\nYour account: {agent_label(target)}\nSend /login YOUR_PASSWORD before accessing leads. Use /help for commands.") if approve else "Your lead access has been revoked.", HOME if approve else None, bold_first_line=approve)
        group = self.s.setting(db, "group")
        if group:
            self.s.send(db, int(group), f"{'✅' if approve else '🔒'} {agent_label(target)} access {'approved' if approve else 'revoked'}.")

    def button(self, db, user, data):
        if data == "next":
            self.s.card(db, user, self.s.next(db, user))
            return
        if data == "undo":
            self.s.card(db, user, self.s.undo(db, user))
            return
        if data == "back":
            self.history(db, user)
            return
        if data == "callbacks":
            self.callbacks(db, user)
            return
        bits = data.split(":")
        if len(bits) not in {3, 4}:
            raise RuleError("Unknown button. Use /current.")
        action = bits[0]
        try:
            lead_id, version = int(bits[1]), int(bits[2])
        except ValueError:
            raise RuleError("Invalid button. Use /current.")
        lead = self.s.owned(db, user, lead_id, version)
        token = f"{lead_id}:{version}"
        if action == "phone":
            try:
                index = int(bits[3]) if len(bits) == 4 else 0
            except ValueError:
                raise RuleError("Invalid phone selection. Use /current.")
            self.s.phone_contact(db, user, lead, index)
        elif action == "callback":
            self.s.send(db, user["telegram_id"], f"Callback for lead #{lead_id} — choose a timeframe:",
                        keyboard([("1 hour", f"due:{token}:1"), ("2 hours", f"due:{token}:2")],
                                 [("4–8 hours", f"range:{token}"), ("Next day", f"due:{token}:tomorrow")],
                                 [("Cancel / current lead", f"current:{token}")]), guard_user=user["id"])
        elif action == "range":
            self.s.send(db, user["telegram_id"], "Choose the exact callback delay:",
                        keyboard(*[[(f"{h} hours", f"due:{token}:{h}")] for h in range(4, 9)]), guard_user=user["id"])
        elif action == "due" and len(bits) == 4:
            self.s.finish(db, user, lead_id, version, "callback", bits[3])
        elif action == "note":
            db.execute("UPDATE users SET note_lead=?,note_version=? WHERE id=?", (lead_id, version, user["id"]))
            self.s.send(db, user["telegram_id"], f"Send your notes for lead #{lead_id} (up to 1,800 characters), or /cancel.")
        elif action == "current":
            self.s.card(db, user, lead)
        elif action == "answered":
            self.s.card(db, user, self.s.start_call(db, user, lead_id, version))
        elif action == "end":
            if lead["call_started"] is None:
                raise RuleError("There is no running call timer. Use /current.")
            self.s.finish(db, user, lead_id, version, "answered")
        elif action == "transfer":
            self.s.finish(db, user, lead_id, version, "transferred")
        elif action in {"no_answer", "invalid", "dnc"}:
            self.s.finish(db, user, lead_id, version, action)
        else:
            raise RuleError("Unknown button. Use /current.")

    def history(self, db, user):
        # The previous lead is read-only; opening it must not release the current lead.
        lead = db.execute("SELECT l.* FROM leads l JOIN events e ON e.lead_id=l.id WHERE l.owner=? AND l.status!='active' AND e.kind='assigned' GROUP BY l.id ORDER BY MAX(e.id) DESC LIMIT 1", (user["id"],)).fetchone()
        if not lead:
            raise RuleError("No previous lead yet")
        events = db.execute("SELECT * FROM events WHERE lead_id=? ORDER BY id DESC LIMIT 4", (lead["id"],)).fetchall()
        text = f"PREVIOUS LEAD · read-only\n{self.s.describe(lead)}Status: {lead['status']}\n\n"
        for e in reversed(events):
            text += f"{self.s.stamp(e['created'])}: {e['kind']}\n{e['detail']}\n"
        text += f"\nFull notes and history: /lead {lead['id']}"
        self.s.send(db, user["telegram_id"], text, HOME, guard_user=user["id"])

    def lead_details(self, db, user, arg):
        try:
            parts = arg.split()
            if len(parts) not in {1, 2}:
                raise ValueError()
            lead_id = int(parts[0].lstrip("#"))
            page = int(parts[1]) if len(parts) == 2 else 1
            if lead_id < 1 or page < 1:
                raise ValueError()
        except ValueError:
            raise RuleError("Use /lead 123 or /lead 123 2 for the next page.")
        admin = user["telegram_id"] in self.admins
        if not admin:
            self.s.require(db, user["id"])
        lead = db.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
        if not lead or (not admin and lead["owner"] != user["id"]):
            raise RuleError("Lead not found or not accessible to you.")
        rows = db.execute("SELECT * FROM events WHERE lead_id=? ORDER BY id DESC LIMIT 5 OFFSET ?", (lead_id, (page - 1) * 5)).fetchall()
        text = f"PRIVATE LEAD RECORD · page {page}\n{self.s.describe(lead)}Status: {lead['status']}\n"
        if lead["owner"]:
            text += f"Owner: {self.s.team_label(db, lead['owner'])}\n"
        if lead["call_started"] is not None:
            text += f"Manual timer started: {self.s.stamp(lead['call_started'])}\n"
        for event in rows:
            text += f"\n{self.s.stamp(event['created'])} · {event['kind']} · Event #{event['id']}\n{event['detail']}\n"
        if len(rows) == 5:
            text += f"\nOlder entries: /lead {lead_id} {page + 1}"
        if not rows:
            text += "\nNo events on this page."
        self.s.send(db, user["telegram_id"], text, guard_user=user["id"])

    def callbacks(self, db, user):
        active_list_id = self.s.active_list(db)['id']
        rows = db.execute("SELECT * FROM leads WHERE owner=? AND list_id=? AND status='callback' ORDER BY due LIMIT 15", (user["id"], active_list_id)).fetchall()
        total = db.execute("SELECT COUNT(*) FROM leads WHERE owner=? AND list_id=? AND status='callback'", (user["id"], active_list_id)).fetchone()[0]
        self.s.send(db, user["telegram_id"], f"Your callbacks: {total}\n" + ("\n".join(
            f"#{r['id']} · {self.s.display_name(r)[:80]} · {self.s.stamp(r['due'])}" for r in rows) or "None scheduled.")
            + "\nShowing the next 15 from the active list. Due callbacks take priority when you request your next lead. Callbacks from other lists are paused.", HOME, guard_user=user["id"])

    def outbox_rows(self):
        with self.s.read() as db:
            group = self.s.setting(db, "group")
            now = time.time()
            if float(self.s.setting(db, 'telegram_send_pause_until', '0')) > now:
                return [], group
            contact_pause = float(self.s.setting(db, 'telegram_contact_pause_until', '0'))
            paused = self.s.setting(db, "bot_paused", "0") == "1"
            rows = db.execute('''SELECT o.* FROM outbox o
                WHERE o.sent IS NULL AND o.dead=0 AND o.next_try<=?
                AND (?=0 OR o.chat_id>0)
                AND (o.delivery_method!='sendContact' OR ?<=?)
                AND NOT EXISTS (SELECT 1 FROM outbox earlier
                    WHERE earlier.chat_id=o.chat_id AND earlier.delivery_method=o.delivery_method
                    AND earlier.id<o.id AND earlier.sent IS NULL AND earlier.dead=0 AND earlier.membership_hold=0)
                ORDER BY (o.chat_id < 0),(o.delivery_method='sendContact'),o.id LIMIT 100''',
                              (now, int(paused), contact_pause, now)).fetchall()
        return rows, group

    def deliver(self, row, group):
        cid = row["chat_id"]
        # Stay below Telegram's per-chat/group limits. Server 429 responses also retry.
        spacing = 3.1 if cid < 0 else 1.1
        if time.monotonic() - self.last_send.get(cid, -100) < spacing:
            return
        payload = json.loads(row['payload'])
        method = payload.pop('_method', 'sendMessage')
        with self.s.read() as db:
            now = time.time()
            if float(self.s.setting(db, 'telegram_send_pause_until', '0')) > now:
                return
            current = db.execute("SELECT dead,sent FROM outbox WHERE id=?", (row['id'],)).fetchone()
            if not current or current['dead'] or current['sent'] is not None:
                return
            if self.s.setting(db, "bot_paused", "0") == "1" and (row['guard_user'] or cid < 0):
                return
            if method == 'sendContact' and float(self.s.setting(db, 'telegram_contact_pause_until', '0')) > now:
                return
        stage = 'getChatMember'
        try:
            if row["guard_user"]:
                with self.s.read() as db:
                    user = db.execute("SELECT * FROM users WHERE id=?", (row["guard_user"],)).fetchone()
                    lead = db.execute("SELECT * FROM leads WHERE id=?", (row["guard_lead"],)).fetchone() if row["guard_lead"] else None
                with self.s.read() as db:
                    permitted = self.access.unlocked(db, user)
                stale = not user or not user["approved"] or not permitted
                if row["guard_lead"]:
                    stale = stale or not lead or lead["owner"] != row["guard_user"] or lead["version"] != row["guard_version"]
                    with self.s.read() as db:
                        stale = stale or (lead['status'] != 'active' and lead['list_id'] != self.s.active_list(db)['id'])
                if stale:
                    with self.s.tx() as db:
                        db.execute("UPDATE outbox SET dead=2 WHERE id=?", (row["id"],))
                    return
                if not self.membership(group, user["telegram_id"]):
                    # Keep private reminders pending in case a member rejoins.
                    with self.s.tx() as db:
                        db.execute("UPDATE outbox SET membership_hold=1,next_try=? WHERE id=?", (time.time() + 30, row["id"]))
                    return
            if method not in {"sendMessage", "sendContact"}:
                raise ApiError(400)
            # Membership checks can take seconds. Re-check the access controls
            # after that network call so a pause/revoke during it takes effect.
            with self.s.read() as db:
                current = db.execute('SELECT dead,sent FROM outbox WHERE id=?', (row['id'],)).fetchone()
                if not current or current['dead'] or current['sent'] is not None:
                    return
                if self.s.setting(db, 'bot_paused', '0') == '1' and (row['guard_user'] or cid < 0):
                    return
                if row['guard_user']:
                    current_user = db.execute('SELECT * FROM users WHERE id=?', (row['guard_user'],)).fetchone()
                    if not self.access.unlocked(db, current_user):
                        return
                    if row['guard_lead']:
                        current_lead = db.execute('SELECT owner,version,status,list_id FROM leads WHERE id=?', (row['guard_lead'],)).fetchone()
                        if not current_lead or current_lead['owner'] != row['guard_user'] or current_lead['version'] != row['guard_version']:
                            return
                        if current_lead['status'] != 'active' and current_lead['list_id'] != self.s.active_list(db)['id']:
                            return
            stage = method
            self.api.call(method, chat_id=cid, **payload)
            self.last_send[cid] = time.monotonic()
            with self.s.tx() as db:
                db.execute("UPDATE outbox SET membership_hold=0,sent=? WHERE id=?", (time.time(), row["id"]))
        except ApiError as e:
            permanent = e.code in {400, 403}
            delay = max(e.retry_after, min(3600, 2 ** min(row["attempts"] + 1, 11)))
            with self.s.tx() as db:
                if e.code == 429:
                    pause_key = 'telegram_contact_pause_until' if stage == 'sendContact' else 'telegram_send_pause_until'
                    self.s.put(db, pause_key, max(float(self.s.setting(db, pause_key, '0')), time.time() + max(1, e.retry_after)))
                db.execute("UPDATE outbox SET membership_hold=0,attempts=attempts+1,next_try=?,dead=? WHERE id=?",
                           (time.time() + delay, int(permanent), row["id"]))
            LOG.warning("Notification %s delayed; method %s; Telegram code %s; retry_after %ss; %s", row["id"], stage, e.code, e.retry_after, e.reason)
            if e.code == 429 and stage != 'sendContact':
                with self.delivery_pause_lock:
                    self.delivery_pause_until = max(self.delivery_pause_until, time.monotonic() + max(1, e.retry_after))

    def flush(self):
        """Synchronous drain for maintenance/tests; production uses delivery_loop."""
        rows, group = self.outbox_rows()
        for row in rows:
            self.deliver(row, group)

    def delivery_loop(self, stop):
        """One in-flight message per chat; stalled chats cannot block polling.

        Only this coordinator schedules deliveries. Each worker opens its own
        SQLite connections; no network operation holds a database transaction.
        """
        pending = {}
        next_start = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.delivery_workers, thread_name_prefix="lead-delivery") as pool:
            while not stop.is_set():
                self.delivery_wakeup.clear()
                for cid, future in list(pending.items()):
                    if future.done():
                        try:
                            future.result()
                        except Exception as e:
                            LOG.error("Message delivery failed (%s); retained for retry", type(e).__name__)
                        del pending[cid]
                try:
                    rows, group = self.outbox_rows()
                    for row in rows:
                        if len(pending) >= self.delivery_workers:
                            break
                        with self.delivery_pause_lock:
                            paused = time.monotonic() < self.delivery_pause_until
                        if paused or time.monotonic() < next_start:
                            break
                        cid = row["chat_id"]
                        if cid in pending:
                            continue
                        spacing = 3.1 if cid < 0 else 1.1
                        if time.monotonic() - self.last_send.get(cid, -100) < spacing:
                            continue
                        pending[cid] = pool.submit(self.deliver, row, group)
                        next_start = time.monotonic() + 0.05
                except sqlite3.Error:
                    LOG.error("Delivery database unavailable; messages retained for retry")
                self.delivery_wakeup.wait(0.05)

    def receive_updates(self, updates):
        """Persist the whole batch before advancing Telegram's receive offset.

        The receive offset must never depend on out-of-order worker completion.
        A crash after receipt leaves the requests in SQLite for the next start.
        """
        if not updates:
            return
        updates = [self.access.prepare(update) for update in updates]
        with self.s.tx() as db:
            for update in updates:
                query = update.get('callback_query')
                msg = (query or {}).get('message') or update.get('message') or {}
                actor = (query or {}).get('from') or msg.get('from') or {}
                key = str(actor['id']) if 'id' in actor else f"update:{update['update_id']}"
                db.execute('''INSERT OR IGNORE INTO inbox(id,actor,payload,created)
                    SELECT ?,?,?,? WHERE NOT EXISTS(SELECT 1 FROM updates WHERE id=?)''',
                           (update['update_id'], key, json.dumps(update), time.time(), update['update_id']))
            old = int(self.s.setting(db, 'receive_offset', self.s.setting(db, 'offset', '0')))
            self.s.put(db, 'receive_offset', max(old, max(u['update_id'] for u in updates) + 1))
        self.request_wakeup.set()
        for update in updates:
            query = update.get('callback_query')
            if query:
                try:
                    self.ack_queue.put_nowait(query['id'])
                except queue.Full:
                    LOG.warning('Button acknowledgement queue full; action saved')

    def acknowledge_loop(self, stop):
        while not stop.is_set():
            try:
                callback_id = self.ack_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self.api.call('answerCallbackQuery', callback_query_id=callback_id)
            except ApiError:
                pass  # An expired spinner must not delay a saved caller action.
            finally:
                self.ack_queue.task_done()

    def supervise(self, stop, service):
        while not stop.is_set():
            try:
                service(stop)
            except Exception as error:
                # Log source locations, never exception text that may contain tokens.
                trace, frames = error.__traceback__, []
                while trace:
                    frames.append(f'{Path(trace.tb_frame.f_code.co_filename).name}:{trace.tb_lineno}')
                    trace = trace.tb_next
                LOG.error('%s interrupted (%s at %s); restarting with saved queues',
                          service.__name__, type(error).__name__, ' > '.join(frames[-4:]))
            if not stop.is_set():
                stop.wait(1)

    def handle_request(self, row):
        try:
            self.process(json.loads(row['payload']))
            with self.s.tx() as db:
                if db.execute('SELECT 1 FROM updates WHERE id=?', (row['id'],)).fetchone():
                    db.execute('DELETE FROM inbox WHERE id=?', (row['id'],))
            self.delivery_wakeup.set()
        except Exception as e:
            retry_after = e.retry_after if isinstance(e, ApiError) else 0
            delay = max(retry_after, min(30, 2 ** min(row['attempts'] + 1, 5)))
            with self.s.tx() as db:
                db.execute('UPDATE inbox SET attempts=attempts+1,next_try=? WHERE id=?',
                           (time.time() + delay, row['id']))
            reason = f'Telegram code {e.code}; {e.reason}' if isinstance(e, ApiError) else type(e).__name__
            LOG.warning('Request %s delayed (%s); saved for retry', row['id'], reason)
        finally:
            self.request_wakeup.set()

    def request_loop(self, stop):
        """Callers progress independently; one request per actor at a time."""
        pending = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.caller_workers, thread_name_prefix='lead-caller') as pool:
            while not stop.is_set():
                self.request_wakeup.clear()
                for actor, future in list(pending.items()):
                    if future.done():
                        try:
                            future.result()
                        except Exception as e:
                            LOG.error('Request worker failed (%s); inbox retained', type(e).__name__)
                        del pending[actor]
                try:
                    with self.s.read() as db:
                        rows = db.execute('''SELECT i.* FROM inbox i WHERE next_try<=?
                            AND NOT EXISTS(SELECT 1 FROM inbox earlier WHERE earlier.actor=i.actor AND earlier.id<i.id)
                            ORDER BY CASE WHEN actor IN (SELECT CAST(telegram_id AS TEXT) FROM users
                                WHERE telegram_id IN (''' + ','.join('?' for _ in self.admins) + '''))
                                THEN 0 ELSE 1 END, id LIMIT 100''', (time.time(), *sorted(self.admins))).fetchall()
                    for row in rows:
                        if len(pending) >= self.caller_workers:
                            break
                        if row['actor'] not in pending:
                            pending[row['actor']] = pool.submit(self.handle_request, dict(row))
                except sqlite3.Error:
                    LOG.error('Request database unavailable; inbox retained for retry')
                self.request_wakeup.wait(0.05)

    def startup_check(self, method):
        attempts = 0
        while True:
            try:
                return self.api.call(method)
            except ApiError as error:
                if error.code not in {0, 429} and not 500 <= error.code <= 599:
                    raise SystemExit(f"Telegram startup check {method} failed (code {error.code}). Check your bot token and access settings; no updates consumed.") from None
                attempts += 1
                delay = max(error.retry_after, min(30, 2 ** min(attempts, 5)))
                LOG.warning('Startup %s unavailable (code %s; %s); retrying in %ss. Ctrl+C stops the bot.',
                            method, error.code, error.reason, delay)
                time.sleep(delay)

    def run(self):
        try:
            info = self.startup_check("getWebhookInfo")
            if info.get("url"):
                raise SystemExit("This token has a webhook configured. Use a fresh bot or deliberately remove the existing webhook before polling.")
            identity = self.startup_check("getMe")
        except KeyboardInterrupt:
            LOG.info("Stopped during startup")
            return
        expected = os.getenv("BOT_USERNAME", "").strip().lstrip("@")
        if expected and identity.get("username", "").lower() != expected.lower():
            raise SystemExit("Configured token belongs to a different bot. Check BOT_TOKEN and BOT_USERNAME; no updates consumed.")
        LOG.info("%s started. %s", BOT_VERSION, "Setup mode: privately send /id." if not self.admins else "Waiting for updates.")
        LOG.info('Connected bot: @%s; caller workers: %s; delivery workers: %s', identity.get('username', 'unknown'), self.caller_workers, self.delivery_workers)
        stop = threading.Event()
        sender = threading.Thread(target=self.supervise, args=(stop, self.delivery_loop), name="lead-delivery-coordinator")
        callers = threading.Thread(target=self.supervise, args=(stop, self.request_loop), name="lead-caller-coordinator")
        balancer = threading.Thread(target=self.supervise, args=(stop, self.auto_rebalance.loop), name='lead-auto-balance')
        acknowledgers = [threading.Thread(target=self.supervise, args=(stop, self.acknowledge_loop), name=f'lead-button-ack-{i}') for i in range(2)]
        sender.start()
        callers.start()
        balancer.start()
        for thread in acknowledgers:
            thread.start()
        try:
            self.poll_updates()
        finally:
            stop.set()
            self.delivery_wakeup.set()
            self.request_wakeup.set()
            callers.join()
            balancer.join()
            sender.join()
            for thread in acknowledgers:
                thread.join()

    def poll_updates(self):
        # Ctrl+C must also work while sleeping inside an error handler.
        try:
            self._poll_updates()
        except KeyboardInterrupt:
            LOG.info("Stopped")

    def receive_batch(self, offset):
        """Fall back after a long-poll timeout without skipping any update IDs."""
        with self.s.read() as db:
            immediate = float(self.s.setting(db, 'receive_short_until', '0')) > time.time()
        payload = dict(offset=offset, limit=50, allowed_updates=["message", "callback_query"])
        try:
            return self.api.call('getUpdates', timeout=0 if immediate else 2, **payload), immediate
        except ApiError as error:
            if immediate or error.code != 0 or error.reason != 'getUpdates/TimeoutError':
                raise
            with self.s.tx() as db:
                self.s.put(db, 'receive_short_until', time.time() + 300)
            LOG.warning('Receive wait timed out; using paced immediate checks for five minutes, then retrying waiting mode')
            return self.api.call('getUpdates', timeout=0, **payload), True

    def _poll_updates(self):
        while True:
            try:
                with self.s.tx() as db:
                    eligible = [r['id'] for r in db.execute("SELECT * FROM users WHERE approved=1") if self.access.unlocked(db, r)]
                    self.s.due_callbacks(db, eligible_users=eligible)
                    offset = int(self.s.setting(db, "receive_offset", self.s.setting(db, "offset", "0")))
                self.delivery_wakeup.set()
                updates, immediate = self.receive_batch(offset)
                self.receive_updates(updates)
                if immediate:
                    time.sleep(1)  # Bound request rate even when batches are full.
            except ApiError as e:
                if e.code == 409:
                    LOG.error('Polling conflict: another process or webhook is using this bot token. Stop the duplicate instance. Saved lead progress is retained.')
                    return
                LOG.warning("Telegram unavailable (code %s; %s); retrying", e.code, e.reason)
                time.sleep(max(3, e.retry_after))
            except sqlite3.Error:
                LOG.error("Database error; update retained for retry. Check disk space and file permissions.")
                time.sleep(5)
            except Exception as error:
                trace = error.__traceback__
                while trace and trace.tb_next:
                    trace = trace.tb_next
                location = f'{Path(trace.tb_frame.f_code.co_filename).name}:{trace.tb_lineno}' if trace else 'unknown'
                LOG.error('Polling interrupted (%s at %s); retaining updates and retrying', type(error).__name__, location)
                time.sleep(3)
            except KeyboardInterrupt:
                LOG.info("Stopped")
                return


def move_group(store, api, admins, destination):
    """Offline switch: verify destination and archive undelivered old-group logs."""
    if destination >= 0:
        raise RuleError("Use the actual negative Telegram group ID")
    info = api.call("getChat", chat_id=destination)
    if info.get("type") not in {"group", "supergroup"}:
        raise RuleError("Destination must be a Telegram group or supergroup")
    me = api.call("getMe")
    bot_member = api.call("getChatMember", chat_id=destination, user_id=me["id"])
    if bot_member["status"] != "administrator":
        raise RuleError("Make the bot an admin of the real group before switching")
    allowed = False
    for uid in sorted(admins):
        status = api.call("getChatMember", chat_id=destination, user_id=uid)["status"]
        if status in {"creator", "administrator"}:
            allowed = True
            break
    if not allowed:
        raise RuleError("At least one configured bot admin must also be an admin of the destination group")
    with store.tx() as db:
        old = store.setting(db, "group")
        archived = 0
        if old != str(destination):
            if old:
                archived = db.execute("UPDATE outbox SET dead=2 WHERE chat_id=? AND sent IS NULL AND dead!=2", (int(old),)).rowcount
            store.put(db, "group", destination)
    return info.get("title", "Group"), archived


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", action="version", version=BOT_VERSION)
    parser.add_argument("--backup", metavar="PATH", help="Consistent SQLite backup; works while bot is running")
    parser.add_argument("--set-group", type=int, help="Offline repair after checking destination; stop the bot first")
    parser.add_argument("--env-file", help="Use this configuration file; its values override terminal environment values")
    args = parser.parse_args()
    if args.env_file and not Path(args.env_file).is_file():
        raise SystemExit("The requested configuration file does not exist. No bot started.")
    load_env(args.env_file or ".env", override=args.env_file is not None)
    path = Path(os.getenv("DATABASE_PATH", "data/leads.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if args.backup:
        dest = Path(args.backup)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() or dest.resolve() == path.resolve():
            raise SystemExit("Use a new backup filename; existing files are not overwritten.")
        from contextlib import closing
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as source:
            with closing(sqlite3.connect(dest)) as target:
                source.backup(target)
        print("Backup saved.")
        return
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token or ":" not in token:
        raise SystemExit("Set BOT_TOKEN in your configuration file. Create your bot using Telegram's @BotFather.")
    try:
        admins = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
    except ValueError:
        raise SystemExit("ADMIN_IDS must be comma-separated numeric Telegram user IDs")
    log_directory = Path('logs')
    log_directory.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), RotatingFileHandler(log_directory / 'leadbot.log', maxBytes=2_000_000, backupCount=3, encoding='utf-8')])
    with InstanceLock(path):
        store = Store(path, os.getenv("TEAM_TIMEZONE", "Europe/London"))
        if args.set_group is not None:
            try:
                title, archived = move_group(store, Telegram(token), admins, args.set_group)
            except (RuleError, ApiError) as e:
                raise SystemExit(str(e)) from None
            print(f"Main group: {title} ({args.set_group}). Archived {archived} undelivered old-group notifications; records and ownership retained.")
            return
        Bot(store, Telegram(token), admins, os.getenv("DEFAULT_COUNTRY_CODE", "1")).run()


if __name__ == "__main__":
    main()
