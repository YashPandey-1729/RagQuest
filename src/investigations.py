"""Answer common dataset investigations with source records and read-only SQL."""

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from .analytics import run_sql
from .config import INDEX
from .ingestion import readonly


@dataclass
class Investigation:
    answer: str
    calculations: list[dict]
    evidence: list[dict] = field(default_factory=list)


MONTHS = 'january february march april may june july august september october november december'.split()
MONTH_NUMBERS = {name: number for number, full in enumerate(MONTHS, 1) for name in (full, full[:3])}
MONTH_PATTERN = '|'.join(sorted(MONTH_NUMBERS, key=len, reverse=True))
DATE_PATTERN = re.compile(
    rf'\b(?P<iso>\d{{4}}-\d{{2}}-\d{{2}})\b'
    rf'|\b(?P<month_first>{MONTH_PATTERN})\s+(?P<day_second>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<year_last>\d{{4}})\b'
    rf'|\b(?P<day_first>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<month_second>{MONTH_PATTERN}),?\s+(?P<year_end>\d{{4}})\b',
    re.IGNORECASE,
)


def dates_in(question):
    dates = set()
    for match in DATE_PATTERN.finditer(question):
        if match['iso']:
            dates.add(date.fromisoformat(match['iso']))
        else:
            month = (match['month_first'] or match['month_second']).lower()
            dates.add(date(int(match['year_last'] or match['year_end']), MONTH_NUMBERS[month],
                           int(match['day_second'] or match['day_first'])))
    return dates


def utc_day(day):
    return f'{day.isoformat()}T00:00:00Z', f'{(day + timedelta(days=1)).isoformat()}T00:00:00Z'


def inr(paise):
    return f'₹{Decimal(paise) / 100:,.2f}'


def evidence_rows(field_name, values):
    # Only these two indexed evidence selectors are needed by the investigations.
    column = {'citation': 'citation = ?', 'file': 'file LIKE ?'}[field_name]
    with readonly(INDEX) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for value in values for row in
                db.execute(f'SELECT * FROM rq_evidence WHERE {column} ORDER BY id', (value,))]


def extract(rows, pattern):
    for row in rows:
        match = re.search(pattern, row['text'], flags=re.IGNORECASE | re.DOTALL)
        if match:
            return match, row
    return None, None


def payment_reconciliation(day):
    calculation = run_sql("""
        WITH successful AS (
            SELECT source_line, txn_id, timestamp_utc, event_type,
                   CAST(ROUND(amount_inr * 100) AS INTEGER) AS amount_paise
            FROM log_payment_gateway
            WHERE status = 'SUCCESS' AND timestamp_utc >= ? AND timestamp_utc < ?
        ), captures AS (
            SELECT amount_paise, ROW_NUMBER() OVER (
                PARTITION BY txn_id ORDER BY timestamp_utc, source_line
            ) AS capture_number
            FROM successful
            WHERE event_type = 'PAYMENT_CAPTURED' AND txn_id IS NOT NULL AND txn_id <> ''
        )
        SELECT
            (SELECT COUNT(*) FROM captures WHERE capture_number = 1) AS captured_transactions,
            (SELECT COALESCE(SUM(amount_paise), 0) FROM captures WHERE capture_number = 1) AS captured_paise,
            COUNT(*) AS successful_lifecycle_rows,
            COALESCE(SUM(amount_paise), 0) AS lifecycle_paise
        FROM successful
    """.strip(), parameters=utc_day(day))
    transactions, captured, event_rows, lifecycle = calculation['rows'][0]
    if not event_rows:
        return Investigation(f'The payment gateway log has no successful events on **{day} UTC**. [CALC: 1]',
                             [calculation])
    return Investigation(
        f'On **{day} UTC**, **{transactions:,} distinct transactions** had a successful '
        f'PAYMENT_CAPTURED event, totaling **{inr(captured)}**. The calculation counts the first '
        f'successful capture per transaction within the day. [CALC: 1]\n\n'
        f'Summing all successful lifecycle events would count **{event_rows:,} rows** and total '
        f'**{inr(lifecycle)}**. A single transaction can appear in multiple lifecycle events, '
        'so that total is not a captured-payment amount. [CALC: 1]',
        [calculation],
    )


def leading_agency():
    calculation = run_sql("""
        WITH agency_totals AS (
            SELECT a.agency_id, a.name, COUNT(*) AS payout_count,
                   SUM(CAST(ROUND(p.net_inr * 100) AS INTEGER)) AS net_paise
            FROM payouts AS p
            JOIN creators AS c ON c.creator_id = p.creator_id
            JOIN agencies AS a ON a.agency_id = c.agency_id
            WHERE p.status = 'PAID'
            GROUP BY a.agency_id, a.name
        )
        SELECT agency_id, name, payout_count, net_paise
        FROM agency_totals
        WHERE net_paise = (SELECT MAX(net_paise) FROM agency_totals)
        ORDER BY agency_id
    """.strip())
    if not calculation['rows'] or calculation['truncated']:
        return None
    leaders = '\n'.join(f'- **{name} ({agency_id})** — **{count:,} PAID payouts** totaling '
                        f'**{inr(total)}** net. [CALC: 1]'
                        for agency_id, name, count, total in calculation['rows'])
    return Investigation('Highest total net paid across named agencies, using current creator-to-agency assignments:\n\n'
                         + leaders, [calculation])


