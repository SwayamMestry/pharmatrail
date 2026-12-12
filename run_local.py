"""Start a local Flask session with the two roles prepared by setup_local.py."""
import json
from pathlib import Path
import os
import sys

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root / "app"))


def configure():
    settings = json.loads((root / ".local.json").read_text())
    for key in ("SECRET_KEY", "VIEWER_DSN", "CURATOR_DSN"):
        os.environ[key] = settings[key]
    os.environ.pop("DATABASE_URL", None)
    return settings


if __name__ == "__main__":
    configure()
    from app import app
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5050)))
