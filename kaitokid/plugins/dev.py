import asyncio
import contextlib
import html
import io
import json
import os
import pickle
import platform
import re
import sys
import traceback
import logging
from logging import getLogger
from datetime import datetime
from inspect import getfullargspec
from shutil import disk_usage
from time import time
from typing import Any, Optional, Tuple

import aiohttp
import cloudscraper
import requests
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont
from psutil import Process, boot_time, cpu_count, cpu_percent
from psutil import disk_usage as disk_usage_percent
from psutil import net_io_counters, virtual_memory
from pyrogram import Client
from pyrogram import __version__ as pyrover
from pyrogram import enums, filters
from pyrogram.errors import (
    ChannelInvalid,
    ChatSendPhotosForbidden,
    ChatSendPlainForbidden,
    FloodWait,
    MessageTooLong,
    PeerIdInvalid,
)
from pyrogram.raw.types import UpdateBotStopped
from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)

from database.gban_db import add_gban_user, is_gbanned_user, remove_gban_user
from database.users_chats_db import db
from kaitokid import BOT_NAME, app, botStartTime, kaitokid_version, user
from kaitokid.core.decorator import new_task
from kaitokid.helper.eval_helper import format_exception, meval
from kaitokid.helper.functions import bq, extract_user, extract_user_and_reason
from kaitokid.helper.http import fetch
from kaitokid.helper.human_read import get_readable_file_size, get_readable_time
from kaitokid.helper.localization import use_chat_lang
from kaitokid.log_channel import log_block, send_log, send_log_message
from kaitokid.vars import AUTO_RESTART, COMMAND_HANDLER, LOG_CHANNEL, SUDO

LOGGER = getLogger("KaitoKid")

__MODULE__ = "LệnhChoDev"
__HELP__ = """
**Chỉ dành cho chủ sở hữu bot.**
<blockquote>/run [args] - Chạy lệnh eval CMD  
/logs [int] - Kiểm tra nhật ký bot  
/dlogs [int] - Xóa nhật ký bot  
/shell [args] - Chạy lệnh Exec/Terminal CMD  
/disablechat [chat id] - Thêm nhóm vào danh sách đen  
/enablechat [chat id] - Xoá nhóm khỏi danh sách đen  
/gban [chat id] - Cấm người dùng trên toàn bộ nhóm  
/ungban [chat id] - Bỏ cấm người dùng trên toàn bộ nhóm  
/listgroup - Liệt kê tất cả nhóm có bot (tên, id, link, số member)  
/group [id nhóm hoặc @username] - Xem thông tin + quyền bot của 1 nhóm/kênh  
/thongbao [nội dung] - Thông báo toàn nhóm, kèm ảnh/file (caption lệnh hoặc reply tin), giữ nguyên định dạng chữ  
/restart - Cập nhật và khởi động lại bot  

**Dành cho người dùng công khai**
/json - Gửi cấu trúc tin nhắn Telegram ở định dạng JSON sử dụng kiểu Pyrogram</blockquote>
"""

var = {}
teskode = {}


async def edit_or_reply(self, msg, **kwargs):
    func = msg.edit if not self.me.is_bot else msg.reply
    spec = getfullargspec(func.__wrapped__).args
    await func(**{k: v for k, v in kwargs.items() if k in spec})


@app.on_message(filters.command(["privacy"], COMMAND_HANDLER))
@use_chat_lang()
async def privacy_policy(self: Client, ctx: Message, strings):
    await ctx.reply_msg(bq(strings("privacy_policy").format(botname=self.me.first_name)), message_effect_id=5104841245755180586 if ctx.chat.type.value == "private" else None)


@app.on_message(filters.command(["stars"], COMMAND_HANDLER))
async def star_donation(self: Client, ctx: Message):
    amount = ctx.command[1] if len(ctx.command) == 2 and ctx.command[1].isdigit() else 5
    await self.send_invoice(
        ctx.chat.id,
        title="Ủng hộ KaitoKid",
        description="Bạn có thể ủng hộ tôi qua việc tặng sao",
        currency="XTR",
        prices=[LabeledPrice(label="Ủng hộ", amount=amount)],
        message_thread_id=ctx.message_thread_id,
        payload="stars",
    )


@app.on_pre_checkout_query()
async def pre_checkout_query_handler(_: Client, query: PreCheckoutQuery):
    await query.answer(success=True)


@app.on_message(filters.private, group=3)
async def successful_payment_handler(_: Client, message: Message):
    if message.successful_payment:
        await message.reply(
            bq(f"Cảm ơn vì đã ủng hộ <b>{message.successful_payment.total_amount} {message.successful_payment.currency}</b>! Your transaction ID is : <code>{message.successful_payment.telegram_payment_charge_id}</code>")
        )


@app.on_message(filters.command(["refund_star"], COMMAND_HANDLER))
async def refund_star_payment(client: Client, message: Message):
    if len(message.command) == 1:
        return await message.reply_msg(
            bq("Please input telegram_payment_charge_id after command.")
        )
    trx_id = message.command[1]
    try:
        await client.refund_star_payment(message.from_user.id, trx_id)
        await message.reply_msg(
            bq(f"Great {message.from_user.mention}, your stars has been refunded to your balance.")
        )
    except Exception as e:
        await message.reply_msg(bq(e))


