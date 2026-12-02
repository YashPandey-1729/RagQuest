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
MONTH_YEAR = re.compile(rf'\b({MONTH_PATTERN})\s+(\d{{4}})\b', re.IGNORECASE)
GIFT_TYPE = re.compile(r'\b(mega[-_ ]cheer|mwi[-_ ]gems|neon[-_ ]rose|star[-_ ]badge|super[-_ ]crown)\b')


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


def ranked_agencies(by_count=False, limit=1):
    metric = 'payout_count' if by_count else 'net_paise'
    ranking = f'ORDER BY {metric} DESC, agency_id'
    if limit == 1:
        ranking = f'WHERE {metric} = (SELECT MAX({metric}) FROM agency_totals) {ranking}'
    else:
        ranking += ' LIMIT ?'
    calculation = run_sql(f"""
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
        {ranking}
    """.strip(), parameters=(limit,) if limit > 1 else ())
    if not calculation['rows'] or calculation['truncated']:
        return None
    leaders = '\n'.join(f'{rank}. **{name} ({agency_id})** had **{count:,} PAID payouts** totaling '
                        f'**{inr(total)}** net. [CALC: 1]'
                        for rank, (agency_id, name, count, total) in enumerate(calculation['rows'], 1))
    criterion = 'paid payout count' if by_count else 'total net paid'
    return Investigation(f'Named agencies ranked by {criterion}, using current creator-to-agency assignments.\n\n'
                         + leaders, [calculation])


def postmortem_documents(incident_id):
    _, year, number = incident_id.split('-')
    return evidence_rows('file', [f'%/Incident_Postmortem_{year}_{number}_%.pdf'])


def incident_metadata(incident_id):
    return run_sql("""
        SELECT i.incident_id, e.name AS owner, i.owner_id, i.detected_at, i.notified_at,
               (unixepoch(i.notified_at) - unixepoch(i.detected_at)) / 60.0 AS minutes_to_notify
        FROM incidents AS i JOIN employees AS e ON e.emp_id = i.owner_id
        WHERE i.incident_id = ?
    """.strip(), parameters=(incident_id,))


def chat_postmortem_metrics(incident_id):
    documents = postmortem_documents(incident_id)
    trigger, root_page = extract(
        documents, r'traced the\s+latency spike to\s+([^:]+):\s*Hot-Key Partition Rebalance Loop:\s*(.*?)\s+CPU Saturation')
    mitigation, timeline_page = extract(documents, r'Mitigation Verified\s+(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)')
    latencies, metrics_page = extract(
        documents, r'p95\s+Chat Broadcast Latency\s+(\d+)\s*ms\s+(\d+)\s*ms\s+(\d+)\s*ms')
    if not (trigger and mitigation and latencies):
        return None
    metadata = incident_metadata(incident_id)
    if not metadata['rows']:
        return None
    _, owner, owner_id, *_ = metadata['rows'][0]
    baseline, peak, recovered = latencies.groups()
    cause = ' '.join(trigger[1].split())
    loop = ' '.join(trigger[2].split())
    return Investigation(
        f'**{owner} ({owner_id})** owned **{incident_id}**. [CALC: 1] '
        f'Mitigation was verified at **{mitigation[1]}**. {timeline_page["citation"]}\n\n'
        f'The trigger was {cause}. {root_page["citation"]} {loop} {root_page["citation"]}\n\n'
        f'p95 chat broadcast latency was **{baseline} ms** at baseline, **{peak} ms** at peak, '
        f'and **{recovered} ms** after recovery. {metrics_page["citation"]}',
        [metadata], [timeline_page, root_page, metrics_page],
    )


def incident_postmortem(incident_id):
    documents = postmortem_documents(incident_id)
    cause, cause_source = extract(documents, r'Immediate Cause:\s*(.*?)(?=\s+\d+\.\s+\w[^:\n]*:|\Z)')
    symptom, symptom_source = extract(documents, r'Symptom:\s*(.*?)\s+\d+\.\s+Immediate Cause:')
    resolution, resolution_source = extract(
        documents, r'(?:Full Resolution Time|Mitigation Time)\s+(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)')
    if not cause or not resolution:
        return None
    calculation = incident_metadata(incident_id)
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


