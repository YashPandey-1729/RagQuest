import json
import sqlite3
import unittest

from src.config import INDEX, RAW
from src.ingestion import chunks, readonly


class ChunkTests(unittest.TestCase):
    def test_chunks_preserve_end_and_overlap(self):
        parts = list(chunks('abcdefghijklmnop', size=8, overlap=2))
        self.assertEqual(parts, ['abcdefgh', 'ghijklmn', 'mnop'])


@unittest.skipUnless(INDEX.exists(), 'Run ingestion first')
class DatasetIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.db = readonly(INDEX)

    def tearDown(self):
        self.db.close()

    def test_all_files_accounted_for(self):
        report = json.loads(self.db.execute('SELECT manifest FROM rq_build').fetchone()[0])
        self.assertEqual(len(report['files']), len(list(RAW.rglob('*.*'))))
        self.assertFalse(report['warnings'])

    def test_every_message_has_citation(self):
        for file, field, kind in [('emails/emails.json', 'email_id', 'EMAIL'),
                                  ('slack/messages.json', 'message_id', 'SLACK')]:
            for record in json.loads((RAW / file).read_text(encoding='utf-8')):
                citation = f'[{kind}: {record[field]}]'
                self.assertIsNotNone(self.db.execute('SELECT id FROM rq_evidence WHERE citation=?', (citation,)).fetchone())

    def test_log_citations_resolve_to_original_lines(self):
        for file, metadata in self.db.execute("SELECT file,metadata FROM rq_evidence WHERE kind='LOG' ORDER BY id LIMIT 100"):
            record = json.loads(metadata)
            line = (RAW / file).read_text(encoding='utf-8-sig').splitlines()[record['source_line'] - 1]
            self.assertTrue(line.strip())

    def test_original_database_row_counts(self):
        with readonly(RAW / 'database/mwi_enterprise.db') as original:
            for (table,) in original.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                expected = original.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
                self.assertEqual(self.db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0], expected)


if __name__ == '__main__':
    unittest.main()