@app.on_message(filters.command(["logs"], COMMAND_HANDLER) & filters.user(SUDO))
@use_chat_lang()
async def log_file(_, ctx: Message, strings):
    """Send log file as document"""
    msg = await ctx.reply_msg(bq("<b>Đang đọc logs ...</b>"), quote=True)
    
    if len(ctx.command) == 1:
        try:
            file_size = os.path.getsize("KaitoKidLogs.txt")
            await ctx.reply_document(
                "KaitoKidLogs.txt",
                caption=bq(f"Log Bot\nKích cỡ: {get_readable_file_size(file_size)}"),
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                strings("cl_btn"),
                                f"close#{ctx.from_user.id}",
                            )
                        ]
                    ]
                ),
            )
            await msg.delete_msg()
        except Exception as e:
            await msg.edit_msg(bq(f"Lỗi khi gửi logs: {str(e)}"))
            
    elif len(ctx.command) == 2:
        val = ctx.text.split()
        tail = await shell_exec(f"tail -n {val[1]} -v KaitoKidLogs.txt")
        try:
            with io.BytesIO(str.encode(tail[0])) as s:
                s.name = "Logs-Tail.txt"
                await ctx.reply_document(
                    s,
                    caption=bq(f"{val[1]} dòng cuối Logs của bot"),
                    reply_markup=InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton(
                                    strings("cl_btn"),
                                    f"close#{ctx.from_user.id}",
                                )
                            ]
                        ]
                    ),
                )
            await msg.delete_msg()
        except Exception as e:
            await msg.edit_msg(bq(f"Lỗi khi xử lý lệnh: {str(e)}"))
            
    else:
        await msg.edit_msg(bq("Không hỗ trợ kiểu"))

@app.on_message(filters.command(["dlogs"], COMMAND_HANDLER) & filters.user(SUDO))
@use_chat_lang()
async def delete_logs(_, ctx: Message, strings):
    """Delete log file content"""
    msg = await ctx.reply_msg(bq("<b>Đang xử lý xóa log ...</b>"), quote=True)
    try:
        # Ghi đè file log bằng file rỗng
        with open("KaitoKidLogs.txt", "w") as file:
            file.write("")
        await msg.edit_msg(bq("File logs được xóa thành công!"))
    except Exception as e:
        await msg.edit_msg(bq(f"Lỗi khi xóa logs: {str(e)}"))



@app.on_message(filters.command(["stats"], COMMAND_HANDLER) & filters.user(SUDO))
@new_task
async def server_stats(_, ctx: Message) -> "Message":
    """
    Give system stats of the server.
    """
    total, used, free = disk_usage(".")
    process = Process(os.getpid())

    botuptime = get_readable_time(time() - botStartTime)
    osuptime = get_readable_time(time() - boot_time())
    currentTime = get_readable_time(time() - botStartTime)
    botusage = f"{round(process.memory_info()[0]/1024 ** 2)} MB"

    upload = get_readable_file_size(net_io_counters().bytes_sent)
    download = get_readable_file_size(net_io_counters().bytes_recv)

    cpu_percentage = cpu_percent()
    cpu_counts = cpu_count()

    ram_percentage = virtual_memory().percent
    ram_total = get_readable_file_size(virtual_memory().total)
    ram_used = get_readable_file_size(virtual_memory().used)

    disk_percenatge = disk_usage_percent("/").percent
    disk_total = get_readable_file_size(total)
    disk_used = get_readable_file_size(used)
    disk_free = get_readable_file_size(free)

    neofetch = (await shell_exec("neofetch --stdout"))[0]

    caption = f"<b>{BOT_NAME} {kaitokid_version} is Up and Running successfully.</b>\n\n<code>{neofetch}</code>\n\n**OS Uptime:** <code>{osuptime}</code>\n<b>Bot Uptime:</b> <code>{currentTime}</code>\n**Bot Usage:** <code>{botusage}</code>\n\n**Total Space:** <code>{disk_total}</code>\n**Free Space:** <code>{disk_free}</code>\n\n**Download:** <code>{download}</code>\n**Upload:** <code>{upload}</code>\n\n<b>PyroFork Version</b>: <code>{pyrover}</code>\n<b>Python Version</b>: <code>{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]} {sys.version_info[3].title()}</code>"

    if "oracle" in platform.uname().release:
        return await ctx.reply_msg(bq(caption), quote=True)

    start = datetime.now()
    msg = await ctx.reply_photo(
        photo="https://te.legra.ph/file/30a82c22854971d0232c7.jpg",
        caption=bq(caption),
        quote=True,
    )
    end = datetime.now()

    image = Image.open("assets/statsbg.jpg").convert("RGB")
    IronFont = ImageFont.truetype("assets/IronFont.otf", 42)
    draw = ImageDraw.Draw(image)

    def draw_progressbar(coordinate, progress):
        progress = 110 + (progress * 10.8)
        draw.ellipse((105, coordinate - 25, 127, coordinate), fill="#FFFFFF")
        draw.rectangle((120, coordinate - 25, progress, coordinate), fill="#FFFFFF")
        draw.ellipse(
            (progress - 7, coordinate - 25, progress + 15, coordinate), fill="#FFFFFF"
        )

    draw_progressbar(243, int(cpu_percentage))
    draw.text(
        (225, 153),
        f"( {cpu_counts} core, {cpu_percentage}% )",
        (255, 255, 255),
        font=IronFont,
    )

    draw_progressbar(395, int(disk_percenatge))
    draw.text(
        (335, 302),
        f"( {disk_used} / {disk_total}, {disk_percenatge}% )",
        (255, 255, 255),
        font=IronFont,
    )

    draw_progressbar(533, int(ram_percentage))
    draw.text(
        (225, 445),
        f"( {ram_used} / {ram_total} , {ram_percentage}% )",
        (255, 255, 255),
        font=IronFont,
    )

    draw.text((335, 600), f"{botuptime}", (255, 255, 255), font=IronFont)
    draw.text(
        (857, 607),
        f"{(end-start).microseconds/1000} ms",
        (255, 255, 255),
        font=IronFont,
    )

    image.save("stats.png")
    await msg.edit_media(media=InputMediaPhoto("stats.png", caption=caption))
    os.remove("stats.png")


