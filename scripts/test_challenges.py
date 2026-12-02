"""Score investigation answers against independent facts and reference SQL."""

import argparse
import json
from pathlib import Path
import re
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv

from src.analytics import run_sql
from src.answering import citation_errors, configured, investigate
from src.config import PROCESSED, ROOT


def missing_facts(answer, checks):
    text = re.sub(r'(?<=\d),(?=\d{3}\b)', '', answer.replace('**', '').replace('`', ''))
    text = ' '.join(text.split())
    return [label for label, pattern in checks.items() if not re.search(pattern, text, re.IGNORECASE)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='Allow Ollama when a question needs model generation')
    args = parser.parse_args()
    load_dotenv(ROOT / '.env')
    if args.live and not configured():
        parser.error('Set OLLAMA_MODEL in .env before running live tests.')

    cases = [json.loads(line) for line in (ROOT / 'evaluation/challenge.jsonl').read_text(encoding='utf-8').splitlines()]
    results = []
    for case in cases:
        start = perf_counter()
        rows = [list(row) for row in run_sql(case['sql'])['rows']]
        response = investigate(case['question'], use_model=args.live)
        evidence = response['evidence']
        citations = list(dict.fromkeys(record['citation'] for record in evidence))
        missing = [group for group in case['sources'] if not any(ref in citations for ref in group)]
        absent = missing_facts(response['answer'], case['answer_checks'])
        missing_citations = [group for group in case['answer_citations']
                             if not any(citation in response['answer'] for citation in group)]
        bad_citations = citation_errors(response['answer'], evidence, response['calculations'])
        passed = (rows == case['rows'] and response['mode'] in ('structured', 'generated')
                  and not (absent or missing_citations or bad_citations))
        result = {
            'id': case['id'], 'question': case['question'], 'reference_answer': case['expected'],
            'gold_sql_matches': rows == case['rows'], 'missing_source_groups': missing,
            'retrieved_citations': citations, 'seconds': round(perf_counter() - start, 2),
            'answer': response['answer'], 'mode': response['mode'], 'notes': response['notes'],
            'executed_queries': response['calculations'], 'missing_facts': absent,
            'missing_answer_citations': missing_citations, 'invalid_answer_citations': bad_citations,
            'passed': passed,
        }
        results.append(result)
        print(f'{case["id"]}: {"PASS" if passed else "FAIL"} ({response["mode"]}, {result["seconds"]:.2f}s)',
              flush=True)
        if absent:
            print('  Missing or incorrect facts: ' + ', '.join(absent), flush=True)

    name = 'challenge_live.json' if args.live else 'challenge_offline.json'
    destination = PROCESSED / name
    destination.write_text(json.dumps(results, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f'{sum(result["passed"] for result in results)}/{len(results)} passed. Report: {destination}')
    return int(not all(result['passed'] for result in results))


if __name__ == '__main__':
    raise SystemExit(main())
