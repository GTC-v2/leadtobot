import json
import unittest

import test_bot as workflow_tests


class GroupNoteTests(unittest.TestCase):
    setUp = workflow_tests.WorkflowTests.setUp
    tearDown = workflow_tests.WorkflowTests.tearDown
    get = workflow_tests.WorkflowTests.get
    finish = workflow_tests.WorkflowTests.finish
    message = workflow_tests.WorkflowTests.message

    def test_full_note_relay_is_plain_text_and_duplicate_update_is_ignored(self):
        lead = self.get()
        self.finish(lead, 'no_answer')
        note = 'Please call after lunch.\n<b>Keep literal text</b> & check availability. 📝'
        update = self.message(1, note)
        self.bot.process(update)
        self.bot.process(update)
        with self.s.read() as db:
            payloads = [json.loads(r[0]) for r in db.execute('SELECT payload FROM outbox WHERE chat_id=-100123 ORDER BY id')]
            notes = [p for p in payloads if 'added a note' in p['text']]
            self.assertEqual(len(notes), 1)
            self.assertEqual(notes[0]['text'], f"📝 Test User · TEAM-071 added a note · #{lead['id']}\n\n{note}")
            self.assertNotIn('parse_mode', notes[0])
            self.assertNotIn('entities', notes[0])
            self.assertEqual(db.execute("SELECT detail FROM events WHERE kind='note'").fetchone()[0], note)
            replies = '\n'.join(json.loads(r[0])['text'] for r in db.execute('SELECT payload FROM outbox WHERE chat_id=101'))
            self.assertIn('queued for the main group', replies)
            self.assertNotIn('saved privately', replies)

    def test_max_length_emoji_note_is_shared_without_truncation(self):
        lead = self.get()
        note = '😀' * 1800
        with self.s.tx() as db:
            running = self.s.start_call(db, self.a, lead['id'], lead['version'])
            self.s.note(db, self.a, note)
        with self.s.read() as db:
            payloads = [json.loads(r[0]) for r in db.execute('SELECT payload FROM outbox WHERE chat_id=-100123 ORDER BY id')]
            self.assertEqual(self.s.current(db, self.a)['call_started'], running['call_started'])
        note_chunks = payloads[1:]
        self.assertEqual(''.join(p['text'] for p in note_chunks), f"📝 Alice · TEAM-071 added a note · #{lead['id']}\n\n{note}")
        self.assertTrue(all(len(p['text'].encode('utf-16-le')) // 2 <= 3500 for p in note_chunks))


if __name__ == '__main__':
    unittest.main()