# Gban
@app.on_message(filters.command("gban", COMMAND_HANDLER) & filters.user(SUDO))
async def ban_globally(self: Client, ctx: Message):
    user_id, reason = await extract_user_and_reason(ctx)
    if not user_id:
        return await ctx.reply_text(bq("Tôi không thể tìm thấy người dùng đó."))
    if not reason:
        return await ctx.reply(bq("Không có lý do được cung cấp."))

    try:
        getuser = await app.get_users(user_id)
        user_mention = getuser.mention
        user_id = getuser.id
    except PeerIdInvalid:
        user_mention = int(user_id)
        user_id = int(user_id)

    from_user = ctx.from_user

    if user_id in [from_user.id, self.me.id] or user_id in SUDO:
        return await ctx.reply_text(bq("Tôi không thể cấm người dùng đó."))
    served_chats = await db.get_all_chats()
    m = await ctx.reply_text(
        bq(f"**Cấm {user_mention} Toàn bộ! Việc này có thể mất nhiều thời gian.**")
    )
    await add_gban_user(user_id)
    number_of_chats = 0
    async for served_chat in served_chats:
        try:
            await app.ban_chat_member(served_chat["id"], user_id)
            number_of_chats += 1
            await asyncio.sleep(1)
        except FloodWait as e:
            await asyncio.sleep(int(e.value))
        except Exception:
            pass
    with contextlib.suppress(Exception):
        await app.send_message(
            user_id,
            bq(f"Xin chào, Bạn đã bị cấm trên toàn cầu bởi {from_user.mention}, Bạn có thể kháng cáo lệnh cấm này bằng cách nói chuyện với anh ấy."),
        )
    await m.edit(f"Đã cấm {user_mention} toàn cầu!")
    ban_text = (
        "<blockquote expandable>🛡️ <b>CẤM TOÀN CẦU</b>\n"
        f"👤 Người bị cấm: {user_mention} (<code>{user_id}</code>)\n"
        f"👮 Admin: {from_user.mention}\n"
        f"💬 Từ nhóm: <b>{ctx.chat.title}</b> (<code>{ctx.chat.id}</code>)\n"
        f"📝 Lý do: <i>{reason}</i>\n"
        f"📊 Số nhóm bot đang ở: <b>{number_of_chats}</b>"
        "</blockquote>"
    )
    try:
        m2 = await send_log_message(app, bq(ban_text), topic="other")
        await m.edit(
            f"Đã cấm {user_mention} toàn cầu!\nNhật ký hành động: {m2.link}",
            disable_web_page_preview=True,
        )
    except Exception:
        await ctx.reply_text(
            bq("Người Dùng Đã Bị Cấm, Nhưng Hành Động Gban Này Không Được Ghi Lại, Thêm Tôi Vào LOG_CHANNEL")
        )


# Ungban
@app.on_message(filters.command("ungban", COMMAND_HANDLER) & filters.user(SUDO))
async def unban_globally(_, ctx: Message):
    user_id = await extract_user(ctx)
    if not user_id:
        return await ctx.reply_text(bq("Tôi không thể tìm thấy người dùng đó."))
    try:
        getuser = await app.get_users(user_id)
        user_mention = getuser.mention
        user_id = getuser.id
    except PeerIdInvalid:
        user_mention = int(user_id)
        user_id = int(user_id)

    is_gbanned = await is_gbanned_user(user_id)
    if not is_gbanned:
        await ctx.reply_text(bq("Tôi không nhớ đã cấm anh ấy."))
    else:
        await remove_gban_user(user_id)
        await ctx.reply_text(bq(f"Đã bỏ lệnh cấm {user_mention}.'"))


# ---------- /listgroup + /group (xem nhóm có bot, chỉ chủ bot) ----------
def _fmt_num(n) -> str:
    """Định dạng số kiểu VN: 1234 -> 1.234."""
    try:
        return f"{int(n):,}".replace(",", ".")
    except (TypeError, ValueError):
        return "?"


def _chat_link(chat) -> str:
    """Link của nhóm/kênh: ưu tiên @username, rồi invite_link."""
    username = getattr(chat, "username", None)
    if username:
        return f"https://t.me/{username}"
    link = getattr(chat, "invite_link", None)
    return link if link else "Không có link"


_CHAT_TYPE_LABEL = {
    enums.ChatType.GROUP: "Nhóm",
    enums.ChatType.SUPERGROUP: "Siêu nhóm",
    enums.ChatType.CHANNEL: "Kênh",
}


async def _members_count(chat) -> str:
    """Số thành viên (dùng sẵn members_count nếu có, không thì gọi API)."""
    count = getattr(chat, "members_count", None)
    if count is None:
        try:
            count = await app.get_chat_members_count(chat.id)
        except Exception:
            return "?"
    return _fmt_num(count)


