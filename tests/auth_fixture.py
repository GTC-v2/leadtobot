"""Pre-authenticated callers for legacy workflow tests, not access-control tests."""
import time
from unittest.mock import patch
from store import Store


def authenticated_registrations(test):
    original = Store.register

    def register(store, db, actor, admin=False):
        user, new = original(store, db, actor, admin)
        if user['approved']:
            credential = 'a1' * 16 + ':' + 'b2' * 32
            db.execute('''INSERT INTO access_credentials(user_id,password_hash,session_key,expires)
                VALUES(?,?,?,?) ON CONFLICT(user_id) DO NOTHING''',
                       (user['id'], credential, credential, time.time()+86400))
        return user, new

    fixture = patch.object(Store, 'register', register)
    fixture.start()
    test.addCleanup(fixture.stop)
