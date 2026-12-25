import asyncio
import os
import shutil
import tempfile
import time
from logging import getLogger

from pyrogram import filters
from pyrogram.types import Message

from kaitokid import app
from kaitokid.core.decorator.permissions import require_admin
from kaitokid.helper.functions import bq
from kaitokid.helper.user_client import get_user_client
from kaitokid.vars import API_HASH, API_ID, COMMAND_HANDLER
from database.wavmp3_db import is_wavmp3_enabled, set_wavmp3, toggle_wavmp3

LOGGER = getLogger("KaitoKid")

__MODULE__ = "WavMp3"
__HELP__ = """
<blockquote><b>Chuyển file âm thanh WAV sang MP3</b>
Khi bật, bot tự chuyển file .wav gửi trong nhóm thành file .mp3 và gửi lại.
Trong lúc chuyển, bot hiện tin trạng thái (đang tải / đang chuyển / đang gửi, kèm %),
xong thì tự xóa tin trạng thái.
Mặc định: <b>tắt</b> (gửi file wav sẽ không có phản ứng).
Chỉ nhận file .wav (âm thanh hoặc tài liệu); file khác sẽ bị bỏ qua.

<b>Giới hạn:</b>
- File ≤ 20MB: bot tự tải + gửi (Bot API).
- File 20MB – 1GB: cần gắn tài khoản người dùng (biến WAVMP3_USER_SESSION
trên Render) để tải/gửi qua MTProto; file MP3 &gt; 50MB sẽ gửi từ tài khoản đó.

<b>Lệnh (chỉ admin nhóm):</b>
<code>/wavmp3</code> — bật/tắt
<code>/wavmp3 on</code> — bật
<code>/wavmp3 off</code> — tắt
</blockquote>
"""

# Bot API: bot chỉ tải file tối đa 20MB, gửi tối đa 50MB.
MAX_WAV_SIZE_BOT = 20 * 1024 * 1024
MAX_BOT_UPLOAD = 50 * 1024 * 1024
# Qua tài khoản người dùng (MTProto) tải được tới 2GB; giới hạn ở 1GB.
MAX_WAV_SIZE_USER = 1024 * 1024 * 1024
_WAV_MIMES = {"audio/wav", "audio/x-wav", "audio/vnd.wave", "audio/wave"}
_USER_SESSION = (
    os.environ.get("WAVMP3_USER_SESSION", "").strip()
    or os.environ.get("USER_SESSION", "").strip()
)


def _fmt_size(n: int) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GB"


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


class _Status:
    """Tin trạng thái: sửa nội dung có throttle, xóa khi xong."""

    def __init__(self, msg):
        self.msg = msg
        self.last_edit = 0.0
        self.last_text = ""

    async def set(self, text, force=False):
        if self.msg is None:
            return
        now = time.monotonic()
        if text == self.last_text:
            return
        if not force and now - self.last_edit < 1.5:
            return
        try:
            await self.msg.edit_text(bq(text))
            self.last_edit = now
            self.last_text = text
        except Exception:
            pass

    async def delete(self):
        if self.msg is None:
            return
        try:
            await self.msg.delete()
        except Exception:
            pass


class _Progress:
    """Callback tiến độ (sync) -> lên lịch sửa tin trạng thái, tối đa 2s/lần."""

    def __init__(self, status: _Status, stage: str):
        self.status = status
        self.stage = stage
        self.last_edit = 0.0
        self.last_pct = -1
        # Callback tiến độ có thể được gọi từ thread khác (không có
        # running loop): asyncio.create_task ở đó vỡ RuntimeError và
        # coroutine status.set không ai await (RuntimeWarning 25/12
        # 21:20). Giữ loop lúc tạo (trong handler async) để lên lịch
        # thread-safe.
        try:
            self.loop = asyncio.get_running_loop()
        except RuntimeError:
            self.loop = None

    def cb(self, current, total):
        pct = int(current * 100 / total) if total else 0
        if pct == self.last_pct:
            return
        now = time.monotonic()
        if now - self.last_edit < 2:
            return
        self.last_pct = pct
        self.last_edit = now
        if self.loop is None or self.loop.is_closed():
            return
        text = f"⏳ {self.stage}... {pct}%"
        self.loop.call_soon_threadsafe(
            lambda: asyncio.create_task(self.status.set(text))
        )


async def _delete_later(msg, delay: int):
    await asyncio.sleep(delay)
    try:
        await msg.delete()
    except Exception:
        pass