def incident_postmortem(incident_id):
    _, year, number = incident_id.split('-')
    documents = evidence_rows('file', [f'%/Incident_Postmortem_{year}_{number}_%.pdf'])
    cause, cause_source = extract(documents, r'Immediate Cause:\s*(.*?)(?=\s+\d+\.\s+\w[^:\n]*:|\Z)')
    symptom, symptom_source = extract(documents, r'Symptom:\s*(.*?)\s+\d+\.\s+Immediate Cause:')
    resolution, resolution_source = extract(
        documents, r'(?:Full Resolution Time|Mitigation Time)\s+(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)')
    if not cause or not resolution:
        return None
    calculation = run_sql("""
        SELECT i.incident_id, e.name AS owner, i.owner_id, i.detected_at, i.notified_at,
               (unixepoch(i.notified_at) - unixepoch(i.detected_at)) / 60.0 AS minutes_to_notify
        FROM incidents AS i JOIN employees AS e ON e.emp_id = i.owner_id
        WHERE i.incident_id = ?
    """.strip(), parameters=(incident_id,))
    if not calculation['rows'] or calculation['rows'][0][-1] is None:
        return None
    _, owner, owner_id, detected, notified, minutes = calculation['rows'][0]
    immediate_cause = ' '.join(cause[1].split())
    impact = f' {" ".join(symptom[1].split())} {symptom_source["citation"]}' if symptom else ''
    return Investigation(
        f'**{owner} ({owner_id})** owned **{incident_id}**. It was detected at **{detected}** '
        f'and users were notified at **{notified}**, **{minutes:g} minutes** later. [CALC: 1]\n\n'
        f'The postmortem records mitigation/full resolution at **{resolution[1]}**. '
        f'{resolution_source["citation"]}\n\n'
        f'**Immediate cause.** {immediate_cause} {cause_source["citation"]}{impact}',
        [calculation],
        [source for source in (cause_source, resolution_source, symptom_source) if source]
        + evidence_rows('citation', [f'[SQL: incidents:{incident_id}]']),
    )


def dmca_suspension(creator_id, day):
    rule, policy = extract(
        evidence_rows('file', ['%/Copyright_and_DMCA_Compliance_SOP.pdf']),
        r'Accumulation of (\d+) active copyright strikes within a rolling (\d+)-day window\s+'
        r'automatically triggers an immediate (\d+)-day channel suspension',
    )
    if not rule:
        return None
    threshold, window, policy_duration = map(int, rule.groups())
    audit = run_sql("""
        SELECT l.source_line, l.timestamp_utc, l.duration_days, l.active_strikes, l.strike_id, l.actor, c.handle
        FROM log_moderation_audit AS l JOIN creators AS c ON c.creator_id = l.target
        WHERE l.action = 'CHANNEL_SUSPEND' AND l.target = ?
          AND l.timestamp_utc >= ? AND l.timestamp_utc < ?
        ORDER BY l.timestamp_utc
    """.strip(), max_rows=2, parameters=(creator_id, *utc_day(day)))
    if len(audit['rows']) != 1:
        return None
    line, timestamp, duration, active_count, trigger, actor, handle = audit['rows'][0]
    if not trigger or not duration or active_count != str(threshold):
        return None
    # The triggering strike defines the policy lookback. Enforcement can occur later.
    strikes = run_sql("""
        SELECT d.strike_id, d.claimant, d.issued_at, d.status
        FROM dmca_strikes AS d JOIN dmca_strikes AS trigger ON trigger.strike_id = ?
        WHERE d.creator_id = ? AND d.status = 'ACTIVE' AND d.issued_at <= trigger.issued_at
          AND julianday(d.issued_at) >= julianday(trigger.issued_at) - ?
        ORDER BY d.issued_at, d.strike_id
    """.strip(), parameters=(trigger, creator_id, window))
    if len(strikes['rows']) != threshold or trigger not in {row[0] for row in strikes['rows']}:
        return None
    log_citation = f'[LOG: moderation_audit.log:{line}]'
    references = [log_citation, *(f'[SQL: dmca_strikes:{row[0]}]' for row in strikes['rows'])]
    strike_list = '\n'.join(f'- **{strike_id}** — {claimant}, issued {issued_at}. [CALC: 2]'
                            for strike_id, claimant, issued_at, _ in strikes['rows'])
    return Investigation(
        f'**{handle} ({creator_id})** was suspended after **{trigger}** brought the count to '
        f'**{threshold} active copyright strikes within {window} days**. The SOP calls for an automatic '
        f'**{policy_duration}-day suspension** at that threshold. {policy["citation"]} [CALC: 1]\n\n'
        f'{strike_list}\n\nThe moderation audit records enforcement at **{timestamp}** by '
        f'**{actor}** for **{duration} days**. {log_citation} [CALC: 1]',
        [audit, strikes], [policy] + evidence_rows('citation', references),
    )


