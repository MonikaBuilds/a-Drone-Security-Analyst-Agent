from pathlib import Path
import os

ROOT = Path(__file__).resolve().parent.parent
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

DATABASE_PATH = Path(os.getenv("DATABASE_PATH", ROOT / "data" / "security.db"))
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", ROOT / "data" / "uploads"))
_MODEL_VALUE = os.getenv("YOLO_MODEL", "").strip()
YOLO_MODEL = str((ROOT / _MODEL_VALUE).resolve()) if _MODEL_VALUE and not Path(_MODEL_VALUE).is_absolute() else _MODEL_VALUE
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "200"))
SIMULATION_INTERVAL_SECONDS = float(os.getenv("SIMULATION_INTERVAL_SECONDS", "4"))
SITE_LAT = float(os.getenv("SITE_LAT", "37.4220"))
SITE_LON = float(os.getenv("SITE_LON", "-122.0841"))

DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
