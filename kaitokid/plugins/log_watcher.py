"""Báo log theo chủ đề vào nhóm log forum Kaitokid Log.

Một handler chạy trước các handler lệnh (group=-3), chỉ ghi log rồi
để tin nhắn đi tiếp bình thường, không chặn lệnh nào. Mỗi nhóm lệnh
vào đúng topic riêng: quản trị nhóm (khác quản trị của bot), đánh
giá, donate/bank, trò chơi, WAV→MP3, AFK.
"""
import html
from logging import getLogger

from pyrogram import filters
from pyrogram.types import Message

from kaitokid import app
from kaitokid.log_channel import log_block, send_log
from kaitokid.vars import COMMAND_HANDLER, LOG_CHANNEL

LOGGER = getLogger("KaitoKid")

COMMAND_TOPICS = {
    "group_admin": (
        "🛡️ <b>LỆNH QUẢN TRỊ NHÓM</b>",
        [
            "cam", "ban", "xcam", "tcam", "bocam", "unban", "camds", "bocamds",
            "canhbao", "xcanhbao", "gocanhbao", "xemcanhbao",
            "sut", "xsut", "xoanhieu", "xoa", "thangcap",
            "fullthangcap", "hacap", "ghim", "boghim", "immom",
            "mute", "timmom", "boimmom", "unmute", "cam_ghosts", "inkick",
            "sutkhonguname", "baocao", "doiten", "doianh", "tagall",
            "lock", "unlock", "dsden", "xemdsden", "dstrang",
            "camthoat", "chaomung", "tinchaomung", "loclienket",
            "baolienket",
        ],
    ),
    "rating": (
        "⭐ <b>LỆNH ĐÁNH GIÁ</b>",
        ["cutie", "hot", "horny", "sexy", "gay", "lesbian", "boob", "cock"],
    ),
    "donate": (
        "💰 <b>DONATE / BANK</b>",
        ["donate", "taogd", "checkgd", "sodumb"],
    ),
    "game": (
        "🎰 <b>TRÒ CHƠI</b>",
        [
            "tx", "bc", "noitu", "nohu", "tungxu", "trochoi", "game",
            "minigame", "bxh", "bangxephang", "sodu", "balance", "add",
            "dice", "dart", "basket", "jackpot", "ball", "football",
        ],
    ),
    "wav": ("🎵 <b>WAV → MP3</b>", ["wavmp3"]),
    "afk": ("💤 <b>AFK</b>", ["afk", "afkdel"]),
}

_CMD_TO_TOPIC = {
    cmd: (topic, title)
    for topic, (title, cmds) in COMMAND_TOPICS.items()
    for cmd in cmds
}
_ALL_COMMANDS = list(_CMD_TO_TOPIC)


@app.on_message(
    filters.command(_ALL_COMMANDS, COMMAND_HANDLER) & ~filters.bot,
    group=-3,
)
async def log_command_watcher(client, msg: Message):
    try:
        if not msg.command:
            return
        cmd = msg.command[0].lower().split("@")[0]
        found = _CMD_TO_TOPIC.get(cmd)
        if not found:
            return
        topic, title = found
        # Lệnh quản trị nhóm chỉ tính khi dùng trong nhóm.
        if topic == "group_admin" and msg.chat.id > 0:
            return
        # Không tự log lệnh gõ ngay trong nhóm log.
        if msg.chat.id == LOG_CHANNEL:
            return
        who = msg.from_user
        who_text = (
            f"{html.escape(who.first_name or '')} (<code>{who.id}</code>)"
            if who else "Không rõ"
        )
        chat = msg.chat
        chat_text = (
            f"{html.escape(chat.title or 'Tin nhắn riêng')} (<code>{chat.id}</code>)"
        )
        target = ""
        if msg.reply_to_message and msg.reply_to_message.from_user:
            t = msg.reply_to_message.from_user
            target = (
                f"\n🎯 Người bị xử lý: {html.escape(t.first_name or '')} "
                f"(<code>{t.id}</code>)"
            )
        text = log_block(
            title,
            [
                f"👤 Người dùng lệnh: {who_text}",
                f"💬 Nhóm: {chat_text}",
                f"📩 Lệnh: <code>{html.escape((msg.text or '')[:200])}</code>"
                f"{target}",
                f"🧾 Tin nhắn: <code>{msg.id}</code>",
            ],
        )
        send_log(client, text, topic=topic)
    except Exception as e:
        LOGGER.debug(f"log_watcher lỗi: {e}")