@app.on_message(filters.command(["listgroup"], COMMAND_HANDLER) & filters.user(SUDO))
@new_task
async def list_groups(_, message: Message):
    msg = await message.reply(bq("Đang lấy danh sách nhóm..."))
    # Bot không dùng được messages.GetDialogs (Telegram cấm bot), nên lấy
    # danh sách nhóm từ DB kk_groups (bot ghi lại khi gặp nhóm), rồi lấy
    # tên/link/số member trực tiếp từ Telegram cho từng nhóm.
    try:
        chats = await db.get_all_chats()
        rows = []
        async for chat in chats:
            rows.append(chat)
    except Exception as e:
        return await msg.edit_text(
            bq(f"Không lấy được danh sách nhóm: {html.escape(str(e))}")
        )
    if not rows:
        return await msg.edit_text(bq("Bot chưa ở trong nhóm/kênh nào."))
    lines = []
    skipped = 0
    for row in rows:
        chat_id = row.get("id")
        try:
            full = await app.get_chat(chat_id)
        except Exception:
            # bot đã rời nhóm hoặc không vào được nữa
            skipped += 1
            continue
        title = html.escape(full.title or row.get("title") or "Không tên")
        type_label = _CHAT_TYPE_LABEL.get(full.type, "Nhóm")
        count_s = await _members_count(full)
        link = html.escape(_chat_link(full))
        disabled = ""
        try:
            if row.get("chat_status", {}).get("is_disabled"):
                disabled = " (Đã cấm)"
        except Exception:
            pass
        lines.append(
            f"{len(lines) + 1}. <b>{title}</b> ({type_label}){disabled}\n"
            f"   🆔 <code>{full.id}</code>\n"
            f"   🔗 {link}\n"
            f"   👥 {count_s} thành viên"
        )
    if not lines:
        return await msg.edit_text(
            bq("Bot chưa ở trong nhóm/kênh nào (hoặc đã rời hết).")
        )
    text = (
        f"<blockquote expandable>📋 <b>DANH SÁCH NHÓM CÓ BOT</b> ({len(lines)})\n\n"
        + "\n\n".join(lines)
        + "</blockquote>"
    )
    if skipped:
        text += f"\n\n<i>Bỏ qua {skipped} nhóm bot đã rời/không vào được.</i>"
    try:
        await msg.edit_text(bq(text))
    except MessageTooLong:
        plain = (
            text.replace("<blockquote expandable>", "")
            .replace("</blockquote>", "")
            .replace("<b>", "").replace("</b>", "")
            .replace("<code>", "").replace("</code>", "")
        )
        with open("listgroup.txt", "w+", encoding="utf-8") as outfile:
            outfile.write(plain)
        await message.reply_document("listgroup.txt", caption=bq("Danh sách nhóm có bot"))
        await msg.delete()


# Nhãn quyền bot trong nhóm/kênh
_PRIV_LABELS_GROUP = [
    ("can_manage_chat", "Quản lý nhóm"),
    ("can_delete_messages", "Xóa tin nhắn"),
    ("can_manage_video_chats", "Quản lý video chat"),
    ("can_restrict_members", "Chặn/hạn chế thành viên"),
    ("can_promote_members", "Thêm quản trị viên"),
    ("can_change_info", "Đổi thông tin nhóm"),
    ("can_invite_users", "Mời thành viên"),
    ("can_pin_messages", "Ghim tin nhắn"),
    ("can_manage_topics", "Quản lý chủ đề"),
    ("is_anonymous", "Ẩn danh"),
]
_PRIV_LABELS_CHANNEL = [
    ("can_manage_chat", "Quản lý kênh"),
    ("can_delete_messages", "Xóa tin nhắn"),
    ("can_post_messages", "Đăng tin"),
    ("can_edit_messages", "Sửa tin"),
    ("can_change_info", "Đổi thông tin kênh"),
    ("can_invite_users", "Mời thành viên"),
]


@app.on_message(filters.command(["group"], COMMAND_HANDLER) & filters.user(SUDO))
@new_task
async def group_info(_, message: Message):
    if len(message.command) < 2:
        return await message.reply(
            bq("Dùng: <code>/group {id nhóm hoặc @username}</code>")
        )
    target = message.command[1]
    try:
        target_id = int(target)
    except ValueError:
        target_id = target
    try:
        chat = await app.get_chat(target_id)
    except Exception:
        return await message.reply(
            bq("Không tìm thấy nhóm/kênh này. Kiểm tra lại id hoặc @username.")
        )
    title = html.escape(chat.title or "Không tên")
    type_label = _CHAT_TYPE_LABEL.get(chat.type, "Nhóm")
    count_s = await _members_count(chat)
    link = html.escape(_chat_link(chat))
    info = (
        "<blockquote expandable>ℹ️ <b>THÔNG TIN NHÓM</b>\n"
        f"📌 Tên: <b>{title}</b>\n"
        f"🆔 ID: <code>{chat.id}</code>\n"
        f"🔗 Link: {link}\n"
        f"👥 Thành viên: {count_s}\n"
        f"📝 Loại: {type_label}</blockquote>"
    )
    try:
        me = await app.get_chat_member(chat.id, "me")
    except Exception:
        me = None
    if me is None:
        perm = "Không lấy được quyền (bot có thể đã bị xóa khỏi nhóm)."
    elif me.status == enums.ChatMemberStatus.OWNER:
        perm = "👑 <b>Chủ sở hữu</b> — toàn quyền."
    elif me.status == enums.ChatMemberStatus.ADMINISTRATOR:
        labels = (
            _PRIV_LABELS_CHANNEL
            if chat.type == enums.ChatType.CHANNEL
            else _PRIV_LABELS_GROUP
        )
        privs = getattr(me, "privileges", None)
        rows = ["🛡️ <b>Quản trị viên</b>"]
        for attr, label in labels:
            has = bool(privs and getattr(privs, attr, False))
            rows.append(f"{'✅' if has else '❌'} {label}")
        perm = "\n".join(rows)
    else:
        status_label = {
            enums.ChatMemberStatus.MEMBER: "👤 Thành viên thường",
            enums.ChatMemberStatus.RESTRICTED: "⛔ Bị hạn chế",
            enums.ChatMemberStatus.LEFT: "🚪 Đã rời nhóm",
            enums.ChatMemberStatus.BANNED: "🚫 Bị cấm",
        }.get(me.status, str(me.status))
        perm = f"{status_label} — không có quyền quản trị."
    perms = "<blockquote expandable>🤖 <b>QUYỀN CỦA BOT</b>\n" + perm + "</blockquote>"
    await message.reply(bq(info + "\n\n" + perms))


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _shift_entities(entities, cut: int):
    """Dời entities sau khi cắt tiền tố lệnh, giữ nguyên định dạng từng chữ.

    Offset/length của Telegram tính theo đơn vị UTF-16. Entity nào nằm
    trong phần bị cắt (vd bot_command) thì bỏ, entity vắt qua điểm cắt
    thì thu ngắn lại.
    """
    from pyrogram.types import MessageEntity

    out = []
    for e in entities or []:
        start, length = e.offset, e.length
        if start + length <= cut:
            continue
        if start < cut:
            length -= cut - start
            start = cut
        out.append(
            MessageEntity(
                type=e.type,
                offset=start - cut,
                length=length,
                url=getattr(e, "url", None),
                user=getattr(e, "user", None),
                language=getattr(e, "language", None),
                custom_emoji_id=getattr(e, "custom_emoji_id", None),
                collapsed=getattr(e, "collapsed", None),
            )
        )
    return out



