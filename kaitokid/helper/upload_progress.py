"""Helper gui media kem thanh tien trinh upload 1-100%.

Dung chung cho moi cho bot gui media (video/audio/anh/document/animation):
thay vi gui thang, truyen ham gui vao ``send_with_progress`` cung voi mot
tin nhan trang thai da gui truoc — helper se edit tin do hien thanh
tien trinh trong luc Pyrogram dang upload file.

CHU Y: file nay CHI dung stdlib (asyncio). Khong import bat ky thu gi
tu ``kaitokid`` (kaitokid.vars, kaitokid.helper, ...) de tranh circular
import — cac plugin import helper nay SAU khi kaitokid/__init__.py
load xong nen an toan.
"""

import asyncio

__all__ = ["send_with_progress"]


def _bar(pct: int) -> str:
    """Thanh tien trinh 10 o, vi du pct=45 -> '▓▓▓▓░░░░░░'."""
    pct = max(0, min(100, int(pct)))
    filled = pct * 10 // 100
    return "▓" * filled + "░" * (10 - filled)


async def _poller(state, status_msg, label):
    """Doc state moi 1s, edit status_msg khi % doi. Chi edit khi % thay
    doi de tranh gioi han flood cua Telegram. Ghi % da hien vao
    state["shown"] de luc gui xong biet co can hien 100% cuoi khong."""
    last_pct = -1
    try:
        while not state["done"]:
            await asyncio.sleep(1)
            total = state["total"]
            if total and total > 0:
                pct = int(state["current"] * 100 / total)
                pct = max(0, min(100, pct))
                if pct != last_pct:
                    last_pct = pct
                    state["shown"] = pct
                    try:
                        await status_msg.edit_text(
                            f"📤 {label}...\n{_bar(pct)} {pct}%"
                        )
                    except Exception:
                        pass
    except asyncio.CancelledError:
        pass


async def send_with_progress(status_msg, send_fn, label="Đang tải lên"):
    """Gui media kem thanh tien trinh.

    status_msg: Message trang thai da gui truoc (se duoc edit hien %,
        roi xoa khi gui xong).
    send_fn: ham nhan 1 doi so ``progress`` (callback sync cua Pyrogram)
        va tra ve coroutine gui media, vi du:
        ``lambda p: msg.reply_video(video=path, caption=..., progress=p)``
    label: nhan hien truoc thanh tien trinh, mac dinh "Đang tải lên".
    Tra ve Message da gui.
    """
    state = {"current": 0, "total": 0, "done": False, "shown": -1}

    def _prog(current, total):
        # Callback SYNC cua Pyrogram — chi ghi vao state, khong lam gi nang.
        state["current"] = current
        state["total"] = total

    poller = asyncio.create_task(_poller(state, status_msg, label))
    try:
        try:
            sent = await send_fn(_prog)
        except BaseException as e:
            # Gắn cờ upload đã đạt 100% hay chưa lên exception: pyrofork
            # có lỗi ném TypeError SAU KHI file đã gửi xong (vd bug
            # topics của send_media_group). Nơi gọi dựa vào cờ này để
            # không báo nhầm "không gửi được" khi file đã tới nơi.
            try:
                e._upload_complete = bool(
                    state["total"] > 0 and state["current"] >= state["total"]
                )
            except Exception:
                pass
            raise
        # Dung poller truoc khi hien 100% cuoi de tranh 2 cho cung edit.
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        # Neu da tung hien % (upload >1s) ma poller chua kip doc 100%
        # (gui xong giua 2 lan poll) thi hien not 100% cho du, de user
        # thay thanh chay tron tru 1->100%.
        if state["shown"] >= 0 and state["total"] > 0 and state["shown"] < 100:
            try:
                await status_msg.edit_text(
                    f"📤 {label}...\n{_bar(100)} 100%"
                )
                await asyncio.sleep(0.5)
            except Exception:
                pass
        return sent
    finally:
        state["done"] = True
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        try:
            await status_msg.delete()
        except Exception:
            pass
