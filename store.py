"""Transactional lead workflow. SQLite must live on one host's persistent disk."""
import csv
import io
import json
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


class RuleError(Exception):
    pass


def team(n):
    return f"TEAM-{n:03d}" if n is not None else "Pending approval"


def duration_text(seconds):
    hours, remainder = divmod(max(0, int(seconds)), 3600)
    minutes, seconds = divmod(remainder, 60)
    parts = []
    for value, unit in ((hours, "hour"), (minutes, "minute"), (seconds, "second")):
        if value:
            parts.append(f"{value} {unit}{'' if value == 1 else 's'}")
    return " ".join(parts) or "0 seconds"


def agent_label(user):
    if user["username"]:
        return "@" + user["username"]
    name = " ".join(user["name"].split())[:45] or "Member"
    return f"{name} (USER-{user['id']})"


def keyboard(*rows):
    return {"inline_keyboard": [[{"text": title, "callback_data": data}
                                  for title, data in row] for row in rows]}


HOME = keyboard([("➡️ Get next lead", "next")],
                [("↩️ Undo", "undo"), ("📂 Go back", "back")],
                [("⏰ My callbacks", "callbacks")])


def normalize_phone(raw, default_country="1"):
    raw = raw.strip()
    if re.search(r"[A-Za-z]", raw):
        raise ValueError("Use phone numbers without extensions or letters")
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("00"):
        digits = digits[2:]
    elif not raw.startswith("+"):
        if default_country == "1" and len(digits) == 10:
            digits = "1" + digits
        elif not (default_country == "1" and len(digits) == 11 and digits[0] == "1"):
            raise ValueError("Use international numbers beginning with +")
    if not re.fullmatch(r"[1-9][0-9]{7,14}", digits):
        raise ValueError("Invalid phone number format")
    return "+" + digits


def parse_csv(data, country="1"):
    if len(data) > 5 * 1024 * 1024:
        raise RuleError("CSV limit is 5 MB. Split larger files.")
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
        if not reader.fieldnames:
            raise RuleError("CSV is empty")
        # Accept the team's exported layout as well as the original template.
        aliases = {"business": "business_name", "business name": "business_name",
                   "firstname": "first_name", "first name": "first_name",
                   "lastname": "last_name", "last name": "last_name",
                   "emailaddress": "email", "email address": "email",
                   "name": "full_name", "full name": "full_name",
                   "phone number": "phone", "phone_number": "phone"}
        headers = [x.strip().lower() for x in reader.fieldnames]
        reader.fieldnames = [aliases.get(x, x) for x in headers]
        if len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise RuleError("Duplicate column headers after mapping. Use only one Business or business_name column.")
        if "phone" not in reader.fieldnames:
            raise RuleError("Required CSV header: phone. Standard columns: business_name,first_name,last_name,email,phone,address")
        good, errors = [], []
        for line, row in enumerate(reader, 2):
            if line > 20001:
                raise RuleError("Maximum 20,000 rows per upload")
            try:
                if None in row or any(v is None for v in row.values()):
                    raise ValueError("Wrong number of columns")
                name = row.get("business_name", "").strip()
                first_name = row.get("first_name", "").strip()
                last_name = row.get("last_name", "").strip()
                if not first_name and not last_name:
                    # Preserve a supplied full name without guessing surname boundaries.
                    first_name = row.get("full_name", "").strip()
                email = row.get("email", "")  # Keep blank/questionable values exactly as supplied.
                phones = []
                for column in ("phone", "phone_2"):
                    for p in re.split(r"[;|]", row.get(column, "")):
                        if p.strip():
                            phones.append(normalize_phone(p, country))
                phones = list(dict.fromkeys(phones))
                if not phones:
                    raise ValueError("Missing phone number — row skipped")
                if len(phones) > 5:
                    raise ValueError("Provide no more than 5 phone numbers")
                # Location may be a city/state/ZIP or the entire address. Keep
                # it even when Address is blank; omit identical components.
                parts = [row.get(k, "").strip() for k in
                         ("address", "location", "city", "state", "postcode")
                         if row.get(k, "").strip()]
                address = ", ".join(dict.fromkeys(parts))
                good.append((line, name, phones, address, first_name, last_name, email))
            except ValueError as e:
                errors.append(f"Row {line}: {e}")
        return good, errors
    except (UnicodeError, csv.Error) as e:
        raise RuleError("Save the file as CSV UTF-8 with comma separators") from e