def longest_notification_delay():
    calculation = run_sql("""
        WITH delays AS (
            SELECT i.incident_id, e.name AS owner, i.owner_id, i.detected_at, i.notified_at,
                   (unixepoch(i.notified_at) - unixepoch(i.detected_at)) / 60.0 AS minutes
            FROM incidents AS i JOIN employees AS e ON e.emp_id = i.owner_id
            WHERE i.notified_at IS NOT NULL
        )
        SELECT * FROM delays WHERE minutes = (SELECT MAX(minutes) FROM delays) ORDER BY incident_id
    """.strip())
    if not calculation['rows'] or calculation['truncated']:
        return None
    lines = [
        f'- **{incident}**, owned by **{owner} ({owner_id})**, was detected at **{detected}** '
        f'and notified at **{notified}**. The delay was **{minutes:g} minutes**. [CALC: 1]'
        for incident, owner, owner_id, detected, notified, minutes in calculation['rows']
    ]
    return Investigation('Longest recorded detection-to-notification delay in the incident register.\n\n'
                         + '\n'.join(lines), [calculation])


def reporting_chain(employee_id):
    calculation = run_sql("""
        SELECT e.name, e.emp_id, m.name AS manager, m.emp_id AS manager_id,
               b.name AS next_manager, b.emp_id AS next_manager_id
        FROM employees AS e
        LEFT JOIN employees AS m ON e.manager_id = m.emp_id
        LEFT JOIN employees AS b ON m.manager_id = b.emp_id
        WHERE e.emp_id = ?
    """.strip(), parameters=(employee_id,))
    if not calculation['rows']:
        return None
    name, employee, manager, manager_id, next_manager, next_id = calculation['rows'][0]
    first = f'**{manager} ({manager_id})**' if manager else 'no direct manager recorded'
    second = f'**{next_manager} ({next_id})**' if next_manager else 'no second manager recorded'
    return Investigation(f'**{name} ({employee})** → {first} → {second}. [CALC: 1]', [calculation])


def permission_at_midnight(permission_id, days):
    timestamps = [utc_day(day)[0] for day in sorted(days)]
    values = ', '.join('(?)' for _ in timestamps)
    calculation = run_sql(f"""
        WITH requested(at_utc) AS (VALUES {values})
        SELECT p.perm_id, e.name, p.emp_id, p.permission_scope, p.granted_at, p.revoked_at, q.at_utc,
               CASE WHEN q.at_utc >= p.granted_at AND (p.revoked_at IS NULL OR q.at_utc < p.revoked_at)
                    THEN 1 ELSE 0 END AS active
        FROM role_permissions AS p JOIN employees AS e ON e.emp_id = p.emp_id
        CROSS JOIN requested AS q
        WHERE p.perm_id = ?
        ORDER BY q.at_utc
    """.strip(), parameters=(*timestamps, permission_id))
    if not calculation['rows']:
        return None
    permission, name, employee, scope, granted, revoked, *_ = calculation['rows'][0]
    revocation = f'It was revoked at **{revoked}**.' if revoked else 'No revocation is recorded.'
    status = '\n'.join(f'- **{at}** — **{"active" if active else "inactive"}**. [CALC: 1]'
                       for *_, at, active in calculation['rows'])
    return Investigation(
        f'**{permission}** grants **{scope}** to **{name} ({employee})**. It was granted at **{granted}** '
        f'UTC. {revocation} [CALC: 1]\n\n{status}', [calculation],
    )


def transaction_lifecycle(transaction_id):
    calculation = run_sql("""
        SELECT source_line, gateway_ref, event_type, status, timestamp_utc,
               CAST(ROUND(amount_inr * 100) AS INTEGER) AS amount_paise, error_code
        FROM log_payment_gateway WHERE txn_id = ? ORDER BY timestamp_utc, source_line
    """.strip(), parameters=(transaction_id,))
    if not calculation['rows'] or calculation['truncated']:
        return None
    refs = list(dict.fromkeys(row[1] for row in calculation['rows'] if row[1]))
    title = f'**{transaction_id}** uses gateway reference **{", ".join(refs)}**. [CALC: 1]\n\n'
    lines = []
    for line, _, event, status, timestamp, paise, error in calculation['rows']:
        citation = f'[LOG: payment_gateway.csv:{line}]'
        amount = inr(paise) if paise is not None else 'amount not recorded'
        lines.append(f'- **{event}** at **{timestamp}** — {status}, {amount}'
                     + (f', error **{error}**' if error else '') + f'. {citation}')
    citations = [f'[LOG: payment_gateway.csv:{row[0]}]' for row in calculation['rows']]
    return Investigation(title + '\n'.join(lines), [calculation], evidence_rows('citation', citations))


def gateway_event_totals(status):
    calculation = run_sql("""
        SELECT event_type, COUNT(*) AS event_rows, COUNT(DISTINCT txn_id) AS transactions,
               SUM(CAST(ROUND(amount_inr * 100) AS INTEGER)) AS amount_paise
        FROM log_payment_gateway WHERE status = ?
        GROUP BY event_type ORDER BY event_type
    """.strip(), parameters=(status,))
    if not calculation['rows']:
        return None
    lines = [f'- **{event}** — **{events:,} rows**, **{transactions:,} distinct transactions**, '
             f'**{inr(amount)}** recorded. [CALC: 1]'
             for event, events, transactions, amount in calculation['rows']]
    return Investigation(f'**{status}** gateway lifecycle events across the full log.\n\n'
                         + '\n'.join(lines), [calculation])


