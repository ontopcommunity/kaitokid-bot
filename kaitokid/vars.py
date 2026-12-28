import requests
import sys
from logging import getLogger
from os import environ

import dotenv

LOGGER = getLogger("KaitoKid")

dotenv.load_dotenv("config.env", override=True)

if API_ID := environ.get("API_ID", ""):
    API_ID = int(API_ID)
else:
    LOGGER.error("API_ID variable is missing! Exiting now")
    sys.exit(1)
API_HASH = environ.get("API_HASH", "")
if not API_HASH:
    LOGGER.error("API_HASH variable is missing! Exiting now")
    sys.exit(1)
BOT_TOKEN = environ.get("BOT_TOKEN", "")
if not BOT_TOKEN:
    LOGGER.error("BOT_TOKEN variable is missing! Exiting now")
    sys.exit(1)
DATABASE_URI = environ.get("DATABASE_URI") or environ.get("DATABASE_URL", "")
if not DATABASE_URI:
    LOGGER.error("DATABASE_URI (or DATABASE_URL) variable is missing! Exiting now")
    sys.exit(1)
if LOG_CHANNEL := environ.get("LOG_CHANNEL", ""):
    LOG_CHANNEL = int(LOG_CHANNEL)

else:
    LOGGER.error("LOG_CHANNEL variable is missing! Exiting now")
    sys.exit(1)
# Optional ENV
LOG_GROUP_ID = environ.get("LOG_GROUP_ID")
USER_SESSION = environ.get("USER_SESSION")
TZ = environ.get("TZ", "Asia/Ho_Chi_Minh")
COMMAND_HANDLER = environ.get("COMMAND_HANDLER", "! / .").split()
SUDO = list(
    {
        int(x)
        for x in environ.get(
            "SUDO",
            "",
        ).split()
    }
)
SUPPORT_CHAT = environ.get("SUPPORT_CHAT", "chatcongnghelo")
AUTO_RESTART = environ.get("AUTO_RESTART", False)

## Config For AUtoForwarder
# Forward From Chat ID
FORWARD_FROM_CHAT_ID = list(
    {
        int(x)
        for x in environ.get(
            "FORWARD_FROM_CHAT_ID",
            "",
        ).split()
    }
)
# Forward To Chat ID
FORWARD_TO_CHAT_ID = list(
    {int(x) for x in environ.get("FORWARD_TO_CHAT_ID", "").split()}
)
FORWARD_FILTERS = list(set(environ.get("FORWARD_FILTERS", "video document").split()))
BLOCK_FILES_WITHOUT_EXTENSIONS = bool(
    environ.get("BLOCK_FILES_WITHOUT_EXTENSIONS", True)
)
BLOCKED_EXTENSIONS = list(
    set(
        environ.get(
            "BLOCKED_EXTENSIONS",
            "html htm json txt php gif png ink torrent url nfo xml xhtml jpg",
        ).split()
    )
)
MINIMUM_FILE_SIZE = environ.get("MINIMUM_FILE_SIZE")
CURRENCY_API = environ.get("CURRENCY_API")
# Kiểm duyệt tự động (/baocao, /scam): khóa model phân tích và nhóm
# Báo Cáo Scam nhận tin chuyển tiếp. Không có khóa thì lệnh báo trục
# trặc rõ ràng trong log, bot vẫn chạy bình thường.
GEMINI_API_KEY = environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
SCAM_REPORT_CHAT_ID = environ.get("SCAM_REPORT_CHAT_ID", "")
SCAM_REPORT_CHAT_ID = int(SCAM_REPORT_CHAT_ID) if SCAM_REPORT_CHAT_ID else None
SCAM_REPORT_LINK = environ.get("SCAM_REPORT_LINK", "")
SCAM_CHANNEL_LINK = environ.get("SCAM_CHANNEL_LINK", "")
SCAM_CHANNEL_ID = environ.get("SCAM_CHANNEL_ID", "")
SCAM_CHANNEL_ID = int(SCAM_CHANNEL_ID) if SCAM_CHANNEL_ID else None