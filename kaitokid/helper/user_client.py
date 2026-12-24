"""Client tài khoản người dùng (MTProto) dùng chung để gửi/tải file lớn.

Bot API chỉ gửi file tối đa 50MB. Khi gắn session tài khoản của Minh
(biến môi trường trên Render) thì bot gửi được file lớn hơn qua tài
khoản đó, và tải được file WAV lớn hơn 20MB.

Session đọc từ biến môi trường, theo thứ tự:
1. ``USER_SESSION`` — nếu đã đặt, ``kaitokid/__init__.py`` đã start sẵn
   client ``user`` lúc bot khởi động, dùng lại client đó.
2. ``WAVMP3_USER_SESSION`` — session riêng cho gửi file lớn, client
   được start lười (lazy) ở lần dùng đầu tiên, không nhận update.

Cả hai đều phải là session RIÊNG cho Render (Pyrogram StringSession).
Không dùng chung session với máy khác: một auth key chỉ dùng được cho
một client/IP, dùng chung sẽ đá nhau và có thể bị Telegram thu hồi.

File này không import gì từ ``kaitokid`` ở cấp module để tránh circular
import; client ``user`` được lấy bên trong hàm lúc chạy.
"""
import asyncio
import os
import time
from logging import getLogger

LOGGER = getLogger("KaitoKid")

# Giới hạn file gửi qua tài khoản người dùng (MTProto cho tới 2GB,
# nhưng đĩa/RAM Render free có hạn nên chặn ở mức này).
MAX_USER_UPLOAD = 300 * 1024 * 1024

_lazy_client = None
_lazy_lock = None
_last_fail_at = 0.0
_RETRY_COOLDOWN = 300  # giây; session lỗi thì 5 phút sau mới thử lại


def _session_string() -> str:
    return (
        os.environ.get("WAVMP3_USER_SESSION", "").strip()
        or os.environ.get("USER_SESSION", "").strip()
    )


def user_session_configured() -> bool:
    """Đã gắn session tài khoản người dùng chưa (chỉ kiểm tra env)."""
    return bool(_session_string())


async def get_user_client():
    """Trả client tài khoản người dùng đã start, hoặc None.

    None khi chưa gắn session, hoặc session lỗi (có cooldown thử lại,
    không khóa vĩnh viễn như trước). Không bao giờ raise.
    """
    global _lazy_client, _lazy_lock, _last_fail_at

    # USER_SESSION đã đặt -> kaitokid/__init__.py start sẵn client user.
    if os.environ.get("USER_SESSION", "").strip():
        try:
            from kaitokid import user as started_user

            if getattr(started_user, "me", None) is not None:
                return started_user
        except Exception as e:
            LOGGER.warning("user client (USER_SESSION) không dùng được: %s", e)
            return None

    if _lazy_client is not None:
        return _lazy_client
    session = _session_string()
    if not session:
        return None
    if time.monotonic() - _last_fail_at < _RETRY_COOLDOWN:
        return None

    if _lazy_lock is None:
        _lazy_lock = asyncio.Lock()
    async with _lazy_lock:
        if _lazy_client is not None:
            return _lazy_client
        try:
            from pyrogram import Client

            from kaitokid.vars import API_HASH, API_ID

            uc = Client(
                "kaitokid_user_files",
                api_id=API_ID,
                api_hash=API_HASH,
                session_string=session,
                no_updates=True,
            )
            await uc.start()
            me = await uc.get_me()
            LOGGER.info(
                "user client gửi file lớn đã start (id=%s)",
                getattr(me, "id", "?"),
            )
            _lazy_client = uc
            return uc
        except Exception as e:
            _last_fail_at = time.monotonic()
            LOGGER.warning("user client start lỗi (thử lại sau 5 phút): %s", e)
            return None


async def send_file_via_user(chat_id, path, kind="document", caption=None,
                             file_name=None, progress=None, **kwargs):
    """Gửi file qua tài khoản người dùng. Raise nếu không gửi được.

    kind: "video" | "audio" | "document". Tài khoản phải có mặt trong
    nhóm đích (hoặc chat riêng với người nhận) thì mới gửi được;
    không có mặt sẽ raise để nơi gọi báo đúng nguyên nhân/dự phòng.
    """
    uc = await get_user_client()
    if uc is None:
        raise RuntimeError(
            "chưa gắn session tài khoản người dùng "
            "(USER_SESSION/WAVMP3_USER_SESSION trên Render)"
        )
    if kind == "video":
        return await uc.send_video(
            chat_id, path, caption=caption, file_name=file_name,
            progress=progress, **kwargs,
        )
    if kind == "audio":
        return await uc.send_audio(
            chat_id, path, caption=caption, file_name=file_name,
            progress=progress, **kwargs,
        )
    return await uc.send_document(
        chat_id, path, caption=caption, file_name=file_name,
        progress=progress, **kwargs,
    )
