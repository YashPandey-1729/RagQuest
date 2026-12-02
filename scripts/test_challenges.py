"""Check gold SQL and evidence retrieval, or collect live answers for review."""

import argparse
import json
from pathlib import Path
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv

from src.analytics import run_sql
from src.answering import configured, investigate
from src.config import PROCESSED, ROOT
from src.retrieval import search


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='Send questions through the configured API')
    args = parser.parse_args()
    load_dotenv(ROOT / '.env')
    if args.live and not configured():
        parser.error('Configure a local Ollama model or hosted API in .env before running live tests.')

    cases = [json.loads(line) for line in (ROOT / 'evaluation/challenge.jsonl').read_text(encoding='utf-8').splitlines()]
    results = []
    for case in cases:
        start = perf_counter()
        rows = [list(row) for row in run_sql(case['sql'])['rows']]
        if args.live:
            response = investigate(case['question'])
            evidence = response['evidence']
        else:
            evidence, _ = search(case['question'])
        citations = list(dict.fromkeys(record['citation'] for record in evidence))
        missing = [group for group in case['sources'] if not any(ref in citations for ref in group)]
        result = {
            'id': case['id'], 'question': case['question'], 'reference_answer': case['expected'],
            'gold_sql_matches': rows == case['rows'], 'missing_source_groups': missing,
            'retrieved_citations': citations, 'seconds': round(perf_counter() - start, 2),
        }
        if args.live:
            result.update(answer=response['answer'], mode=response['mode'], notes=response['notes'],
                          executed_queries=response['calculations'])
        results.append(result)
        coverage = f'{len(case["sources"]) - len(missing)}/{len(case["sources"])} reference source groups' if case['sources'] else 'SQL reference'
        mode = f', {result["mode"]}' if args.live else ''
        print(f'{case["id"]}: gold SQL {"PASS" if result["gold_sql_matches"] else "FAIL"}, {coverage}{mode}', flush=True)

    name = 'challenge_live.json' if args.live else 'challenge_offline.json'
    destination = PROCESSED / name
    destination.write_text(json.dumps(results, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f'Report: {destination}')
    if args.live:
        print('Compare each answer and executed query with its reference before assigning an accuracy score.')
    return int(any(not result['gold_sql_matches'] or (args.live and result['mode'] != 'generated') for result in results))


if __name__ == '__main__':
    raise SystemExit(main())
