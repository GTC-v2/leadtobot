"""Telegram lead bot: long polling, durable updates and notification outbox."""
import argparse
import json
import logging
import os
from pathlib import Path
import sqlite3
import time
import urllib.error
import urllib.request

from store import Store, RuleError, HOME, keyboard, team, parse_csv

LOG = logging.getLogger("leadbot")
BOT_VERSION = "Telegram Lead Desk 1.7.0-senior-transfer"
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


def load_env(path=".env"):
    if Path(path).exists():
        for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


class ApiError(Exception):
    def __init__(self, code=0, retry_after=0):
        self.code, self.retry_after = code, retry_after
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
            with urllib.request.urlopen(req, timeout=40) as response:
                result = json.load(response)
        except urllib.error.HTTPError as e:
            try:
                result = json.loads(e.read())
            except (ValueError, OSError):
                raise ApiError(e.code) from None
        except (OSError, ValueError):
            raise ApiError() from None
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
/back — view previous lead, without changing it
/undo — reopen your latest outcome when no lead is active
/callbacks — your scheduled callbacks
/queue — return to your lead menu
/cancel — cancel note entry
/id — your Telegram ID
/lead NUMBER [page] — your lead details and full notes

Tap Answered when the person answers: this starts a manual timer. Tap End call when finished, or Transfer to senior at handoff to save the time before transfer. Transfer to senior records the outcome; it does not transfer the telephone call itself. End & callback / End & do not contact are also available. The timer measures your taps, not telephone-provider events. No answer and Invalid number can be recorded without a timer. Finish the current lead before moving on.

Group activity is a short status with your agent name, team ID and lead number. Notes are shared in full with the main group. Full contact details stay private. /lead shows your own records; configured admins can inspect any lead. You can add notes during or after a call.

Callback choices: 1 hour, 2 hours, 4–8 hours (choose exact hour), or next day at the same local time. All displayed times use the configured team timezone.

Get next lead uses only your personal queue. Due callbacks take priority after you finish your current lead. Ask your admin for a distribution if your queue is empty.
"""

ADMIN_HELP = """
Admin commands (private chat):
/users [page] — identity directory and approval state
/approve USER-123 — approve a pending request; assign a random TEAM-070–TEAM-120 ID
/revoke TEAM-070 — remove access; leads stay reserved
/who TEAM-070 — identify one member
/lead NUMBER [page] — view any lead and its full notes privately
/stats — lead and notification counts
/import — show CSV instructions, then upload the file
/distribute [TEAM-IDs] — split all unassigned leads evenly
/queues [page] — see each member's reserved lead counts
/retrylogs — retry failed main-group notifications