def monthly_gift_leaders(month, item_type):
    next_month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    calculation = run_sql("""
        WITH totals AS (
            SELECT g.creator_id, c.handle, COUNT(*) AS gift_count, COUNT(DISTINCT g.viewer_id) AS viewers,
                   SUM(CAST(ROUND(g.amount_inr * 100) AS INTEGER)) AS amount_paise
            FROM log_gifting_events AS g LEFT JOIN creators AS c ON c.creator_id = g.creator_id
            WHERE g.item_type = ? AND g.timestamp_utc >= ? AND g.timestamp_utc < ?
            GROUP BY g.creator_id, c.handle
        )
        SELECT * FROM totals
        WHERE amount_paise = (SELECT MAX(amount_paise) FROM totals)
        ORDER BY creator_id
    """.strip(), parameters=(item_type, utc_day(month)[0], utc_day(next_month)[0]))
    if not calculation['rows'] or calculation['truncated']:
        return None
    lines = [f'- **{handle or creator} ({creator})** received **{count:,} gifts** from '
             f'**{viewers:,} distinct viewers**, totaling **{inr(total)}**. [CALC: 1]'
             for creator, handle, count, viewers, total in calculation['rows']]
    return Investigation(f'Highest total **{item_type}** in **{month:%Y-%m} UTC**.\n\n'
                         + '\n'.join(lines), [calculation])


RETENTION_ARTIFACTS = (
    ('auth_access.log', r'auth_access\.log', r'auth_access\.log|\bauth(?:entication| access)? logs?\b'),
    ('payment_gateway.csv', r'payment_gateway\.csv', r'payment_gateway\.csv|\bpayment gateway logs?\b'),
    ('Creator KYC scans', r'Creator KYC Scans', r'\b(?:creator )?KYC scans?\b'),
    ('cloud_acl_audit.json', r'cloud_acl_audit\.json', r'cloud_acl_audit\.json|\bcloud ACL audit logs?\b'),
    ('moderation_audit.log', r'moderation_audit\.log', r'moderation_audit\.log|\bmoderation audit logs?\b'),
)


def retention_schedule(question, evidence):
    page = next((row for row in evidence
                 if row['file'].endswith('/Data_Retention_and_Audit_Logging_Policy.pdf')
                 and 'Mandatory Retention & Immutability Schedule' in row['text']), None)
    if not page:
        return None
    requested = [(name, label) for name, label, alias in RETENTION_ARTIFACTS
                 if re.search(alias, question, re.IGNORECASE)]
    if not requested:
        return None
    storage = re.search(r'\bstorage(?: enforcement)?\b([^?]*)', question, re.IGNORECASE)
    if storage:
        targets = {name for name, _, alias in RETENTION_ARTIFACTS if re.search(alias, storage[1], re.IGNORECASE)}
        if targets != {'auth_access.log'}:
            return None

    schedule = page['text'].split('Mandatory Retention & Immutability Schedule', 1)[1]
    schedule = schedule.split('Strict Prohibition on Deletion', 1)[0]
    blocks = re.split(r'\n\s*\n', schedule)
    lines = []
    for name, label in requested:
        row = next((block.strip() for block in blocks if re.match(label, block.strip(), re.IGNORECASE)), None)
        columns = re.split(r' {2,}', row.splitlines()[0]) if row else []
        if len(columns) < 3 or not re.search(r'\b\d+\s+(?:days|years)\b', columns[1], re.IGNORECASE):
            return None
        line = f'- **{name}** has a minimum retention of **{columns[1]}**.'
        if storage and name == 'auth_access.log':
            vault = re.search(r'\bcentralized syslog vault\b', row, re.IGNORECASE)
            location = f' in the {vault[0]}' if vault else ''
            line += f' Storage enforcement is **{columns[2]}**{location}.'
        lines.append(f'{line} {page["citation"]}')
    return Investigation('\n'.join(lines), [], [page])