def partner_payout_eligibility(creator_id):
    rule, policy = extract(
        evidence_rows('file', ['%/MWI_Creator_Monetization_Policy_v4.pdf']),
        r'Partner\s+Minimum\s+([\d,]+)\s+watch\s+VERIFIED KYC',
    )
    if not rule:
        return None
    minimum = int(rule[1].replace(',', ''))
    creator = run_sql("""
        SELECT creator_id, tier, watch_hours_q3, kyc_status
        FROM creators WHERE creator_id = ?
    """.strip(), parameters=(creator_id,))
    if not creator['rows'] or creator['rows'][0][1].lower() != 'partner':
        return None
    _, _, hours, status = creator['rows'][0]
    payouts = run_sql("""
        SELECT payout_id, status, paid_at FROM payouts WHERE creator_id = ? ORDER BY payout_id
    """.strip(), parameters=(creator_id,))
    if payouts['truncated']:
        return None
    paid = [row[0] for row in payouts['rows'] if row[1] == 'PAID' or row[2]]
    payout_list = '; '.join(f'{payout_id} is **{payout_status}**' + (f' (paid_at: {paid_at})' if paid_at else '')
                            for payout_id, payout_status, paid_at in payouts['rows'])
    payout_result = f'Recorded payout rows with a PAID status or a payment timestamp: {", ".join(paid)}.' if paid else (
        'No listed payout is PAID or has a payment timestamp.' if payout_list else 'The dataset lists no payout rows.')
    if any(row[1] == 'FROZEN' for row in payouts['rows']):
        payout_result += ' The payout statuses alone do not say why a payout was frozen.'
    return Investigation(
        f'**{creator_id}** has **{hours:,} Q3 watch hours** and **{status} KYC**. [CALC: 1] '
        f'The Partner policy requires **{minimum:,} quarterly watch hours** and **VERIFIED KYC**. '
        f'{policy["citation"]} The watch-hours requirement {"is met" if hours >= minimum else "is not met"} '
        f'and the KYC requirement {"is met" if status == "VERIFIED" else "is not met"}. '
        f'[CALC: 1] {policy["citation"]}\n\n'
        f'{payout_list + ". " if payout_list else ""}{payout_result} [CALC: 2]',
        [creator, payouts], [policy] + evidence_rows('citation', [f'[SQL: creators:{creator_id}]']),
    )


def match_investigation(question):
    """Route only questions with a scope that the matching calculation can honor."""
    query = question.lower()
    dates = dates_in(query)
    creator_ids = set(re.findall(r'\bCR-\d+\b', question.upper()))
    incident_ids = set(re.findall(r'\bINC-\d{4}-\d+\b', question.upper()))

    if (len(dates) == 1 and 'gateway' in query and 'captur' in query and 'successful' in query
            and re.search(r'\b(?:all|every)\b.{0,45}\b(?:events?|rows?)\b', query)
            and not re.search(r'\b(?:between|since|until|before|after|hours?|local time|IST|PST|EST)\b', question, re.I)
            and not creator_ids and not re.search(r'\b(?:TXN|PGW|EMP)-\d+\b', question, re.I)):
        return payment_reconciliation(dates.pop())
    if (not dates and not creator_ids and re.search(r'\bagenc', query) and 'payout' in query
            and 'net' in query and re.search(r'\bpaid\b', query) and re.search(r'\b(?:total|sum)\b', query)
            and re.search(r'\b(?:leads?|highest|largest|top|most)\b', query)
            and not re.search(r'\b(?:AG-\d+|Q[1-4]|monthly|quarterly|gross|after|before)\b', question, re.I)
            and not re.search(r'\btop\s+(?:[2-9]|\d{2,})\b', query)):
        return leading_agency()
    if (len(incident_ids) == 1 and 'caus' in query and 'detect' in query
            and 'notif' in query and 'mitigat' in query):
        return incident_postmortem(incident_ids.pop())
    if len(creator_ids) == 1 and len(dates) == 1 and 'suspend' in query and 'strike' in query:
        return dmca_suspension(creator_ids.pop(), dates.pop())
    if (len(creator_ids) == 1 and not dates and 'partner' in query and 'watch' in query
            and 'kyc' in query and 'payout' in query):
        return partner_payout_eligibility(creator_ids.pop())
    return None
