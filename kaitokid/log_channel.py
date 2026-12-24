"""Gửi log về kênh log (LOG_CHANNEL) nhanh và không chặn handler.

Vấn đề cũ: mọi chỗ gửi log đều `await` trực tiếp, mà lỗi còn ghi file
rồi upload document + tải ảnh ngoài — nên log về kênh rất chậm và làm
chậm luôn cả lệnh đang chạy. Giờ log được gửi fire-and-forget qua
asyncio.create_task: lệnh trả lời người dùng ngay, log bay về kênh
ngay sau đó. Lỗi gửi log không bao giờ làm hỏng handler.
"""
import asyncio
import hashlib
import re
import time
from datetime import datetime, timezone
from logging import getLogger

from kaitokid.vars import LOG_CHANNEL

LOGGER = getLogger("KaitoKid")


def vn_now() -> str:
    """Giờ VN dạng 28/11/2026 20:45:12."""
    tz = timezone.utc
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("Asia/Ho_Chi_Minh")
    except Exception:
        pass
    return datetime.now(tz).strftime("%d/%m/%Y %H:%M:%S")


# Chống lặp tin log: cùng một nội dung (bỏ dòng giờ VN, vì giờ đổi theo
# giây nên hai tin giống hệt nhau vẫn khác chuỗi) chỉ gửi 1 lần trong
# cửa sổ này. Lặp thường do một lỗi bị hai lớp decorator cùng ghi log,
# hoặc handler chạy trùng; dedupe ở đây chặn mọi đường gửi.
_DEDUPE_WINDOW = 60.0
_recent_logs: dict[str, float] = {}


def _dedupe_key(text: str) -> str:
    normalized = re.sub(r"🕐[^<\n]*", "", text)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return hashlib.sha256(normalized.encode("utf-8", "ignore")).hexdigest()


def _is_duplicate_log(text: str) -> bool:
    now = time.monotonic()
    # Dọn khóa cũ để dict không phình theo thời gian chạy.
    for key in [k for k, ts in _recent_logs.items()
                if now - ts >= _DEDUPE_WINDOW]:
        del _recent_logs[key]
    key = _dedupe_key(text)
    if key in _recent_logs:
        return True
    _recent_logs[key] = now
    return False


async def _send_log(client, text: str) -> None:
    try:
        await client.send_message(
            LOG_CHANNEL, text, disable_web_page_preview=True
        )
    except Exception as e:
        LOGGER.warning(f"Không gửi được log về kênh: {e}")


def send_log(client, text: str) -> None:
    """Gửi log về kênh ngay, không chờ (fire-and-forget), chống trùng."""
    if _is_duplicate_log(text):
        LOGGER.debug("Bỏ qua log trùng trong %ss", int(_DEDUPE_WINDOW))
        return
    try:
        asyncio.create_task(_send_log(client, text))
    except Exception as e:
        LOGGER.warning(f"Không tạo được task gửi log: {e}")


def log_block(title: str, lines: list[str]) -> str:
    """Đóng gói log thành 1 blockquote gọn, đẹp, có giờ VN."""
    body = "\n".join(lines)
    return (
        f"<blockquote expandable>{title}\n{body}\n"
        f"🕐 {vn_now()}</blockquote>"
    )


def log_error_block(title: str, lines: list[str], code: str) -> str:
    """Log lỗi: blockquote thông tin + khối mã nguồn (bash) cho traceback.

    Dùng cho log lỗi gửi về kênh: phần thông tin gọn trong trích dẫn,
    đoạn mã lỗi hiện dạng khối code để đọc cho dễ.
    """
    import html as _html

    info = log_block(title, lines)
    code = _html.escape(code.strip())
    if not code:
        return info
    return f"{info}\n<pre language=\"bash\">{code}</pre>"


async def _delete_later(client, chat_id: int, msg_id: int, delay: int) -> None:
    await asyncio.sleep(delay)
    try:
        await client.delete_messages(chat_id, msg_id, revoke=True)
    except Exception as e:
        LOGGER.debug(f"Không xóa được tin (đã xóa rồi?): {e}")


def delete_after(client, chat_id: int, msg_id: int, delay: int = 120) -> None:
    """Xóa một tin nhắn sau N giây (cho mọi người, revoke=True).

    Dùng cho tin báo lỗi gửi cho người dùng: hiện 2 phút rồi tự biến mất.
    """
    try:
        asyncio.create_task(_delete_later(client, chat_id, msg_id, delay))
    except Exception as e:
        LOGGER.warning(f"Không tạo được task xóa tin: {e}")
