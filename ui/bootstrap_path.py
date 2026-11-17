"""Make the project root (parent of this folder) importable, so `asterix_decoder` and `csv_export` can be found."""
import sys
from pathlib import Path

PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
