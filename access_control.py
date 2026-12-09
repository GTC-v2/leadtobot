"""Password gate for approved callers. Never persist incoming plaintext secrets."""
import copy
import hashlib
import hmac
import json
import secrets
import time

from store import RuleError, agent_label, HOME


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    derived = hashlib.scrypt(password.encode('utf-8'), salt=bytes.fromhex(salt),
                             n=16384, r=8, p=1, dklen=32).hex()
    return salt + ':' + derived


class AccessControl:
    def __init__(self, bot):
        self.bot, self.s = bot, bot.s
        with self.s.read() as db:
            self.key = bytes.fromhex(self.s.setting(db, 'access_proof_key'))

    def credential(self, db, user_id):
        if self.s.setting(db, 'access_mode') == 'shared':
            return self.s.setting(db, 'access_shared_hash', '')
        row = db.execute('SELECT password_hash FROM access_credentials WHERE user_id=?', (user_id,)).fetchone()
        return row[0] if row else ''

    def unlocked(self, db, user):
        if not user or not user['approved']:
            return False
        row = db.execute('SELECT * FROM access_credentials WHERE user_id=?', (user['id'],)).fetchone()
        credential = self.credential(db, user['id'])
        return bool(credential and row and hmac.compare_digest(row['session_key'], credential)
                    and (row['expires'] == 0 or row['expires'] > time.time()))

    def require(self, db, user):
        if not self.unlocked(db, user):
            raise RuleError('🔐 Password required. Send /login YOUR_PASSWORD privately here. Ask your admin for your password.')

    def seal(self, update_id, actor_id, command, proof):
        value = json.dumps([update_id, actor_id, command, proof], sort_keys=True).encode()
        return hmac.new(self.key, value, hashlib.sha256).hexdigest()

    def prepare(self, update):
        """Run before durable inbox insertion. Hashing happens outside SQL writes."""
        update = copy.deepcopy(update)
        update.pop('_access', None)
        msg = update.get('message', {})
        text = msg.get('text', '').lstrip()
        if not text.startswith('/'):
            return update
        parts = text.split(maxsplit=1)
        command = parts[0].split('@')[0].lower()
        if command not in {'/login', '/setpassword'}:
            return update
        uid = msg.get('from', {}).get('id')
        if uid is None:
            return update
        arg = parts[1] if len(parts) > 1 else ''
        proof = {}
        safe_text = command
        if msg.get('chat', {}).get('type') != 'private':
            proof['error'] = 'Password commands must be sent in private.'
        elif command == '/setpassword':
            target, sep, password = arg.partition(' ')
            safe_text += ' ' + target
            if uid not in self.bot.admins:
                proof['error'] = 'Only configured bot admins can set passwords.'
            elif not sep or not 12 <= len(password) <= 128:
                proof['error'] = 'Use /setpassword @username PASSWORD (12–128 characters), or /setpassword all PASSWORD for a shared team password.'
            else:
                proof = {'target': target, 'hash': password_hash(password)}
        else:
            with self.s.read() as db:
                user = db.execute('SELECT * FROM users WHERE telegram_id=?', (uid,)).fetchone()
                row = db.execute('SELECT * FROM access_credentials WHERE user_id=?', (user['id'],)).fetchone() if user else None
                credential = self.credential(db, user['id']) if user else ''
            if not user or not user['approved']:
                proof['error'] = 'Admin approval is required first.'
            elif row and row['blocked_until'] > time.time():
                proof['error'] = 'Too many attempts. Try again after 15 minutes or ask your admin to use /lock @username to reset access.'
            elif not credential:
                proof['error'] = 'Your admin has not set a password yet.'
            elif not arg or len(arg) > 128:
                proof['error'] = 'Send /login YOUR_PASSWORD privately here.'
            else:
                actual = password_hash(arg, credential.split(':', 1)[0])
                proof = {'credential': credential, 'epoch': row['epoch'] if row else 0,
                         'ok': hmac.compare_digest(actual, credential)}
        # Keep only the command and routing fields. No passwords in reply text,
        # entities, the durable inbox, outbox or diagnostic logs.
        update['message'] = {k: msg[k] for k in ('message_id', 'chat', 'from', 'date') if k in msg}
        update['message']['text'] = safe_text
        update['_access'] = {'proof': proof, 'signature': self.seal(update['update_id'], uid, safe_text, proof)}
        return update

    def proof(self, update):
        msg = update.get('message', {})
        access = update.get('_access', {})
        proof = access.get('proof', {})
        expected = self.seal(update['update_id'], msg.get('from', {}).get('id'), msg.get('text', ''), proof)
        return proof if hmac.compare_digest(access.get('signature', ''), expected) else {'error': 'Please send the login or password command again.'}

    def route(self, db, user, cid, admin, command, arg, proof):
        if command not in {'/login', '/logout', '/setpassword', '/lock', '/sessionpolicy'}:
            return False
        if command in {'/setpassword', '/lock', '/sessionpolicy'} and not admin:
            raise RuleError('Only configured bot admins may use this command.')
        if command == '/sessionpolicy':
            if arg not in {'daily', 'persistent'}:
                raise RuleError('Use /sessionpolicy daily (24 hours) or /sessionpolicy persistent.')
            self.s.put(db, 'access_session_hours', '24' if arg == 'daily' else '0')
            db.execute("UPDATE access_credentials SET session_key='',expires=0,epoch=epoch+1")
            self.s.send(db, cid, 'Session policy updated. Everyone must log in again. Passwords and lead progress retained.')
            return True
        if command == '/lock':
            target = self.bot.find_user(db, arg)
            db.execute('INSERT OR IGNORE INTO access_credentials(user_id) VALUES(?)', (target['id'],))
            db.execute("UPDATE access_credentials SET session_key='',expires=0,failures=0,blocked_until=0,epoch=epoch+1 WHERE user_id=?", (target['id'],))
            db.execute('UPDATE outbox SET dead=2 WHERE guard_user=? AND sent IS NULL', (target['id'],))
            self.s.send(db, cid, f"{agent_label(target)} locked. They must log in again. Their leads stay reserved.")
            return True
        if command == '/logout':
            db.execute('INSERT OR IGNORE INTO access_credentials(user_id) VALUES(?)', (user['id'],))
            db.execute("UPDATE access_credentials SET session_key='',expires=0,epoch=epoch+1 WHERE user_id=?", (user['id'],))
            db.execute('UPDATE outbox SET dead=2 WHERE guard_user=? AND sent IS NULL', (user['id'],))
            self.s.send(db, cid, 'Logged out. Your leads and progress are saved.')
            return True
        if proof.get('error'):
            self.s.send(db, cid, proof['error'])
            return True
        if command == '/setpassword':
            if 'hash' not in proof or proof.get('target') != arg:
                raise RuleError('Send /setpassword @username PASSWORD again.')
            mode = 'shared' if arg.lower() == 'all' else 'individual'
            if mode != self.s.setting(db, 'access_mode'):
                db.execute("UPDATE access_credentials SET session_key='',expires=0,epoch=epoch+1")
            self.s.put(db, 'access_mode', mode)
            if mode == 'shared':
                self.s.put(db, 'access_shared_hash', proof['hash'])
                db.execute("UPDATE access_credentials SET session_key='',expires=0,failures=0,blocked_until=0,epoch=epoch+1")
                label = 'All approved members'
            else:
                target = self.bot.find_user(db, arg)
                db.execute('''INSERT INTO access_credentials(user_id,password_hash) VALUES(?,?)
                    ON CONFLICT(user_id) DO UPDATE SET password_hash=excluded.password_hash,
                    session_key='',expires=0,failures=0,blocked_until=0,epoch=epoch+1''', (target['id'], proof['hash']))
                label = agent_label(target)
            self.s.send(db, cid, f'{label}: password set. Mode: {mode}. Share the password privately. Members use /login PASSWORD. Only a salted hash is stored by the bot; you can delete your password message from Telegram.')
            return True
        self.s.require(db, user['id'])
        credential = self.credential(db, user['id'])
        if not credential or proof.get('credential') != credential:
            raise RuleError('Password changed while processing. Please log in again.')
        db.execute('INSERT OR IGNORE INTO access_credentials(user_id) VALUES(?)', (user['id'],))
        row = db.execute('SELECT * FROM access_credentials WHERE user_id=?', (user['id'],)).fetchone()
        if proof.get('epoch') != row['epoch']:
            raise RuleError('Access was reset while processing. Please log in again.')
        if row['blocked_until'] > time.time():
            self.s.send(db, cid, 'Too many attempts. Try again after 15 minutes.')
        elif not proof.get('ok'):
            failures = row['failures'] + 1 if row['blocked_until'] == 0 else 1
            blocked = time.time() + 900 if failures >= 5 else 0
            db.execute('UPDATE access_credentials SET failures=?,blocked_until=? WHERE user_id=?', (failures, blocked, user['id']))
            self.s.send(db, cid, 'Incorrect password.' + (' Try again after 15 minutes.' if blocked else ' Please try again.'))
        else:
            hours = float(self.s.setting(db, 'access_session_hours', '24'))
            expires = time.time() + hours * 3600 if hours else 0
            db.execute('UPDATE access_credentials SET session_key=?,expires=?,failures=0,blocked_until=0 WHERE user_id=?', (credential, expires, user['id']))
            db.execute("UPDATE leads SET notified=0 WHERE owner=? AND status='callback'", (user['id'],))
            self.s.send(db, cid, '🔓 Password accepted. Use /next to begin or /current to continue. Your admin may still pause access.', HOME)
        return True
