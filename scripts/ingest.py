import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.ingestion import build

if __name__ == '__main__':
    result = build()
    print(json.dumps({'files': len(result['files']), 'records': result['records'], 'warnings': result['warnings']}, indent=2))
