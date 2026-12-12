"""Donate + tao GD (QR VietQR) cho KaitoKid.

Lệnh:
- /donate — mọi người: tạo mã QR VietQR (MB Bank, TK đuôi 4288)
  nội dung "donate kaitokid", KHÔNG cố định số tiền (người quét tự
  nhập). Chỉ gửi ảnh QR, không nói gì thêm. Bot đọc API bank mỗi 3.5s
  trong 5 phút; thấy giao dịch mới khớp nội dung thì gửi tin cảm ơn
  (kèm số tiền) + quảng cáo bot.
- /taogd [nội dung] — CHỈ CHỦ BOT (SUDO), KHÔNG có trong menu/help:
  tạo mã QR + thông tin CK (ngân hàng, STK, CTK, nội dung) dạng trích
  dẫn, kèm nút "Hủy GD". Check giao dịch tự động 5 phút (3.5s/lần);
  hết 5 phút không có GD mới vẫn giữ nguyên mã QR; bấm Hủy GD thì xóa.
- /checkgd [nội dung] — CHỈ CHỦ BOT (SUDO): lấy giao dịch MỚI NHẤT
  (không nội dung: GD mới nhất bất kể vào/ra; có nội dung: GD mới
  nhất khớp nội dung). Chỉ hiện đúng 5 thứ: số tiền, vào hay ra,
  nội dung, thời gian, mã giao dịch — dạng trích dẫn.
- /sodumb — CHỈ CHỦ BOT (SUDO), KHÔNG có trong menu/help (chỉ chủ
  bot biết): đọc số dư MB + giao dịch mới nhất từ API bank, hiện đầy
  đủ thông tin dạng trích dẫn.

Các lệnh phải chờ API bank (/checkgd, /sodumb) gửi tin chờ trước,
có kết quả thì sửa tin chờ thành kết quả.

API bank đọc từ env DONATE_BANK_API_URL (đặt trên Render, KHÔNG ghi
token vào repo vì repo này public). QR VietQR tự vẽ bằng qrcode,
payload EMVCo/NAPAS chuẩn (CRC16-CCITT-FALSE).
"""
import asyncio
import html
import io
import os
import re
import time
from datetime import datetime, timedelta, timezone
from logging import getLogger

import httpx
from pyrogram import filters
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from kaitokid import app
from kaitokid.core.decorator import new_task
from kaitokid.helper.functions import get_sender, bq
from kaitokid.vars import COMMAND_HANDLER, SUDO

LOGGER = getLogger("KaitoKid")

# ------------------------------------------------------------------ cấu hình
BANK_CODE = "MB"
BANK_NAME = "MB Bank"
BANK_BIN = "970422"
BANK_VQRQ = "VQRQABVBL4288"
BANK_ACCOUNT_NO = "0374249125"
BANK_ACCOUNT_NAME = "CAO NHAT MINH"
DONATE_CONTENT = "donate kaitokid"
# Caption cu cua /donate (truoc khi doi sang QR VietQR) — Minh bao giu lai.
DONATE_CAPTION = (
    "Xin chào, Nếu bạn thấy bot này hữu ích, bạn có thể quyên góp vào "
    "tài khoản bên dưới. Bởi vì bot này chạy trên server không miễn phí. "
    "Cảm ơn.\n\n"
    "<b>Các phương thức ủng hộ:</b>\n"
    "<b>Ngân hàng MBBank:</b> VQRQABVBL4288 (CAO NHAT MINH)\n\n"
    "Liên hệ / hỗ trợ: https://t.me/sharecongngheontop"
)
BANK_API_URL = os.environ.get("DONATE_BANK_API_URL", "").strip()

POLL_SEC = 3.5          # mỗi lần đọc API cách nhau 3.5s
TTL_SEC = 5 * 60        # check trong 5 phút
_VN = timezone(timedelta(hours=7))

