"""
Media Downloader — dán link là bot gửi nhạc/video.

- Link SoundCloud -> lấy info + file nhạc qua API apisynthesis
  (repo ontopcommunity/apisynthesis, deploy apisynthesis-liard.vercel.app).
- Link TikTok -> lấy info + video không watermark qua API repo Tiktok
  (repo ontopcommunity/Tiktok, deploy tiktokvippro-sigma.vercel.app).
- Link video nền tảng khác (YouTube, Instagram, Facebook, X, ...) ->
  tải video qua API studiointernet (repo ontopcommunity/studiointernet-,
  deploy superinternetapi-tau.vercel.app, backend gendownload.com) — lấy
  link stream chất lượng cao nhất rồi tải về gửi. yt-dlp chỉ còn là
  fallback khi API lỗi.
- /tiktok {username} -> thông tin tài khoản TikTok.

Toàn bộ caption đều dùng định dạng trích dẫn (blockquote) + nút
inline "Mở link" dẫn tới link gốc.
"""

import asyncio
import html
import logging
from logging import getLogger
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import quote, urlparse

import aiohttp
from pyrogram import enums, filters
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

from kaitokid import app
from kaitokid.core.decorator.errors import capture_err
from kaitokid.helper.functions import bq
from kaitokid.helper.image_cards import make_info_card
from kaitokid.helper.upload_progress import send_with_progress
from kaitokid.helper.user_client import (
    MAX_USER_UPLOAD,
    send_file_via_user,
    user_session_configured,
)
from kaitokid.log_channel import log_block, send_log
from kaitokid.vars import COMMAND_HANDLER

LOGGER = getLogger("KaitoKid")

__MODULE__ = "TảiNhạcVideo"
__HELP__ = """
<blockquote>🎵 <b>Tải nhạc & video bằng link</b>
Dán link SoundCloud -> bot gửi file nhạc kèm tên bài + tác giả.
Dán link TikTok -> bot gửi video không watermark kèm thông tin video.
Dán link TikTok ảnh (Photo Mode) -> bot gửi album ảnh, bấm nút "🎵 Lấy file âm thanh" để tải nhạc nền.
Dán link YouTube / Facebook / Instagram / X / ... -> bot gửi video chất lượng cao.
<b>/tiktok {username}</b> - Xem thông tin tài khoản TikTok, trả về thẻ ảnh riêng (avatar + tên + follower + video).

Mọi lệnh đều chạy được với cả 3 đầu / . ! (ví dụ: /tiktok, .tiktok, !tiktok).</blockquote>
"""

APISYNTHESIS_BASE = os.getenv(
    "APISYNTHESIS_API_URL", "https://apisynthesis-liard.vercel.app/api"
).rstrip("/")
TIKTOK_API_BASE = os.getenv(
    "TIKTOK_API_URL", "https://tiktokvippro-sigma.vercel.app/api"
).rstrip("/")

# Cache nhạc nền của bài TikTok ảnh: post_id -> {"music": url, "title": title}.
# Nút "🎵 Lấy file âm thanh" dùng lại khi bấm; cache mất khi bot khởi động lại
# (lúc đó bấm nút sẽ báo hết hạn, gửi lại link là được).
TT_AUDIO_CACHE = {}
# API tải video đa nền tảng (repo ontopcommunity/studiointernet-,
# backend gendownload.com). POST /api/extract {url} -> info + formats.
STUDIOINTERNET_API = os.getenv(
    "STUDIOINTERNET_API_URL", "https://superinternetapi-tau.vercel.app/api"
).rstrip("/")

# Telegram Bot API giới hạn file gửi 50MB, để dư 2MB.
MAX_FILE_SIZE = 48 * 1024 * 1024


class _SendFailed(Exception):
    """Đã tải được file nhưng gửi không được (khác lỗi tải/API).

    Nơi gọi báo đúng là lỗi gửi + nguyên nhân + link gốc dự phòng,
    không báo nhầm thành video bị xóa/không lấy được.
    """


def _download_cap() -> int:
    """Trần dung lượng tải về: có session tài khoản người dùng thì
    gửi được file lớn qua tài khoản đó nên cho tải lớn hơn."""
    return MAX_USER_UPLOAD if user_session_configured() else MAX_FILE_SIZE


def _log_media(msg, caption, url, kind):
    """Báo về topic Media: ai gửi link ở nhóm nào + thông tin video/nhạc."""
    try:
        who = msg.from_user
        who_text = (
            f"{html.escape(who.first_name or '')} (<code>{who.id}</code>)"
            if who else "Không rõ"
        )
        chat = msg.chat
        chat_text = (
            f"{html.escape(chat.title or 'Tin nhắn riêng')} (<code>{chat.id}</code>)"
            if chat else "Không rõ"
        )
        info = (caption or "").strip()
        text = log_block(
            "🎬 <b>MEDIA ĐÃ GỬI</b>",
            [
                f"👤 Người gửi link: {who_text}",
                f"💬 Nhóm: {chat_text}",
                f"📦 Loại: {kind}",
                f"🔗 Link gốc: {html.escape(url or '')}",
                f"🧾 Tin nhắn: <code>{msg.id}</code>",
            ],
        )
        if info:
            text += f"\n{info[:3000]}"
        send_log(app, text, topic="media")
    except Exception as e:
        LOGGER.debug(f"log media lỗi: {e}")


async def _send_media(msg, status, kind, path, caption, url,
                      reply_markup=None, audio_kwargs=None):
    """Gửi video/audio: bot trước, file lớn hoặc bot gửi lỗi thì qua
    tài khoản người dùng. Chỉ raise _SendFailed khi thật sự không
    gửi được bằng cả hai đường; file đã gửi xong mà pyrofork ném lỗi
    sau đó thì coi như thành công, không báo nhầm.
    """
    size = os.path.getsize(path) if path and os.path.exists(path) else 0
    bot_err = None
    if size <= MAX_FILE_SIZE:
        try:
            if kind == "video":
                await send_with_progress(
                    status,
                    lambda p: msg.reply_video(
                        video=str(path), caption=caption,
                        parse_mode=enums.ParseMode.HTML,
                        reply_markup=reply_markup, quote=True, progress=p,
                    ),
                    label="Đang tải video lên",
                )
            else:
                kw = dict(audio_kwargs or {})
                await send_with_progress(
                    status,
                    lambda p: msg.reply_audio(
                        audio=str(path), caption=caption,
                        parse_mode=enums.ParseMode.HTML,
                        reply_markup=reply_markup, quote=True, progress=p,
                        **kw,
                    ),
                    label="Đang tải nhạc lên",
                )
            _log_media(msg, caption, url, kind)
            return
        except Exception as e:
            if isinstance(e, TypeError) and getattr(e, "_upload_complete", False):
                LOGGER.warning(
                    "pyrofork lỗi sau khi đã gửi xong (bỏ qua): %s", e)
                _log_media(msg, caption, url, kind)
                return
            bot_err = e
            LOGGER.warning("bot gửi %s lỗi, thử tài khoản người dùng: %s",
                           kind, e)
    # File > 48MB hoặc bot gửi lỗi: đường tài khoản người dùng.
    try:
        await send_file_via_user(
            msg.chat.id, str(path), kind=kind, caption=caption,
            parse_mode=enums.ParseMode.HTML,
        )
    except Exception as e:
        if isinstance(e, TypeError) and getattr(e, "_upload_complete", False):
            _log_media(msg, caption, url, kind)
            return
        reason = str(e) or e.__class__.__name__
        if size > MAX_FILE_SIZE and not user_session_configured():
            reason = (
                f"file {size // (1024 * 1024)}MB vượt giới hạn 48MB của "
                "bot và chưa gắn session tài khoản người dùng"
            )
        elif bot_err is not None:
            reason = f"bot gửi lỗi ({bot_err}); tài khoản người dùng: {reason}"
        raise _SendFailed(reason)
    _log_media(msg, caption, url, kind)
    # Gửi qua tài khoản người dùng xong thì xóa tin trạng thái của bot.
    try:
        await status.delete()
    except Exception:
        pass

UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    )
}

SOUNDCLOUD_RE = re.compile(
    r"https?://(?:www\.|m\.)?(?:soundcloud\.com|on\.soundcloud\.com)/\S+",
    re.IGNORECASE,
)
TIKTOK_RE = re.compile(
    r"https?://(?:www\.|m\.|vt\.|vm\.)?tiktok\.com/\S+",
    re.IGNORECASE,
)
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

VIDEO_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "instagram.com",
    "facebook.com",
    "fb.watch",
    "twitter.com",
    "x.com",
    "vimeo.com",
    "dailymotion.com",
    "twitch.tv",
    "reddit.com",
    "pinterest.",
    "threads.net",
    "capcut.com",
    "likee.video",
    "snapchat.com",
    "bilibili.com",
)


def _fmt_duration(ms_or_s):
    """Đổi mili-giây (SoundCloud) hoặc giây thành mm:ss."""
    try:
        total = int(ms_or_s)
    except (TypeError, ValueError):
        return ""
    if total > 10000:  # mili-giây
        total //= 1000
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _fmt_date(ts):
    """Unix timestamp -> DD/MM/YYYY (giờ VN). Trả về "" nếu không có."""
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    try:
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo
        dt = datetime.fromtimestamp(ts, tz=ZoneInfo("Asia/Ho_Chi_Minh"))
        return dt.strftime("%d/%m/%Y")
    except Exception:
        return ""


def _bio_link(a):
    """Link bio của TikTok: ưu tiên field bioLink, fallback URL trong signature."""
    link = (a.get("bioLink") or "").strip()
    if link:
        return link
    sig = a.get("signature") or ""
    m = re.search(r"https?://\S+|www\.\S+", sig)
    return m.group(0) if m else ""