async def _thongbao_mixed(body, kept, target):
    """Parse dấu markdown/trích dẫn ở đoạn chưa định dạng, giữ entities cũ."""
    from pyrogram.types import MessageEntity as _ME

    pos = [0]
    for ch in body:
        pos.append(pos[-1] + (2 if ord(ch) > 0xFFFF else 1))
    u2i = {u: i for i, u in enumerate(pos)}
    spans = sorted((e.offset, e.offset + e.length) for e in kept if e.length)
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    segments, cursor = [], 0
    for a, b in merged:
        if a > cursor:
            segments.append((cursor, a, False))
        segments.append((a, b, True))
        cursor = b
    if cursor < pos[-1]:
        segments.append((cursor, pos[-1], False))

    out_text, out_ents = "", []
    # delta_at[u] = độ dời tích lũy tại vị trí UTF-16 gốc u
    deltas = []  # (vị trí gốc kết thúc segment, delta tích lũy sau segment)
    delta = 0
    for a, b, formatted in segments:
        seg = body[u2i.get(a, len(body)):u2i.get(b, len(body))]
        if formatted or not re.search(
            r"\*\*|__|~~|--|`|\|\||\[[^\]]+\]\([^)]+\)|^> ", seg, re.M
        ):
            out_text += seg
        else:
            parsed = await app.parser.parse(seg, enums.ParseMode.MARKDOWN)
            lead = seg[: len(seg) - len(seg.lstrip())]
            trail = seg[len(seg.rstrip()):] if seg.strip() else ""
            base_u = _utf16_len(out_text) + _utf16_len(lead)
            out_text += lead + parsed["message"] + trail
            for e in parsed.get("entities") or []:
                ent = _ME._parse(app, e, {})
                if ent:
                    ent.offset += base_u
                    out_ents.append(ent)
            delta += _utf16_len(lead + parsed["message"] + trail) - (b - a)
        deltas.append((b, delta))

    def delta_before(u):
        d = 0
        for end_u, cum in deltas:
            if end_u <= u:
                d = cum
            else:
                break
        return d

    for e in kept:
        e.offset += delta_before(e.offset)
        out_ents.append(e)
    out_ents.sort(key=lambda e: e.offset)
    return out_text, out_ents, target

async def _thongbao_text(message: Message):
    """Lấy nội dung sau /thongbao kèm định dạng.

    - Chữ Minh đã định dạng sẵn trong Telegram (đậm/nghiêng/gạch chân/
      gạch ngang/code/spoiler/link/trích dẫn/custom emoji): giữ nguyên
      entities từng đoạn.
    - Chưa định dạng mà gõ dấu: **đậm** __nghiêng__ --gạch chân--
      ~~gạch ngang~~ `code` ||spoiler|| [chữ](link), dòng bắt đầu
      bằng "> " là trích dẫn, "**>" là trích dẫn thu gọn.
    Trả (text, entities, target): target là chat_id nếu nội dung bắt
    đầu bằng id nhóm dạng -100... (gửi thử 1 nhóm), ngược lại None
    (gửi toàn bộ nhóm). Không có nội dung -> ("", [], None).
    """
    raw = message.text or message.caption or ""
    entities = message.entities or message.caption_entities or []
    m = re.match(r"^[!/.]\w+(?:@\w+)?[ \t]*\n?", raw)
    if not m:
        return "", [], None
    body = raw[m.end():]
    target = None
    tm = re.match(r"(-100\d{6,})[ \t]+", body)
    if tm:
        target = int(tm.group(1))
        body = body[tm.end():]
    if not body.strip() and target is None:
        return "", [], None
    cut = _utf16_len(raw[: len(raw) - len(body)])
    kept = _shift_entities(entities, cut)
    # Chỉ còn entity thường (link/mention tự nhận) hoặc không có entity
    # định dạng nào mà có dấu markdown/trích dẫn thì parse dấu.
    fmt_types = {
        enums.MessageEntityType.BOLD, enums.MessageEntityType.ITALIC,
        enums.MessageEntityType.UNDERLINE, enums.MessageEntityType.STRIKETHROUGH,
        enums.MessageEntityType.CODE, enums.MessageEntityType.PRE,
        enums.MessageEntityType.SPOILER, enums.MessageEntityType.BLOCKQUOTE,
        enums.MessageEntityType.TEXT_LINK,
        enums.MessageEntityType.CUSTOM_EMOJI,
    }
    has_marks = bool(
        re.search(r"\*\*|__|~~|--|`|\|\||\[[^\]]+\]\([^)]+\)|^> ", body, re.M)
    )
    if has_marks:
        try:
            return await _thongbao_mixed(body, kept, target)
        except Exception:
            LOGGER.exception("thongbao: parse markdown lỗi, gửi text gốc")
    return body, kept, target