_CLAIMED_TX = set()     # mã GD đã được 1 phiên nhận (tránh nhận trùng)
_POLL_TASKS = {}        # sid -> asyncio.Task đang poll
_SID = 0


def _next_sid() -> str:
    global _SID
    _SID += 1
    return f"{int(time.time())}{_SID}"


def _fmt_vnd(n) -> str:
    try:
        return f"{int(float(str(n).replace(',', ''))):,}".replace(",", ".") + "đ"
    except Exception:
        return str(n)


def _vn_now():
    return datetime.now(_VN)


# ------------------------------------------------------------------ VietQR
def _crc16_ccitt_false(data: bytes) -> str:
    """CRC16-CCITT-FALSE (poly 0x1021, init 0xFFFF) — chuẩn EMVCo/VietQR."""
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return f"{crc:04X}"


def _tlv(tag: str, value: str) -> str:
    n = len(value.encode("utf-8"))
    return f"{tag}{n:02d}{value}"


def vietqr_payload(content: str, amount=None) -> str:
    """Payload VietQR (EMVCo/NAPAS). Không có amount -> QR tĩnh (người
    quét tự nhập số tiền), Point of Initiation = 11. Có amount -> QR
    động (12) + tag 54. Dùng mã VQRQ VQRQABVBL4288 (đuôi 4288)."""
    guid = _tlv("00", "A000000727")
    beneficiary = _tlv("00", BANK_BIN) + _tlv("01", BANK_VQRQ)
    m38 = _tlv("38", guid + _tlv("01", beneficiary) + _tlv("02", "QRIBFTTA"))
    add_data = _tlv("62", _tlv("08", content))
    if amount is None:
        payload = (
            _tlv("00", "01")
            + _tlv("01", "11")
            + m38
            + _tlv("53", "704")
            + _tlv("58", "VN")
            + _tlv("59", BANK_ACCOUNT_NAME[:25])
            + add_data
            + "6304"
        )
    else:
        payload = (
            _tlv("00", "01")
            + _tlv("01", "12")
            + m38
            + _tlv("53", "704")
            + _tlv("54", str(int(amount)))
            + _tlv("58", "VN")
            + _tlv("59", BANK_ACCOUNT_NAME[:25])
            + add_data
            + "6304"
        )
    return payload + _crc16_ccitt_false(payload.encode("utf-8"))


def make_qr_png(payload: str) -> bytes:
    """Vẽ mã QR từ payload VietQR, trả về bytes PNG (RGB để Telegram
    nhận là ảnh, không phải file)."""
    import qrcode

    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.name = "qr.png"
    return buf.getvalue()


# ------------------------------------------------------------------ API bank
async def _fetch_bank_txs(rows: int = 20, days: int = 1):
    """Đọc lịch sử MB qua API shop. Trả về list giao dịch hoặc None."""
    if not BANK_API_URL:
        return None
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.get(BANK_API_URL, params={"rows": rows, "days": days})
            if r.status_code != 200:
                return None
            d = r.json()
            if d.get("status") != "success":
                return None
            return d.get("transactions") or []
    except Exception:
        return None


async def _fetch_bank_summary(rows: int = 10, days: int = 7):
    """Đọc API bank: trả về dict gốc {balance, so_du, account_no,
    provider, transactions} hoặc None nếu lỗi/chưa cấu hình."""
    if not BANK_API_URL:
        return None
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.get(BANK_API_URL, params={"rows": rows, "days": days})
            if r.status_code != 200:
                return None
            d = r.json()
            if d.get("status") != "success":
                return None
            return d
    except Exception:
        return None


def _newest_tx(txs):
    """Giao dịch mới nhất theo ngày (bất kể IN/OUT)."""
    if not txs:
        return None
    best = None
    best_dt = None
    for t in txs:
        dt = _parse_tx_date(t.get("transactionDate"))
        if best is None or (dt is not None and (best_dt is None or dt > best_dt)):
            best = t
            best_dt = dt
    return best


