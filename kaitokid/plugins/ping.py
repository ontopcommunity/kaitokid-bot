import platform
import time
import logging
from logging import getLogger
from asyncio import Lock
from re import MULTILINE, findall
from subprocess import run as srun

from pyrogram import __version__ as pyrover
from pyrogram import filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton

from kaitokid import app, botStartTime, kaitokid_version
from kaitokid.helper.human_read import get_readable_time
from kaitokid.vars import COMMAND_HANDLER
from kaitokid.helper.functions import bq

LOGGER = getLogger("KaitoKid")

PING_LOCK = Lock()

@app.on_message(filters.command(["ping"], COMMAND_HANDLER))
async def ping(_, ctx: Message):
    currentTime = get_readable_time(time.time() - botStartTime)
    start_t = time.time()
    
    # Define contact button
    contact_button = InlineKeyboardMarkup(
        [[InlineKeyboardButton("Liên hệ tác giả", url="t.me/ontopdz2k9")]]
    )
    
    rm = await ctx.reply_msg(
        bq("🐱 Pong!!..."),
        reply_markup=contact_button
    )
        
    end_t = time.time()
    time_taken_s = round(end_t - start_t, 3)
    
    # Update message with ping results
    await rm.edit_msg(
        bq(
            f"<b>KaitoKid {kaitokid_version} bởi @ontopdz2k9 dựa trên Pyrogram {pyrover}.</b>\n\n"
            f"<b>Thời gian phản hồi:</b> <code>{time_taken_s} ms</code>\n"
            f"<b>Thời gian Uptime:</b> <code>{currentTime}</code>\n"
            f"<b>Mọi thắc mắc và hợp tác vui lòng liên hệ tác giả</b>"
        ),
        reply_markup=contact_button
    )

@app.on_message(filters.command(["ping_dc"], COMMAND_HANDLER))
async def ping_handler(_, ctx: Message):
    # Define contact button
    contact_button = InlineKeyboardMarkup(
        [[InlineKeyboardButton("Liên hệ tác giả", url="t.me/ontopdz2k9")]]
    )
    
    m = await ctx.reply_msg(
        bq("Pinging datacenters..."),
        reply_markup=contact_button
    )
        
    async with PING_LOCK:
        ips = {
            "dc1": "149.154.175.53",
            "dc2": "149.154.167.51",
            "dc3": "149.154.175.100",
            "dc4": "149.154.167.91",
            "dc5": "91.108.56.130",
        }
        text = "**Pings:**\n"

        for dc, ip in ips.items():
            try:
                shell = srun(
                    ["ping", "-c", "1", "-W", "2", ip],
                    text=True,
                    check=True,
                    capture_output=True,
                )
                resp_time = findall(r"time=.+m?s", shell.stdout, MULTILINE)[0].replace(
                    "time=", ""
                )

                text += f"    **{dc.upper()}:** {resp_time} ✅\n"
            except Exception:
                # There's a cross emoji here, but it's invisible.
                text += f"    **{dc.upper}:** ❌\n"
        await m.edit_msg(
            bq(text),
            reply_markup=contact_button
        )
