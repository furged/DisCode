import os
import sys

os.environ.setdefault("GEMINI_API_KEY", "test")

INDEXER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "indexer"))
if INDEXER_DIR not in sys.path:
    sys.path.insert(0, INDEXER_DIR)