def _fmt_num(n):
    """1.234.567 -> 1,2M / 3,4K cho gọn."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "0"
    # API TikTok trả heart dạng int32 có dấu -> số lượt thích >2,1 tỷ tràn thành số âm.
    # Đổi sang unsigned 32-bit để ra số đúng (vd: -495029812 -> 3,8 tỷ).
    if n < 0:
        n += 2 ** 32
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.1f}B".replace(".", ",")
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".", ",")
    if n >= 1_000:
        return f"{n / 1_000:.1f}K".replace(".", ",")
    return str(n)


def _esc(s):
    return html.escape(str(s or ""), quote=False)


def _open_link_kb(url, label="🔗 Mở link"):
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(text=label, url=url)]]
    )


# Lỗi tải media đã biết nguyên nhân (bài riêng tư/cần đăng nhập, kênh
# không live, bài đã xoá...): báo rõ cho người gửi + log warning 1 dòng,
# KHÔNG phun traceback vào Log lỗi như lỗi hệ thống (27/12/2026: link
# Facebook cần đăng nhập và link TikTok live/riêng tư lặp lại nhiều lần
# đều thành "Generic video handler error" kèm traceback dài).
_PERMANENT_BODY_MARKERS = (
    "riêng tư", "bị khóa", "bị khoá", "private", "đã bị xóa",
    "đã bị xoá", "không tồn tại", "could not fetch this link",
)


def _classify_download_error(url, *errors):
    """Phân loại lỗi tải media -> (kind, tin báo cho người dùng).

    kind == "unknown" là lỗi chưa rõ nguyên nhân (giữ traceback để
    còn biết mà sửa); các kind còn lại là lỗi phía link/nền tảng,
    thử lại cũng không được nên chỉ log warning.
    """
    err = " | ".join(str(e) for e in errors if e)
    low = err.lower()
    host = urlparse(url).netloc.lower()
    is_fb = "facebook.com" in host or host == "fb.watch" or host.endswith(".fb.watch")
    if any(m in low for m in (
        "not currently live", "is not live", "usernotlive",
        "live event will begin", "không còn đang live",
    )):
        return ("not_live",
                "❌ Link này là kênh/phiên live không còn đang live nữa "
                "nên không có video để tải. Gửi link video đã đăng thì bot tải được.")
    if ("youtube.com" in host or "youtu.be" in host) and (
        "sign in to confirm" in low or "not a bot" in low
    ):
        return ("youtube_bot",
                "❌ Không tải được video này (API lỗi, yt-dlp cũng bị YouTube "
                "chặn vì đòi đăng nhập xác minh).")
    if any(m in low for m in (
        "file quá lớn", "max_filesize", "file is larger",
        "larger than max", "too large",
    )):
        return ("too_large",
                "❌ Video quá lớn, bot không gửi được qua Telegram.")
    if any(m in low for m in (
        "riêng tư", "private", "login required", "log in", "sign in",
        "must be logged", "content isn't available",
        "content is not available", "confirm your age", "age-restricted",
        "no video found", "bị khóa", "bị khoá",
    )):
        if is_fb:
            return ("private_or_login",
                    "❌ Không tải được video Facebook này: bài riêng tư, bị "
                    "giới hạn người xem hoặc cần đăng nhập Facebook mới xem "
                    "được (đã thử cả API lẫn yt-dlp đều bị chặn). Gửi link "
                    "bài công khai hoặc gửi thẳng file video thì bot xử lý được.")
        return ("private_or_login",
                "❌ Không tải được: bài riêng tư, bị giới hạn người xem "
                "hoặc cần đăng nhập mới xem được. Gửi link bài công khai "
                "thì bot tải được.")
    if any(m in low for m in (
        "has been removed", "video unavailable", "no longer available",
        "does not exist", "đã bị xóa", "đã bị xoá", "bài đăng lỗi",
        "không tồn tại", "not found", "404",
    )):
        return ("deleted_or_missing",
                "❌ Không lấy được video: bài đã bị xoá, bị gỡ hoặc link "
                "không còn tồn tại.")
    if any(m in low for m in (
        "could not fetch this link", "không có format video",
        "unsupported url", "no suitable extractor", "không tải được video",
    )):
        return ("fetch_failed",
                "❌ Không lấy được video từ link này (nền tảng không cho "
                "lấy hoặc link không phải link video công khai). Kiểm tra "
                "lại link rồi gửi lại nhé.")
    if any(m in low for m in (
        "timeout", "timed out", "connection", "temporarily", "429",
        "500", "502", "503", "504", "api lỗi mạng", "eof occurred",
        "connection reset", "temporary failure",
    )):
        return ("temporary",
                "❌ Nguồn tải đang lỗi tạm thời, thử lại sau ít phút nhé.")
    return ("unknown",
            "❌ Không tải được video này (có thể link lỗi, video riêng tư "
            "hoặc quá lớn).")


def _log_download_error(label, url, kind, err):
    """Lỗi đã biết nguyên nhân: warning 1 dòng. Lỗi lạ: giữ traceback."""
    if kind == "unknown":
        LOGGER.exception(label)
    else:
        LOGGER.warning("%s [%s] url=%s err=%s", label, kind, url,
                       str(err)[:300].replace("\n", " "))


def _tmpdir():
    d = Path(tempfile.gettempdir()) / "kaitokid_media"
    d.mkdir(parents=True, exist_ok=True)
    return d


async def _fetch_json(session, url, params=None, timeout=60):
    # API phía ngoài đôi khi trả 5xx/429 tạm thời (vd TikTok API 500
    # ngày 27/12/2026): thử lại tối đa 3 lần với backoff 1s/2s trước
    # khi bỏ cuộc, thay vì ném lỗi ngay ở lần đầu. Lỗi 4xx khác là
    # lỗi thật (link sai/không tồn tại) nên không thử lại.
    last_err = None
    for attempt in range(1, 4):
        try:
            async with session.get(
                url, params=params, headers=UA,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.status >= 400:
                    body = (await resp.text())[:200].replace("\n", " ")
                    LOGGER.warning(
                        "API %s trả %s (lần %d/3) params=%s body=%s",
                        url, resp.status, attempt, params, body,
                    )
                    if any(m in body.lower()
                           for m in _PERMANENT_BODY_MARKERS):
                        # API trả 500 nhưng body nói rõ bài riêng tư/đã
                        # xoá: thử lại 3 lần cũng vậy, dừng ngay và
                        # đánh dấu PERMANENT để nơi gọi không fallback
                        # yt-dlp rồi phun traceback (TikTok 27/12).
                        raise RuntimeError(f"PERMANENT: {body}")
                    if resp.status >= 500 or resp.status == 429:
                        last_err = RuntimeError(f"API lỗi {resp.status}")
                    else:
                        raise RuntimeError(f"API lỗi {resp.status}")
                else:
                    return await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            LOGGER.warning(
                "API %s lỗi mạng (lần %d/3) params=%s: %s",
                url, attempt, params, e,
            )
            last_err = RuntimeError(f"API lỗi mạng: {e}")
        if attempt < 3:
            await asyncio.sleep(attempt)
    raise last_err or RuntimeError("API lỗi không rõ")


async def _post_json(session, url, payload, timeout=60):
    # Cùng luật với _fetch_json: 5xx/429/lỗi mạng thử lại tối đa 3 lần
    # (backoff 1s/2s); lỗi vĩnh viễn kiểu "Could not fetch this link"
    # (bài riêng tư/cần đăng nhập) dừng ngay để còn fallback yt-dlp.
    last_err = None
    for attempt in range(1, 4):
        try:
            async with session.post(
                url, json=payload, headers=UA,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    data = {}
                if not isinstance(data, dict):
                    data = {}
                if resp.status < 400 and not data.get("error"):
                    return data
                err_text = str(data.get("error")
                               or data.get("message")
                               or f"API lỗi {resp.status}")
                LOGGER.warning(
                    "API POST %s trả %s (lần %d/3) err=%s",
                    url, resp.status, attempt, err_text[:200],
                )
                if any(m in err_text.lower()
                       for m in _PERMANENT_BODY_MARKERS):
                    raise RuntimeError(err_text)
                if resp.status >= 500 or resp.status == 429:
                    last_err = RuntimeError(err_text)
                else:
                    raise RuntimeError(err_text)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            LOGGER.warning(
                "API POST %s lỗi mạng (lần %d/3): %s", url, attempt, e)
            last_err = RuntimeError(f"API lỗi mạng: {e}")
        if attempt < 3:
            await asyncio.sleep(attempt)
    raise last_err or RuntimeError("API lỗi không rõ")


async def _download_file(session, url, dest: Path, timeout=300, max_size=None):
    """Tải file trực tiếp về dest, trả về kích thước bytes."""
    async with session.get(
        url, headers=UA, timeout=aiohttp.ClientTimeout(total=timeout)
    ) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"Tải file lỗi {resp.status}")
        size = 0
        with open(dest, "wb") as f:
            async for chunk in resp.content.iter_chunked(512 * 1024):
                f.write(chunk)
                size += len(chunk)
                cap = max_size if max_size is not None else _download_cap()
                if size > cap:
                    raise RuntimeError(
                        f"File quá lớn (>{cap // (1024 * 1024)}MB)")
        return size


def _ytdlp_download(url, outtmpl, audio_only=False):
    """Chạy yt-dlp (blocking) -> trả về (file_path, info)."""
    import yt_dlp

    if audio_only:
        ydl_opts = {
            "format": "bestaudio[ext=m4a]/bestaudio[ext=mp3]/bestaudio/best",
            "outtmpl": outtmpl,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "max_filesize": _download_cap(),
            "postprocessors": [],
        }
    else:
        ydl_opts = {
            # File đơn chất lượng cao nhất, không cần ffmpeg để gộp.
            "format": "best[ext=mp4]/best[ext=webm]/best",
            "outtmpl": outtmpl,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "max_filesize": _download_cap(),
        }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        path = ydl.prepare_filename(info)
        # yt-dlp có thể đổi đuôi file thực tế so với prepare_filename
        if not os.path.exists(path):
            base = os.path.splitext(path)[0]
            for cand in Path(outtmpl).parent.glob(os.path.basename(base) + ".*"):
                if cand.is_file() and cand.stat().st_size > 0:
                    path = str(cand)
                    break
        return path, info


# ---------------------------------------------------------------- SoundCloud

async def _handle_soundcloud(msg: Message, url: str):
    status = await msg.reply_text(bq("🎵 Đang lấy nhạc SoundCloud..."), quote=True)
    tmp = _tmpdir()
    audio_path = None
    thumb_path = None
    try:
        # API apisynthesis thỉnh thoảng lỗi "No ClientID" (do cào client_id
        # từ soundcloud.com), thử lại tối đa 3 lần.
        data = None
        last_err = None
        for attempt in range(3):
            try:
                async with aiohttp.ClientSession() as session:
                    data = await _fetch_json(
                        session, APISYNTHESIS_BASE, params={"url": url}
                    )
                if data.get("type") == "track" and not data.get("error"):
                    break
                last_err = data.get("error") or "Không phải track"
                data = None
            except Exception as e:
                last_err = str(e)
                data = None
            if attempt < 2:
                await asyncio.sleep(2)

        title = author = permalink = thumb = None
        duration = ""
        duration_sec = 0
        if data:
            title = data.get("title") or "Untitled"
            author = data.get("author") or "Unknown artist"
            duration = _fmt_duration(data.get("duration") or 0)
            duration_sec = int(data.get("duration") or 0) // 1000
            permalink = data.get("permalink_url") or url
            thumb = data.get("thumbnail") or ""

        # Tải nhạc bằng yt-dlp (link HLS của API bị mã hóa, không tải trực tiếp được).
        safe = re.sub(
            r"[^A-Za-z0-9_-]+", "_", f"{author or 'sc'}-{title or 'track'}"
        )[:60]
        outtmpl = str(tmp / f"sc_{safe}.%(ext)s")
        info = None
        try:
            audio_path, info = await asyncio.to_thread(
                _ytdlp_download, url, outtmpl, True
            )
        except Exception as e:
            LOGGER.warning("yt-dlp SoundCloud fail: %s", e)
            audio_path = None

        # Nếu API lỗi mà yt-dlp tải được thì lấy info từ yt-dlp.
        if not data and info:
            title = info.get("title") or "Untitled"
            author = info.get("uploader") or info.get("artist") or "Unknown artist"
            duration = _fmt_duration(info.get("duration") or 0)
            duration_sec = int(info.get("duration") or 0)
            permalink = info.get("webpage_url") or url
            thumb = info.get("thumbnail") or ""
        if not data and not info:
            await status.edit_text(
                bq("❌ Không lấy được bài này. Kiểm tra lại link SoundCloud nhé.")
            )
            return

        # Thumbnail cho file nhạc: Pyrogram cần file local, không nhận URL.
        thumb_path = None
        if thumb:
            try:
                thumb_path = tmp / f"sc_{safe}_thumb.jpg"
                async with aiohttp.ClientSession() as session:
                    await _download_file(session, thumb, thumb_path)
            except Exception:
                thumb_path = None

        caption = (
            "<blockquote expandable>"
            f"🎵 <b>{_esc(title)}</b>\n"
            f"👤 Tác giả: {_esc(author)}\n"
            + (f"⏱ Thời lượng: {duration}\n" if duration else "")
            + f"🔗 Link: {_esc(permalink)}\n"
            + "📥 Nguồn: SoundCloud"
            + "</blockquote>"
        )
        kb = _open_link_kb(permalink)

        if audio_path and os.path.exists(audio_path) and os.path.getsize(audio_path) > 0:
            await _send_media(
                msg, status, "audio", audio_path, caption, permalink,
                reply_markup=kb,
                audio_kwargs={
                    "title": title,
                    "performer": author,
                    "duration": duration_sec or None,
                    "thumb": str(thumb_path) if thumb_path else None,
                },
            )
        else:
            # Không tải được file thì vẫn gửi info + nút mở link.
            await msg.reply_text(
                caption + "\n⚠️ Không tải được file nhạc, bấm nút dưới để nghe trên SoundCloud nhé.",
                parse_mode=enums.ParseMode.HTML,
                reply_markup=kb,
                quote=True,
                disable_web_page_preview=False,
            )
            await status.delete()
    except _SendFailed as e:
        LOGGER.warning("SoundCloud gửi file lỗi: %s", e)
        err_msg = bq(
            "❌ Tải được nhạc nhưng gửi file không được.\n"
            f"Lý do: {_esc(str(e))}\n🔗 Link gốc: {_esc(url)}"
        )
        try:
            await msg.reply_text(err_msg, quote=True)
        except Exception:
            pass
    except Exception as e:
        kind, known_msg = _classify_download_error(url, e)
        _log_download_error("SoundCloud handler error", url, kind, e)
        # Không lộ lỗi API thô cho người dùng.
        err_msg = bq(known_msg if kind != "unknown" else
                     "❌ Không lấy được bài này. Kiểm tra lại link SoundCloud nhé.")
        try:
            await status.edit_text(err_msg)
        except Exception:
            try:
                await msg.reply_text(err_msg, quote=True)
            except Exception:
                pass
    finally:
        if audio_path and os.path.exists(audio_path):
            try:
                os.remove(audio_path)
            except OSError:
                pass
        if thumb_path and os.path.exists(thumb_path):
            try:
                os.remove(thumb_path)
            except OSError:
                pass


# ---------------------------------------------------------------- TikTok

async def _handle_tiktok_photos(msg: Message, url: str, data, images, status):
    """Bài TikTok ảnh (Photo Mode): gửi album ảnh + nút lấy file âm thanh.

    API trả `images` là danh sách URL ảnh. Nhạc nền nằm ở `music.playUrl`
    (file MP3) — chỉ tải khi người dùng bấm nút "🎵 Lấy file âm thanh",
    không tải kèm sẵn. Telegram chỉ cho tối đa 10 ảnh/nhóm nên chia nhóm.
    """
    author = data.get("author") or {}
    vd = data.get("video_data") or {}
    stats = data.get("stats") or {}
    music = data.get("music") or {}
    post_id = str(vd.get("id") or "")
    desc = vd.get("description") or ""
    nickname = author.get("nickname") or ""
    unique_id = author.get("uniqueId") or ""
    music_url = music.get("playUrl") or ""
    music_title = music.get("title") or ""

    caption = (
        "<blockquote expandable>"
        + (f"🖼 <b>{_esc(desc)}</b>\n" if desc else "🖼 <b>Ảnh TikTok</b>\n")
        + (f"👤 Tên: {_esc(nickname)}\n" if nickname else "")
        + (f"🆔 Username: @{_esc(unique_id)}\n" if unique_id else "")
        + f"❤️ Tim: {_fmt_num(stats.get('like'))}\n"
        + f"👁️ View: {_fmt_num(stats.get('play'))}\n"
        + f"💬 Bình luận: {_fmt_num(stats.get('comment'))}\n"
        + f"🔁 Chia sẻ: {_fmt_num(stats.get('share'))}\n"
        + (f"🎵 Nhạc: {_esc(music_title)}\n" if music_title else "")
        + (f"🕐 Thời gian: {_fmt_date(vd.get('create_time'))}\n" if vd.get("create_time") else "")
        + f"🔗 Link: {_esc(url)}\n"
        + "📥 Nguồn: TikTok"
        + "</blockquote>"
    )

    tmp = _tmpdir()
    photo_paths = []
    try:
        # Tải ảnh song song cho nhanh (mỗi ảnh thường vài trăm KB).
        async def _dl_one(i, img_url):
            p = tmp / f"tt_{post_id or 'photo'}_{i}.jpg"
            async with aiohttp.ClientSession() as session:
                await _download_file(session, img_url, p)
            return p if _is_image_file(p) else None

        results = await asyncio.gather(
            *[_dl_one(i, u) for i, u in enumerate(images)],
            return_exceptions=True,
        )
        photo_paths = [r for r in results if isinstance(r, Path)]
        if not photo_paths:
            await status.edit_text(bq("❌ Không tải được ảnh nào từ bài này."))
            return

        # Gửi theo nhóm tối đa 10 ảnh/nhóm, caption ở ảnh đầu tiên.
        for gi in range(0, len(photo_paths), 10):
            chunk = photo_paths[gi : gi + 10]
            media = [
                InputMediaPhoto(
                    media=str(p),
                    caption=caption if gi == 0 and i == 0 else None,
                    parse_mode=enums.ParseMode.HTML if gi == 0 and i == 0 else None,
                )
                for i, p in enumerate(chunk)
            ]
            try:
                await msg.reply_media_group(media=media, quote=(gi == 0))
            except TypeError as e:
                # Bug của pyrofork: send_media_group gửi ảnh xong rồi mới lỗi
                # khi dựng kết quả trả về (Messages thiếu 'topics'). Ảnh đã
                # gửi, chỉ cần bỏ qua lỗi này và tiếp tục.
                if "topics" not in str(e):
                    raise
                LOGGER.warning(
                    "pyrofork send_media_group topics bug (ảnh đã gửi): %s", e
                )

        # Lưu nhạc để nút bấm tải lại khi cần.
        if music_url and post_id:
            TT_AUDIO_CACHE[post_id] = {"music": music_url, "title": music_title}

        # Tin nhắn nút: mở link + lấy file âm thanh (chỉ khi có nhạc).
        buttons = []
        if music_url and post_id:
            buttons.append(
                [
                    InlineKeyboardButton(
                        "🎵 Lấy file âm thanh", callback_data=f"tt_audio:{post_id}"
                    )
                ]
            )
        buttons.append([InlineKeyboardButton("🔗 Mở link", url=url)])
        await msg.reply_text(
            bq(f"🎵 Nhạc: {_esc(music_title)}" if music_title else "🖼 Ảnh TikTok"),
            reply_markup=InlineKeyboardMarkup(buttons),
            quote=True,
        )
        _log_media(msg, caption, url, "album ảnh TikTok")
        await status.delete()
    finally:
        for p in photo_paths:
            try:
                os.remove(p)
            except OSError:
                pass


async def _handle_tiktok_video(msg: Message, url: str):
    status = await msg.reply_text(bq("🎬 Đang lấy video TikTok..."), quote=True)
    video_path = None
    try:
        try:
            async with aiohttp.ClientSession() as session:
                data = await _fetch_json(
                    session, f"{TIKTOK_API_BASE}/video", params={"video": url}
                )
        except Exception as e:
            if str(e).startswith("PERMANENT:"):
                # Bài riêng tư/bị khoá/đã xoá: API đã nói rõ, không
                # fallback yt-dlp (chỉ thêm traceback UserNotLive).
                kind, known_msg = _classify_download_error(url, e)
                _log_download_error("TikTok video handler error", url, kind, e)
                await status.edit_text(bq(known_msg))
                return
            # API TikTok chết hẳn sau khi đã thử lại 3 lần (vd 500 liên
            # tục): rơi về yt-dlp tải trực tiếp thay vì báo lỗi luôn.
            # Chỉ fallback khi API không trả lời được; API trả error/
            # status khác Live (video đã xoá) vẫn báo như cũ ở dưới.
            LOGGER.warning(
                "TikTok API fail sau retry, fallback yt-dlp: %s url=%s", e, url
            )
            try:
                await status.delete()
            except Exception:
                pass
            await _handle_generic_video(msg, url, prior_error=e)
            return
        if data.get("error") or data.get("status") != "Live":
            # API không lấy được video: phân loại theo lỗi API trả về
            # (riêng tư/đã xoá thì nói đúng), không lộ mã lỗi thô.
            api_err = data.get("error") or data.get("message") or data.get("status")
            kind, known_msg = _classify_download_error(url, api_err)
            _log_download_error("TikTok video handler error", url, kind, api_err)
            await status.edit_text(bq(
                known_msg if kind != "unknown"
                else "❌ Ko lấy đc video hoặc video đã bị xoá."))
            return
        author = data.get("author") or {}
        vd = data.get("video_data") or {}
        stats = data.get("stats") or {}
        urls = data.get("urls") or {}
        music = data.get("music") or {}
        # Bài ảnh (Photo Mode): API trả `images`, `no_watermark` lúc này là
        # link nhạc chứ không phải video -> rẽ sang nhánh ảnh.
        images = data.get("images") or []
        if images:
            await _handle_tiktok_photos(msg, url, data, images, status)
            return
        dl_url = urls.get("no_watermark")
        if not dl_url:
            await status.edit_text(
                bq("❌ Ko lấy đc video hoặc video đã bị xoá.")
            )
            return

        desc = vd.get("description") or ""
        nickname = author.get("nickname") or ""
        unique_id = author.get("uniqueId") or ""
        duration = _fmt_duration(vd.get("duration") or 0)
        create_time = _fmt_date(vd.get("create_time"))

        tmp = _tmpdir()
        video_path = tmp / f"tt_{vd.get('id') or 'video'}.mp4"
        async with aiohttp.ClientSession() as session:
            await _download_file(session, dl_url, video_path)

        caption = (
            "<blockquote expandable>"
            + (f"🎬 <b>{_esc(desc)}</b>\n" if desc else "🎬 <b>Video TikTok</b>\n")
            + f"👤 Tên: {_esc(nickname)}\n"
            + (f"🆔 Username: @{_esc(unique_id)}\n" if unique_id else "")
            + f"❤️ Tim: {_fmt_num(stats.get('like'))}\n"
            + f"👁️ View: {_fmt_num(stats.get('play'))}\n"
            + f"💬 Bình luận: {_fmt_num(stats.get('comment'))}\n"
            + f"🔁 Chia sẻ: {_fmt_num(stats.get('share'))}\n"
            + (f"⏱ Thời lượng: {duration}\n" if duration else "")
            + (f"🎵 Nhạc: {_esc(music.get('title'))}\n" if music.get("title") else "")
            + (f"🕐 Thời gian: {create_time}\n" if create_time else "")
            + f"🔗 Link: {_esc(url)}\n"
            + "📥 Nguồn: TikTok"
            + "</blockquote>"
        )
        await _send_media(
            msg, status, "video", video_path, caption, url,
            reply_markup=_open_link_kb(url),
        )
    except _SendFailed as e:
        # Tải được rồi, chỉ gửi không được: báo đúng, kèm link gốc.
        LOGGER.warning("TikTok gửi video lỗi: %s", e)
        err_msg = bq(
            "❌ Tải được video nhưng gửi file không được.\n"
            f"Lý do: {_esc(str(e))}\n🔗 Link gốc: {_esc(url)}"
        )
        try:
            await msg.reply_text(err_msg, quote=True)
        except Exception:
            pass
    except Exception as e:
        kind, known_msg = _classify_download_error(url, e)
        _log_download_error("TikTok video handler error", url, kind, e)
        err = str(e)
        if kind not in ("unknown", "too_large"):
            err_msg = bq(known_msg)
        elif err.startswith("API lỗi") or err.startswith("Tải file lỗi"):
            err_msg = bq("❌ Ko lấy đc video hoặc video đã bị xoá.")
        elif err.startswith("File quá lớn"):
            err_msg = bq(
                "❌ Video quá lớn, bot không gửi được. "
                + ("Gắn session tài khoản người dùng thì gửi được file lớn hơn."
                   if not user_session_configured() else "Thử lại sau nhé.")
            )
        else:
            err_msg = bq("❌ Không lấy được video này, thử lại sau nhé.")
        try:
            await status.edit_text(err_msg)
        except Exception:
            try:
                await msg.reply_text(err_msg, quote=True)
            except Exception:
                pass
    finally:
        if video_path and os.path.exists(video_path):
            try:
                os.remove(video_path)
            except OSError:
                pass


@app.on_callback_query(filters.regex(r"^tt_audio:(\d+)$"))
@capture_err
async def tiktok_audio_callback(_, query: CallbackQuery):
    """Nút "🎵 Lấy file âm thanh" trên bài TikTok ảnh: tải nhạc nền (MP3) và gửi."""
    m = re.match(r"^tt_audio:(\d+)$", query.data or "")
    post_id = m.group(1) if m else ""
    info = TT_AUDIO_CACHE.get(post_id)
    if not info or not info.get("music"):
        await query.answer(
            "Nhạc đã hết hạn (bot vừa khởi động lại). Gửi lại link TikTok nhé.",
            show_alert=True,
        )
        return
    await query.answer("🎵 Đang tải nhạc...")
    audio_path = None
    try:
        tmp = _tmpdir()
        audio_path = tmp / f"tt_audio_{post_id}.mp3"
        async with aiohttp.ClientSession() as session:
            await _download_file(session, info["music"], audio_path)
        title = info.get("title") or "Nhạc TikTok"
        status = await query.message.reply_text(bq("🎵 Đang tải nhạc..."), quote=True)
        await send_with_progress(
            status,
            lambda p: query.message.reply_audio(
                audio=str(audio_path),
                title=title,
                caption=bq(f"🎵 <b>{_esc(title)}</b>"),
                parse_mode=enums.ParseMode.HTML,
                quote=True,
                progress=p,
            ),
            label="Đang tải nhạc lên",
        )
    except Exception as e:
        LOGGER.warning("TikTok audio download fail: %s", e)
        await query.message.reply_text(bq("❌ Không tải được file âm thanh lúc này."))
    finally:
        if audio_path and os.path.exists(audio_path):
            try:
                os.remove(audio_path)
            except OSError:
                pass


@app.on_message(filters.command(["tiktok"], COMMAND_HANDLER))
@capture_err
async def tiktok_user_info(_, ctx: Message):
    if len(ctx.command) < 2:
        return await ctx.reply_text(
            "<blockquote>👤 Dùng: <b>/tiktok {username}</b>\nVí dụ: <b>/tiktok charlidamelio</b></blockquote>",
            parse_mode=enums.ParseMode.HTML,
            quote=True,
        )
    username = ctx.command[1].lstrip("@").strip()
    status = await ctx.reply_text(bq("🔍 Đang tìm tài khoản TikTok..."), quote=True)
    try:
        async with aiohttp.ClientSession() as session:
            data = await _fetch_json(
                session, TIKTOK_API_BASE, params={"username": username}
            )
        if data.get("status") != "Live" or not data.get("author"):
            return await status.edit_text(
                bq("❌ Không tìm thấy tài khoản này. Kiểm tra lại username nhé.")
            )
        a = data["author"]
        sr = data.get("stats_raw") or {}
        live = data.get("live_info") or {}
        nickname = a.get("nickname") or ""
        unique_id = a.get("uniqueId") or username
        verified = " ✅" if a.get("verified") else ""
        tick_line = "☑️ Tick xanh: Có\n" if a.get("verified") else ""
        sig = (a.get("signature") or "").strip()
        bio_link = _bio_link(a)
        create_time = _fmt_date(a.get("createTime"))
        caption = (
            "<blockquote expandable>"
            f"👤 Tên: <b>{_esc(nickname)}</b>{verified}\n"
            f"🆔 Username: @{_esc(unique_id)}\n"
            f"{tick_line}"
            f"👥 Follower: <b>{_fmt_num(sr.get('follower'))}</b>\n"
            f"👤 Đang follow: {_fmt_num(sr.get('following'))}\n"
            f"❤️ Tim: {_fmt_num(sr.get('heart'))}\n"
            f"🎬 Video: {_fmt_num(sr.get('video'))}\n"
            + (f"📝 Bio: {_esc(sig)}\n" if sig else "")
            + (f"🔗 Link bio: {_esc(bio_link)}\n" if bio_link else "")
            + (f"🌍 Khu vực: {_esc(a.get('region'))}\n" if a.get("region") else "")
            + (f"🔴 Đang livestream\n" if live.get("is_live") else "")
            + (f"🕐 Thời gian: {create_time}\n" if create_time else "")
            + "📥 Nguồn: TikTok"
            + "</blockquote>"
        )
        kb = _open_link_kb(
            f"https://www.tiktok.com/@{unique_id}", label="🔗 Mở TikTok"
        )
        # Vẽ thẻ ảnh thông tin TikTok (cùng cơ chế welcomepic: nền bg.png,
        # avatar tròn). Nếu vẽ lỗi thì gửi ảnh đại diện gốc, rồi mới text.
        avatar = a.get("avatar")
        card_path = None
        avatar_path = None
        try:
            tmp = _tmpdir()
            if avatar:
                avatar_path = tmp / f"tt_avatar_{unique_id}.jpg"
                async with aiohttp.ClientSession() as session:
                    await _download_file(session, avatar, avatar_path)
            card_path = await make_info_card(
                str(avatar_path) if avatar_path and avatar_path.exists() else None,
                "THÔNG TIN TIKTOK",
                str(tmp / f"tt_card_{unique_id}.png"),
                # Truyền vị trí, không dùng keyword: asyncify dùng
                # run_in_executor nên không nhận keyword argument.
                # Thẻ đơn giản: chỉ avatar + tên + username.
                "tiktok",
                nickname or unique_id,
                f"@{unique_id}",
                None,
                None,
                None,
                None,
                bool(a.get("verified")),
            )
        except Exception as e:
            LOGGER.warning("Không vẽ được thẻ TikTok: %s", e)
            card_path = None
        try:
            if card_path:
                await send_with_progress(
                    status,
                    lambda p: ctx.reply_photo(
                        photo=card_path,
                        caption=caption,
                        parse_mode=enums.ParseMode.HTML,
                        reply_markup=kb,
                        quote=True,
                        progress=p,
                    ),
                    label="Đang tải ảnh lên",
                )
            elif avatar:
                await send_with_progress(
                    status,
                    lambda p: ctx.reply_photo(
                        photo=avatar,
                        caption=caption,
                        parse_mode=enums.ParseMode.HTML,
                        reply_markup=kb,
                        quote=True,
                        progress=p,
                    ),
                    label="Đang tải ảnh lên",
                )
            else:
                await ctx.reply_text(
                    caption,
                    parse_mode=enums.ParseMode.HTML,
                    reply_markup=kb,
                    quote=True,
                    disable_web_page_preview=True,
                )
                await status.delete()
        finally:
            for p in (avatar_path, card_path):
                if p:
                    try:
                        os.remove(p)
                    except OSError:
                        pass
    except Exception:
        LOGGER.exception("TikTok user handler error")
        # Không lộ lỗi API thô cho người dùng.
        err_msg = bq("❌ Không lấy được thông tin tài khoản lúc này, thử lại sau nhé.")
        try:
            await status.edit_text(err_msg)
        except Exception:
            try:
                await ctx.reply_text(err_msg, quote=True)
            except Exception:
                pass


# ---------------------------------------------------------------- Video nền tảng khác

def _is_video_domain(url: str):
    try:
        host = urlparse(url).netloc.lower().lstrip("www.")
    except Exception:
        return False
    return any(host == d or host.endswith("." + d) for d in VIDEO_DOMAINS)


def _pick_video_formats(data):
    """Chọn thứ tự thử các format video: ưu tiên 720p, rồi từ cao xuống thấp.

    API trả formats đã xếp từ cao xuống thấp (2160p -> 144p + Audio).
    filesize API trả không đáng tin (thường cùng 1 số) nên phải tải thử
    mới biết có quá 48MB không — thử lần lượt cho tới khi tải được.
    """
    fmts = [f for f in (data.get("formats") or [])
            if f.get("type") == "video" and f.get("url")]
    if not fmts:
        return []
    # Đưa 720p lên đầu (cân bằng chất lượng/dung lượng cho Telegram).
    pref = [f for f in fmts if f.get("label") == "720p"]
    rest = [f for f in fmts if f.get("label") != "720p"]
    return pref + rest


def _is_video_file(path: Path) -> bool:
    """Kiểm tra file tải về có thật là video không (magic bytes).

    API đôi khi trả thumbnail (JPEG/PNG) thay cho video (gặp ở Instagram)
    — gửi nhầm ảnh dưới dạng video thì người dùng nhận được file hỏng.
    MP4/MOV có 'ftyp' ở byte 4-8, WebM bắt đầu bằng 1A 45 DF A3.
    """
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        return False
    if len(head) < 12:
        return False
    if head[:3] == b"\xff\xd8\xff":  # JPEG
        return False
    if head[:8] == b"\x89PNG\r\n\x1a\n":  # PNG
        return False
    if head[:4] == b"\x1a\x45\xdf\xa3":  # WebM
        return True
    return b"ftyp" in head[4:12]  # MP4/MOV


def _is_image_file(path: Path) -> bool:
    """Kiểm tra file tải về có thật là ảnh không (magic bytes JPEG/PNG/WebP)."""
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        return False
    if head[:3] == b"\xff\xd8\xff":  # JPEG
        return True
    if head[:8] == b"\x89PNG\r\n\x1a\n":  # PNG
        return True
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":  # WebP
        return True
    return False


async def _handle_studiointernet(msg: Message, url: str):
    """Tải video đa nền tảng qua API studiointernet (gendownload).

    Nếu API lỗi thì rơi về yt-dlp (_handle_generic_video).
    """
    status = await msg.reply_text(bq("🎬 Đang tải video..."), quote=True)
    video_path = None
    try:
        async with aiohttp.ClientSession() as session:
            data = await _post_json(
                session, f"{STUDIOINTERNET_API}/extract", {"url": url}
            )
        candidates = _pick_video_formats(data)
        if not candidates:
            raise RuntimeError("Không có format video.")
        title = data.get("title") or "Video"
        author = data.get("author") or ""
        source = data.get("source") or urlparse(url).netloc
        # API đôi khi trả title dạng slug (vd: instagram_DVlQlfRkzKB) — đổi thành "Video".
        if title.startswith(source + "_"):
            title = "Video"
        raw_duration = data.get("duration") or 0
        duration = _fmt_duration(raw_duration) if raw_duration else ""
        views = data.get("views")
        likes = data.get("likes")

        tmp = _tmpdir()
        safe = re.sub(r"[^A-Za-z0-9_-]+", "_", urlparse(url).path.strip("/"))[:40]
        video_path = tmp / f"si_{safe or 'video'}.mp4"
        last_err = None
        downloaded = False
        for fmt in candidates:
            try:
                if video_path.exists():
                    video_path.unlink()
                async with aiohttp.ClientSession() as session:
                    await _download_file(session, fmt["url"], video_path)
                if not _is_video_file(video_path):
                    raise RuntimeError("File tải về không phải video (có thể là ảnh).")
                downloaded = True
                break
            except Exception as e:
                last_err = e
                LOGGER.warning("studiointernet format %s fail: %s", fmt.get("label"), e)
                continue
        if not downloaded or not video_path.exists() or video_path.stat().st_size == 0:
            raise RuntimeError(str(last_err or "Không tải được video."))

        caption = (
            "<blockquote expandable>"
            f"🎬 <b>{_esc(title)}</b>\n"
            + (f"👤 Tác giả: {_esc(author)}\n" if author else "")
            + (f"⏱ Thời lượng: {duration}\n" if duration else "")
            + (f"👀 View: {_fmt_num(views)}\n" if views else "")
            + (f"❤️ Tim: {_fmt_num(likes)}\n" if likes else "")
            + f"🔗 Link: {_esc(url)}\n"
            + f"📥 Nguồn: {_esc(source)}"
            + "</blockquote>"
        )
        await _send_media(
            msg, status, "video", video_path, caption, url,
            reply_markup=_open_link_kb(url),
        )
    except _SendFailed as e:
        # Đã tải được video, chỉ gửi lỗi: KHÔNG fallback yt-dlp (sẽ
        # tải/gửi trùng và báo nhầm), báo đúng lỗi gửi + link gốc.
        LOGGER.warning("studiointernet gửi video lỗi: %s", e)
        try:
            await msg.reply_text(
                bq("❌ Tải được video nhưng gửi file không được.\n"
                   f"Lý do: {_esc(str(e))}\n🔗 Link gốc: {_esc(url)}"),
                quote=True,
            )
        except Exception:
            pass
    except Exception as e:
        LOGGER.warning("studiointernet fail, fallback yt-dlp: %s", e)
        try:
            await status.delete()
        except Exception:
            pass
        await _handle_generic_video(msg, url, prior_error=e)
    finally:
        if video_path and os.path.exists(video_path):
            try:
                os.remove(video_path)
            except OSError:
                pass


async def _handle_generic_video(msg: Message, url: str, prior_error=None):
    status = await msg.reply_text(bq("🎬 Đang tải video..."), quote=True)
    video_path = None
    try:
        host = urlparse(url).netloc
        safe = re.sub(r"[^A-Za-z0-9_-]+", "_", urlparse(url).path.strip("/"))[:40]
        outtmpl = str(_tmpdir() / f"vid_{safe or 'video'}.%(ext)s")
        # Lỗi mạng/5xx tạm thời của yt-dlp: thử lại 1 lần sau 2 giây.
        # Lỗi vĩnh viễn (riêng tư/cần đăng nhập/không live/đã xoá)
        # không thử lại, phân loại ở except bên dưới.
        for attempt in (1, 2):
            try:
                video_path, info = await asyncio.to_thread(
                    _ytdlp_download, url, outtmpl, False
                )
                break
            except Exception as dl_err:
                kind, _ = _classify_download_error(url, dl_err)
                if attempt == 1 and kind == "temporary":
                    LOGGER.warning(
                        "yt-dlp lỗi tạm thời, thử lại sau 2s: %s url=%s",
                        dl_err, url)
                    await asyncio.sleep(2)
                    continue
                raise
        if not video_path or not os.path.exists(video_path) or os.path.getsize(video_path) == 0:
            raise RuntimeError("Không tải được video.")
        title = info.get("title") or "Video"
        uploader = info.get("uploader") or info.get("channel") or ""
        duration = _fmt_duration(info.get("duration") or 0)
        upload_date = info.get("upload_date") or ""
        if upload_date and len(upload_date) == 8:
            upload_date = f"{upload_date[6:8]}/{upload_date[4:6]}/{upload_date[0:4]}"
        caption = (
            "<blockquote expandable>"
            f"🎬 <b>{_esc(title)}</b>\n"
            + (f"👤 Tác giả: {_esc(uploader)}\n" if uploader else "")
            + (f"⏱ Thời lượng: {duration}\n" if duration else "")
            + (f"👀 View: {_fmt_num(info.get('view_count'))}\n" if info.get("view_count") else "")
            + (f"❤️ Tim: {_fmt_num(info.get('like_count'))}\n" if info.get("like_count") else "")
            + (f"🕐 Thời gian: {upload_date}\n" if upload_date else "")
            + f"🔗 Link: {_esc(url)}\n"
            + f"📥 Nguồn: {_esc(host)}"
            + "</blockquote>"
        )
        await _send_media(
            msg, status, "video", video_path, caption, url,
            reply_markup=_open_link_kb(url),
        )
    except _SendFailed as e:
        LOGGER.warning("Generic gửi video lỗi: %s", e)
        try:
            await msg.reply_text(
                bq("❌ Tải được video nhưng gửi file không được.\n"
                   f"Lý do: {_esc(str(e))}\n🔗 Link gốc: {_esc(url)}"),
                quote=True,
            )
        except Exception:
            pass
    except Exception as e:
        kind, known_msg = _classify_download_error(url, e)
        if kind in ("unknown", "fetch_failed") and prior_error is not None:
            # yt-dlp không nói rõ nguyên nhân thì xét lỗi của nguồn
            # trước đó (vd studiointernet "Could not fetch this link").
            prior_kind, prior_msg = _classify_download_error(url, prior_error)
            if prior_kind != "unknown":
                kind, known_msg = prior_kind, prior_msg
        _log_download_error("Generic video handler error", url, kind, e)
        err_msg = bq(known_msg)
        try:
            await status.edit_text(err_msg)
        except Exception:
            try:
                await msg.reply_text(err_msg, quote=True)
            except Exception:
                pass
    finally:
        if video_path and os.path.exists(video_path):
            try:
                os.remove(video_path)
            except OSError:
                pass


# ---------------------------------------------------------------- Watcher: bắt link trong tin nhắn

# Hàng đợi media: tối đa 4 tải/gửi cùng lúc toàn bot (Render free
# RAM/đĩa có hạn), mỗi nhóm 1 việc tại một thời điểm để 1 nhóm spam
# link không chiếm hết luồng của 100 nhóm còn lại. Việc chờ xếp hàng
# trong semaphore, không chặn event loop, lệnh khác vẫn chạy.
_MEDIA_SEMAPHORE = None
_MEDIA_CHAT_LOCKS: dict = {}


def _media_semaphore():
    global _MEDIA_SEMAPHORE
    if _MEDIA_SEMAPHORE is None:
        _MEDIA_SEMAPHORE = asyncio.Semaphore(4)
    return _MEDIA_SEMAPHORE


@app.on_message(
    filters.text & ~filters.bot & ~filters.via_bot & ~filters.command(COMMAND_HANDLER),
    group=2,
)
@capture_err
async def media_link_watcher(_, msg: Message):
    text = msg.text or ""
    if not text:
        return
    job = None
    m = SOUNDCLOUD_RE.search(text)
    if m:
        job = (_handle_soundcloud, m.group(0).rstrip(").,]>"))
    else:
        m = TIKTOK_RE.search(text)
        if m:
            job = (_handle_tiktok_video, m.group(0).rstrip(").,]>"))
        else:
            for m in URL_RE.finditer(text):
                link = m.group(0).rstrip(").,]>")
                if _is_video_domain(link):
                    job = (_handle_studiointernet, link)
                    break
    if job is None:
        return
    chat_id = msg.chat.id if msg.chat else 0
    lock = _MEDIA_CHAT_LOCKS.get(chat_id)
    if lock is None:
        if len(_MEDIA_CHAT_LOCKS) > 2000:
            _MEDIA_CHAT_LOCKS.clear()
        lock = _MEDIA_CHAT_LOCKS[chat_id] = asyncio.Lock()
    async with lock:
        async with _media_semaphore():
            return await job[0](msg, job[1])
