"""Build a local index while retaining original source locations."""
import csv
import hashlib
import io
import json
import re
import sqlite3
from pathlib import Path

from .config import RAW, PROCESSED, INDEX


class ReadOnlyConnection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, factory=ReadOnlyConnection)


CHUNK_OVERLAP = 250


def chunks(text, size=2200, overlap=CHUNK_OVERLAP):
    text = text.strip()
    for start in range(0, len(text), size - overlap):
        yield text[start:start + size]
        if start + size >= len(text):
            break


def build(raw=RAW, output=INDEX):
    raw, output = Path(raw), Path(output)
    manifest_path = raw.parent / 'processed' / 'dataset_manifest.json'
    if not manifest_path.exists():
        raise FileNotFoundError('Fetch the dataset first: python scripts/fetch_dataset.py')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    # Verify every input before replacing a previously usable index.
    for entry in manifest['files']:
        path = raw / entry['path']
        if hashlib.sha256(path.read_bytes()).hexdigest() != entry['sha256']:
            raise ValueError(f"Dataset checksum mismatch: {entry['path']}")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix('.building')
    db = sqlite3.connect(temporary)
    with readonly(raw / 'database/mwi_enterprise.db') as source:
        source.backup(db)
    db.executescript('''
        CREATE TABLE rq_evidence (
          id INTEGER PRIMARY KEY, citation TEXT NOT NULL, kind TEXT NOT NULL,
          file TEXT NOT NULL, text TEXT NOT NULL, timestamp TEXT, thread TEXT,
          metadata TEXT NOT NULL);
        CREATE INDEX rq_citation ON rq_evidence(citation);
        CREATE INDEX rq_thread ON rq_evidence(thread);
        CREATE VIRTUAL TABLE rq_fts USING fts5(text, content='rq_evidence', content_rowid='id');
        CREATE TABLE rq_entities (alias TEXT, entity_id TEXT);
    ''')
    report = {'commit': manifest['commit'], 'files': [], 'warnings': []}

    def add(citation, kind, file, text, timestamp='', thread='', metadata=None, split=False):
        for part in chunks(text) if split else [text]:
            if part.strip():
                db.execute('INSERT INTO rq_evidence VALUES(NULL,?,?,?,?,?,?,?)',
                           (citation, kind, file, part, timestamp, thread, json.dumps(metadata or {})))

    # Index source rows and create identity aliases without altering original tables.
    tables = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'rq_%'").fetchall()
    for (table,) in tables:
        info = db.execute(f'PRAGMA table_info("{table}")').fetchall()
        columns = [r[1] for r in info]
        primary = next(r[1] for r in info if r[5])
        for row in db.execute(f'SELECT * FROM "{table}"').fetchall():
            record = dict(zip(columns, row))
            add(f'[SQL: {table}:{record[primary]}]', 'SQL', 'database/mwi_enterprise.db',
                table + ' ' + json.dumps(record, ensure_ascii=False), metadata=record)
            if table in ('employees', 'creators', 'agencies', 'projects'):
                for key in ('name', 'email', 'handle', 'workstation_ip'):
                    if record.get(key):
                        db.execute('INSERT INTO rq_entities VALUES(?,?)', (str(record[key]).lower(), record[primary]))

    for entry in manifest['files']:
        relative = entry['path']
        path = raw / relative
        before = db.execute('SELECT count(*) FROM rq_evidence').fetchone()[0]
        if relative.startswith('database/'):
            pass
        elif relative.startswith('logs/'):
            text = path.read_text(encoding='utf-8-sig')
            lines = text.splitlines()
            parsed = []
            if path.suffix == '.csv':
                reader = csv.DictReader(io.StringIO(text))
                previous_line = 1
                for row in reader:
                    # csv.reader.line_num tracks physical lines, including multiline fields.
                    parsed.append((previous_line + 1, row))
                    previous_line = reader.line_num
            else:
                for number, line in enumerate(lines, 1):
                    if not line.strip():
                        continue
                    if path.suffix == '.json':
                        row = json.loads(line)  # This dataset's JSON audit is JSONL.
                    else:
                        row = {'timestamp_utc': line.split()[0], **dict(re.findall(r'(\w+)=([^\s]+)', line))}
                    parsed.append((number, row))
            keys = sorted({key for _, row in parsed for key in row})
            table = 'log_' + path.stem
            def quote(value):
                return '"' + value.replace('"', '""') + '"'
            definition = ','.join(quote(k) + ' TEXT' for k in keys)
            db.execute(f'CREATE TABLE {quote(table)} (source_line INTEGER PRIMARY KEY, {definition})')
            for number, row in parsed:
                values = [json.dumps(row[k]) if isinstance(row.get(k), (dict, list)) else row.get(k) for k in keys]
                db.execute(f'INSERT INTO {quote(table)} VALUES ({",".join("?" for _ in range(len(keys)+1))})', [number, *values])
                add(f'[LOG: {path.name}:{number}]', 'LOG', relative,
                    path.stem + ' ' + json.dumps(row, ensure_ascii=False) + '\n' + lines[number-1],
                    row.get('timestamp_utc', ''), metadata={'source_line': number, **row})
        elif relative in ('emails/emails.json', 'slack/messages.json'):
            is_email = relative.startswith('emails/')
            for row in json.loads(path.read_text(encoding='utf-8')):
                kind = 'EMAIL' if is_email else 'SLACK'
                key = row['email_id' if is_email else 'message_id']
                thread = row['thread_id'] if is_email else row['channel_id'] + ':' + (row.get('thread_ts') or row['timestamp_utc'])
                add(f'[{kind}: {key}]', kind, relative, json.dumps(row, ensure_ascii=False),
                    row.get('timestamp_utc', ''), kind + ':' + thread, row, split=True)
        elif path.suffix == '.pdf':
            import pymupdf
            with pymupdf.open(path) as document:
                for number, page in enumerate(document, 1):
                    text = page.get_text(sort=True)
                    if not text.strip():
                        report['warnings'].append(f'{relative} page {number}: empty text; OCR required')
                    add(f'[DOC: {path.name}#p{number}]', 'DOC', relative,
                        path.stem + '\n' + text, metadata={'page': number}, split=True)
        elif path.suffix == '.docx':
            from docx import Document
            document = Document(path)
            # Stable source-order paragraph/table numbering, also exposed in the evidence browser.
            for number, item in enumerate(document.iter_inner_content(), 1):
                text = item.text if hasattr(item, 'text') else '\n'.join(' | '.join(c.text for c in r.cells) for r in item.rows)
                add(f'[DOC: {path.name}#block-{number}]', 'DOC', relative,
                    path.stem + '\n' + text, metadata={'block': number}, split=True)
        elif path.suffix in ('.md', '.txt'):
            text = path.read_text(encoding='utf-8-sig')
            for number, section in enumerate(re.split(r'(?m)(?=^#{1,6} )', text), 1):
                add(f'[DOC: {path.name}#section-{number}]', 'DOC', relative,
                    path.stem + '\n' + section, metadata={'section': number}, split=True)
        elif relative.startswith('slack/'):
            # Directory metadata is searchable as context; do not invent message IDs.
            for row in json.loads(path.read_text(encoding='utf-8')):
                if row.get('emp_id'):
                    for key in ('user_id', 'display_name', 'name', 'email'):
                        if row.get(key):
                            db.execute('INSERT INTO rq_entities VALUES(?,?)', (str(row[key]).lower(), row['emp_id']))
        else:
            raise ValueError(f'Unhandled input: {relative}')
        count = db.execute('SELECT count(*) FROM rq_evidence').fetchone()[0] - before
        report['files'].append({'path': relative, 'evidence_records': count,
                                 'status': 'directory' if relative.startswith('slack/') and relative != 'slack/messages.json' else 'indexed'})
    db.execute("INSERT INTO rq_fts(rq_fts) VALUES('rebuild')")
    report['records'] = db.execute('SELECT count(*) FROM rq_evidence').fetchone()[0]
    db.execute('CREATE TABLE rq_build (manifest TEXT)')
    db.execute('INSERT INTO rq_build VALUES (?)', (json.dumps(report),))
    db.commit()
    db.close()
    temporary.replace(output)
    (output.parent / 'ingestion_report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    return report
