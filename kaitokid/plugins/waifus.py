import asyncio
import os
import time

import requests
from logging import getLogger

from pyrogram import filters
from pyrogram.types import Message
from kaitokid import app
from kaitokid.core.decorator.errors import capture_err
from kaitokid.helper.functions import (bq,
    DAILY_LIMIT,
    is_daily_unlimited,
    rate_day,
)
from kaitokid.vars import COMMAND_HANDLER
from database.funny_db import get_daily_usage_count, increment_daily_usage

LOGGER = getLogger("KaitoKid")
logger = LOGGER

__MODULE__ = "HHTươngTác"
__HELP__ = (
    "<blockquote>/punch, /slap, /lick, /kill, /hug, /bite, /kiss, /highfive, /die, /run, /shoot, /dance [trả lời một tin nhắn hoặc không] - Gửi ảnh động tương tác.</blockquote>"
)

# Danh sách lệnh và thông tin tương ứng
COMMANDS = {
    "punch": {"emoji": "💥", "text": "đấm"},
    "slap": {"emoji": "😒", "text": "tát"},
    "lick": {"emoji": "😛", "text": "liếm"},
    "kill": {"emoji": "😵", "text": "giết"},
    "hug": {"emoji": "🤗", "text": "ôm"},
    "bite": {"emoji": "😈", "text": "cắn"},
    "kiss": {"emoji": "😘", "text": "hôn"},
    "highfive": {"emoji": "🙌", "text": "đập tay"},
    "die": {"emoji": "💀", "text": "chết"},
    "run": {"emoji": "🏃", "text": "chạy"},
    "shoot": {"emoji": "🔫", "text": "bắn"},
    "dance": {"emoji": "💃", "text": "nhảy"}
}

# Cache GIF gần nhất theo lệnh + cooldown khi waifu.it trả 429, tránh
# spam gọi API lúc đang bị giới hạn và vẫn có GIF dự phòng để trả.
_GIF_CACHE = {}
_RATE_LIMITED_UNTIL = 0.0


def _fetch_animation(api_token, animation_type):
    url = f"https://waifu.it/api/v4/{animation_type}"
    headers = {"Authorization": api_token} if api_token else {}
    return requests.get(url, headers=headers, timeout=10)


async def get_animation(api_token, animation_type):
    global _RATE_LIMITED_UNTIL
    cached = _GIF_CACHE.get(animation_type)
    if time.monotonic() < _RATE_LIMITED_UNTIL:
        return cached
    try:
        response = await asyncio.to_thread(
            _fetch_animation, api_token, animation_type
        )
        if response.status_code == 429:
            try:
                retry_after = float(response.headers.get("Retry-After", 60))
            except (TypeError, ValueError):
                retry_after = 60
            retry_after = min(max(retry_after, 30), 300)
            _RATE_LIMITED_UNTIL = time.monotonic() + retry_after
            logger.warning(
                "waifu.it rate limited (429) for %s, cooldown %.0fs",
                animation_type, retry_after,
            )
            return cached
        response.raise_for_status()
        gif_url = response.json().get("url")
        if gif_url:
            _GIF_CACHE[animation_type] = gif_url
        return gif_url or cached
    except Exception as e:
        logger.error(f"Failed to fetch animation for {animation_type}: {e}")
        return cached


def _is_rate_limited():
    return time.monotonic() < _RATE_LIMITED_UNTIL

@app.on_message(
    filters.command(list(COMMANDS.keys()), COMMAND_HANDLER)
    & ~filters.forwarded
    & ~filters.via_bot
)
@capture_err
async def animation_command(_, ctx: Message):
    # Phản hồi ngay lập tức khi nhận lệnh
    msg = await ctx.reply_msg(bq("Đang xử lý ảnh động..."), quote=True)
    command = "animation"

    try:
        # Validate sender
        if not ctx.from_user:
            await msg.edit_msg(bq("Lệnh này chỉ dành cho người dùng, không phải kênh hoặc nhóm ẩn danh!"))
            return

        # Get sender and chat info
        sender_id = ctx.from_user.id
        sender = ctx.from_user.mention(style="markdown")
        chat_id = ctx.chat.id
        command = ctx.command[0].lower()

        # Check if sender can use the command
        # (admin/chủ bot vô hạn; người khác tối đa 10 lượt/ngày/lệnh).
        if not await is_daily_unlimited(ctx, sender_id):
            used = await get_daily_usage_count(
                chat_id, sender_id, command, rate_day()
            )
            if used >= DAILY_LIMIT:
                await msg.edit_msg(
                    bq(f"🚫 Bạn đã dùng hết {DAILY_LIMIT} lượt lệnh /{command} hôm nay. Hãy thử lại vào ngày mai! 😊")
                )
                return

        # Determine target
        target = sender
        if ctx.reply_to_message:
            target = (
                ctx.reply_to_message.from_user.mention(style="markdown")
                if ctx.reply_to_message.from_user
                else ctx.reply_to_message.sender_chat.title
            )

        # Fetch animation
        api_token = os.environ.get("WAIFU_API_TOKEN", "")
        gif_url = await get_animation(api_token, command)

        if gif_url:
            caption = f"{sender} {COMMANDS[command]['text']} {target}! {COMMANDS[command]['emoji']}"
            await ctx.reply_animation(animation=gif_url, caption=bq(caption), quote=True)
            # Update sender's command usage (admin không tính lượt).
            if not await is_daily_unlimited(ctx, sender_id):
                await increment_daily_usage(chat_id, sender_id, command, rate_day())
            await msg.delete()
        elif _is_rate_limited():
            await msg.edit_msg(bq("⏳ Nguồn ảnh động đang bị giới hạn lượt gọi, thử lại sau ít phút nhé!"))
        else:
            await msg.edit_msg(bq("Không thể lấy ảnh động. Vui lòng thử lại sau!"))
    except Exception as e:
        logger.error(f"Error in {command} command: {str(e)}")
        await msg.edit_msg(bq("Lỗi, vui lòng thử lại sau! 😔"))