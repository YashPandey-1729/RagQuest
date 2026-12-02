import io
import json
import os
import sqlite3
import unittest
from unittest.mock import patch

from src.config import INDEX
from src.analytics import run_sql
from src.answering import citation_errors, complete, configured, investigate
from src.retrieval import search
from src.ingestion import readonly


@unittest.skipUnless(INDEX.exists(), 'Run ingestion first')
class ChatbotTests(unittest.TestCase):
    def test_database_context_closes_handle(self):
        with readonly(INDEX) as db:
            db.execute('SELECT 1')
        with self.assertRaises(sqlite3.ProgrammingError):
            db.execute('SELECT 1')

    def test_exact_entity_identity_beats_log_mentions(self):
        rows, _ = search('EMP-001', semantic=False)
        self.assertEqual(rows[0]['citation'], '[SQL: employees:EMP-001]')

    def test_names_resolve_to_employee(self):
        rows, _ = search('Who is Siddharth Kapoor?', semantic=False)
        self.assertIn('[SQL: employees:EMP-001]', [r['citation'] for r in rows])

    def test_one_document_citation_supplies_both_fragments_of_retention_schedule(self):
        rows, _ = search('Data Retention and Audit Logging Policy auth_access.log payment_gateway.csv KYC')
        source = next(row for row in rows if row['citation'] == '[DOC: Data_Retention_and_Audit_Logging_Policy.pdf#p1]')
        self.assertIn('auth_access.log', source['text'])
        self.assertIn('Active tenure + 5 Years', source['text'])
        self.assertEqual(sum(row['citation'] == source['citation'] for row in rows), 1)

    def test_type_and_time_filters_are_applied(self):
        rows, _ = search('EMP-001', kind='LOG', since='2026-11-01T00:00:00Z', until='2026-11-25T23:59:59Z')
        self.assertTrue(rows)
        self.assertTrue(all(r['kind'] == 'LOG' and '2026-11-01' <= r['timestamp'] <= '2026-11-25T23:59:59Z' for r in rows))

    def test_absent_entity_does_not_get_answer(self):
        with patch.dict(os.environ, {'OLLAMA_MODEL': ''}):
            result = investigate('XYZNONEXISTENT999999')
        self.assertEqual(result['evidence'], [])
        self.assertIn('No matching evidence', result['answer'])

    def test_writes_attachments_and_extensions_are_denied(self):
        for sql in ['DELETE FROM employees', 'DROP TABLE employees', "ATTACH DATABASE ':memory:' AS injected",
                    "SELECT load_extension('bad')", 'PRAGMA writable_schema=ON', 'SELECT * FROM rq_entities']:
            with self.subTest(sql=sql), self.assertRaises(sqlite3.Error):
                run_sql(sql)
        self.assertEqual(run_sql('SELECT COUNT(*) FROM employees')['rows'], [(60,)])

    def test_result_truncation_is_visible(self):
        result = run_sql('SELECT * FROM employees', max_rows=3)
        self.assertTrue(result['truncated'])
        self.assertEqual(len(result['rows']), 3)

    def test_readonly_sql_can_filter_log_timestamps_with_like(self):
        result = run_sql("SELECT COUNT(*) FROM log_payment_gateway WHERE timestamp_utc LIKE '2026-10-01%' AND status='SUCCESS'")
        self.assertEqual(result['rows'], [(196,)])

    def test_expensive_queries_are_interrupted(self):
        with self.assertRaises(sqlite3.OperationalError):
            run_sql('SELECT COUNT(*) FROM transactions a CROSS JOIN transactions b CROSS JOIN transactions c', timeout=0.001)

    def test_joins_work(self):
        result = run_sql("SELECT e.name,m.name FROM employees e JOIN employees m ON e.manager_id=m.emp_id WHERE e.emp_id='EMP-005'")
        self.assertEqual(len(result['rows']), 1)
        self.assertTrue(result['rows'][0][0].startswith('Divya'))

    def test_grounded_generation_workflow(self):
        with patch.dict(os.environ, {'OLLAMA_MODEL': 'test'}), patch(
                'src.answering.complete', side_effect=['{"queries":[],"sql":[]}',
                'Siddharth Kapoor is VP of Partnerships. [SQL: employees:EMP-001]']):
            result = investigate('Who is Siddharth Kapoor?')
        self.assertEqual(result['mode'], 'generated')
        self.assertIn('[SQL: employees:EMP-001]', result['answer'])

    def test_fabricated_citation_withholds_answer(self):
        with patch.dict(os.environ, {'OLLAMA_MODEL': 'test'}), patch(
                'src.answering.complete', side_effect=['{"queries":[],"sql":[]}',
                'An invented person. [EMAIL: EM-NONEXISTENT]']):
            result = investigate('Who is Siddharth Kapoor?')
        self.assertEqual(result['mode'], 'evidence')
        self.assertIn('validation failed', ' '.join(result['notes']))

    def test_markdown_escapes_do_not_invalidate_a_real_citation(self):
        question = 'What does the Data Retention and Audit Logging Policy say about auth_access.log?'
        answer = r'Seven years. [DOC: Data\_Retention\_and\_Audit\_Logging\_Policy.pdf#p1]'
        with patch.dict(os.environ, {'OLLAMA_MODEL': 'test'}), patch(
                'src.answering.complete', side_effect=['{"queries":[],"sql":[]}', answer]):
            result = investigate(question)
        self.assertEqual(result['mode'], 'generated')
        self.assertIn('[DOC: Data_Retention_and_Audit_Logging_Policy.pdf#p1]', result['answer'])

    def test_sql_aggregate_can_reference_executed_calculation(self):
        with patch.dict(os.environ, {'OLLAMA_MODEL': 'test'}), patch(
                'src.answering.complete', side_effect=['{"queries":[],"sql":["SELECT COUNT(*) FROM employees"]}',
                'The dataset contains 60 employees. [CALC: 1]']):
            result = investigate('How many employees are in the database?')
        self.assertEqual(result['mode'], 'generated')
        self.assertEqual(result['calculations'][0]['rows'], [(60,)])

    def test_ollama_failure_preserves_search(self):
        with patch.dict(os.environ, {'OLLAMA_MODEL': 'test'}), patch(
                'src.answering.complete', side_effect=RuntimeError('Service unavailable')):
            result = investigate('Who is Siddharth Kapoor?')
        self.assertTrue(result['evidence'])
        self.assertEqual(result['mode'], 'evidence')