def match_investigation(question, evidence=()):
    """Route only questions with a scope that the matching calculation can honor."""
    query = question.lower()
    if ('policy' in query and evidence
            and re.search(r'\b(?:minimum retention|retention (?:periods?|durations?|times?|windows?)|how long)\b', query)
            and not re.search(r'\b(?:as of|before|after|previous|version)\b', query)
            and not (DATE_PATTERN.search(query) or MONTH_YEAR.search(query))):
        schedule = retention_schedule(question, evidence)
        if schedule:
            return schedule
    dates = dates_in(query)
    months = {date(int(year), MONTH_NUMBERS[month], 1) for month, year in MONTH_YEAR.findall(query)}
    creator_ids = set(re.findall(r'\bCR-\d+\b', question.upper()))
    incident_ids = set(re.findall(r'\bINC-\d{4}-\d+\b', question.upper()))
    employee_ids = set(re.findall(r'\bEMP-\d+\b', question.upper()))
    permission_ids = set(re.findall(r'\bPERM-\d+\b', question.upper()))
    txn_ids = set(re.findall(r'\bTXN-\d+\b', question.upper()))

    if (len(dates) == 1 and 'gateway' in query and 'captur' in query and 'successful' in query
            and re.search(r'\b(?:all|every)\b.{0,45}\b(?:events?|rows?)\b', query)
            and not re.search(r'\b(?:between|since|until|before|after|hours?|local time|IST|PST|EST)\b', question, re.I)
            and not creator_ids and not re.search(r'\b(?:TXN|PGW|EMP)-\d+\b', question, re.I)):
        return payment_reconciliation(dates.pop())
    count_rank = bool(re.search(r'\b(?:rank by (?:paid )?payout count|most paid payout rows)\b', query))
    top = re.search(r'\btop\s+(\d+)\b', query)
    if (not (dates or months or creator_ids) and re.search(r'\bagenc', query) and 'payout' in query
            and re.search(r'\bpaid\b', query)
            and (count_rank or re.search(r'\b(?:total|sum)\s+net\b', query))
            and re.search(r'\b(?:leads?|highest|largest|top|most)\b', query)
            and not re.search(r'\b(?:AG-\d+|Q[1-4]|monthly|quarterly|gross|after|before)\b', question, re.I)
            and (top or not re.search(r'\btop\s+agencies\b', query))):
        limit = int(top[1]) if top else 1
        if 1 <= limit <= 20:
            return ranked_agencies(count_rank, limit)
    if (len(incident_ids) == 1 and 'caus' in query and 'detect' in query
            and 'notif' in query and 'mitigat' in query):
        return incident_postmortem(incident_ids.pop())
    if (len(incident_ids) == 1 and 'p95' in query and 'chat' in query and 'latenc' in query
            and 'postmortem' in query and 'mitigat' in query):
        return chat_postmortem_metrics(incident_ids.pop())
    if len(creator_ids) == 1 and len(dates) == 1 and 'suspend' in query and 'strike' in query:
        return dmca_suspension(creator_ids.pop(), dates.pop())
    if (len(creator_ids) == 1 and not dates and 'partner' in query and 'watch' in query
            and 'kyc' in query and 'payout' in query):
        return partner_payout_eligibility(creator_ids.pop())
    if (not (dates or months or incident_ids or employee_ids) and 'incident' in query
            and 'longest' in query and 'detect' in query and 'notif' in query
            and not re.search(r'\b(?:SEV[- ]?[0-9]+|severity|after|before|during)\b', query, re.I)):
        return longest_notification_delay()
    if (len(employee_ids) == 1 and not (dates or months or permission_ids)
            and re.search(r"\b(?:manager['’]s manager|two levels? (?:above|up))\b", query)):
        return reporting_chain(employee_ids.pop())
    times = set(re.findall(r'(?<!\d)\d{2}:\d{2}(?::\d{2})?\b', query))
    if (len(permission_ids) == 1 and 1 <= len(dates) <= 8 and times <= {'00:00', '00:00:00'}
            and re.search(r'\b(?:00:00(?::00)?|midnight)\s+UTC\b', query, re.I)):
        return permission_at_midnight(permission_ids.pop(), dates)
    if (len(txn_ids) == 1 and not (dates or months) and 'gateway' in query and 'lifecycle' in query
            and not re.search(r'\b(?:after|before|between|since|until)\b', query)):
        return transaction_lifecycle(txn_ids.pop())
    if (not (dates or months or txn_ids) and 'gateway' in query and 'by event type' in query
            and re.search(r'\b(?:whole|full|entire) log\b', query)):
        status = re.search(r'\b(failed|success|successful)\s+events?\b', query)
        if status:
            return gateway_event_totals('FAILED' if status[1] == 'failed' else 'SUCCESS')
    if (len(months) == 1 and not (dates or creator_ids) and 'gifting log' in query
            and 'creator' in query and 'inr' in query and 'total' in query
            and re.search(r'\b(?:most|highest|leads?)\b', query)):
        items = {re.sub(r'[- ]', '_', item).upper() for item in GIFT_TYPE.findall(query)}
        if len(items) == 1:
            return monthly_gift_leaders(months.pop(), items.pop())
    return None