def _parse_tx_date(s):
    """Ngày giao dịch MB -> datetime UTC. Trả về None nếu không parse được."""
    s = str(s or "").strip()
    if not s:
        return None
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.replace(tzinfo=_VN).astimezone(timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_VN)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _find_newest_match(txs, content: str, since=None):
    """Giao dịch tiền VÀO MỚI NHẤT khớp nội dung (không cần khớp số tiền
    — donate/CK tự nhập số tiền). Chỉ khớp GD từ lúc tạo lệnh (since)
    và chưa từng được nhận (_CLAIMED_TX)."""
    if not txs:
        return None
    needle = content.upper()
    best = None
    best_dt = None
    for t in txs:
        if str(t.get("type", "")).upper() != "IN":
            continue
        tx_id = str(t.get("transactionID") or "")
        if tx_id and tx_id in _CLAIMED_TX:
            continue
        desc = str(t.get("description") or "").upper()
        if needle not in desc:
            continue
        tx_dt = _parse_tx_date(t.get("transactionDate"))
        if since is not None and tx_dt is not None and tx_dt < since:
            continue
        if best is None or (tx_dt is not None and (best_dt is None or tx_dt > best_dt)):
            best = t
            best_dt = tx_dt
    if best is not None:
        tx_id = str(best.get("transactionID") or "")
        if tx_id:
            _CLAIMED_TX.add(tx_id)
    return best


def _tx_amount(t) -> float:
    try:
        return abs(float(str(t.get("amount") or 0).replace(",", "")))
    except Exception:
        return 0.0


def _tx_time_str(t) -> str:
    dt = _parse_tx_date(t.get("transactionDate"))
    if dt is None:
        return str(t.get("transactionDate") or "Không rõ")
    return dt.astimezone(_VN).strftime("%d/%m/%Y %H:%M:%S")


def _find_newest_match_any(txs, content: str):
    """GD mới nhất (IN hoặc OUT) khớp nội dung. Chỉ để xem (/checkgd),
    KHÔNG đánh dấu claimed để không chặn poller donate/taogd."""
    if not txs:
        return None
    needle = content.upper()
    best = None
    best_dt = None
    for t in txs:
        desc = str(t.get("description") or "").upper()
        if needle not in desc:
            continue
        dt = _parse_tx_date(t.get("transactionDate"))
        if best is None or (dt is not None and (best_dt is None or dt > best_dt)):
            best = t
            best_dt = dt
    return best


def _fmt_checkgd_tx(tx) -> str:
    """/checkgd: CHỈ đúng 5 thứ — số tiền, vào hay ra, nội dung,
    thời gian, mã giao dịch. Không thêm gì khác."""
    amt = _tx_amount(tx)
    is_in = str(tx.get("type", "")).upper() == "IN"
    sign = "+" if is_in else "-"
    kind = "Tiền vào" if is_in else "Tiền ra"
    icon = "📥" if is_in else "📤"
    desc = str(tx.get("description") or "")
    return (
        "<blockquote expandable>🔍 <b>GIAO DỊCH MỚI NHẤT</b>\n"
        f"💵 Số tiền: <b>{sign}{_fmt_vnd(amt)}</b>\n"
        f"{icon} Loại: <b>{kind}</b>\n"
        f"📝 Nội dung: <code>{html.escape(desc)}</code>\n"
        f"🕐 Thời gian: <code>{_tx_time_str(tx)}</code>\n"
        f"🆔 Mã GD: <code>{html.escape(str(tx.get('transactionID') or ''))}</code></blockquote>"
    )


# ------------------------------------------------------------------ tin chờ bank
async def _bank_wait(message: Message):
    """Phản hồi chờ đợi cho lệnh liên quan MB Bank: gửi tin chờ ngay,
    trả về tin chờ để sửa thành kết quả khi API bank trả về."""
    try:
        return await message.reply(
            bq("⏳ Đang lấy dữ liệu MB Bank, chờ chút nhé...")
        )
    except Exception:
        return None


