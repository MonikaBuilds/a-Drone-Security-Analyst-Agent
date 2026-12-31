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
SITE_LAT = float(os.getenv("SITE_LAT", "37.6745"))
SITE_LON = float(os.getenv("SITE_LON", "-122.3925"))

# Explainable rule thresholds (all free, local, configurable)
AFTER_HOURS_START = int(os.getenv("AFTER_HOURS_START", "22"))  # 22:00 UTC inclusive
AFTER_HOURS_END = int(os.getenv("AFTER_HOURS_END", "6"))       # 05:59 UTC inclusive
LOITERING_MIN_FRAMES = int(os.getenv("LOITERING_MIN_FRAMES", "3"))
LOITERING_MIN_SECONDS = float(os.getenv("LOITERING_MIN_SECONDS", "60"))
REPEATED_SIGHTING_MIN_FRAMES = int(os.getenv("REPEATED_SIGHTING_MIN_FRAMES", "3"))

# Optional 100% free local LLM via Ollama (leave empty for deterministic grounded mode)
OLLAMA_URL = os.getenv("OLLAMA_URL", "").strip().rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2:3b").strip()
OLLAMA_TIMEOUT_SECONDS = float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "12"))

DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