In the intended main group: /bindgroup@YourBotUsername
Add the bot as a group admin so it can verify membership.
Approve callers before distributing. /distribute excludes configured bot admins, main-group admins/owners and all bot accounts. Only approved human group members receive leads. To choose callers, use /distribute TEAM-071 TEAM-072; the same exclusions apply. New imports wait for this command. Existing allocations are never moved.
"""


class Bot:
    def __init__(self, store, api, admins, country="1"):
        self.s, self.api, self.admins, self.country = store, api, set(admins), country
        self.last_send = {}

    def membership(self, group, uid):
        if not group:
            return False
        result = self.api.call("getChatMember", chat_id=int(group), user_id=uid)
        return (result["status"] in {"creator", "administrator", "member"}
                or result["status"] == "restricted" and result.get("is_member", False))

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
        msg = update.get("message")
        query = update.get("callback_query")
        if query:
            msg = query.get("message")
            try:
                self.api.call("answerCallbackQuery", callback_query_id=query["id"])
            except ApiError:
                pass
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
            known = db.execute("SELECT approved FROM users WHERE telegram_id=?", (uid,)).fetchone()
        # Network checks precede the transaction; failures leave the update unacknowledged.
        member = False
        admin_action = is_admin and command in {"/users", "/who", "/lead", "/approve", "/revoke", "/stats", "/import", "/distribute", "/queues", "/retrylogs", "/help", "/start", "/id"}
        if private and group and (known and known["approved"] or is_admin) and not admin_action:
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
        if private and is_admin and command == "/distribute":
            try:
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
                        raise RuleError(f"{team(candidate['team_number'])} is excluded: {reason}. No distribution made. Select only approved non-admin callers.")
                    else:
                        skipped.append((candidate["id"], reason))
                if not eligible:
                    raise RuleError("No eligible callers. Approve at least one non-admin human member of the main group, then run /distribute. Leads remain unassigned.")
                distribution = (group, eligible, skipped)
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
            db.execute("SAVEPOINT action")
            try:
                self.route(db, actor, chat, msg, query, command, arg, member, bind_ok, csv_result, csv_error, distribution, distribution_error)
            except RuleError as e:
                db.execute("ROLLBACK TO action")
                self.s.send(db, chat["id"], str(e))
            db.execute("RELEASE action")
            db.execute("INSERT INTO updates VALUES(?,?)", (update["update_id"], time.time()))
            self.s.put(db, "offset", update["update_id"] + 1)

    def mark_ignored(self, update_id):
        with self.s.tx() as db:
            db.execute("INSERT OR IGNORE INTO updates VALUES(?,?)", (update_id, time.time()))
            self.s.put(db, "offset", update_id + 1)

    def route(self, db, actor, chat, msg, query, command, arg, member, bind_ok, csv_result, csv_error, distribution=None, distribution_error=None):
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
            heading = SHIFT_HEADING + "\n\n" if user["approved"] and not admin else ""
            self.s.send(db, cid, heading + f"Welcome to corp hitters.\nYour ID: {team(user['team_number'])}\n{state}.\n"
                        "You must also be a member of the main group to access leads.\nUse /help for commands."
                        + (ADMIN_HELP if admin else ""), HOME if user["approved"] else None, bold_first_line=bool(heading))
            return
        if admin and query and query.get("data", "").split(":")[0] in {"approve", "revoke"}:
            verb, number = query["data"].split(":", 1)
            self.change_access(db, user, number, verb == "approve", internal=True)
            return
        if admin and command in {"/approve", "/revoke"}:
            self.change_access(db, user, arg, command == "/approve")
            return
        if admin and command == "/who":
            target = self.find_user(db, arg)
            self.s.send(db, cid, self.identity(target))
            return
        if admin and command == "/lead":
            self.lead_details(db, user, arg)
            return
        if admin and command == "/distribute":
            if distribution_error:
                raise RuleError(distribution_error)
            if not distribution or distribution[0] != self.s.setting(db, "group"):
                raise RuleError("Main group changed. Run /distribute again.")
            allocations = self.s.distribute(db, distribution[1])
            total = sum(count for _, count in allocations)
            text = f"Distribution complete: {total:,} leads across {len(allocations)} callers.\n"
            text += "\n".join(f"{team(u['team_number'])}: +{count:,} · ready {self.s.queue_counts(db, u['id'])['ready']:,}" for u, count in allocations)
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
            unassigned = db.execute("SELECT COUNT(*) FROM leads WHERE status='available' AND owner IS NULL").fetchone()[0]
            rows = db.execute("SELECT * FROM users ORDER BY id LIMIT 8 OFFSET ?", ((page - 1) * 8,)).fetchall()
            text = f"Personal queues · page {page}\nUnassigned: {unassigned:,}\n"
            for recipient in rows:
                c = self.s.queue_counts(db, recipient["id"])
                text += (f"\n{team(recipient['team_number'])} · {recipient['name']} · {'approved' if recipient['approved'] else 'not approved'}\n"
                         f"Ready: {c['ready']:,} · Active: {c['active']} · Callbacks: {c['callbacks']:,} · Total owned: {c['total']:,}\n")
            text += f"\nTotal owned includes completed leads. Next page: /queues {page + 1}"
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
            failed = db.execute("SELECT COUNT(*) FROM outbox WHERE sent IS NULL AND dead=1").fetchone()[0]
            self.s.send(db, cid, "Lead totals\n" + "\n".join(f"{r['status']}: {r['n']}" for r in counts)
                        + f"\nQueued notifications: {pending}\nFailed notifications: {failed}")
            return
        if admin and command == "/retrylogs":
            group = self.s.setting(db, "group")
            count = db.execute("UPDATE outbox SET dead=0,next_try=0,attempts=0 WHERE chat_id=? AND dead=1 AND sent IS NULL", (group,)).rowcount
            self.s.send(db, cid, f"Requeued {count} failed group notifications.")
            return
        if admin and command == "/import":
            self.s.send(db, cid, "Send the normalized CSV UTF-8 file here. Standard columns:\n"
                        "business_name,first_name,last_name,email,phone,address\n"
                        "Only phone is required. Business and personal leads can share one file. Blank emails stay blank.\n"
                        "Use the US-only converter before importing. Multiple phones use | or ;.\n"
                        "Maximum 5 MB / 20,000 rows. Invalid rows and any row sharing an existing phone are skipped; a summary is returned.\n"
                        "After importing and approving callers, use /distribute to reserve leads evenly. Until then new leads remain unassigned.")
            return
        if msg.get("document") and not query:
            if not admin:
                raise RuleError("Only configured admins may import lead files")
            if csv_error:
                raise RuleError(csv_error)
            rows, errors = csv_result
            added, duplicates = self.s.import_rows(db, rows)
            self.s.send(db, cid, f"Import complete\nAdded: {added}\nDuplicate rows skipped: {len(duplicates)}\nInvalid rows: {len(errors)}\n"
                        + (f"Duplicate row numbers (first 30): {duplicates[:30]}\n" if duplicates else "")
                        + "\n".join(errors[:12])
                        + "\nNew leads are unassigned. Approve all callers, then use /distribute (or /distribute TEAM-071 TEAM-072 to choose callers).")
            group = self.s.setting(db, "group")
            if group:
                self.s.send(db, int(group), f"📥 {team(user['team_number'])} imported {added} leads.")
            return
        self.s.require(db, user["id"])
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
        value = str(value).upper()
        if value.startswith("USER-"):
            internal = True
            value = value.removeprefix("USER-")
        try:
            number = int(value.upper().removeprefix("TEAM-"))
        except (ValueError, AttributeError):
            raise RuleError("Specify a team ID such as TEAM-070 or a pending request such as USER-123")
        column = "id" if internal else "team_number"
        user = db.execute(f"SELECT * FROM users WHERE {column}=?", (number,)).fetchone()
        if not user:
            raise RuleError("Member not found. They must press Start in the bot first.")
        return user

    @staticmethod
    def identity(user):
        return (f"{team(user['team_number'])} · {'approved' if user['approved'] else 'not approved'}\n"
                f"Request reference: USER-{user['id']}\n"
                f"Name: {user['name']}\nUsername: @{user['username'] or '(none)'}\nTelegram ID: {user['telegram_id']}")

    def change_access(self, db, admin, number, approve, internal=False):
        target = self.find_user(db, number, internal=internal)
        if target["telegram_id"] in self.admins and not approve:
            raise RuleError("Remove configured administrators from ADMIN_IDS and restart before revoking them")
        if approve:
            self.s.assign_team_number(db, target["id"])
            target = db.execute("SELECT * FROM users WHERE id=?", (target["id"],)).fetchone()
        db.execute("UPDATE users SET approved=?,note_lead=NULL,note_version=NULL WHERE id=?", (int(approve), target["id"]))
        if approve:
            db.execute("UPDATE leads SET notified=0 WHERE owner=? AND status='callback'", (target["id"],))
        self.s.send(db, admin["telegram_id"], f"{team(target['team_number'])}: {'approved' if approve else 'revoked'}. Leads remain reserved.")
        self.s.send(db, target["telegram_id"], (SHIFT_HEADING + f"\n\nYour access has been approved.\nYour ID: {team(target['team_number'])}\nUse /next to begin or /help for commands.") if approve else "Your lead access has been revoked.", HOME if approve else None, bold_first_line=approve)
        group = self.s.setting(db, "group")
        if group:
            self.s.send(db, int(group), f"{'✅' if approve else '🔒'} {team(target['team_number'])} access {'approved' if approve else 'revoked'}.")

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
        if action == "callback":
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
        self.s.send(db, user["telegram_id"], text, guard_user=None if admin else user["id"])

    def callbacks(self, db, user):
        rows = db.execute("SELECT * FROM leads WHERE owner=? AND status='callback' ORDER BY due LIMIT 15", (user["id"],)).fetchall()
        total = db.execute("SELECT COUNT(*) FROM leads WHERE owner=? AND status='callback'", (user["id"],)).fetchone()[0]
        self.s.send(db, user["telegram_id"], f"Your callbacks: {total}\n" + ("\n".join(
            f"#{r['id']} · {self.s.display_name(r)[:80]} · {self.s.stamp(r['due'])}" for r in rows) or "None scheduled.")
            + "\nShowing the next 15. Due callbacks take priority when you request your next lead.", HOME, guard_user=user["id"])

    def flush(self):
        with self.s.read() as db:
            rows = db.execute("SELECT o.* FROM outbox o WHERE o.sent IS NULL AND o.dead=0 AND o.next_try<=? AND NOT EXISTS (SELECT 1 FROM outbox earlier WHERE earlier.chat_id=o.chat_id AND earlier.id<o.id AND earlier.sent IS NULL AND earlier.dead=0) ORDER BY o.id LIMIT 100", (time.time(),)).fetchall()
            group = self.s.setting(db, "group")
        for row in rows:
            cid = row["chat_id"]
            # Stay below Telegram's per-chat/group limits. Server 429 responses also retry.
            spacing = 3.1 if cid < 0 else 1.1
            if time.monotonic() - self.last_send.get(cid, -100) < spacing:
                continue
            try:
                if row["guard_user"]:
                    with self.s.read() as db:
                        user = db.execute("SELECT * FROM users WHERE id=?", (row["guard_user"],)).fetchone()
                        lead = db.execute("SELECT * FROM leads WHERE id=?", (row["guard_lead"],)).fetchone() if row["guard_lead"] else None
                    stale = not user or not user["approved"]
                    if row["guard_lead"]:
                        stale = stale or not lead or lead["owner"] != row["guard_user"] or lead["version"] != row["guard_version"]
                    if stale:
                        with self.s.tx() as db:
                            db.execute("UPDATE outbox SET dead=2 WHERE id=?", (row["id"],))
                        continue
                    if not self.membership(group, user["telegram_id"]):
                        # Keep private reminders pending in case a member rejoins.
                        with self.s.tx() as db:
                            db.execute("UPDATE outbox SET next_try=? WHERE id=?", (time.time() + 300, row["id"]))
                        continue
                self.api.call("sendMessage", chat_id=cid, **json.loads(row["payload"]))
                self.last_send[cid] = time.monotonic()
                with self.s.tx() as db:
                    db.execute("UPDATE outbox SET sent=? WHERE id=?", (time.time(), row["id"]))
            except ApiError as e:
                permanent = e.code in {400, 403}
                delay = max(e.retry_after, min(3600, 2 ** min(row["attempts"] + 1, 11)))
                with self.s.tx() as db:
                    db.execute("UPDATE outbox SET attempts=attempts+1,next_try=?,dead=? WHERE id=?",
                               (time.time() + delay, int(permanent), row["id"]))
                LOG.warning("Notification %s delayed; Telegram code %s", row["id"], e.code)
                if e.code == 429:
                    break

    def run(self):
        info = self.api.call("getWebhookInfo")
        if info.get("url"):
            raise SystemExit("This token has a webhook configured. Use a fresh bot or deliberately remove the existing webhook before polling.")
        self.api.call("getMe")
        LOG.info("%s started. %s", BOT_VERSION, "Setup mode: privately send /id." if not self.admins else "Waiting for updates.")
        while True:
            try:
                with self.s.tx() as db:
                    self.s.due_callbacks(db)
                    offset = int(self.s.setting(db, "offset", "0"))
                self.flush()
                updates = self.api.call("getUpdates", offset=offset, timeout=2, limit=50,
                                        allowed_updates=["message", "callback_query"])
                for update in updates:
                    self.process(update)
                    self.flush()
            except ApiError as e:
                LOG.warning("Telegram unavailable (code %s); retrying", e.code)
                time.sleep(min(30, max(3, e.retry_after)))
            except sqlite3.Error:
                LOG.error("Database error; update retained for retry. Check disk space and file permissions.")
                time.sleep(5)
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
    load_env()
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", action="version", version=BOT_VERSION)
    parser.add_argument("--backup", metavar="PATH", help="Consistent SQLite backup; works while bot is running")
    parser.add_argument("--set-group", type=int, help="Offline repair after checking destination; stop the bot first")
    args = parser.parse_args()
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
        raise SystemExit("Set BOT_TOKEN in .env. Create your bot using Telegram's @BotFather.")
    try:
        admins = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
    except ValueError:
        raise SystemExit("ADMIN_IDS must be comma-separated numeric Telegram user IDs")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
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
