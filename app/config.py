import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("SPARK_DATA_DIR", "./data/spark")).resolve()
CACHE_DIR = Path(os.environ.get("SPARK_CACHE_DIR", "./data/cache")).resolve()
BACKUP_DIR = DATA_DIR / "backups"
DB_PATH = DATA_DIR / "spark.db"
DATABASE_URL = f"sqlite:///{DB_PATH}"

TYPESENSE = {
    "host": os.environ.get("TYPESENSE_HOST", "localhost"),
    "port": int(os.environ.get("TYPESENSE_PORT", "8108")),
    "protocol": "http",
    "api_key": os.environ.get("TYPESENSE_API_KEY", ""),
}

for d in (DATA_DIR, CACHE_DIR, BACKUP_DIR):
    d.mkdir(parents=True, exist_ok=True)
