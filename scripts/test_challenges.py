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
    text = re.sub(r'\\([_.*-])', r'\1', answer.replace('**', '').replace('`', ''))
    text = re.sub(r'(?<=\d),(?=\d{3}\b)', '', text)
    text = ' '.join(text.split())
    return [label for label, pattern in checks.items() if not re.search(pattern, text, re.IGNORECASE)]


def score_answer(case, result):
    answer = result['answer']
    absent = missing_facts(answer, case['answer_checks'])
    missing_citations = [group for group in case['answer_citations']
                         if not any(citation in answer for citation in group)]
    evidence = [{'citation': citation} for citation in result['retrieved_citations']]
    bad_citations = citation_errors(answer, evidence, result['executed_queries'])
    passed = (result['gold_sql_matches'] is not False and result['mode'] in ('structured', 'generated')
              and not (absent or missing_citations or bad_citations))
    return {**result, 'missing_facts': absent, 'missing_answer_citations': missing_citations,
            'invalid_answer_citations': bad_citations, 'passed': passed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='Allow Ollama when a question needs model generation')
    parser.add_argument('--cases', type=Path, default=ROOT / 'evaluation/challenge.jsonl', help='JSONL question set')
    parser.add_argument('--report', type=Path, help='Report path, updated after each question')
    args = parser.parse_args()
    load_dotenv(ROOT / '.env')
    if args.live and not configured():
        parser.error('Set OLLAMA_MODEL in .env before running live tests.')

    cases = [json.loads(line) for line in args.cases.read_text(encoding='utf-8').splitlines() if line.strip()]
    if not cases:
        parser.error('The question set is empty.')
    mode = 'live' if args.live else 'offline'
    destination = args.report or PROCESSED / f'{args.cases.stem}_{mode}.json'
    destination.parent.mkdir(parents=True, exist_ok=True)
    results = []
    for case in cases:
        start = perf_counter()
        gold_matches = None
        if 'sql' in case:
            rows = [list(row) for row in run_sql(case['sql'])['rows']]
            gold_matches = rows == case['rows']
        response = investigate(case['question'], use_model=args.live)
        evidence = response['evidence']
        citations = list(dict.fromkeys(record['citation'] for record in evidence))
        missing = [group for group in case['sources'] if not any(ref in citations for ref in group)]
        result = score_answer(case, {
            'id': case['id'], 'question': case['question'], 'reference_answer': case['expected'],
            'gold_sql_matches': gold_matches, 'missing_source_groups': missing,
            'retrieved_citations': citations, 'seconds': round(perf_counter() - start, 2),
            'answer': response['answer'], 'mode': response['mode'], 'notes': response['notes'],
            'executed_queries': response['calculations'],
        })
        results.append(result)
        temporary = destination.with_suffix(destination.suffix + '.tmp')
        temporary.write_text(json.dumps(results, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        temporary.replace(destination)
        print(f'{case["id"]}: {"PASS" if result["passed"] else "FAIL"} ({response["mode"]}, {result["seconds"]:.2f}s)',
              flush=True)
        if result['missing_facts']:
            print('  Missing or incorrect facts: ' + ', '.join(result['missing_facts']), flush=True)

    print(f'{sum(result["passed"] for result in results)}/{len(results)} passed. Report: {destination}')
    return int(not all(result['passed'] for result in results))


if __name__ == '__main__':
    raise SystemExit(main())