class CitationTests(unittest.TestCase):
    def test_reference_validation(self):
        evidence = [{'citation': '[EMAIL: EM-0001]'}]
        self.assertEqual(citation_errors('Fact [EMAIL: EM-0001]', evidence), [])
        self.assertTrue(citation_errors('Fact [EMAIL: EM-9999]', evidence))
        self.assertTrue(citation_errors('Unsupported fact', evidence))

    def test_unexecuted_calculation_reference_is_rejected(self):
        self.assertTrue(citation_errors('Fact [CALC: 2]', [], [{'rows': [(60,)]}]))


class OllamaTests(unittest.TestCase):
    def test_local_planner_uses_ollama_json_schema(self):
        config = {'OLLAMA_MODEL': 'gemma4:e4b', 'OLLAMA_BASE_URL': 'http://127.0.0.1:11435',
                  'OLLAMA_CPU_ONLY': '1'}
        response = io.BytesIO(b'{"message":{"content":"{\\"sql\\": [], \\"queries\\": []}"}}')
        with patch.dict(os.environ, config), patch('urllib.request.urlopen', return_value=response) as request:
            self.assertTrue(configured())
            self.assertEqual(json.loads(complete('Plan in JSON', 'Question', True)), {'sql': [], 'queries': []})
        sent = request.call_args.args[0]
        self.assertEqual(sent.full_url, 'http://127.0.0.1:11435/api/chat')
        self.assertEqual(dict(sent.header_items()), {'Content-type': 'application/json'})
        payload = json.loads(sent.data)
        self.assertFalse(payload['think'])
        self.assertEqual(payload['options']['num_gpu'], 0)
        self.assertEqual(payload['format']['required'], ['queries', 'sql'])
