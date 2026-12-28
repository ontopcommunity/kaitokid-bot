import asyncio
import importlib
import os
import pickle
import logging
import traceback
from logging import getLogger

from pyrogram import __version__, idle
from pyrogram.raw.all import layer

from database import dbname
from kaitokid import (
    BOT_NAME,
    BOT_USERNAME,
    HELPABLE,
    UBOT_NAME,
    app,
    get_event_loop,
    scheduler,
)
from kaitokid.plugins import ALL_MODULES
from kaitokid.vars import SUDO, USER_SESSION
from utils import auto_clean
from kaitokid.health_server import start_health_server
from kaitokid.log_channel import log_block, send_log

LOGGER = getLogger("KaitoKid")

# Menu lệnh hiện khi nhập / trong khung chat: chỉ lệnh người dùng
# thường, mô tả tiếng Việt gọn. Lệnh dev/admin bot (banuser, gban,
# shell...) không đưa vào menu.
BOT_MENU_COMMANDS = [
    ("start", "Bắt đầu dùng bot"),
    ("help", "Xem các lệnh sử dụng"),
    ("trochoi", "Menu trò chơi"),
    ("tx", "Tài xỉu"),
    ("nohu", "Nổ hũ"),
    ("bc", "Bầu cua"),
    ("tungxu", "Tung xu sấp ngửa"),
    ("noitu", "Nối từ"),
    ("sodu", "Xem số dư"),
    ("bxh", "Bảng xếp hạng"),
    ("donate", "Ủng hộ bot"),
    ("checkgd", "Kiểm tra giao dịch"),
    ("afk", "Báo vắng mặt"),
    ("wavmp3", "Chuyển WAV sang MP3"),
    ("thoitiet", "Xem thời tiết"),
    ("cam", "Cấm thành viên (admin nhóm)"),
    ("bocam", "Bỏ cấm thành viên (admin nhóm)"),
    ("immom", "Tắt tiếng thành viên (admin nhóm)"),
    ("boimmom", "Bỏ tắt tiếng (admin nhóm)"),
    ("canhbao", "Cảnh cáo thành viên (admin nhóm)"),
    ("ghim", "Ghim tin nhắn (admin nhóm)"),
    ("baocao", "Báo cáo tin nhắn, kiểm tra tự động"),
    ("scam", "Báo cáo scam, kiểm tra tự động"),
]


async def set_bot_menu():
    try:
        from pyrogram.types import (
            BotCommand,
            BotCommandScopeAllGroupChats,
            BotCommandScopeDefault,
        )

        commands = [BotCommand(c, d) for c, d in BOT_MENU_COMMANDS]
        await app.set_bot_commands(commands, scope=BotCommandScopeDefault())
        await app.set_bot_commands(
            commands, scope=BotCommandScopeAllGroupChats()
        )
        LOGGER.info("[INFO]: Đã đặt menu lệnh / (%s lệnh)", len(commands))
    except Exception as e:
        LOGGER.warning(f"Không đặt được menu lệnh /: {e}")


# Run Bot
async def start_bot():
    try:
        for module in ALL_MODULES:
            try:
                imported_module = importlib.import_module(f"kaitokid.plugins.{module}")
                if hasattr(imported_module, "__MODULE__") and imported_module.__MODULE__:
                    imported_module.__MODULE__ = imported_module.__MODULE__
                    if hasattr(imported_module, "__HELP__") and imported_module.__HELP__:
                        HELPABLE[imported_module.__MODULE__.lower()] = imported_module
            except Exception as e:
                LOGGER.error(f"Failed to load module {module}: {str(e)}")

        bot_modules = ""
        j = 1
        for i in ALL_MODULES:
            if j == 4:
                bot_modules += "|{:<15}|\n".format(i)
                j = 0
            else:
                bot_modules += "|{:<15}".format(i)
            j += 1
        LOGGER.info("+===============================================================+")
        LOGGER.info("|                        KaitoKid                           |")
        LOGGER.info("+===============+===============+===============+===============+")
        LOGGER.info(bot_modules)
        LOGGER.info("+===============+===============+===============+===============+")
        LOGGER.info("[INFO]: BOT STARTED AS @%s!", BOT_USERNAME)
        await set_bot_menu()

        send_log(
            app,
            log_block(
                "🚀 <b>BOT ĐÃ KHỞI ĐỘNG</b>",
                [f"🤖 Bot: @{BOT_USERNAME}", f"🧩 Số module: {len(ALL_MODULES)}"],
            ),
            topic="startup",
        )
        LOGGER.info("[INFO]: SENDING ONLINE STATUS")
        for i in SUDO:
            try:
                if USER_SESSION:
                    await app.send_message(
                        i,
                        f"<b>Bot và UserBot đã khởi động thành công</b>\n\nUserBot: {UBOT_NAME} và Bot: {BOT_NAME}\n\nBot sử dụng Pyrogram v{__version__} (Layer {layer}) và đã khởi động như @{BOT_USERNAME}.\n\n<blockquote expandable>{bot_modules}</blockquote>",
                    )
                else:
                    await app.send_message(
                        i,
                        f"<b>Bot đã khởi động thành công với tên {BOT_NAME}</b>\n\nBot sử dụng Pyrogram v{__version__} (Layer {layer}) và đã khởi động như @{BOT_USERNAME}.\n\n<blockquote expandable>{bot_modules}</blockquote>",
                    )
            except Exception as e:
                LOGGER.error(f"Failed to send message to {i}: {str(e)}")

        try:
            scheduler.start()
        except Exception as e:
            LOGGER.error(f"Failed to start scheduler: {str(e)}")

        if os.path.exists("restart.pickle"):
            try:
                with open("restart.pickle", "rb") as status:
                    chat_id, message_id = pickle.load(status)
                os.remove("restart.pickle")
                await app.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text="<b>KaitoKid đã khởi động lại thành công!</b>",
                )
            except Exception as e:
                LOGGER.error(f"Failed to handle restart.pickle: {str(e)}")

        try:
            asyncio.create_task(auto_clean())
        except Exception as e:
            LOGGER.error(f"Failed to start auto_clean task: {str(e)}")

        await idle()
    except Exception as e:
        LOGGER.error(f"Error in start_bot: {str(e)}")
        raise

if __name__ == "__main__":
    try:
        # Render free web service must bind $PORT; serve health endpoint.
        try:
            start_health_server()
        except Exception as e:
            LOGGER.error(f"Failed to start health server: {str(e)}")
        get_event_loop().run_until_complete(start_bot())
    except KeyboardInterrupt:
        LOGGER.info("Bot stopped by user")
    except Exception:
        err = traceback.format_exc()
        LOGGER.error(f"Error occurred: {err}")
    finally:
        LOGGER.info("------------------------ Stopped Services ------------------------")