async def _bank_done(wait, message: Message, text: str):
    """Sửa tin chờ thành kết quả; sửa lỗi thì gửi tin mới."""
    if wait is not None:
        try:
            await wait.edit_text(text)
            return
        except Exception:
            pass
    await message.reply(text)


# ------------------------------------------------------------------ poller
async def _poll_tx(chat_id: int, content: str, since, kind: str, sid: str,
                   donor_mention: str = ""):
    """Poll API bank mỗi POLL_SEC, tối đa TTL_SEC. Thấy GD mới thì gửi
    tin báo rồi dừng. Hết giờ không thấy thì dừng lặng (không xóa QR)."""
    deadline = time.time() + TTL_SEC
    try:
        while time.time() < deadline:
            await asyncio.sleep(POLL_SEC)
            txs = await _fetch_bank_txs()
            tx = _find_newest_match(txs, content, since=since)
            if not tx:
                continue
            amt = _tx_amount(tx)
            if kind == "donate":
                text = (
                    "<blockquote expandable>💝 <b>CẢM ƠN BẠN ĐÃ DONATE CHO KAITOKID!</b>\n"
                    f"💵 Số tiền donate: <b>{_fmt_vnd(amt)}</b>\n"
                    f"🙏 Cảm ơn {donor_mention or 'bạn'} đã ủng hộ bot! "
                    "Sự ủng hộ của bạn giúp bot duy trì và phát triển thêm nhiều tính năng mới.\n\n"
                    "🤖 <b>KaitoKid</b> — Bot Telegram đa năng: tải nhạc & video, mini game, quản lý nhóm, tra cứu...\n"
                    "👉 Thêm bot vào nhóm của bạn: https://t.me/kaitokidontopbot?startgroup=true\n"
                    "📢 Kênh: @sharecongngheontop | Nhóm: @chatcongnghelo</blockquote>"
                )
            else:  # taogd: báo chủ bot đã nhận tiền
                text = (
                    "<blockquote expandable>✅ <b>ĐÃ NHẬN GIAO DỊCH</b>\n"
                    f"💵 Số tiền: <b>{_fmt_vnd(amt)}</b>\n"
                    f"📝 Nội dung: <code>{html.escape(content)}</code>\n"
                    f"🕐 Thời gian: <code>{_tx_time_str(tx)}</code>\n"
                    f"🆔 Mã GD: <code>{html.escape(str(tx.get('transactionID') or ''))}</code></blockquote>"
                )
            try:
                await app.send_message(chat_id, bq(text))
            except Exception as e:
                LOGGER.debug(f"Không gửi được tin báo GD: {e}")
            return
    except asyncio.CancelledError:
        return
    except Exception as e:
        LOGGER.debug(f"poll donate lỗi: {e}")
    finally:
        _POLL_TASKS.pop(sid, None)


def _start_poll(chat_id: int, content: str, since, kind: str,
                donor_mention: str = "") -> str:
    sid = _next_sid()
    _POLL_TASKS[sid] = asyncio.create_task(
        _poll_tx(chat_id, content, since, kind, sid, donor_mention)
    )
    return sid


