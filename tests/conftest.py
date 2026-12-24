import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("BOT_TOKEN", "123456789:" + "A" * 35)
os.environ.setdefault("API_ID", "1234567")
os.environ.setdefault("API_HASH", "a" * 32)
os.environ.setdefault("ADMIN_IDS", "111,222")