@app.on_message(filters.command(["thongbao"], COMMAND_HANDLER) & filters.user(SUDO))
@new_task
async def thongbao(_, message: Message):
    """Gửi thông báo tới toàn bộ nhóm/kênh đang có bot. Chỉ cần gửi 1 lần.

    Cách dùng:
    - /thongbao <nội dung>: chữ định dạng sẵn giữ nguyên từng đoạn;
      hoặc gõ dấu **đậm** __nghiêng__ --gạch chân-- ~~gạch ngang~~
      `code` ||spoiler|| [chữ](link), dòng "> " là trích dẫn.
    - Gửi ảnh/video/file kèm caption /thongbao <nội dung>: gửi kèm
      media đó, caption giữ định dạng.
    - Reply vào 1 tin (ảnh/file/video/album/chữ đã định dạng) rồi
      /thongbao: gửi nguyên tin đó. Thêm chữ sau lệnh thì chữ đó
      thành caption mới (media) hoặc nối thêm (tin chữ).
    """
    text, entities, target = await _thongbao_text(message)
    replied = message.reply_to_message
    own_media = message.media not in (None, enums.MessageMediaType.WEB_PAGE_PREVIEW)
    if not text and not replied and not own_media:
        return await message.reply_text(
            bq(
                "📣 <b>Thông báo tới toàn bộ nhóm</b>\n"
                "/thongbao &lt;nội dung&gt; — chữ định dạng sẵn giữ nguyên, "
                "hoặc dấu **đậm** __nghiêng__ --gạch chân-- ~~gạch ngang~~ "
                "`code` ||spoiler||, dòng &gt; là trích dẫn.\n"
                "Kèm ảnh/file: gửi media với caption /thongbao &lt;nội dung&gt;, "
                "hoặc reply vào tin/ảnh/file rồi /thongbao.\n"
                "Gửi thử 1 nhóm: /thongbao -100xxxxxxxxxx &lt;nội dung&gt;."
            )
        )
    msg = await message.reply_text(bq("📣 Đang gửi thông báo tới các nhóm..."))
    try:
        if target is not None:
            rows = [{"id": target}]
        else:
            chats = await db.get_all_chats()
            rows = [chat async for chat in chats]
    except Exception as e:
        return await msg.edit_text(
            bq(f"Không lấy được danh sách nhóm: {html.escape(str(e))}")
        )

    async def _send_one(chat_id):
        if own_media:
            if message.media_group_id:
                return await app.copy_media_group(
                    chat_id, message.chat.id, message.id,
                    captions=text or "",
                )
            # Media gửi kèm lệnh: copy chính tin này, caption là nội dung.
            return await message.copy(
                chat_id, caption=text,
                caption_entities=entities or None,
                parse_mode=enums.ParseMode.DISABLED,
            )
        if replied is not None:
            if replied.media_group_id:
                return await app.copy_media_group(
                    chat_id, replied.chat.id, replied.id,
                    captions=text or None,
                )
            if replied.media:
                if text:
                    return await replied.copy(
                        chat_id, caption=text, caption_entities=entities,
                        parse_mode=enums.ParseMode.DISABLED,
                    )
                return await replied.copy(chat_id)
            base = replied.text or replied.caption or ""
            base_ents = list(replied.entities or replied.caption_entities or [])
            if text:
                joined = base + "\n\n" + text
                shift = _utf16_len(base) + 2
                from pyrogram.types import MessageEntity

                base_ents += [
                    MessageEntity(
                        type=e.type, offset=e.offset + shift, length=e.length,
                        url=getattr(e, "url", None),
                        user=getattr(e, "user", None),
                        language=getattr(e, "language", None),
                        custom_emoji_id=getattr(e, "custom_emoji_id", None),
                        collapsed=getattr(e, "collapsed", None),
                    )
                    for e in entities
                ]
                return await app.send_message(
                    chat_id, joined, entities=base_ents,
                    parse_mode=enums.ParseMode.DISABLED,
                )
            return await replied.copy(chat_id)
        return await app.send_message(
            chat_id, text, entities=entities,
            parse_mode=enums.ParseMode.DISABLED,
        )

    sent = failed = cleaned = 0
    first_error = ""
    for row in rows:
        chat_id = row.get("id")
        if chat_id == LOG_CHANNEL:
            continue
        try:
            if row.get("chat_status", {}).get("is_disabled"):
                continue
        except Exception:
            pass
        for attempt in range(3):
            try:
                await _send_one(chat_id)
                sent += 1
                break
            except FloodWait as e:
                await asyncio.sleep(min(int(getattr(e, "value", 5)) + 1, 120))
            except (ChannelInvalid, PeerIdInvalid) as e:
                # Nhóm chết (đã xoá/bot bị đá hẳn): loại khỏi danh sách
                # nhận thông báo để lần sau không gửi/báo lỗi lặp nữa.
                cleaned += 1
                LOGGER.warning(
                    f"thongbao: loại nhóm chết {chat_id} ({type(e).__name__})"
                )
                with contextlib.suppress(Exception):
                    await db.disable_chat(
                        chat_id, reason=f"thongbao: {type(e).__name__}"
                    )
                break
            except Exception as e:
                failed += 1
                LOGGER.exception(f"thongbao gửi lỗi tới {chat_id}: {e}")
                if not first_error:
                    first_error = f"{type(e).__name__}: {e}"
                break
        else:
            failed += 1
        await asyncio.sleep(0.3)
        if (sent + failed) % 20 == 0 and sent + failed:
            with contextlib.suppress(Exception):
                await msg.edit_text(
                    bq(f"📣 Đang gửi thông báo... {sent + failed} nhóm, "
                       f"thành công {sent}, lỗi {failed}.")
                )
    done = f"📣 Đã gửi thông báo tới {sent}/{sent + failed + cleaned} nhóm."
    if cleaned:
        done += f" Đã loại {cleaned} nhóm chết khỏi danh sách."
    if failed:
        done += f" ({failed} nhóm gửi lỗi.)"
        if first_error:
            done += f"\nLỗi đầu tiên: {first_error[:200]}"
    await msg.edit_text(bq(done))
    send_log(
        app,
        log_block(
            "📣 <b>THÔNG BÁO TOÀN NHÓM</b>",
            [
                f"Người gửi: <code>{message.from_user.id if message.from_user else '?'}</code>",
                f"Kèm media: {'có' if (own_media or (replied and replied.media)) else 'không'}",
                f"Kết quả: {sent} thành công, {failed} lỗi, {cleaned} nhóm chết đã loại",
            ],
        ),
        topic="other",
    )


