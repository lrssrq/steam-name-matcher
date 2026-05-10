import os
from dotenv import load_dotenv

load_dotenv()

DATABASE = os.getenv("DATABASE", "steam_names.db")
CHUNK_SIZE = 1000
LOG_LEVEL = os.getenv("LOG_LEVEL", "info")
STEAM_API_KEY = os.getenv("STEAM_API_KEY", "")
HTTP_PROXY = os.getenv("HTTP_PROXY", "http://127.0.0.1:10808")
USE_PROXY = os.getenv("USE_PROXY", "false").lower() not in ("false", "0", "no")
STEAM_TIMEOUT = 3
STEAM_RETRIES = 2


def get_db_path():
    return DATABASE