# ------------------------------------------------------------------ /donate
@app.on_message(filters.command(["donate"], COMMAND_HANDLER))
@new_task
async def donate_cmd(client, message: Message):
    if not BANK_API_URL:
        return await message.reply(
            "<blockquote>❌ Tính năng donate chưa được cấu hình (thiếu API bank).</blockquote>"
        )
    sender_id, sender_name = get_sender(message)
    mention = (
        f"<a href='tg://user?id={sender_id}'>{html.escape(sender_name)}</a>"
        if sender_id
        else "bạn"
    )
    try:
        payload = vietqr_payload(DONATE_CONTENT)
        png = make_qr_png(payload)
    except Exception as e:
        LOGGER.warning(f"Không tạo được QR donate: {e}")
        return await message.reply(
            "<blockquote>❌ Không tạo được mã QR lúc này, thử lại sau nhé.</blockquote>"
        )
    # Gui anh QR kem caption cu (tin nhan donate goc).
    try:
        buf = io.BytesIO(png)
        buf.name = "qr.png"
        await message.reply_photo(photo=buf, caption=bq(DONATE_CAPTION))
    except Exception as e:
        LOGGER.warning(f"Không gửi được QR donate: {e}")
        return
    since = datetime.now(timezone.utc)
    _start_poll(message.chat.id, DONATE_CONTENT, since, "donate", donor_mention=mention)


# ------------------------------------------------------------------ /taogd
@app.on_message(filters.command(["taogd"], COMMAND_HANDLER) & filters.user(SUDO))
@new_task
async def taogd_cmd(client, message: Message):
    if not BANK_API_URL:
        return await message.reply(
            "<blockquote>❌ Chưa cấu hình API bank (DONATE_BANK_API_URL).</blockquote>"
        )
    parts = (message.text or "").split(None, 1)
    content = parts[1].strip() if len(parts) > 1 else DONATE_CONTENT
    if len(content) > 50:
        content = content[:50]
    try:
        payload = vietqr_payload(content)
        png = make_qr_png(payload)
    except Exception as e:
        LOGGER.warning(f"Không tạo được QR taogd: {e}")
        return await message.reply(
            "<blockquote>❌ Không tạo được mã QR lúc này, thử lại sau nhé.</blockquote>"
        )
    caption = (
        "<blockquote expandable>"
        f"🏦 Ngân hàng: <b>{BANK_NAME}</b>\n"
        f"💳 STK: <code>{BANK_ACCOUNT_NO}</code>\n"
        f"👤 CTK: <b>{BANK_ACCOUNT_NAME}</b>\n"
        f"📝 Nội dung: <code>{html.escape(content)}</code>"
        "</blockquote>"
    )
    sid = _next_sid()
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("❌ Hủy GD", callback_data=f"taogd:x:{sid}")]]
    )
    try:
        buf = io.BytesIO(png)
        buf.name = "qr.png"
        await message.reply_photo(photo=buf, caption=bq(caption), reply_markup=kb)
    except Exception as e:
        LOGGER.warning(f"Không gửi được QR taogd: {e}")
        return
    since = datetime.now(timezone.utc)
    _POLL_TASKS[sid] = asyncio.create_task(
        _poll_tx(message.chat.id, content, since, "taogd", sid)
    )


@app.on_callback_query(filters.regex(r"^taogd:x:"))
async def taogd_cancel_cb(client, query: CallbackQuery):
    sid = query.data.split(":", 2)[2]
    # Chỉ chủ bot mới được hủy.
    if query.from_user is None or query.from_user.id not in SUDO:
        return await query.answer("Chỉ chủ bot mới hủy được.", show_alert=True)
    task = _POLL_TASKS.pop(sid, None)
    if task:
        task.cancel()
    try:
        await query.message.delete()
    except Exception:
        pass
    try:
        await query.answer("Đã hủy giao dịch.", show_alert=False)
    except Exception:
        pass


