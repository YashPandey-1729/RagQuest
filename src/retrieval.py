"""Keyword search, optional semantic fusion, identity resolution, and threads."""
import json
import os
import re
from functools import lru_cache

from .config import INDEX, PROCESSED
from .ingestion import CHUNK_OVERLAP, readonly

STOP = set('a an the is are was were who what when where why how of for to in on at and or with from did does do this that which please tell me about'.split())


def terms(query):
    return list(dict.fromkeys(t for t in re.findall(r'[\w]+(?:[-.@:/][\w]+)*', query) if t.lower() not in STOP and len(t) > 1))[:30]


def include_page_context(db, hit):
    if hit['kind'] != 'DOC':
        return hit
    # Several indexed fragments can share the same page or section citation.
    pieces = db.execute(
        'SELECT text FROM rq_evidence WHERE citation=? AND id BETWEEN ? AND ? ORDER BY id',
        (hit['citation'], hit['id'] - 1, hit['id'] + 1),
    ).fetchall()
    if len(pieces) < 2:
        return hit
    combined = pieces[0][0]
    for (piece,) in pieces[1:]:
        if combined.endswith(piece[:CHUNK_OVERLAP]):
            combined += piece[CHUNK_OVERLAP:]
        else:
            combined += '\n\n' + piece
    limit = 4600
    start = max(0, min(combined.find(hit['text']), len(combined) - limit))
    return {**hit, 'text': combined[start:start + limit]}


@lru_cache(maxsize=2)
def embedding_model(name):
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(name)


@lru_cache(maxsize=2)
def reranker(name):
    from sentence_transformers import CrossEncoder
    return CrossEncoder(name)


def build_semantic():
    import numpy as np
    name = os.environ.get('EMBEDDING_MODEL')
    if not name:
        raise ValueError('Set EMBEDDING_MODEL first')
    with readonly(INDEX) as db:
        # Dense search targets language-rich sources; logs and rows retain exact keyword search.
        records = db.execute("SELECT id,text FROM rq_evidence WHERE kind IN ('DOC','EMAIL','SLACK') ORDER BY id").fetchall()
        commit = db.execute('SELECT manifest FROM rq_build').fetchone()[0]
    vectors = embedding_model(name).encode([r[1] for r in records], normalize_embeddings=True, show_progress_bar=True)
    np.savez_compressed(PROCESSED / 'semantic.npz', ids=np.array([r[0] for r in records]), vectors=vectors)
    (PROCESSED / 'semantic.json').write_text(json.dumps({'model': name, 'build': commit}), encoding='utf-8')


def search(question, limit=12, kind=None, since='', until='', semantic=True):
    notes = []
    with readonly(INDEX) as db:
        db.row_factory = __import__('sqlite3').Row
        aliases = db.execute('SELECT alias,entity_id FROM rq_entities').fetchall()
        expanded = question + ' ' + ' '.join({r['entity_id'] for r in aliases if r['alias'] in question.lower()})
        tokens = terms(expanded)
        if not tokens:
            return [], notes
        match = ' OR '.join('"' + token.replace('"', '""') + '"' for token in tokens)
        filters, params = [], [match]
        if kind:
            filters.append('e.kind=?'); params.append(kind)
        if since:
            filters.append('e.timestamp>=?'); params.append(since)
        if until:
            filters.append('e.timestamp<=?'); params.append(until)
        suffix = (' AND ' + ' AND '.join(filters)) if filters else ''
        rows = db.execute('SELECT e.*,bm25(rq_fts) AS score FROM rq_fts JOIN rq_evidence e ON e.id=rq_fts.rowid '
                          'WHERE rq_fts MATCH ?' + suffix + ' ORDER BY score LIMIT 60', params).fetchall()
        records = {r['id']: dict(r) for r in rows}
        scores = {r['id']: 1 / (60 + rank) for rank, r in enumerate(rows, 1)}
        # Exact record identity outranks incidental mentions in long logs or README examples.
        for token in tokens:
            if re.fullmatch(r'[A-Z]{1,8}-[A-Za-z0-9-]+', token):
                exact = db.execute('SELECT e.* FROM rq_evidence e WHERE (citation LIKE ? OR citation LIKE ?)' + suffix,
                                   ['%:' + token + ']', '%: ' + token + ']', *params[1:]]).fetchall()
                for row in exact:
                    records[row['id']] = dict(row)
                    scores[row['id']] = scores.get(row['id'], 0) + 1
        model_name = os.environ.get('EMBEDDING_MODEL')
        if semantic and model_name and not (kind or since or until):
            try:
                import numpy as np
                meta = json.loads((PROCESSED / 'semantic.json').read_text(encoding='utf-8'))
                current = db.execute('SELECT manifest FROM rq_build').fetchone()[0]
                if meta != {'model': model_name, 'build': current}:
                    raise ValueError('Semantic index is stale; rebuild it')
                with np.load(PROCESSED / 'semantic.npz', allow_pickle=False) as index:
                    vector = embedding_model(model_name).encode(question, normalize_embeddings=True)
                    order = np.argsort(index['vectors'] @ vector)[-40:][::-1]
                    ids = [int(index['ids'][i]) for i in order]
                for rank, record_id in enumerate(ids, 1):
                    scores[record_id] = scores.get(record_id, 0) + 1 / (60 + rank)
                    if record_id not in records:
                        records[record_id] = dict(db.execute('SELECT * FROM rq_evidence WHERE id=?', (record_id,)).fetchone())
            except (ImportError, OSError, ValueError) as exc:
                notes.append(f'Semantic search unavailable: {exc}. Using keyword search.')
        ranked = sorted(records.values(), key=lambda r: scores[r['id']], reverse=True)
        if os.environ.get('RERANKER_MODEL') and ranked:
            try:
                values = reranker(os.environ['RERANKER_MODEL']).predict([(question, r['text']) for r in ranked[:50]])
                ranked = [r for _, r in sorted(zip(values, ranked[:50]), key=lambda pair: float(pair[0]), reverse=True)]
            except (ImportError, OSError, ValueError) as exc:
                notes.append(f'Reranking unavailable: {exc}')
        selected, seen = [], set()
        for row in ranked:
            if row['citation'] not in seen:
                selected.append(row); seen.add(row['citation'])
            if len(selected) >= limit:
                break
        # Return nearby conversation context without replacing the strongest hits.
        if not (since or until):
            for hit in selected[:2].copy():
                if hit['thread']:
                    for row in db.execute('SELECT * FROM rq_evidence WHERE thread=? ORDER BY timestamp LIMIT 4', (hit['thread'],)):
                        if row['citation'] not in seen:
                            selected.append(dict(row)); seen.add(row['citation'])
        return [include_page_context(db, row) for row in selected], notes