class Store:
    def __init__(self, path, timezone="Europe/London"):
        self.path = str(path)
        self.zone = ZoneInfo(timezone)
        with self.read() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS lead_lists(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL COLLATE NOCASE UNIQUE,created REAL NOT NULL);
                INSERT OR IGNORE INTO lead_lists(id,name,created) VALUES(1,'Main',0);
                CREATE TABLE IF NOT EXISTS users(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,telegram_id INTEGER UNIQUE NOT NULL,
                    name TEXT NOT NULL,username TEXT NOT NULL,approved INTEGER NOT NULL DEFAULT 0,
                    note_lead INTEGER,note_version INTEGER,created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS leads(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,business TEXT NOT NULL,address TEXT NOT NULL,
                    first_name TEXT NOT NULL DEFAULT '',last_name TEXT NOT NULL DEFAULT '',email TEXT NOT NULL DEFAULT '',
                    call_started REAL,last_call_seconds INTEGER,
                    phones TEXT NOT NULL,owner INTEGER REFERENCES users(id),
                    status TEXT NOT NULL DEFAULT 'available',version INTEGER NOT NULL DEFAULT 0,
                    due REAL,notified INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_per_user ON leads(owner) WHERE status='active';
                CREATE INDEX IF NOT EXISTS lead_queue ON leads(status,due,id);
                CREATE INDEX IF NOT EXISTS personal_queue ON leads(owner,status,id);
                CREATE TABLE IF NOT EXISTS phone_index(phone TEXT PRIMARY KEY,lead_id INTEGER REFERENCES leads(id));
                CREATE TABLE IF NOT EXISTS events(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,lead_id INTEGER REFERENCES leads(id),
                    user_id INTEGER REFERENCES users(id),kind TEXT NOT NULL,detail TEXT NOT NULL,
                    created REAL NOT NULL,duration_seconds INTEGER);
                CREATE INDEX IF NOT EXISTS events_by_lead ON events(lead_id,id);
                CREATE INDEX IF NOT EXISTS events_by_user ON events(user_id,id);
                CREATE TABLE IF NOT EXISTS outbox(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,chat_id INTEGER NOT NULL,payload TEXT NOT NULL,
                    guard_user INTEGER,guard_lead INTEGER,guard_version INTEGER,
                    attempts INTEGER NOT NULL DEFAULT 0,next_try REAL NOT NULL DEFAULT 0,
                    sent REAL,dead INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS pending_notifications ON outbox(chat_id,id) WHERE sent IS NULL AND dead=0;
                CREATE TABLE IF NOT EXISTS updates(id INTEGER PRIMARY KEY,created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS inbox(
                    id INTEGER PRIMARY KEY,actor TEXT NOT NULL,payload TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,next_try REAL NOT NULL DEFAULT 0,
                    created REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS inbox_by_actor ON inbox(actor,id);
                CREATE TABLE IF NOT EXISTS access_credentials(
                    user_id INTEGER PRIMARY KEY REFERENCES users(id), password_hash TEXT NOT NULL DEFAULT '',
                    session_key TEXT NOT NULL DEFAULT '', expires REAL NOT NULL DEFAULT 0,
                    failures INTEGER NOT NULL DEFAULT 0, blocked_until REAL NOT NULL DEFAULT 0,
                    epoch INTEGER NOT NULL DEFAULT 0);
            ''')
            # Additive migration: preserve all existing identities, assignments,
            # outcomes, notes, callbacks and queued messages. Safe to rerun.
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("BEGIN IMMEDIATE")
            try:
                for key, value in (("access_mode", "individual"), ("access_session_hours", "24"), ("access_proof_key", secrets.token_hex(32))):
                    if not self.setting(db, key):
                        self.put(db, key, value)
                user_columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
                if "team_number" not in user_columns:
                    db.execute("ALTER TABLE users ADD COLUMN team_number INTEGER CHECK(team_number BETWEEN 70 AND 120)")
                schema = db.execute("SELECT sql FROM sqlite_master WHERE name='users'").fetchone()[0]
                if "BETWEEN 70 AND 90" in schema:
                    # Rebuild the constrained table without renaming the original:
                    # foreign keys in leads/events continue to reference users.
                    sequence = db.execute("SELECT seq FROM sqlite_sequence WHERE name='users'").fetchone()
                    db.execute('''CREATE TABLE users_expanded(
                        id INTEGER PRIMARY KEY AUTOINCREMENT,telegram_id INTEGER UNIQUE NOT NULL,
                        name TEXT NOT NULL,username TEXT NOT NULL,approved INTEGER NOT NULL DEFAULT 0,
                        note_lead INTEGER,note_version INTEGER,created REAL NOT NULL,
                        team_number INTEGER CHECK(team_number BETWEEN 70 AND 120))''')
                    columns = "id,telegram_id,name,username,approved,note_lead,note_version,created,team_number"
                    db.execute(f"INSERT INTO users_expanded({columns}) SELECT {columns} FROM users")
                    db.execute("DROP TABLE users")
                    db.execute("ALTER TABLE users_expanded RENAME TO users")
                    if sequence:
                        db.execute("UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name='users'", (sequence[0],))
                for user in db.execute("SELECT id FROM users WHERE approved=1 AND team_number IS NULL ORDER BY id").fetchall():
                    self.assign_team_number(db, user["id"])
                db.execute("CREATE UNIQUE INDEX IF NOT EXISTS unique_team_number ON users(team_number)")
                columns = {row["name"] for row in db.execute("PRAGMA table_info(leads)")}
                if 'list_id' not in columns:
                    db.execute('ALTER TABLE leads ADD COLUMN list_id INTEGER NOT NULL DEFAULT 1 REFERENCES lead_lists(id)')
                db.execute('CREATE INDEX IF NOT EXISTS leads_by_list ON leads(list_id,status,owner,id)')
                if not self.setting(db, 'active_list'):
                    self.put(db, 'active_list', 1)
                for column in ("first_name", "last_name", "email"):
                    if column not in columns:
                        db.execute(f"ALTER TABLE leads ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
                for column, declaration in (("call_started", "REAL"), ("last_call_seconds", "INTEGER")):
                    if column not in columns:
                        db.execute(f"ALTER TABLE leads ADD COLUMN {column} {declaration}")
                event_columns = {row["name"] for row in db.execute("PRAGMA table_info(events)")}
                if "duration_seconds" not in event_columns:
                    db.execute("ALTER TABLE events ADD COLUMN duration_seconds INTEGER")
                outbox_columns = {row["name"] for row in db.execute("PRAGMA table_info(outbox)")}
                if "membership_hold" not in outbox_columns:
                    db.execute("ALTER TABLE outbox ADD COLUMN membership_hold INTEGER NOT NULL DEFAULT 0")
                if "delivery_method" not in outbox_columns:
                    db.execute("ALTER TABLE outbox ADD COLUMN delivery_method TEXT NOT NULL DEFAULT 'sendMessage'")
                    for row in db.execute("SELECT id,payload FROM outbox WHERE payload LIKE '%sendContact%'").fetchall():
                        if json.loads(row['payload']).get('_method') == 'sendContact':
                            db.execute("UPDATE outbox SET delivery_method='sendContact' WHERE id=?", (row['id'],))
                # Retain legacy contact waits even if the original card is stale.
                held_until = db.execute("SELECT MAX(next_try) FROM outbox WHERE delivery_method='sendContact' AND sent IS NULL AND dead=0 AND attempts>0").fetchone()[0] or 0
                if held_until > float(self.setting(db, 'telegram_contact_pause_until', '0')):
                    self.put(db, 'telegram_contact_pause_until', held_until)
                if db.execute("PRAGMA foreign_key_check").fetchone():
                    raise RuleError("Database relationships failed validation; migration rolled back.")
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.execute("PRAGMA foreign_keys=ON")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def read(self):
        db = self.connect()
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def tx(self):
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def setting(self, db, key, default=None):
        row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def put(self, db, key, value):
        db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

    def register(self, db, telegram_user, admin=False):
        uid = telegram_user["id"]
        name = " ".join(telegram_user.get(k, "") for k in ("first_name", "last_name")).strip()[:200]
        username = telegram_user.get("username", "")[:100]
        if username:
            # A newly observed username owner supersedes stale cached names;
            # ownership and permissions always remain on immutable Telegram IDs.
            db.execute("UPDATE users SET username='' WHERE lower(username)=lower(?) AND telegram_id!=?", (username, uid))
        exists = db.execute("SELECT id FROM users WHERE telegram_id=?", (uid,)).fetchone()
        if not exists:
            db.execute("INSERT INTO users(telegram_id,name,username,approved,created,team_number) VALUES(?,?,?,?,?,?)",
                       (uid, name, username, int(admin), time.time(), None))
        else:
            db.execute("UPDATE users SET name=?,username=? WHERE telegram_id=?", (name, username, uid))
            if admin:
                db.execute("UPDATE users SET approved=1 WHERE telegram_id=?", (uid,))
        if admin:
            user_id = db.execute("SELECT id FROM users WHERE telegram_id=?", (uid,)).fetchone()[0]
            self.assign_team_number(db, user_id)
        return db.execute("SELECT * FROM users WHERE telegram_id=?", (uid,)).fetchone(), not exists

    def assign_team_number(self, db, user_id):
        """Call inside a write transaction; retain IDs across revoke/reapprove."""
        import secrets
        current = db.execute("SELECT team_number FROM users WHERE id=?", (user_id,)).fetchone()
        if not current:
            raise RuleError("Member not found")
        if current[0] is not None:
            return current[0]
        available = sorted(set(range(70, 121)) - {r[0] for r in db.execute("SELECT team_number FROM users")})
        if not available:
            raise RuleError("All 51 team IDs (TEAM-070 to TEAM-120) are assigned. Expand the range before approving more members.")
        number = secrets.choice(available)
        db.execute("UPDATE users SET team_number=? WHERE id=?", (number, user_id))
        return number

    def team_label(self, db, user_id):
        return agent_label(db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())

    def send(self, db, chat_id, text, markup=None, guard_user=None, guard_lead=None, guard_version=None, bold_first_line=False):
        # Plain text prevents imported names and notes from injecting Telegram formatting.
        # Split long details instead of discarding imported names/email/address.
        chunks, chars, units = [], [], 0
        for char in text:
            width = 2 if ord(char) > 0xFFFF else 1
            if units + width > 3500:
                chunks.append("".join(chars))
                chars, units = [], 0
            chars.append(char)
            units += width
        if chars:
            chunks.append("".join(chars))
        for index, chunk in enumerate(chunks):
            payload = {"text": chunk}
            if bold_first_line and index == 0:
                payload["entities"] = [{"type": "bold", "offset": 0,
                                        "length": len(chunk.split("\n", 1)[0].encode("utf-16-le")) // 2}]
            if markup and index == len(chunks) - 1:
                payload["reply_markup"] = markup
            db.execute("INSERT INTO outbox(chat_id,payload,guard_user,guard_lead,guard_version) VALUES(?,?,?,?,?)",
                       (chat_id, json.dumps(payload), guard_user, guard_lead, guard_version))

    def stamp(self, timestamp):
        return datetime.fromtimestamp(timestamp, self.zone).strftime("%d %b %Y %H:%M %Z")

    def describe(self, lead):
        details = [f"Lead #{lead['id']}"]
        full_name = " ".join(part for part in (lead["first_name"], lead["last_name"]) if part)
        if full_name:
            details.append(f"Full name: {full_name}")
        elif lead["business"]:
            details.append(f"Business: {lead['business']}")
        details.append(f"Phone: {' / '.join(json.loads(lead['phones']))}")
        if lead["email"]:
            details.append(f"Email: {lead['email']}")
        if lead["address"]:
            details.append(f"Address: {lead['address']}")
        if full_name and lead["business"]:
            details.append(f"Business: {lead['business']}")
        return "\n".join(details) + "\n"

    def display_name(self, lead):
        return (lead["business"] or " ".join(part for part in (lead["first_name"], lead["last_name"]) if part)
                or f"Lead #{lead['id']}")

    def event(self, db, lead, user, kind, detail="", duration_seconds=None):
        eid = db.execute("INSERT INTO events(lead_id,user_id,kind,detail,created,duration_seconds) VALUES(?,?,?,?,?,?)",
                         (lead["id"], user["id"], kind, detail, time.time(), duration_seconds)).lastrowid
        group = self.setting(db, "group")
        labels = {
            "call_started": ("📞", "is on a call"),
            "answered": ("✅", "call ended" if duration_seconds is not None else "called — answered"),
            "transferred": ("🤝", "transferred to a senior"),
            "no_answer": ("📵", "called — no answer"),
            "invalid": ("❌", "marked an invalid number"),
            "dnc": ("🚫", "marked do not contact"),
            "callback": ("⏰", "scheduled a callback"),
            "note": ("📝", "added a note"),
            "undo": ("↩️", "undid the last outcome"),
        }
        if group and kind in labels:
            emoji, label = labels[kind]
            extra = f" · {duration_text(duration_seconds)}" if duration_seconds is not None else ""
            if kind == "transferred" and duration_seconds is not None:
                extra += " before transfer"
            if kind == "callback":
                extra += " · " + detail.split("\n", 1)[0].removeprefix("Callback due: ")
            message = f"{emoji} {agent_label(user)} {label}{extra} · #{lead['id']}"
            if kind == "note":
                message += "\n\n" + detail
            self.send(db, int(group), message)
        return eid

    def require(self, db, user_id):
        user = db.execute("SELECT * FROM users WHERE id=? AND approved=1", (user_id,)).fetchone()
        if not user:
            raise RuleError("Admin approval is required")
        return user

    def owned(self, db, user, lead_id, version=None, active=True):
        self.require(db, user["id"])
        lead = db.execute("SELECT * FROM leads WHERE id=? AND owner=?", (lead_id, user["id"])).fetchone()
        if not lead or (version is not None and lead["version"] != version) or (active and lead["status"] != "active"):
            raise RuleError("That button is from an older lead state. Use /current for your current lead.")
        return lead

    def current(self, db, user):
        return db.execute("SELECT * FROM leads WHERE owner=? AND status='active'", (user["id"],)).fetchone()

    def card(self, db, user, lead):
        token = f"{lead['id']}:{lead['version']}"
        if lead["call_started"] is not None:
            markup = keyboard([("✅ End call", f"end:{token}")],
                              [("🤝 Transfer to senior", f"transfer:{token}")],
                              [("📝 Add notes", f"note:{token}")],
                              [("⏰ End & callback", f"callback:{token}")],
                              [("🚫 End & do not contact", f"dnc:{token}")])
            prompt = f"Call timer started: {self.stamp(lead['call_started'])}\nTap End call when finished, or Transfer to senior at handoff. Timer measures your button taps."
        else:
            markup = keyboard([("✅ Answered", f"answered:{token}"), ("📵 No answer", f"no_answer:{token}")],
                          [("⏰ Callback", f"callback:{token}"), ("📝 Add notes", f"note:{token}")],
                          [("❌ Invalid number", f"invalid:{token}")],
                          [("🚫 Do not contact", f"dnc:{token}")],
                          [("📂 Go back", "back"), ("⏰ My callbacks", "callbacks")])
            prompt = "Tap Answered when the person answers to start the timer, or record another outcome."
        phones = json.loads(lead['phones'])
        phone_rows = [[{'text': '📞 Phone contact' + (f' {i + 1}' if len(phones) > 1 else ''),
                        'callback_data': f'phone:{token}:{i}'}] for i in range(len(phones))]
        markup['inline_keyboard'] = phone_rows + markup['inline_keyboard']
        prompt += "\nPhone contact sends a separate contact card when available. If unavailable, copy the number into your phone's dialer."
        self.send(db, user["telegram_id"], f"{agent_label(user)} · CURRENT LEAD\n{self.describe(lead)}\n"
                  + prompt, markup,
                  guard_user=user["id"], guard_lead=lead["id"], guard_version=lead["version"])

    def phone_contact(self, db, user, lead, index=0):
        """Send only an owned, current lead's stored phone as a native contact."""
        lead = self.owned(db, user, lead['id'], lead['version'])
        phones = json.loads(lead['phones'])
        if index < 0 or index >= len(phones):
            raise RuleError("Phone not found. Use /current.")
        paused_until = float(self.setting(db, 'telegram_contact_pause_until', '0'))
        if paused_until > time.time():
            raise RuleError(f"Phone contact cards are paused until {self.stamp(paused_until)}. Your lead is unchanged. For now, copy its number into your phone's dialer.")
        first = lead['first_name'] or lead['business'] or f"Lead #{lead['id']}"
        payload = {'_method': 'sendContact', 'phone_number': phones[index],
                   'first_name': first[:128]}
        if lead['last_name']:
            payload['last_name'] = lead['last_name'][:128]
        encoded = json.dumps(payload)
        if db.execute("SELECT 1 FROM outbox WHERE guard_user=? AND guard_lead=? AND guard_version=? AND delivery_method='sendContact' AND payload=? AND sent IS NULL AND dead=0",
                      (user['id'], lead['id'], lead['version'], encoded)).fetchone():
            raise RuleError("This phone contact is already queued. Please wait; your lead is unchanged.")
        db.execute("INSERT INTO outbox(chat_id,payload,guard_user,guard_lead,guard_version,delivery_method) VALUES(?,?,?,?,?,'sendContact')",
                   (user['telegram_id'], encoded, user['id'], lead['id'], lead['version']))

    def next(self, db, user, now=None):
        self.require(db, user["id"])
        now = time.time() if now is None else now
        lead = self.current(db, user)
        if lead:
            return lead
        lead = db.execute("SELECT * FROM leads WHERE owner=? AND list_id=? AND status='callback' AND due<=? ORDER BY due,id LIMIT 1",
                          (user["id"], self.active_list(db)['id'], now)).fetchone()
        if not lead:
            lead = db.execute("SELECT * FROM leads WHERE status='queued' AND owner=? AND list_id=? ORDER BY id LIMIT 1", (user["id"], self.active_list(db)['id'])).fetchone()
        if not lead:
            raise RuleError("Your personal queue is empty and you have no due callbacks. Future callbacks stay yours. Ask your admin for more leads.")
        db.execute("UPDATE leads SET owner=?,status='active',version=version+1,due=NULL,notified=0,call_started=NULL,last_call_seconds=NULL WHERE id=?", (user["id"], lead["id"]))
        db.execute("UPDATE users SET note_lead=NULL,note_version=NULL WHERE id=?", (user["id"],))
        lead = db.execute("SELECT * FROM leads WHERE id=?", (lead["id"],)).fetchone()
        self.event(db, lead, user, "assigned")
        return lead

    def distribute(self, db, user_ids):
        """Reserve only unowned leads, equally per run. Caller holds a write transaction.

        Temporary SQL tables keep large pools out of Python memory. Existing
        ownership/status/version/timers/notes are never changed. Remainders go
        to recipients with fewer lifetime-owned leads, then lowest team ID.
        """
        ids = sorted(set(user_ids))
        if not ids:
            raise RuleError("No approved callers in the main group. Approve callers before distributing.")
        users = [self.require(db, uid) for uid in ids]
        users.sort(key=lambda u: (db.execute("SELECT COUNT(*) FROM leads WHERE owner=?", (u["id"],)).fetchone()[0], u["id"]))
        list_id = self.active_list(db)['id']
        total = db.execute("SELECT COUNT(*) FROM leads WHERE status='available' AND owner IS NULL AND list_id=?", (list_id,)).fetchone()[0]
        base, remainder = divmod(total, len(users))
        allocations = [(u, base + int(i < remainder)) for i, u in enumerate(users)]
        if not total:
            return allocations
        db.execute("CREATE TEMP TABLE distribution_recipients(slot INTEGER PRIMARY KEY,user_id INTEGER NOT NULL)")
        db.execute("CREATE TEMP TABLE distribution_leads(seq INTEGER PRIMARY KEY,lead_id INTEGER UNIQUE NOT NULL)")
        try:
            db.executemany("INSERT INTO distribution_recipients VALUES(?,?)", [(i, u["id"]) for i, u in enumerate(users)])
            db.execute("INSERT INTO distribution_leads(lead_id) SELECT id FROM leads WHERE status='available' AND owner IS NULL AND list_id=? ORDER BY id", (list_id,))
            db.execute("""UPDATE leads SET status='queued',owner=(
                SELECT r.user_id FROM distribution_leads d JOIN distribution_recipients r
                ON r.slot=(d.seq-1) % ? WHERE d.lead_id=leads.id)
                WHERE id IN (SELECT lead_id FROM distribution_leads)
                AND status='available' AND owner IS NULL""", (len(users),))
        finally:
            db.execute("DROP TABLE distribution_leads")
            db.execute("DROP TABLE distribution_recipients")
        return allocations

    def rebalance(self, db, user_ids, admin_id):
        """Balance never-opened leads atomically; retain as many owners as possible.

        Eligibility is checked by Bot before this write transaction. Any work
        history, timer, callback date or pending note target protects a lead.
        Rebalance audit entries do not count as work on later runs.
        """
        users = [self.require(db, uid) for uid in sorted(set(user_ids))]
        if not users:
            raise RuleError("No eligible callers. No leads changed.")
        db.execute("""CREATE TEMP TABLE rebalance_plan(
            lead_id INTEGER PRIMARY KEY, old_owner INTEGER, new_owner INTEGER)""")
        try:
            db.execute("""INSERT INTO rebalance_plan(lead_id,old_owner)
                SELECT l.id,l.owner FROM leads l
                WHERE (l.status='queued' OR (l.status='available' AND l.owner IS NULL))
                AND l.list_id=?
                AND l.call_started IS NULL AND l.last_call_seconds IS NULL AND l.due IS NULL
                AND NOT EXISTS(SELECT 1 FROM events e WHERE e.lead_id=l.id AND e.kind!='queue_rebalanced')
                AND NOT EXISTS(SELECT 1 FROM users u WHERE u.note_lead=l.id)""", (self.active_list(db)['id'],))
            db.execute("CREATE INDEX rebalance_owners ON rebalance_plan(old_owner,new_owner,lead_id)")
            counts = dict(db.execute("SELECT old_owner,COUNT(*) FROM rebalance_plan GROUP BY old_owner").fetchall())
            # Give remainder slots to existing larger queues to avoid needless moves.
            users.sort(key=lambda u: (-counts.get(u['id'], 0), u['id']))
            total = db.execute("SELECT COUNT(*) FROM rebalance_plan").fetchone()[0]
            base, remainder = divmod(total, len(users))
            allocations = [(u, base + int(i < remainder)) for i, u in enumerate(users)]
            for user, target in allocations:
                db.execute("""UPDATE rebalance_plan SET new_owner=? WHERE lead_id IN (
                    SELECT lead_id FROM rebalance_plan WHERE old_owner=? ORDER BY lead_id LIMIT ?)""",
                           (user['id'], user['id'], target))
            for user, target in allocations:
                needed = target - min(target, counts.get(user['id'], 0))
                db.execute("""UPDATE rebalance_plan SET new_owner=? WHERE lead_id IN (
                    SELECT lead_id FROM rebalance_plan WHERE new_owner IS NULL ORDER BY lead_id LIMIT ?)""",
                           (user['id'], needed))
            changed = db.execute("SELECT COUNT(*) FROM rebalance_plan WHERE old_owner IS NOT new_owner").fetchone()[0]
            db.execute("""INSERT INTO events(lead_id,user_id,kind,detail,created)
                SELECT lead_id,?,'queue_rebalanced',
                    'Owner internal ID ' || COALESCE(CAST(old_owner AS TEXT),'unassigned') ||
                    ' -> ' || CAST(new_owner AS TEXT),?
                FROM rebalance_plan WHERE old_owner IS NOT new_owner""", (admin_id, time.time()))
            db.execute("""UPDATE leads SET owner=(SELECT new_owner FROM rebalance_plan WHERE lead_id=leads.id),
                status='queued',version=version+1
                WHERE id IN (SELECT lead_id FROM rebalance_plan WHERE old_owner IS NOT new_owner)""")
            return allocations, changed
        finally:
            db.execute("DROP TABLE rebalance_plan")

    def queue_counts(self, db, user_id):
        counts = {r["status"]: r["n"] for r in db.execute(
            "SELECT status,COUNT(*) n FROM leads WHERE owner=? GROUP BY status", (user_id,))}
        ready = db.execute("SELECT COUNT(*) FROM leads WHERE owner=? AND status='queued' AND list_id=?", (user_id, self.active_list(db)['id'])).fetchone()[0]
        return {"ready": ready, "active": counts.get("active", 0),
                "callbacks": counts.get("callback", 0), "total": sum(counts.values())}

    def start_call(self, db, user, lead_id, version, now=None):
        lead = self.owned(db, user, lead_id, version)
        if lead["call_started"] is not None:
            raise RuleError("Your call timer is already running. Use /current.")
        now = time.time() if now is None else now
        db.execute("UPDATE leads SET call_started=?,last_call_seconds=NULL,version=version+1 WHERE id=?", (now, lead_id))
        db.execute("UPDATE users SET note_lead=?,note_version=? WHERE id=?", (lead_id, version + 1, user["id"]))
        self.event(db, lead, user, "call_started", "Agent tapped Answered; manual timer started.")
        return self.current(db, user)

    def finish(self, db, user, lead_id, version, status, hours=None, now=None):
        lead = self.owned(db, user, lead_id, version)
        if status not in {"answered", "transferred", "no_answer", "callback", "invalid", "dnc"}:
            raise RuleError("Unknown outcome")
        if status == "transferred" and lead["call_started"] is None:
            raise RuleError("Tap Answered to start the call before recording a transfer. Use /current.")
        now = time.time() if now is None else now
        if lead["call_started"] is not None and status in {"no_answer", "invalid"}:
            raise RuleError("A call timer is running. Use End call or End & callback.")
        seconds = max(0, int(now - lead["call_started"])) if lead["call_started"] is not None else None
        due = None
        detail = ""
        if status == "callback":
            if hours == "tomorrow":
                due = (datetime.fromtimestamp(now, self.zone) + timedelta(days=1)).timestamp()
            elif str(hours) in {"1", "2", "4", "5", "6", "7", "8"}:
                due = now + int(hours) * 3600
            else:
                raise RuleError("Select a callback time")
            detail = f"Callback due: {self.stamp(due)}"
        if seconds is not None:
            timer_label = "Time before transfer" if status == "transferred" else "Manual call timer"
            detail += ("\n" if detail else "") + f"{timer_label}: {duration_text(seconds)}"
        db.execute("UPDATE leads SET status=?,due=?,notified=0,version=version+1,call_started=NULL,last_call_seconds=? WHERE id=?", (status, due, seconds, lead_id))
        self.event(db, lead, user, status, detail, duration_seconds=seconds)
        # Notes attach to this exact outcome until the user requests another lead.
        db.execute("UPDATE users SET note_lead=?,note_version=? WHERE id=?", (lead_id, version + 1, user["id"]))
        outcome_label = "transferred to a senior" if status == "transferred" else status.replace('_', ' ')
        self.send(db, user["telegram_id"], f"Saved: {outcome_label} · Lead #{lead_id}\n{detail}\n"
                  "Send a message to add notes, or get your next lead.", HOME, guard_user=user["id"])

    def note(self, db, user, text):
        user = self.require(db, user["id"])
        if not user["note_lead"]:
            raise RuleError("Tap Add notes on your current lead first, or select an outcome.")
        lead = self.owned(db, user, user["note_lead"], user["note_version"], active=False)
        if not text.strip() or len(text) > 1800:
            raise RuleError("Notes must contain 1–1,800 characters")
        self.event(db, lead, user, "note", text.strip())
        self.send(db, user["telegram_id"], f"Note saved for lead #{lead['id']} and queued for the main group. Details: /lead {lead['id']}",
                  HOME if lead["status"] != "active" else None, guard_user=user["id"])

    def undo(self, db, user):
        self.require(db, user["id"])
        if self.current(db, user):
            raise RuleError("Finish your current lead before undoing the previous outcome. /back is read-only.")
        event = db.execute("SELECT * FROM events WHERE user_id=? AND kind IN ('answered','transferred','no_answer','callback','invalid','dnc','undo') ORDER BY id DESC LIMIT 1",
                           (user["id"],)).fetchone()
        if not event or event["kind"] == "undo":
            raise RuleError("There is no latest outcome to undo")
        lead = self.owned(db, user, event["lead_id"], active=False)
        if lead['list_id'] != self.active_list(db)['id']:
            raise RuleError("That outcome belongs to an inactive list. Its progress is saved. Ask your admin to select that list before using Undo.")
        if lead["status"] != event["kind"]:
            raise RuleError("This lead has changed since that outcome")
        db.execute("UPDATE leads SET status='active',due=NULL,notified=0,version=version+1,call_started=NULL,last_call_seconds=NULL WHERE id=?", (lead["id"],))
        db.execute("UPDATE users SET note_lead=NULL,note_version=NULL WHERE id=?", (user["id"],))
        self.event(db, lead, user, "undo", f"Reopened outcome event #{event['id']}; existing notes retained.")
        return self.current(db, user)

    def active_list(self, db):
        row = db.execute('SELECT * FROM lead_lists WHERE id=?', (int(self.setting(db, 'active_list', '1')),)).fetchone()
        if not row:
            raise RuleError('Active lead list is missing. Ask your admin to use /lists and /use NUMBER.')
        return row

    def get_or_create_list(self, db, name):
        name = ' '.join(name.split())
        if not name or len(name) > 80:
            raise RuleError('Use a list name between 1 and 80 characters as the CSV caption.')
        db.execute('INSERT OR IGNORE INTO lead_lists(name,created) VALUES(?,?)', (name, time.time()))
        return db.execute('SELECT * FROM lead_lists WHERE name=? COLLATE NOCASE', (name,)).fetchone()

    def select_list(self, db, value):
        if value.isascii() and value.isdecimal():
            row = db.execute('SELECT * FROM lead_lists WHERE id=?', (int(value),)).fetchone()
        else:
            row = db.execute('SELECT * FROM lead_lists WHERE name=? COLLATE NOCASE', (value.strip(),)).fetchone()
        if not row:
            raise RuleError('List not found. Send /lists, then /use NUMBER.')
        if row['id'] != self.active_list(db)['id']:
            # Retire saved reminders on a switch; regenerate due reminders only
            # for the selected list. Never change ownership, outcome or due time.
            db.execute("UPDATE outbox SET dead=2 WHERE sent IS NULL AND dead=0 AND guard_lead IN (SELECT id FROM leads WHERE status='callback')")
            db.execute("UPDATE leads SET notified=0 WHERE status='callback'")
        self.put(db, 'active_list', row['id'])
        return row

    def request_rebalance(self, db, admin_id):
        revision = int(self.setting(db, 'rebalance_requested', '0')) + 1
        self.put(db, 'rebalance_requested', revision)
        self.put(db, 'rebalance_admin', admin_id)
        # Preserve retry-after across repeated approvals/list changes.

    def import_rows(self, db, rows, list_id=None):
        list_id = self.active_list(db)['id'] if list_id is None else list_id
        if not db.execute('SELECT 1 FROM lead_lists WHERE id=?', (list_id,)).fetchone():
            raise RuleError('Lead list not found.')
        added, duplicates = 0, []
        for record in rows:
            if len(record) == 4:  # Compatibility with original business-only imports.
                line, business, phones, address = record
                first_name = last_name = email = ""
            else:
                line, business, phones, address, first_name, last_name, email = record
            if any(db.execute("SELECT 1 FROM phone_index WHERE phone=?", (p,)).fetchone() for p in phones):
                duplicates.append(line)
                continue
            lead_id = db.execute("INSERT INTO leads(business,address,phones,first_name,last_name,email,created,list_id) VALUES(?,?,?,?,?,?,?,?)",
                                 (business, address, json.dumps(phones), first_name, last_name, email, time.time(), list_id)).lastrowid
            db.executemany("INSERT INTO phone_index VALUES(?,?)", [(p, lead_id) for p in phones])
            added += 1
        return added, duplicates

    def due_callbacks(self, db, now=None, eligible_users=None):
        if self.setting(db, 'bot_paused', '0') == '1':
            return
        now = time.time() if now is None else now
        rows = db.execute("SELECT l.*,u.telegram_id FROM leads l JOIN users u ON u.id=l.owner WHERE l.list_id=? AND l.status='callback' AND l.due<=? AND l.notified=0 AND u.approved=1", (self.active_list(db)['id'], now)).fetchall()
        for lead in rows:
            if eligible_users is not None and lead["owner"] not in eligible_users:
                continue
            self.send(db, lead["telegram_id"], f"⏰ CALLBACK DUE\n{self.describe(lead)}"
                      "This lead is reserved for you. Finish your current lead, then Get next lead.", HOME,
                      guard_user=lead["owner"], guard_lead=lead["id"], guard_version=lead["version"])
            db.execute("UPDATE leads SET notified=1 WHERE id=?", (lead["id"],))

    def backup(self, destination):
        source = self.connect()
        target = sqlite3.connect(str(destination))
        try:
            source.backup(target)
        finally:
            source.close()
            target.close()