# ------------------------------------------------------------------ /checkgd
@app.on_message(filters.command(["checkgd"], COMMAND_HANDLER) & filters.user(SUDO))
@new_task
async def checkgd_cmd(client, message: Message):
    """CHỈ CHỦ BOT: giao dịch mới nhất (vào/ra đều được), chỉ hiện
    số tiền + vào/ra + nội dung + thời gian + mã GD. Có kèm nội dung
    thì lấy GD mới nhất khớp nội dung đó."""
    if not BANK_API_URL:
        return await message.reply(
            "<blockquote>❌ Chưa cấu hình API bank (DONATE_BANK_API_URL).</blockquote>"
        )
    parts = (message.text or "").split(None, 1)
    content = parts[1].strip() if len(parts) > 1 else ""
    wait = await _bank_wait(message)
    txs = await _fetch_bank_txs(rows=50, days=7)
    if txs is None:
        return await _bank_done(
            wait, message,
            "<blockquote>❌ Không đọc được lịch sử bank (API lỗi hoặc chưa cấu hình). Thử lại sau nhé.</blockquote>",
        )
    tx = _find_newest_match_any(txs, content) if content else _newest_tx(txs)
    if not tx:
        if content:
            text = (
                "<blockquote expandable>🔍 <b>KHÔNG TÌM THẤY GIAO DỊCH</b>\n"
                f"Không có giao dịch nào khớp nội dung <code>{html.escape(content)}</code> "
                "trong lịch sử 7 ngày qua.</blockquote>"
            )
        else:
            text = (
                "<blockquote expandable>🔍 <b>KHÔNG CÓ GIAO DỊCH</b>\n"
                "Không có giao dịch nào trong lịch sử 7 ngày qua.</blockquote>"
            )
        return await _bank_done(wait, message, text)
    await _bank_done(wait, message, _fmt_checkgd_tx(tx))


# ------------------------------------------------------------------ /sodumb
@app.on_message(filters.command(["sodumb"], COMMAND_HANDLER) & filters.user(SUDO))
@new_task
async def sodumb_cmd(client, message: Message):
    """CHỈ CHỦ BOT, KHÔNG có trong menu/help: số dư MB + GD mới nhất."""
    if not BANK_API_URL:
        return await message.reply(
            "<blockquote>❌ Chưa cấu hình API bank (DONATE_BANK_API_URL).</blockquote>"
        )
    wait = await _bank_wait(message)
    d = await _fetch_bank_summary(rows=10, days=7)
    if d is None:
        return await _bank_done(
            wait, message,
            bq("❌ Không đọc được số dư bank (API lỗi hoặc chưa cấu hình). Thử lại sau nhé."),
        )
    bal = d.get("balance", d.get("so_du"))
    bal_str = _fmt_vnd(bal) if bal is not None else "Không rõ"
    acc = str(d.get("account_no") or "VQRQABVBL4288")
    provider = str(d.get("provider") or "MB Bank")
    tx = _newest_tx(d.get("transactions") or [])
    lines = [
        "💰 <b>SỐ DƯ MB BANK</b>",
        f"🏦 Ngân hàng: <b>{html.escape(provider)}</b>",
        f"💳 Tài khoản: <code>{html.escape(acc)}</code>",
        f"💵 Số dư: <b>{bal_str}</b>",
    ]
    if tx is None:
        lines.append("")
        lines.append("Không có giao dịch nào trong 7 ngày qua.")
    else:
        amt = _tx_amount(tx)
        is_in = str(tx.get("type", "")).upper() == "IN"
        sign = "+" if is_in else "-"
        kind = "Tiền vào" if is_in else "Tiền ra"
        desc = str(tx.get("description") or "")
        tx_bal = tx.get("balance")
        tx_bal_str = _fmt_vnd(tx_bal) if tx_bal is not None else "Không rõ"
        lines += [
            "",
            "🔍 <b>GIAO DỊCH MỚI NHẤT</b>",
            f"💵 Số tiền: <b>{sign}{_fmt_vnd(amt)}</b>",
            f"📥 Loại: <b>{kind}</b>",
            f"📝 Nội dung: <code>{html.escape(desc)}</code>",
            f"🕐 Thời gian: <code>{_tx_time_str(tx)}</code>",
            f"🆔 Mã GD: <code>{html.escape(str(tx.get('transactionID') or ''))}</code>",
            f"💰 Số dư sau GD: <b>{tx_bal_str}</b>",
        ]
    await _bank_done(wait, message, bq("\n".join(lines)))
