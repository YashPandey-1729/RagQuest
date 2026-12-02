from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dotenv import load_dotenv
from src.config import ROOT
from src.retrieval import build_semantic

if __name__ == '__main__':
    load_dotenv(ROOT / '.env')
    build_semantic()
