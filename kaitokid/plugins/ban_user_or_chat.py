import logging
from logging import getLogger

from curses.ascii import isblank

from pyrogram import Client, enums, filters
from pyrogram.enums import ChatMemberStatus as CMS
from pyrogram.errors import ChannelPrivate, PeerIdInvalid
from pyrogram.types import (
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from database.users_chats_db import db
from kaitokid import app
from kaitokid.helper.localization import use_chat_lang
from kaitokid.log_channel import send_log
from kaitokid.vars import COMMAND_HANDLER, SUDO, SUPPORT_CHAT
from kaitokid.helper.functions import bq

LOGGER = getLogger("KaitoKid")

# Chống race log "nhóm mới": bot_added_handler và grp_bd cùng thấy chat
# chưa có trong DB (add_chat chạy sau khi lấy link/đếm thành viên) nên
# log trùng nhiều lần cùng lúc (25/12 21:19 log 3 lần). Claim chat_id
# ngay khi bắt đầu log, handler còn lại thấy claim thì bỏ qua.
_new_group_logging: set[int] = set()


async def _resolve_chat_link(client: Client, chat) -> str:
    """Lấy link nhóm/kênh để ghi vào log khi bot được thêm vào.

    Thứ tự: (1) link công khai t.me/username nếu có; (2) invite_link có
    sẵn trên đối tượng chat; (3) nếu bot là admin và có quyền mời người
    (can_invite_users) thì xuất link mời — kể cả nhóm/kênh riêng tư chưa
    có link công khai. Không lấy được thì trả về 'Không có link'.
    """
    if getattr(chat, "username", None):
        return f"https://t.me/{chat.username}"
    if getattr(chat, "invite_link", None):
        return chat.invite_link
    try:
        me = await client.get_chat_member(chat.id, "me")
        priv = getattr(me, "privileges", None)
        if priv and getattr(priv, "can_invite_users", False):
            link = await client.export_chat_invite_link(chat.id)
            if link:
                return link
    except Exception as e:
        LOGGER.debug(f"Không xuất được invite link cho {chat.id}: {e}")
    return "Không có link"


@app.on_chat_member_updated(group=-1)
@use_chat_lang()
async def bot_added_handler(client: Client, member: ChatMemberUpdated, strings):
    """Log ngay khi CHÍNH BOT được thêm vào nhóm/kênh (kể cả kênh).

    Chạy trước grp_bd (log ở tin nhắn đầu tiên) nên log về kênh ngay lúc
    bot vừa được thêm, không phải đợi có người nhắn. Tránh log trùng với
    grp_bd bằng cách ghi chat vào DB ngay sau khi log — grp_bd thấy chat
    đã có trong DB thì bỏ qua.
    """
    try:
        new = member.new_chat_member
        if not new:
            return
        me = await client.get_me()
        if new.user.id != me.id:
            return  # Không phải bot, bỏ qua (người khác tham gia)
        if new.status not in (CMS.MEMBER, CMS.ADMINISTRATOR):
            return  # Bot bị xóa/kick, không phải được thêm
        old = member.old_chat_member
        if old and old.status in (CMS.MEMBER, CMS.ADMINISTRATOR, CMS.OWNER):
            return  # Bot đã ở trong này từ trước
        chat = member.chat
        if await db.is_chat_exist(chat.id):
            return  # Đã log rồi (grp_bd log trước)
        if chat.id in _new_group_logging:
            return  # Handler khác đang log nhóm này
        _new_group_logging.add(chat.id)
        link = await _resolve_chat_link(client, chat)
        try:
            total = await client.get_chat_members_count(chat.id)
        except Exception:
            total = "Không rõ"
        r_j = member.from_user.mention if member.from_user else "Không rõ"
        if chat.type == enums.ChatType.CHANNEL:
            text = strings("log_bot_added_channel", context="grup_tools").format(
                ttl=chat.title, cid=chat.id, tot=total, r_j=r_j, link=link
            )
        else:
            text = strings("log_bot_added", context="grup_tools").format(
                ttl=chat.title, cid=chat.id, tot=total, r_j=r_j, link=link
            )
        send_log(client, text, topic="new_group")
        await db.add_chat(chat.id, chat.title)
    except Exception as e:
        LOGGER.debug(f"bot_added_handler lỗi: {e}")


@app.on_message(filters.incoming & filters.private, group=-5)
async def ban_reply(_, ctx: Message):
    if not ctx.from_user:
        return
    isban, alesan = await db.get_ban_status(ctx.from_user.id)
    if isban:
        await ctx.reply_msg(
            bq(f'Tôi rất tiếc, Bạn bị cấm sử dụng Tôi. \nLý do: {alesan["reason"]}')
        )
        await ctx.stop_propagation()


@app.on_message(filters.group & filters.incoming, group=-2)
@use_chat_lang()
async def grp_bd(self: Client, ctx: Message, strings):
    if not ctx.from_user:
        return
    if not await db.is_chat_exist(ctx.chat.id) and ctx.chat.id not in _new_group_logging:
        _new_group_logging.add(ctx.chat.id)
        try:
            total = await self.get_chat_members_count(ctx.chat.id)
        except ChannelPrivate:
            await ctx.stop_propagation()
        r_j = ctx.from_user.mention if ctx.from_user else "Anonymous"
        link = await _resolve_chat_link(self, ctx.chat)
        send_log(
            self,
            strings("log_bot_added", context="grup_tools").format(
                ttl=ctx.chat.title, cid=ctx.chat.id, tot=total, r_j=r_j, link=link
            ),
            topic="new_group",
        )
        await db.add_chat(ctx.chat.id, ctx.chat.title)
    chck = await db.get_chat(ctx.chat.id)
    if chck["is_disabled"]:
        buttons = [
            [InlineKeyboardButton("Liên hệ hỗ trợ", url=f"https://t.me/{SUPPORT_CHAT}")]
        ]
        reply_markup = InlineKeyboardMarkup(buttons)
        vazha = await db.get_chat(ctx.chat.id)
        try:
            k = await ctx.reply_msg(
                bq(f"KHÔNG ĐƯỢC PHÉP TRÒ CHUYỆN 🐞\n\nChủ sở hữu của tôi đã hạn chế tôi làm việc ở đây!\nLý do : <code>{vazha['reason']}</code>."),
                reply_markup=reply_markup,
            )
            await k.pin()
        except:
            pass
        try:
            await self.leave_chat(ctx.chat.id)
        except:
            pass
        await ctx.stop_propagation()


@app.on_message(filters.command("banuser", COMMAND_HANDLER) & filters.user(SUDO))
async def ban_a_user(bot, message):
    if len(message.command) == 1:
        return await message.reply(bq("Đưa cho tôi user id / username"))
    r = message.text.split(None)
    if len(r) > 2:
        reason = message.text.split(None, 2)[2]
        chat = message.text.split(None, 2)[1]
    else:
        chat = message.command[1]
        reason = "Không có lý do nào được cung cấp"
    try:
        chat = int(chat)
    except:
        pass
    try:
        k = await bot.get_users(chat)
    except PeerIdInvalid:
        return await message.reply(
            bq("Đây là người dùng không hợp lệ, hãy đảm bảo rằng tôi đã gặp họ trước đây.")
        )
    except IndexError:
        return await message.reply(bq("Đây có thể là một kênh, hãy đảm bảo đó là một người dùng."))
    except Exception as e:
        return await message.reply(bq(f"Error - {e}"))
    else:
        isban, alesan = await db.get_ban_status(k.id)
        if isban:
            return await message.reply(
                bq(f"{k.mention} đã bị cấm rồi \n<b>Lý do:</b> {alesan['reason']}")
            )
        await db.ban_user(k.id, reason)
        await message.reply(
            bq(f"Đã cấm người dùng thành công {k.mention}!!\n<b>Lý do:</b> {reason}")
        )


@app.on_message(filters.command("unbanuser", COMMAND_HANDLER) & filters.user(SUDO))
async def unban_a_user(bot, message):
    if len(message.command) == 1:
        return await message.reply(bq("Đưa cho tôi user id / username"))
    r = message.text.split(None)
    chat = message.text.split(None, 2)[1] if len(r) > 2 else message.command[1]
    try:
        chat = int(chat)
    except ValueError:
        pass

    try:
        k = await bot.get_users(chat)
    except PeerIdInvalid:
        return await message.reply(
            bq("Đây là một người dùng không hợp lệ, hãy chắc chắn rằng tôi đã gặp anh ấy trước đây.")
        )
    except IndexError:
        return await message.reply(bq("Đây có thể là một kênh, hãy chắc chắn rằng đó là một người dùng."))
    except Exception as e:
        return await message.reply(bq(f"Lỗi - {e}"))
    
    is_banned, user_data = await db.get_ban_status(k.id)
    if not is_banned:
        return await message.reply(bq(f"{k.mention} chưa bị cấm."))
    
    await db.remove_ban(user_data["_id"])  # Thay k.id bằng user_data["_id"]
    await message.reply(bq(f"Người dùng đã bỏ cấm thành công {k.mention}!!!"))


@app.on_message(filters.command("disablechat", COMMAND_HANDLER) & filters.user(SUDO))
async def disable_chat(bot, message):
    if len(message.command) == 1:
        return await message.reply(bq("Cho tôi một ID trò chuyện"))
    r = message.text.split(None)
    if len(r) > 2:
        reason = message.text.split(None, 2)[2]
        chat = message.text.split(None, 2)[1]
    else:
        chat = message.command[1]
        reason = "Không có lý do được cung cấp"
    try:
        chat_ = int(chat)
    except:
        return await message.reply(bq("Cho Tôi Một ID Trò Chuyện Hợp Lệ"))
    cha_t = await db.get_chat(chat_)
    if not cha_t:
        return await message.reply(bq("Không Tìm Thấy Cuộc Trò Chuyện Trong DB"))
    if cha_t["is_disabled"]:
        return await message.reply(
            bq(f"Cuộc trò chuyện này đã bị vô hiệu hóa rồi:\nLý do-<code> {cha_t['reason']} </code>")
        )
    await db.disable_chat(chat_, reason)
    await message.reply(bq("Trò chuyện bị vô hiệu hóa thành công"))
    try:
        buttons = [
            [InlineKeyboardButton("Support", url=f"https://t.me/{SUPPORT_CHAT}")]
        ]
        reply_markup = InlineKeyboardMarkup(buttons)
        await bot.send_message(
            chat_id=chat_,
            text=bq(f"<b>Xin chào các bạn, \nChủ sở hữu của tôi đã bảo tôi rời khỏi nhóm nên tôi đi! Nếu bạn muốn thêm tôi một lần nữa hãy liên hệ với Chủ sở hữu của tôi.</b> \nLý do : <code>{reason}</code>"),
            reply_markup=reply_markup,
        )
        await bot.leave_chat(chat_)
    except Exception as e:
        await message.reply(bq(f"Lỗi - {e}"))


@app.on_message(filters.command("enablechat", COMMAND_HANDLER) & filters.user(SUDO))
async def re_enable_chat(_, ctx: Message):
    if len(ctx.command) == 1:
        return await ctx.reply(bq("Cho tôi một ID trò chuyện"))
    chat = ctx.command[1]
    try:
        chat_ = int(chat)
    except:
        return await ctx.reply(bq("Cho Tôi Một ID Trò Chuyện Hợp Lệ"))
    sts = await db.get_chat(int(chat))
    if not sts:
        return await ctx.reply(bq("Không Tìm Thấy Cuộc Trò Chuyện Trong DB !"))
    if not sts.get("is_disabled"):
        return await ctx.reply(bq("Cuộc trò chuyện này chưa bị vô hiệu hóa."))
    await db.re_enable_chat(chat_)
    await ctx.reply(bq("Trò chuyện được kích hoạt lại thành công"))
