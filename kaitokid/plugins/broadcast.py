import asyncio
import datetime
import time
import logging
from logging import getLogger

from pyrogram import filters
from pyrogram.types import Message

from database.users_chats_db import peers_db
from kaitokid import app
from kaitokid.vars import COMMAND_HANDLER, SUDO
from utils import broadcast_messages
from kaitokid.helper.functions import bq

LOGGER = getLogger("KaitoKid")

@app.on_message(filters.command("broadcast", COMMAND_HANDLER) & filters.user(SUDO) & filters.reply)
async def broadcast(_, ctx: Message):
    peers = await peers_db.get_all_peers()
    b_msg = ctx.reply_to_message
    sts = await ctx.reply_msg(bq("Broadcasting your messages..."))
    start_time = time.time()
    total_users = len(peers)
    done = 0
    blocked = 0
    deleted = 0
    failed = 0

    success = 0
    async for chat in peers:
        if chat.get("type") != "user":
            continue
        pti, sh = await broadcast_messages(int(chat["_id"]), b_msg)
        if pti:
            success += 1
        elif pti is False:
            if sh == "Blocked":
                blocked += 1
            elif sh == "Deleted":
                deleted += 1
            elif sh == "Error":
                failed += 1
        done += 1
        await asyncio.sleep(2)
        if not done % 20:
            await sts.edit_msg(
                bq(f"Broadcast in progress:\n\nTotal Users {total_users}\nCompleted: {done} / {total_users}\nSuccess: {success}\nBlocked: {blocked}\nDeleted: {deleted}")
            )
    time_taken = datetime.timedelta(seconds=int(time.time() - start_time))
    await sts.edit_msg(
        bq(f"Broadcast Completed:\nCompleted in {time_taken} seconds.\n\nTotal Users {total_users}\nCompleted: {done} / {total_users}\nSuccess: {success}\nBlocked: {blocked}\nDeleted: {deleted}")
    )
