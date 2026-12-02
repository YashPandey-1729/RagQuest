import csv
import json
import sqlite3
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from scripts.test_challenges import missing_facts
from src.answering import investigate
from src.config import INDEX, RAW, ROOT
from src.investigations import match_investigation, payment_reconciliation, permission_at_midnight


class PaymentReconciliationTests(unittest.TestCase):
    def test_one_capture_per_transaction_and_only_successful_rows_in_utc_day(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / 'gateway.db'
            db = sqlite3.connect(database)
            try:
                db.execute('CREATE TABLE log_payment_gateway (source_line INTEGER PRIMARY KEY, txn_id TEXT, '
                           'timestamp_utc TEXT, event_type TEXT, status TEXT, amount_inr TEXT)')
                db.executemany('INSERT INTO log_payment_gateway VALUES (?,?,?,?,?,?)', [
                    (1, 'A', '2026-11-15T10:00:00Z', 'PAYMENT_CAPTURED', 'SUCCESS', '20.01'),
                    (2, 'A', '2026-11-15T09:00:00Z', 'PAYMENT_CAPTURED', 'SUCCESS', '10.01'),
                    (3, 'A', '2026-11-15T00:00:00Z', 'AUTH_INIT', 'SUCCESS', '10.01'),
                    (4, 'B', '2026-11-15T09:30:00Z', 'PAYMENT_CAPTURED', 'FAILED', '1.00'),
                    (5, 'B', '2026-11-15T11:00:00Z', 'PAYMENT_CAPTURED', 'SUCCESS', '5.99'),
                    (6, 'C', '2026-11-16T00:00:00Z', 'PAYMENT_CAPTURED', 'SUCCESS', '999.00'),
                    (7, 'D', '2026-11-14T23:59:59Z', 'PAYMENT_CAPTURED', 'SUCCESS', '100.00'),
                ])
                db.commit()
            finally:
                db.close()
            with patch('src.analytics.INDEX', database):
                answer = payment_reconciliation(date(2026, 11, 15))
                self.assertEqual(answer.calculations[0]['rows'], [(2, 1600, 4, 4602)])

    def test_explicit_hour_scope_cannot_run_whole_day_comparison(self):
        self.assertIsNone(match_investigation(
            'Compare successful gateway captures before 12:00 on 2026-10-02 with every successful event row.'))

    @unittest.skipUnless(INDEX.exists() and (RAW / 'logs/payment_gateway.csv').exists(), 'Run ingestion first')
    def test_paraphrased_comparison_on_another_date_matches_raw_log(self):
        question = ('For 2 October 2026 UTC, compare successful gateway captures and total INR '
                    'against all successful event rows.')
        answer = investigate(question, use_model=False)
        self.assertEqual(answer['mode'], 'structured')
        calculation = answer['calculations'][0]
        self.assertEqual(calculation['parameters'], ['2026-10-02T00:00:00Z', '2026-10-03T00:00:00Z'])

        with (RAW / 'logs/payment_gateway.csv').open(encoding='utf-8-sig', newline='') as source:
            rows = [row for row in csv.DictReader(source)
                    if row['timestamp_utc'].startswith('2026-10-02') and row['status'] == 'SUCCESS']
        captured = {}
        for row in sorted(rows, key=lambda event: event['timestamp_utc']):
            if row['event_type'] == 'PAYMENT_CAPTURED':
                captured.setdefault(row['txn_id'], Decimal(row['amount_inr']))
        expected = (len(captured), int(100 * sum(captured.values())),
                    len(rows), int(100 * sum(Decimal(row['amount_inr']) for row in rows)))
        self.assertEqual(calculation['rows'], [expected])

    def test_payment_benchmark_rejects_swapped_amounts(self):
        cases = (json.loads(line) for line in (ROOT / 'evaluation/challenge.jsonl').read_text(encoding='utf-8').splitlines())
        case = next(case for case in cases if case['id'] == 'payment-reconciliation')
        answer = ('On 2026-10-01 UTC, 50 distinct transactions totaled ₹562,416.00. '
                  'Summing all successful lifecycle events would count 196 rows and total ₹141,479.00. '
                  'A single transaction can appear in multiple lifecycle events.')
        self.assertCountEqual(missing_facts(answer, case['answer_checks']), ['captured INR', 'lifecycle INR'])

    def test_fact_check_accepts_markdown_escaped_log_names(self):
        checks = {'retention': r'auth_access\.log.{0,60}\b7 years\b'}
        self.assertEqual(missing_facts(r'**auth\_access.log** has 7 years of retention.', checks), [])


@unittest.skipUnless(INDEX.exists(), 'Run ingestion first')
class InvestigationTests(unittest.TestCase):
    def test_retention_period_comes_from_the_duration_column(self):
        result = investigate('Compare the minimum retention for cloud_acl_audit.json and creator KYC scans '
                             'under the Data Retention and Audit Logging Policy.', use_model=False)
        self.assertEqual(result['mode'], 'structured')
        self.assertIn('**cloud_acl_audit.json** has a minimum retention of **7 Years**', result['answer'])
        self.assertIn('**Creator KYC scans** has a minimum retention of **Active tenure + 5 Years**', result['answer'])
        self.assertNotIn('OCR', result['answer'])

    def test_chat_postmortem_points_to_distinct_trigger_and_telemetry_pages(self):
        result = investigate('For INC-2026-012, explain the postmortem trigger and mitigation time '
                             'with the p95 chat broadcast latencies.', use_model=False)
        self.assertEqual(result['mode'], 'structured')
        trigger = next(line for line in result['answer'].splitlines() if 'The trigger was' in line)
        metrics = next(line for line in result['answer'].splitlines() if line.startswith('p95 chat'))
        self.assertIn('45,000', trigger)
        self.assertIn('[DOC: Incident_Postmortem_2026_012_Chat.pdf#p1]', trigger)
        self.assertIn('[DOC: Incident_Postmortem_2026_012_Chat.pdf#p2]', metrics)

    def test_agency_ranking_respects_count_instead_of_net_value(self):
        base = 'Which named agency has the highest total net INR from PAID payouts?'
        by_amount = investigate(base, use_model=False)
        by_count = investigate('Which named agency has the most PAID payout rows? Rank by payout count.',
                               use_model=False)
        self.assertEqual(by_amount['calculations'][0]['rows'][0][:3], ('AG-11', 'MetroPulse Talent', 20))
        self.assertEqual(by_count['calculations'][0]['rows'][0][:3], ('AG-01', 'Apex Creators Guild', 25))

    def test_permission_becomes_inactive_at_exact_revocation(self):
        result = permission_at_midnight('PERM-0001', (date(2026, 8, 31), date(2026, 9, 1)))
        self.assertEqual([row[-2:] for row in result.calculations[0]['rows']],
                         [('2026-08-31T00:00:00Z', 1), ('2026-09-01T00:00:00Z', 0)])

    def test_mixed_hours_do_not_use_midnight_permission_lookup(self):
        self.assertIsNone(match_investigation(
            'Was PERM-0013 active at 00:00 UTC on 2026-11-17 and 09:00 UTC on 2026-11-18?'))

    def test_permission_lookup_does_not_interpret_a_full_month_as_one_day(self):
        self.assertIsNone(match_investigation('Was PERM-0013 active at midnight UTC in November 2026?'))
