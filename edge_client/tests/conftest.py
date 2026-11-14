from __future__ import annotations

import sys
from pathlib import Path

EDGE_CLIENT_ROOT = Path(__file__).resolve().parents[1]
if str(EDGE_CLIENT_ROOT) not in sys.path:
    sys.path.insert(0, str(EDGE_CLIENT_ROOT))
