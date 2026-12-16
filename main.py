"""Railway / Railpack entrypoint (root main.py is auto-detected)."""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure src/ layout works even if the package was not pip-installed yet.
_SRC = Path(__file__).resolve().parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cashflow.web import main  # noqa: E402

if __name__ == "__main__":
    main()
