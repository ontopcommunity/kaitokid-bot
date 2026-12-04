import asyncio
import os
import tempfile
from logging import getLogger

from pyrogram import filters
from pyrogram.types import Message

from kaitokid import app
from kaitokid.core.decorator.permissions import require_admin
from kaitokid.helper.functions import bq
from kaitokid.vars import COMMAND_HANDLER
from database.wavmp3_db import is_wavmp3_enabled, set_wavmp3, toggle_wavmp3

LOGGER = getLogger("KaitoKid")

__MODULE__ = "WavMp3"
__HELP__ = """
<blockquote><b>Chuyển file âm thanh WAV sang MP3</b>
Khi bật, bot tự chuyển file .wav gửi trong nhóm thành file .mp3 và gửi lại.
Mặc định: <b>tắt</b> (gửi file wav sẽ không có phản ứng).
Chỉ nhận file .wav (âm thanh hoặc tài liệu); file khác sẽ bị bỏ qua.

<b>Lệnh (chỉ admin nhóm):</b>
<code>/wavmp3</code> — bật/tắt
<code>/wavmp3 on</code> — bật
<code>/wavmp3 off</code> — tắt
</blockquote>
"""

# Bot API chỉ cho bot tải file tối đa 20MB.
MAX_WAV_SIZE = 20 * 1024 * 1024
_WAV_MIMES = {"audio/wav", "audio/x-wav", "audio/vnd.wave", "audio/wave"}


def _ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def _is_wav(message: Message) -> bool:
    media = message.audio or message.document
    if media is None:
        return False
    name = (getattr(media, "file_name", "") or "").lower()
    mime = (getattr(media, "mime_type", "") or "").lower()
    return name.endswith(".wav") or mime in _WAV_MIMES


def _base_name(message: Message) -> str:
    media = message.audio or message.document
    name = (getattr(media, "file_name", "") or "").strip()
    if name.lower().endswith(".wav"):
        name = name[:-4]
    return name or "audio"


@app.on_message(filters.command(["wavmp3"], COMMAND_HANDLER))
@require_admin(allow_in_private=True)
async def wavmp3_cmd(_, message: Message):
    args = (message.text or "").split()[1:]
    arg = args[0].lower() if args else ""
    if arg in ("on", "bat", "bật", "1", "enable"):
        await set_wavmp3(message.chat.id, True)
        new_state = True
    elif arg in ("off", "tat", "tắt", "0", "disable"):
        await set_wavmp3(message.chat.id, False)
        new_state = False
    else:
        new_state = await toggle_wavmp3(message.chat.id)
    if new_state:
        text = "✅ <b>Đã bật</b> chuyển file WAV sang MP3 trong nhóm này.\nGửi file .wav vào, bot sẽ gửi lại bản .mp3."
    else:
        text = "❌ <b>Đã tắt</b> chuyển file WAV sang MP3 trong nhóm này.\nGửi file .wav sẽ không có phản ứng."
    await message.reply_text(bq(text), quote=True)


@app.on_message(filters.audio | filters.document)
async def wav_to_mp3_handler(_, message: Message):
    # Chỉ xử lý file .wav; file khác bỏ qua ngay (không tốn DB).
    if not _is_wav(message):
        return
    # Mặc định tắt: không bật thì không phản ứng gì.
    if not await is_wavmp3_enabled(message.chat.id):
        return
    media = message.audio or message.document
    if getattr(media, "file_size", 0) and media.file_size > MAX_WAV_SIZE:
        await message.reply_text(
            bq("❌ File WAV quá lớn (giới hạn 20MB), bot không chuyển được."),
            quote=True,
        )
        return
    tmpdir = tempfile.mkdtemp(prefix="wavmp3_")
    wav_path = os.path.join(tmpdir, "input.wav")
    mp3_path = os.path.join(tmpdir, "output.mp3")
    try:
        await message.download(file_name=wav_path)
        proc = await asyncio.create_subprocess_exec(
            _ffmpeg_exe(),
            "-y",
            "-i",
            wav_path,
            "-codec:a",
            "libmp3lame",
            "-q:a",
            "2",
            mp3_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0 or not os.path.exists(mp3_path) or os.path.getsize(mp3_path) == 0:
            LOGGER.warning("wav->mp3 convert failed: %s", stderr.decode(errors="ignore")[-500:])
            await message.reply_text(
                bq("❌ Không chuyển được file WAV này sang MP3."),
                quote=True,
            )
            return
        out_name = _base_name(message) + ".mp3"
        await message.reply_audio(
            audio=mp3_path,
            file_name=out_name,
            quote=True,
        )
    except Exception as e:
        LOGGER.warning("wav->mp3 handler error: %s", e)
        await message.reply_text(
            bq("❌ Không chuyển được file WAV này sang MP3."),
            quote=True,
        )
    finally:
        for p in (wav_path, mp3_path):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass
        try:
            os.rmdir(tmpdir)
        except Exception:
            pass