async def _get_user_client():
    """Client tài khoản người dùng dùng chung (helper.user_client).

    Đọc WAVMP3_USER_SESSION hoặc USER_SESSION; session lỗi có cooldown
    thử lại 5 phút, không khóa vĩnh viễn như bản cũ.
    """
    return await get_user_client()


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
    size = int(getattr(media, "file_size", 0) or 0)

    # --- chọn đường tải: Bot API tối đa 20MB, lớn hơn cần tài khoản ---
    use_user = False
    if size > MAX_WAV_SIZE_USER:
        await message.reply_text(
            bq(f"❌ File WAV quá lớn ({_fmt_size(size)}), giới hạn 1GB."),
            quote=True,
        )
        return
    if size > MAX_WAV_SIZE_BOT:
        if await _get_user_client() is None:
            await message.reply_text(
                bq(
                    "❌ File WAV này lớn hơn 20MB, Bot API không tải được.\n"
                    "Muốn chuyển file tới 1GB thì cần gắn tài khoản người dùng "
                    "(WAVMP3_USER_SESSION) cho bot."
                ),
                quote=True,
            )
            return
        use_user = True

    tmpdir = tempfile.mkdtemp(prefix="wavmp3_")
    wav_path = os.path.join(tmpdir, "input.wav")
    mp3_path = os.path.join(tmpdir, "output.mp3")

    # --- kiểm tra dung lượng đĩa cho file lớn ---
    if use_user and size:
        try:
            free = shutil.disk_usage(tmpdir).free
        except Exception:
            free = 0
        need = int(size * 1.3) + 50 * 1024 * 1024
        if free and free < need:
            shutil.rmtree(tmpdir, ignore_errors=True)
            await message.reply_text(
                bq(
                    f"❌ Máy chủ không đủ dung lượng trống để chuyển file "
                    f"{_fmt_size(size)} (cần ~{_fmt_size(need)})."
                ),
                quote=True,
            )
            return

    # --- tin trạng thái: phản hồi ngay khi bắt đầu chuyển ---
    try:
        status_msg = await message.reply_text(
            bq("⏳ Đang chuyển file .wav sang .mp3, chờ xíu..."),
            quote=True,
        )
    except Exception:
        status_msg = None
    status = _Status(status_msg)
    stage = "tải file WAV"

    try:
        # --- tải file (kèm % tiến độ) ---
        prog = _Progress(status, "Đang tải file")
        if use_user:
            uc = await _get_user_client()
            umsg = await uc.get_messages(message.chat.id, message.id)
            if umsg is None or (not umsg.audio and not umsg.document):
                await status.set(
                    "❌ Không lấy được file WAV này (tài khoản chưa vào nhóm này?).",
                    force=True,
                )
                return
            await uc.download_media(umsg, file_name=wav_path, progress=prog.cb)
        else:
            await message.download(file_name=wav_path, progress=prog.cb)
        if not os.path.exists(wav_path) or os.path.getsize(wav_path) == 0:
            await status.set("❌ Không tải được file WAV này.", force=True)
            return

        # --- chuyển sang MP3 ---
        stage = "chuyển sang MP3"
        await status.set("⏳ Đang chuyển sang MP3...", force=True)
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
            await status.set("❌ Không chuyển được file WAV này sang MP3.", force=True)
            return

        # --- gửi file MP3 (kèm % tiến độ) ---
        stage = "gửi file MP3"
        out_name = _base_name(message) + ".mp3"
        mp3_size = os.path.getsize(mp3_path)
        prog2 = _Progress(status, "Đang gửi file MP3")
        if mp3_size <= MAX_BOT_UPLOAD:
            try:
                await message.reply_audio(
                    audio=mp3_path,
                    file_name=out_name,
                    quote=True,
                    progress=prog2.cb,
                )
            except Exception as bot_err:
                # Bot gửi lỗi thì thử tài khoản người dùng trước khi
                # báo lỗi; chỉ báo khi cả hai đường đều không gửi được.
                uc = await _get_user_client()
                if uc is None:
                    raise RuntimeError(
                        f"bot gửi lỗi ({bot_err}) và chưa gắn session "
                        "tài khoản người dùng để gửi dự phòng"
                    )
                await uc.send_audio(
                    message.chat.id, mp3_path, file_name=out_name,
                    progress=prog2.cb,
                )
            await status.delete()
        else:
            uc = await _get_user_client()
            if uc is None:
                await status.set(
                    "❌ File MP3 lớn hơn 50MB mà chưa gắn tài khoản người dùng để gửi.",
                    force=True,
                )
                return
            await uc.send_audio(
                message.chat.id, mp3_path, file_name=out_name, progress=prog2.cb
            )
            await status.set(
                "✅ Đã chuyển xong, file MP3 đã gửi (file lớn nên gửi từ tài khoản của bạn).",
                force=True,
            )
            if status_msg is not None:
                asyncio.create_task(_delete_later(status_msg, 10))
    except Exception as e:
        # Báo đúng giai đoạn lỗi: lỗi gửi không báo thành lỗi chuyển.
        LOGGER.warning("wav->mp3 lỗi ở giai đoạn %s: %s", stage, e)
        await status.set(
            f"❌ Lỗi khi {stage}: {e}", force=True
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
