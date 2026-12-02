"""Fetch a pinned public dataset snapshot without requiring git submodules."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import urllib.request
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.config import RAW, PROCESSED

REPO = 'Application-Club-MNNIT/mwi_dataset'


def get(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'RagQuest/1.0'})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ref', default='main', help='Git commit SHA or branch')
    args = parser.parse_args()
    commit = json.loads(get(f'https://api.github.com/repos/{REPO}/commits/{args.ref}'))['sha']
    archive = zipfile.ZipFile(io.BytesIO(get(f'https://codeload.github.com/{REPO}/zip/{commit}')))
    RAW.mkdir(parents=True, exist_ok=True)
    manifest = {'repository': f'https://github.com/{REPO}', 'commit': commit, 'files': []}
    for item in archive.infolist():
        if item.is_dir():
            continue
        relative = Path(*Path(item.filename).parts[1:])
        target = (RAW / relative).resolve()
        if not target.is_relative_to(RAW.resolve()):
            raise ValueError('Unsafe archive member')
        payload = archive.read(item)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        manifest['files'].append({'path': relative.as_posix(), 'bytes': len(payload),
                                  'sha256': hashlib.sha256(payload).hexdigest()})
    PROCESSED.mkdir(parents=True, exist_ok=True)
    (PROCESSED / 'dataset_manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print(f"Fetched {len(manifest['files'])} files at {commit}")


if __name__ == '__main__':
    main()
