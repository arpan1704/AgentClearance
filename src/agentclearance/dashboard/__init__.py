"""The dashboard: a web UI and read API over stored runs (see docs/design/dashboard.md).

`store`, `views` and `export` have no web dependencies. `api` needs the optional extra:
pip install 'agentclearance[dashboard]'.
"""

from pathlib import Path

# The built web UI (web/ → npm run build). Absent in a source checkout until it is built.
STATIC_DIR = Path(__file__).parent / "static"
