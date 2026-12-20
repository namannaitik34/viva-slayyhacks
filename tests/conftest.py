import os
import sys
from pathlib import Path

# Tests always run offline in demo mode, whatever the developer's environment holds.
os.environ["VIVA_DEMO"] = "1"
os.environ.pop("VIVA_API_KEY", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