@app.on_message(
    filters.command(["shell", "sh", "term"], COMMAND_HANDLER) & filters.user(SUDO)
)
@app.on_edited_message(
    filters.command(["shell", "sh", "term"], COMMAND_HANDLER)
    & filters.user(SUDO)
    & ~filters.react
)
@user.on_message(filters.command(["shell", "sh", "term"], COMMAND_HANDLER) & filters.me)
@use_chat_lang()
async def shell_cmd(self: Client, ctx: Message, strings):
    if len(ctx.command) == 1:
        return await edit_or_reply(self, ctx, text=bq(strings("no_cmd")))
    msg = (
        await ctx.edit_msg(bq(strings("run_exec")))
        if not self.me.is_bot
        else await ctx.reply_msg(bq(strings("run_exec")))
    )
    shell = (await shell_exec(ctx.input))[0]
    if len(shell) > 3000:
        with io.BytesIO(str.encode(shell)) as doc:
            doc.name = "shell_output.txt"
            await ctx.reply_document(
                document=doc,
                caption=f"<code>{ctx.input[: 4096 // 4 - 1]}</code>",
                file_name=doc.name,
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                text=strings("cl_btn"),
                                callback_data=f"close#{ctx.from_user.id if ctx.from_user else self.me.id}",
                            )
                        ]
                    ]
                ),
            )
            await msg.delete_msg()
    elif len(shell) != 0:
        await edit_or_reply(
            self,
            ctx,
            text=bq(html.escape(shell)),
            parse_mode=enums.ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            text=strings("cl_btn"),
                            callback_data=f"close#{ctx.from_user.id if ctx.from_user else self.me.id}",
                        )
                    ]
                ]
            ),
        )
        if self.me.is_bot:
            await msg.delete_msg()
    else:
        await ctx.reply_msg(bq(strings("no_reply")), del_in=5)


