"""Measure source retrieval on a small development smoke set, not answer accuracy."""
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.config import ROOT, PROCESSED
from src.retrieval import search


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--questions', type=Path, default=ROOT / 'evaluation/development.jsonl')
    args = parser.parse_args()
    results = []
    for line in args.questions.read_text(encoding='utf-8').splitlines():
        case = json.loads(line)
        start = time.perf_counter()
        records, notes = search(case['question'], limit=12, semantic=False)
        passed = any(case['citation_contains'] in r['citation'] for r in records)
        results.append({**case, 'passed': passed, 'latency_ms': round((time.perf_counter()-start)*1000, 1)})
    report = {'metric': 'Expected source present in keyword top-12 plus thread expansion',
              'passed': sum(r['passed'] for r in results), 'total': len(results), 'cases': results,
              'limitations': 'Small development smoke set. Does not measure generated-answer correctness, citation entailment, or hidden quiz performance.'}
    PROCESSED.mkdir(parents=True, exist_ok=True)
    (PROCESSED / 'evaluation_report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2))
    return 0 if report['passed'] == report['total'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