@app.on_message(
    (
        filters.command(["ev", "run", "myeval"], COMMAND_HANDLER)
        | filters.regex(r"app.run\(\)$")
    )
    & filters.user(SUDO)
)
@app.on_edited_message(
    (
        filters.command(["ev", "run", "meval"], COMMAND_HANDLER)
        | filters.regex(r"app.run\(\)$")
    )
    & filters.user(SUDO)
    & ~filters.react
)
@user.on_message(filters.command(["ev", "run", "meval"], COMMAND_HANDLER) & filters.me)
@use_chat_lang()
async def cmd_eval(self: Client, ctx: Message, strings) -> Optional[str]:
    if (ctx.command and len(ctx.command) == 1) or ctx.text == "app.run()":
        return await edit_or_reply(self, ctx, text=bq(strings("no_eval")))
    status_message = (
        await ctx.edit_msg(bq(strings("run_eval")))
        if not self.me.is_bot
        else await ctx.reply_msg(bq(strings("run_eval")), quote=True)
    )
    code = (
        ctx.text.split(maxsplit=1)[1]
        if ctx.command
        else ctx.text.split("\napp.run()")[0]
    )
    out_buf = io.StringIO()
    out = ""
    humantime = get_readable_time

    async def _eval() -> Tuple[str, Optional[str]]:
        # Message sending helper for convenience
        async def send(*args: Any, **kwargs: Any) -> Message:
            return await ctx.reply_msg(bq(*args), **kwargs)

        # Print wrapper to capture output
        # We don't override sys.stdout to avoid interfering with other output
        def _print(*args: Any, **kwargs: Any) -> None:
            if "file" not in kwargs:
                kwargs["file"] = out_buf
            return print(*args, **kwargs)

        def _help(*args: Any, **kwargs: Any) -> None:
            with contextlib.redirect_stdout(out_buf):
                help(*args, **kwargs)

        eval_vars = {
            "self": self,
            "humantime": humantime,
            "ctx": ctx,
            "var": var,
            "teskode": teskode,
            "re": re,
            "os": os,
            "asyncio": asyncio,
            "cloudscraper": cloudscraper,
            "json": json,
            "aiohttp": aiohttp,
            "print": _print,
            "send": send,
            "stdout": out_buf,
            "traceback": traceback,
            "fetch": fetch,
            "r": ctx.reply_to_message,
            "requests": requests,
            "soup": BeautifulSoup,
            "h": _help,
        }
        eval_vars.update(var)
        eval_vars.update(teskode)
        try:
            return "", await meval(code, globals(), **eval_vars)
        except Exception as e:  # skipcq: PYL-W0703
            # Find first traceback frame involving the snippet
            first_snip_idx = -1
            tb = traceback.extract_tb(e.__traceback__)
            for i, frame in enumerate(tb):
                if frame.filename == "<string>" or frame.filename.endswith("ast.py"):
                    first_snip_idx = i
                    break
            # Re-raise exception if it wasn't caused by the snippet
            # Return formatted stripped traceback
            stripped_tb = tb[first_snip_idx:]
            formatted_tb = format_exception(e, tb=stripped_tb)
            return "⚠️ Error while executing snippet\n\n", formatted_tb

    before = time()
    prefix, result = await _eval()
    after = time()
    # Always write result if no output has been collected thus far
    if not out_buf.getvalue() or result is not None:
        print(result, file=out_buf)
    el_us = after - before
    try:
        el_str = get_readable_time(el_us)
    except:
        el_str = "1s"
    if not el_str or el_str is None:
        el_str = "0.1s"

    out = out_buf.getvalue()
    # Strip only ONE final newline to compensate for our message formatting
    if out.endswith("\n"):
        out = out[:-1]
    final_output = f"{prefix}<b>INPUT:</b>\n<pre language='python'>{html.escape(code)}</pre>\n<b>OUTPUT:</b>\n<pre language='python'>{html.escape(out)}</pre>\nThời gian thực hiện: {el_str}"
    if len(final_output) > 4096:
        with io.BytesIO(str.encode(out)) as out_file:
            out_file.name = "KaitoKidEval.txt"
            await ctx.reply_document(
                document=out_file,
                caption=f"<code>{code[: 4096 // 4 - 1]}</code>",
                disable_notification=True,
                thumb="assets/thumb.jpg",
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                text=strings("cl_btn"),
                                callback_data=f"close#{ctx.from_user.id if ctx.from_user else self.me.id}",
                            )
                        ]
                    ]
                ),
            )
            await status_message.delete_msg()
    else:
        await edit_or_reply(
            self,
            ctx,
            text=bq(final_output),
            parse_mode=enums.ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            text=strings("cl_btn"),
                            callback_data=f"close#{ctx.from_user.id if ctx.from_user else self.me.id}",
                        )
                    ]
                ]
            ),
        )
        if self.me.is_bot:
            await status_message.delete_msg()


# Update and restart bot
@app.on_message(filters.command(["restart"], COMMAND_HANDLER) & filters.user(SUDO))
@use_chat_lang()
async def update_restart(_, ctx: Message, strings):
    msg = await ctx.reply_msg(bq(strings("up_and_rest")))
    with open("restart.pickle", "wb") as status:
        pickle.dump([ctx.chat.id, msg.id], status)
    os.execvp(sys.executable, [sys.executable, "-m", "kaitokid"])


@app.on_poll(filters.chat(-1005709128483), group=-5)
async def tespoll(self, msg):
    await ctx.reply(bq(msg))


@app.on_raw_update(group=-99)
async def updtebot(client, update, users, _):
    if isinstance(update, UpdateBotStopped):
        niuser = users[update.user_id]
        if update.stopped and await db.is_user_exist(niuser.id):
            await db.delete_user(niuser.id)
        send_log(
            client,
            log_block(
                "🚫 <b>NGƯỜI DÙNG CHẶN BOT</b>"
                if update.stopped
                else "✅ <b>NGƯỜI DÙNG BỎ CHẶN BOT</b>",
                [
                    f"👤 <a href='tg://user?id={niuser.id}'>{niuser.first_name}</a> "
                    f"(<code>{niuser.id}</code>)",
                    "⛔ Đã chặn bot." if update.stopped else "✅ Đã bỏ chặn bot.",
                ],
            ),
        )


async def aexec(code, c, m):
    exec(
        "async def __aexec(c, m): "
        + "\n p = print"
        + "\n replied = m.reply_to_message"
        + "".join(f"\n {l_}" for l_ in code.split("\n"))
    )
    return await locals()["__aexec"](c, m)


async def shell_exec(code, treat=True):
    process = await asyncio.create_subprocess_shell(
        code, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )

    stdout = (await process.communicate())[0]
    if treat:
        stdout = stdout.decode().strip()
    return stdout, process


async def auto_restart():
    os.execvp(sys.executable, [sys.executable, "-m", "kaitokid"])


if AUTO_RESTART:
    scheduler = AsyncIOScheduler(timezone="Asia/Ho_Chi_Minh")
    scheduler.add_job(auto_restart, trigger="interval", days=3)
    scheduler.start()
