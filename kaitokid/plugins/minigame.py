"""Mini game KaitoKid: tài xỉu, bầu cua, nối từ, nổ hũ.

Lệnh: /tx, /bc, /noitu, /nohu, /trochoi (menu), /bxh, /add, /sodu.
Số dư lưu ở kk_game_balance (database/game_db.py); người chơi mới
được cấp 500.000, hết tiền thì chơi lại được cấp 500.000.
Từ vựng nối từ lấy từ repo tuvungvn (assets/tuvung.txt, 70.446 từ
2 âm tiết). Không có __MODULE__/__HELP__ riêng — phần hướng dẫn
nằm trong module TròChơi (fungame.py).
"""
import asyncio
import math
import pathlib
import random
import re
import time
import unicodedata
from logging import getLogger

from pyrogram import filters
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from database import game_db
from kaitokid import app
from kaitokid.core.decorator import new_task
from kaitokid.helper.functions import get_sender, bq
from kaitokid.vars import COMMAND_HANDLER, SUDO

LOGGER = getLogger("KaitoKid")

# ---------------------------------------------------------------- từ vựng
_WORDS = set()
_BY_FIRST = {}
_BY_FIRST_NORM = {}
_NORM_TO_CANON = {}


def _strip(s: str) -> str:
    """Bỏ dấu tiếng Việt để so khớp khi người chơi gõ không dấu."""
    s = unicodedata.normalize("NFD", s)
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return s.replace("đ", "d").replace("Đ", "D").lower()


def _load_words():
    global _WORDS, _BY_FIRST, _BY_FIRST_NORM, _NORM_TO_CANON
    path = (
        pathlib.Path(__file__).resolve().parent.parent.parent
        / "assets"
        / "tuvung.txt"
    )
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception as e:
        LOGGER.warning(f"Không đọc được assets/tuvung.txt: {e}")
        lines = []
    if not lines:
        lines = [
            "học sinh", "sinh viên", "viên gạch", "gạch đá", "đá quý",
            "quý khách", "khách hàng", "hàng hóa", "hóa học", "học tập",
        ]
    for w in lines:
        w = " ".join(w.strip().lower().split())
        if len(w.split()) != 2:
            continue
        _WORDS.add(w)
        a, _b = w.split()
        _BY_FIRST.setdefault(a, []).append(w)
        na = _strip(a)
        _BY_FIRST_NORM.setdefault(na, []).append(w)
        _NORM_TO_CANON[_strip(w)] = w
    LOGGER.info(f"MiniGame: nạp {_WORDS and len(_WORDS)} từ vựng nối từ.")


_load_words()

# ---------------------------------------------------------------- state
TX_SESSIONS = {}  # (chat_id, user_id) -> {"choice", "amount", "msg_id"}
BC_SESSIONS = {}  # (chat_id, user_id) -> {"bets", "chip", "msg_id"}
NT_SESSIONS = {}  # (chat_id, user_id) -> {"current", "used", "streak", "ts"}
PENDING_CUSTOM = {}  # (chat_id, user_id) -> {"game", "choice"/"chip"}

BC_SYMBOLS = [
    ("nai", "🦌 Nai"),
    ("bau", "🎃 Bầu"),
    ("ga", "🐔 Gà"),
    ("tom", "🦐 Tôm"),
    ("cua", "🦀 Cua"),
    ("ca", "🐟 Cá"),
]
BC_EMOJI = dict(BC_SYMBOLS)

DICE_FACE = {1: "⚀", 2: "⚁", 3: "⚂", 4: "⚃", 5: "⚄", 6: "⚅"}

MIN_BET = 5000
TX_AMOUNTS = [5000, 50000, 500000]
BC_CHIPS = [5000, 50000, 500000]
OWNER_BAL = 10**15  # Số dư chủ bot (hiển thị 'Vô hạn')

# Chống spam/lag: giới hạn tần suất lệnh + callback game theo người chơi,
# khóa xử lý để bấm nút liên tục không tạo nhiều ván/tin nhắn chồng nhau.
_RATE = {}
_BUSY = set()
SESSION_TTL = 300


def _rate_ok(key, cooldown=3.0):
    now = time.time()
    if now - _RATE.get(key, 0) < cooldown:
        return False
    _RATE[key] = now
    if len(_RATE) > 5000:
        _RATE.clear()
    return True


async def _safe_answer(query, text=None, show_alert=False):
    try:
        await _safe_answer(query, text, show_alert=show_alert)
    except Exception:
        pass  # QUERY_ID_INVALID khi bấm quá nhanh/hết hạn: bỏ qua, không spam log



def _is_owner(uid: int) -> bool:
    return uid in SUDO


def _fmt_bal(uid: int, bal: int) -> str:
    """Hiển thị số dư: chủ bot là Vô hạn, người khác là số thường."""
    if _is_owner(uid) or bal >= OWNER_BAL:
        return "Vô hạn"
    return _fmt(bal)


def _fmt(n: int) -> str:
    return f"{int(n):,}".replace(",", ".")


def _parse_amount(text: str, balance: int):
    """'5', '5.000', '5k', '1.5m', '1b', '2t', 'all' -> số tiền, None nếu sai.

    k = nghìn, m = triệu, b/t = tỷ. Có hậu tố thì . hoặc , là dấu thập phân
    (1.5m = 1.500.000); không hậu tố thì . hoặc , là phân tách nghìn (5.000 = 5000).
    """
    t = text.strip().lower()
    if t in ("all", "tatca", "tất cả", "het", "hết"):
        return balance if balance > 0 else None
    m = re.fullmatch(r"([\d.,]+)\s*([kmbt]?)", t)
    if not m:
        return None
    num_txt, suf = m.group(1), m.group(2)
    if suf:
        if num_txt.count(".") + num_txt.count(",") > 1:
            return None
        mult = {"k": 1000, "m": 1000000, "b": 1000000000, "t": 1000000000}[suf]
        n = int(float(num_txt.replace(",", ".")) * mult)
    else:
        n = int(num_txt.replace(".", "").replace(",", ""))
    return n if n > 0 else None


async def _ensure_playable(user_id: int):
    """Trả về (số dư, vừa_cấp).

    Chủ bot luôn có số dư OWNER_BAL (hiển thị Vô hạn).
    Người chơi mới lần đầu được cấp 500k (game_db.ensure_user tự tạo
    tài khoản). Hết tiền (số dư 0) thì là 0, không cấp lại nữa.
    """
    if _is_owner(user_id):
        bal = await game_db.get_balance(user_id)
        if bal < OWNER_BAL:
            bal = await game_db.add_balance(user_id, OWNER_BAL - bal)
        return bal, False
    bal = await game_db.get_balance(user_id)
    return bal, False


def _owner_ok(query: CallbackQuery, stored_id: int) -> bool:
    """Chỉ người chơi mới bấm được nút của ván mình (acc kênh: ai cũng bấm)."""
    if stored_id < 0:
        return True
    return bool(query.from_user and query.from_user.id == stored_id)


def _tx_kb(uid: int, stage: str, choice: str = ""):
    if stage == "choice":
        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🔴 Tài", callback_data=f"tx:c:tai:{uid}"),
                InlineKeyboardButton("🔵 Xỉu", callback_data=f"tx:c:xiu:{uid}"),
            ],
            [InlineKeyboardButton("❌ Thoát", callback_data=f"tx:x:{uid}")],
        ])
    if stage == "amount":
        row = [
            InlineKeyboardButton(f"{_fmt(a)}", callback_data=f"tx:a:{a}:{uid}")
            for a in TX_AMOUNTS
        ]
        row.append(InlineKeyboardButton("ALL", callback_data=f"tx:a:all:{uid}"))
        return InlineKeyboardMarkup([
            row,
            [InlineKeyboardButton("✏️ Tùy chỉnh", callback_data=f"tx:cu:{uid}")],
            [InlineKeyboardButton("⬅️ Đổi cửa", callback_data=f"tx:back:{uid}")],
        ])
    # after result
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔄 Chơi tiếp", callback_data=f"tx:again:{uid}"),
            InlineKeyboardButton("❌ Thoát", callback_data=f"tx:x:{uid}"),
        ],
    ])


def _tx_help_text(uid: int, balance: int, name: str = "") -> str:
    who = f"👤 Người chơi: <b>{name}</b>\n" if name else ""
    return (
        "<blockquote expandable>"
        "🎲 <b>TÀI XỈU</b>\n"
        f"{who}"
        f"💰 Số dư: <b>{_fmt_bal(uid, balance)}</b>"
        "</blockquote>"
    )


def _roll_tx():
    d = [random.randint(1, 6) for _ in range(3)]
    total = sum(d)
    if d[0] == d[1] == d[2]:
        return d, total, "bao"
    return d, total, ("tai" if total >= 11 else "xiu")


_TX_ROLLING = set()


async def _play_tx(client, message: Message, uid: int, name: str, choice: str, amount: int):
    """Đủ cửa + tiền: tung 3 xúc xắc 🎲 thật, chờ xong hiện kết quả."""
    if amount < MIN_BET:
        await message.reply_text(
            bq(f"Cược tối thiểu là <b>{_fmt(MIN_BET)}</b>."),
            quote=True,
        )
        return
    bal, refilled = await _ensure_playable(uid)
    if not _is_owner(uid) and amount > bal:
        await message.reply_text(
            bq(f"Không đủ số dư! Bạn có {_fmt_bal(uid, bal)}, cược tối đa {_fmt_bal(uid, bal)}."),
            quote=True,
        )
        return
    roll_key = (message.chat.id, uid)
    if roll_key in _TX_ROLLING:
        await message.reply_text(bq("🎲 Đang tung xúc xắc, chờ kết quả đã!"), quote=True)
        return
    _TX_ROLLING.add(roll_key)
    try:
        d = []
        last_dice = None
        for _ in range(3):
            last_dice = await client.send_dice(
                message.chat.id, emoji="🎲", reply_to_message_id=message.id
            )
            d.append(last_dice.dice.value if last_dice.dice else random.randint(1, 6))
        await asyncio.sleep(3)  # chờ animation tung xúc xắc xong
        total = sum(d)
        result = "bao" if d[0] == d[1] == d[2] else ("tai" if total >= 11 else "xiu")
        faces = " ".join(DICE_FACE[x] for x in d)
        old = bal
        if result == "bao":
            new = await game_db.add_balance(uid, -amount)
            outcome = "🌪️ <b>BÃO!</b> Ba con giống nhau, nhà cái ăn cả hai cửa."
            delta_txt = f"-{_fmt(amount)}"
        elif result == choice:
            new = await game_db.add_balance(uid, amount * 3)
            outcome = "🎉 <b>THẮNG!</b>"
            delta_txt = f"+{_fmt(amount * 3)}"
        else:
            new = await game_db.add_balance(uid, -amount)
            outcome = "💔 <b>THUA!</b>"
            delta_txt = f"-{_fmt(amount)}"
        res_name = {"tai": "Tài", "xiu": "Xỉu", "bao": "Bão"}[result]
        choice_name = "Tài" if choice == "tai" else "Xỉu"
        refill_txt = "\n💸 Hết tiền nên bot cấp lại 500.000 để chơi tiếp." if refilled else ""
        who = f"👤 Người chơi: <b>{name}</b>\n" if name else ""
        text = (
            "<blockquote expandable>"
            "🎲 <b>KẾT QUẢ TÀI XỈU</b>\n"
            f"{who}"
            f"{faces}  ({d[0]} - {d[1]} - {d[2]})\n"
            f"Tổng: <b>{total}</b> → <b>{res_name}</b>\n"
            f"Bạn cược: <b>{choice_name} {_fmt(amount)}</b>\n"
            f"{outcome} ({delta_txt})\n"
            f"Số dư cũ: {_fmt_bal(uid, old)}\n"
            f"Số dư mới: <b>{_fmt_bal(uid, new)}</b>{refill_txt}"
            "</blockquote>"
        )
        await client.send_message(
            message.chat.id, bq(text), reply_markup=_tx_kb(uid, "after"),
            reply_to_message_id=last_dice.id if last_dice else message.id,
        )
    finally:
        _TX_ROLLING.discard(roll_key)


@app.on_message(filters.command(["tx"], COMMAND_HANDLER))
@new_task
async def tx_cmd(client, message: Message):
    uid, name = get_sender(message)
    if uid is None:
        return
    if message.from_user and message.from_user.is_bot:
        return
    if not _rate_ok(("tx", message.chat.id, uid), 3.0):
        return
    args = message.text.split()[1:] if message.text else []
    bal, _ = await _ensure_playable(uid)
    key = (message.chat.id, uid)
    # Phân loại tham số bất kể thứ tự: cửa (tài/xỉu) và tiền (số/all).
    choice = None
    amount = None
    for a in args:
        low = a.lower()
        if low in ("tai", "tài", "t"):
            choice = "tai"
        elif low in ("xiu", "xỉu", "x"):
            choice = "xiu"
        else:
            parsed = _parse_amount(a, bal)
            if parsed is None:
                await message.reply_text(
                    bq("Tham số không hợp lệ. Dùng <code>/tx tài 50k</code>, "
                       "<code>/tx xỉu all</code> hoặc gõ <code>/tx</code> để chọn."),
                    quote=True,
                )
                return
            amount = parsed
    if choice and amount:
        # Đủ cả hai: tung ngay.
        TX_SESSIONS.pop(key, None)
        await _play_tx(client, message, uid, name, choice, amount)
        return
    if choice:
        # Thiếu tiền: chỉ hỏi tiền.
        TX_SESSIONS[key] = {"choice": choice, "amount": None, "ts": time.time()}
        cname = "Tài" if choice == "tai" else "Xỉu"
        await message.reply_text(
            f"<blockquote expandable>🎲 <b>TÀI XỈU</b>\n"
            f"👤 Người chơi: <b>{name}</b>\n"
            f"🎯 Cửa: <b>{cname}</b>\n"
            f"💰 Số dư: <b>{_fmt_bal(uid, bal)}</b>\n"
            "Cược bao nhiêu?</blockquote>",
            reply_markup=_tx_kb(uid, "amount", choice), quote=True,
        )
        return
    if amount:
        # Thiếu cửa: chỉ hỏi tài hay xỉu (all đã là tiền cược).
        TX_SESSIONS[key] = {"choice": None, "amount": amount, "ts": time.time()}
        await message.reply_text(
            f"<blockquote expandable>🎲 <b>TÀI XỈU</b>\n"
            f"👤 Người chơi: <b>{name}</b>\n"
            f"🎟 Cược: <b>{_fmt(amount)}</b>\n"
            f"💰 Số dư: <b>{_fmt_bal(uid, bal)}</b>\n"
            "Cược Tài hay Xỉu?</blockquote>",
            reply_markup=_tx_kb(uid, "choice"), quote=True,
        )
        return
    # Thiếu cả hai: hỏi cả hai (chọn cửa trước, rồi tiền).
    TX_SESSIONS[key] = {"choice": None, "amount": None, "ts": time.time()}
    await message.reply_text(
        bq(_tx_help_text(uid, bal, name)), reply_markup=_tx_kb(uid, "choice"), quote=True
    )


@app.on_callback_query(filters.regex(r"^tx:"))
@new_task
async def tx_callback(client, query: CallbackQuery):
    parts = query.data.split(":")
    action = parts[1]
    uid = int(parts[-1])
    if not _owner_ok(query, uid):
        await _safe_answer(query, "Đây không phải ván của bạn!", show_alert=True)
        return
    chat_id = query.message.chat.id
    key = (chat_id, uid)
    busy_key = ("tx", chat_id, uid, query.message.id)
    if busy_key in _BUSY:
        await _safe_answer(query)
        return
    _BUSY.add(busy_key)
    try:
        await _tx_callback_inner(client, query, parts, action, uid, key)
    finally:
        _BUSY.discard(busy_key)


async def _tx_callback_inner(client, query, parts, action, uid, key):
    if action == "x":
        await query.message.delete()
        TX_SESSIONS.pop(key, None)
        return
    if action == "c":
        choice = parts[2]
        sess = TX_SESSIONS.get(key) or {}
        if sess.get("amount"):
            # Đã có tiền từ trước, chọn cửa xong là tung ngay.
            amount = sess["amount"]
            TX_SESSIONS.pop(key, None)
            pname = await _resolve_name(client, uid)
            await query.message.delete()
            await _play_tx(client, query.message, uid, pname, choice, amount)
            return
        TX_SESSIONS[key] = {"choice": choice, "amount": None, "ts": time.time()}
        cname = "Tài" if choice == "tai" else "Xỉu"
        pname = await _resolve_name(client, uid)
        bal, _ = await _ensure_playable(uid)
        await query.edit_message_text(
            f"<blockquote expandable>🎲 <b>TÀI XỈU</b>\n"
            f"👤 Người chơi: <b>{pname}</b>\n"
            f"🎯 Cửa: <b>{cname}</b>\n"
            f"💰 Số dư: <b>{_fmt_bal(uid, bal)}</b></blockquote>",
            reply_markup=_tx_kb(uid, "amount", choice),
        )
        return
    if action == "back":
        bal, _ = await _ensure_playable(uid)
        pname = await _resolve_name(client, uid)
        await query.edit_message_text(
            _tx_help_text(uid, bal, pname), reply_markup=_tx_kb(uid, "choice")
        )
        return
    if action == "a":
        sess = TX_SESSIONS.get(key)
        if not sess or time.time() - sess.get("ts", 0) > SESSION_TTL:
            TX_SESSIONS.pop(key, None)
            await _safe_answer(query, "Ván đã hết hạn, gõ /tx để chơi lại.", show_alert=True)
            return
        bal, _ = await _ensure_playable(uid)
        amount = bal if parts[2] == "all" else int(parts[2])
        pname = await _resolve_name(client, uid)
        if not sess.get("choice"):
            # Có tiền rồi, thiếu cửa: hỏi tài hay xỉu.
            sess["amount"] = amount
            sess["ts"] = time.time()
            await query.edit_message_text(
                f"<blockquote expandable>🎲 <b>TÀI XỈU</b>\n"
                f"👤 Người chơi: <b>{pname}</b>\n"
                f"🎟 Cược: <b>{_fmt(amount)}</b>\n"
                f"💰 Số dư: <b>{_fmt_bal(uid, bal)}</b>\n"
                "Cược Tài hay Xỉu?</blockquote>",
                reply_markup=_tx_kb(uid, "choice"),
            )
            return
        await query.message.delete()
        await _play_tx(client, query.message, uid, pname, sess["choice"], amount)
        TX_SESSIONS.pop(key, None)
        return
    if action == "cu":
        sess = TX_SESSIONS.get(key)
        if not sess:
            await _safe_answer(query, "Ván đã hết hạn, gõ /tx để chơi lại.", show_alert=True)
            return
        PENDING_CUSTOM[key] = {"game": "tx"}
        await query.edit_message_text(
            "<blockquote expandable>✏️ Nhập số tiền cược muốn đặt "
            "(gõ số, ví dụ <code>5k</code>, <code>1m</code>, <code>1b</code>, <code>all</code>).</blockquote>",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Hủy", callback_data=f"tx:x:{uid}")]
            ]),
        )
        return
    if action == "again":
        bal, _ = await _ensure_playable(uid)
        pname = await _resolve_name(client, uid)
        await query.edit_message_text(
            _tx_help_text(uid, bal, pname), reply_markup=_tx_kb(uid, "choice")
        )
        return

# ---------------------------------------------------------------- bầu cua
def _bc_kb(uid: int, bets: dict, chip: int):
    rows = []
    for i in range(0, 6, 3):
        row = []
        for key, label in BC_SYMBOLS[i:i + 3]:
            amt = bets.get(key, 0)
            row.append(InlineKeyboardButton(
                f"{label}\n{_fmt(amt)}" if amt else label,
                callback_data=f"bc:s:{key}:{uid}",
            ))
        rows.append(row)
    chips = [
        InlineKeyboardButton(
            f"{'✅ ' if c == chip else ''}{_fmt(c)}",
            callback_data=f"bc:chip:{c}:{uid}",
        )
        for c in BC_CHIPS
    ]
    chips.append(InlineKeyboardButton("ALL", callback_data=f"bc:chip:all:{uid}"))
    rows.append(chips)
    rows.append([
        InlineKeyboardButton("✏️ Tùy chỉnh mức cược", callback_data=f"bc:cu:{uid}"),
    ])
    rows.append([
        InlineKeyboardButton("🎲 Lắc", callback_data=f"bc:roll:{uid}"),
        InlineKeyboardButton("❌ Hủy", callback_data=f"bc:x:{uid}"),
    ])
    return InlineKeyboardMarkup(rows)


def _bc_text(uid: int, bets: dict, chip: int, balance: int, name: str = "") -> str:
    total = sum(bets.values())
    lines = [
        "<blockquote expandable>🦀 <b>BẦU CUA TÔM CÁ</b>",
    ]
    if name:
        lines.append(f"👤 Người chơi: <b>{name}</b>")
    lines += [
        f"🎯 Mức cược: <b>{_fmt(chip)}</b>",
        f"💰 Số dư: <b>{_fmt_bal(uid, balance)}</b>",
        f"Đã đặt: <b>{_fmt(total)}</b>",
    ]
    if bets:
        lines.append("—")
        for key, label in BC_SYMBOLS:
            if bets.get(key):
                lines.append(f"{label}: <b>{_fmt(bets[key])}</b>")
    lines.append("</blockquote>")
    return "\n".join(lines)



BC_ALIASES = {
    "nai": "nai", "bau": "bau", "bầu": "bau", "ga": "ga", "gà": "ga",
    "tom": "tom", "tôm": "tom", "cua": "cua", "ca": "ca", "cá": "ca",
}


def _bc_amount_kb(uid: int):
    row = [
        InlineKeyboardButton(f"{_fmt(a)}", callback_data=f"bc:betamt:{a}:{uid}")
        for a in BC_CHIPS
    ]
    row.append(InlineKeyboardButton("ALL", callback_data=f"bc:betamt:all:{uid}"))
    return InlineKeyboardMarkup([
        row,
        [InlineKeyboardButton("✏️ Tùy chỉnh", callback_data=f"bc:cu:{uid}")],
        [InlineKeyboardButton("❌ Hủy", callback_data=f"bc:x:{uid}")],
    ])


async def _bc_roll(client, chat_id, uid: int, sess: dict, edit_message=None):
    """Lắc bầu cua với bets đã đặt, hiện kết quả."""
    key = (chat_id, uid)
    dice = [random.choice([k for k, _ in BC_SYMBOLS]) for _ in range(3)]
    counts = {k: dice.count(k) for k, _ in BC_SYMBOLS}
    total_bet = sum(sess["bets"].values())
    total_back = 0
    detail = []
    for bkey, label in BC_SYMBOLS:
        b = sess["bets"].get(bkey, 0)
        if not b:
            continue
        c = counts[bkey]
        if c:
            back = b * (c + 1)
            total_back += back
            detail.append(f"{label}: ra {c} lần → +{_fmt(back - b)}")
        else:
            detail.append(f"{label}: không ra → -{_fmt(b)}")
    old = sess.get("start_bal", await game_db.get_balance(uid))
    new = await game_db.add_balance(uid, total_back)
    net = total_back - total_bet
    faces = " ".join(BC_EMOJI[k] for k in dice)
    verdict = "🎉 <b>THẮNG!</b>" if net > 0 else ("😐 <b>HÒA!</b>" if net == 0 else "💔 <b>THUA!</b>")
    pname = sess.get("name", "")
    who = f"👤 Người chơi: <b>{pname}</b>\n" if pname else ""
    text = (
        "<blockquote expandable>🦀 <b>KẾT QUẢ BẦU CUA</b>\n"
        f"{who}"
        f"{faces}\n"
        + "\n".join(detail)
        + f"\n{verdict} ({'+' if net >= 0 else ''}{_fmt(net)})\n"
        f"Tổng cược: {_fmt(total_bet)}  •  Nhận lại: {_fmt(total_back)}\n"
        f"Số dư cũ: {_fmt_bal(uid, old)}\n"
        f"Số dư mới: <b>{_fmt_bal(uid, new)}</b>"
        "</blockquote>"
    )
    BC_SESSIONS.pop(key, None)
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔄 Chơi tiếp", callback_data=f"mg:bc:{uid}"),
            InlineKeyboardButton("❌ Thoát", callback_data=f"bc:x:{uid}"),
        ],
    ])
    if edit_message is not None:
        await edit_message.edit_text(text, reply_markup=kb)
    else:
        await client.send_message(chat_id, text, reply_markup=kb)


async def _bc_bet_and_roll(client, chat_id, uid: int, sess: dict, symbol: str, amount: int, edit_message=None):
    """Đủ ô + tiền: đặt cược rồi lắc ngay. Trả False nếu không đủ số dư."""
    bal, _ = await _ensure_playable(uid)
    if not _is_owner(uid) and amount > bal:
        return False
    await game_db.add_balance(uid, -amount)
    sess["bets"][symbol] = sess["bets"].get(symbol, 0) + amount
    await _bc_roll(client, chat_id, uid, sess, edit_message=edit_message)
    return True


@app.on_message(filters.command(["bc"], COMMAND_HANDLER))
@new_task
async def bc_cmd(client, message: Message):
    uid, name = get_sender(message)
    if uid is None:
        return
    bal, _ = await _ensure_playable(uid)
    key = (message.chat.id, uid)
    args = message.text.split()[1:] if message.text else []
    # Phân loại tham số: ô (nai/bầu/gà/tôm/cua/cá) và tiền (số/all).
    symbol = None
    amount = None
    for a in args:
        low = a.lower()
        if low in BC_ALIASES:
            symbol = BC_ALIASES[low]
        else:
            parsed = _parse_amount(a, bal)
            if parsed is None:
                await message.reply_text(
                    bq("Tham số không hợp lệ. Dùng <code>/bc cua 50k</code>, "
                       "<code>/bc tôm all</code> hoặc gõ <code>/bc</code> để chọn."),
                    quote=True,
                )
                return
            amount = parsed
    sess = {"bets": {}, "chip": amount or BC_CHIPS[0], "msg_id": None,
            "start_bal": bal, "name": name, "pending_symbol": symbol}
    BC_SESSIONS[key] = sess
    if symbol and amount:
        # Đủ cả hai: đặt rồi lắc ngay.
        if not await _bc_bet_and_roll(client, message.chat.id, uid, sess, symbol, amount):
            BC_SESSIONS.pop(key, None)
            await message.reply_text(
                bq(f"Không đủ số dư! Bạn có {_fmt_bal(uid, bal)}, cược tối đa {_fmt_bal(uid, bal)}."),
                quote=True,
            )
        return
    if symbol:
        # Thiếu tiền: chỉ hỏi tiền.
        label = BC_EMOJI[symbol]
        sent = await message.reply_text(
            f"<blockquote expandable>🦀 <b>BẦU CUA TÔM CÁ</b>\n"
            f"👤 Người chơi: <b>{name}</b>\n"
            f"🎯 Ô: <b>{label}</b>\n"
            f"💰 Số dư: <b>{_fmt_bal(uid, bal)}</b>\n"
            "Cược bao nhiêu?</blockquote>",
            reply_markup=_bc_amount_kb(uid), quote=True,
        )
        sess["msg_id"] = sent.id
        return
    # Thiếu ô (hoặc thiếu cả hai): hiện bàn chọn ô, mức cược đã có thì giữ.
    sent = await message.reply_text(
        bq(_bc_text(uid, {}, sess["chip"], bal, name)),
        reply_markup=_bc_kb(uid, {}, sess["chip"]),
        quote=True,
    )
    sess["msg_id"] = sent.id


@app.on_callback_query(filters.regex(r"^bc:"))
@new_task
async def bc_callback(client, query: CallbackQuery):
    parts = query.data.split(":")
    action = parts[1]
    uid = int(parts[-1])
    if not _owner_ok(query, uid):
        await query.answer("Đây không phải ván của bạn!", show_alert=True)
        return
    key = (query.message.chat.id, uid)
    sess = BC_SESSIONS.get(key)
    if action == "x":
        if sess and sess["bets"]:
            refund = sum(sess["bets"].values())
            await game_db.add_balance(uid, refund)
        BC_SESSIONS.pop(key, None)
        await query.message.delete()
        return
    if sess is None:
        await query.answer("Ván này đã hết hạn, gõ /bc để chơi ván mới.", show_alert=True)
        return
    if action == "chip":
        bal, _ = await _ensure_playable(uid)
        sess["chip"] = bal if parts[2] == "all" else int(parts[2])
        await query.edit_message_text(
            _bc_text(uid, sess["bets"], sess["chip"], bal, sess.get("name", "")),
            reply_markup=_bc_kb(uid, sess["bets"], sess["chip"]),
        )
        return
    if action == "cu":
        PENDING_CUSTOM[key] = {"game": "bc"}
        await query.answer("Nhập mức cược mới vào khung chat.", show_alert=True)
        return
    if action == "s":
        symbol = parts[2]
        bal, _ = await _ensure_playable(uid)
        chip = sess["chip"]
        if chip <= 0:
            await query.answer("Chọn mức cược trước đã!", show_alert=True)
            return
        if not _is_owner(uid) and chip > bal:
            await query.answer(
                f"Không đủ số dư! Bạn còn {_fmt_bal(uid, bal)}.", show_alert=True
            )
            return
        await game_db.add_balance(uid, -chip)
        sess["bets"][symbol] = sess["bets"].get(symbol, 0) + chip
        bal -= chip
        await query.edit_message_text(
            _bc_text(uid, sess["bets"], sess["chip"], bal, sess.get("name", "")),
            reply_markup=_bc_kb(uid, sess["bets"], sess["chip"]),
        )
        return
    if action == "betamt":
        symbol = sess.get("pending_symbol")
        if not symbol:
            await query.answer("Chọn ô trước đã!", show_alert=True)
            return
        bal, _ = await _ensure_playable(uid)
        amount = bal if parts[2] == "all" else int(parts[2])
        if not await _bc_bet_and_roll(
            client, query.message.chat.id, uid, sess, symbol, amount,
            edit_message=query.message,
        ):
            await query.answer(
                f"Không đủ số dư! Bạn còn {_fmt_bal(uid, bal)}.", show_alert=True
            )
        return
    if action == "roll":
        if not sess["bets"]:
            await query.answer("Đặt cược vào ít nhất một ô trước đã!", show_alert=True)
            return
        await _bc_roll(client, query.message.chat.id, uid, sess, edit_message=query.message)
        return
# ---------------------------------------------------------------- nối từ
NT_TIMEOUT = 300  # 5 phút không chơi thì ván tự hết


def _canon_word(raw: str):
    """Chuẩn hóa từ người chơi về dạng có dấu trong list, None nếu không có."""
    w = " ".join(raw.strip().lower().split())
    if len(w.split()) != 2:
        return None
    if w in _WORDS:
        return w
    return _NORM_TO_CANON.get(_strip(w))


def _bot_pick(last_syllable: str, used: set):
    cands = _BY_FIRST.get(last_syllable) or _BY_FIRST_NORM.get(_strip(last_syllable), [])
    cands = [w for w in cands if w not in used]
    return random.choice(cands) if cands else None


@app.on_message(filters.command(["noitu"], COMMAND_HANDLER))
@new_task
async def noitu_cmd(client, message: Message):
    uid, name = get_sender(message)
    if uid is None:
        return
    args = message.text.split()[1:] if message.text else []
    key = (message.chat.id, uid)
    # /noitu dung: dừng ván đang chơi
    if args and args[0].lower() in ("dung", "stop"):
        sess = NT_SESSIONS.pop(key, None)
        if sess:
            bal = await game_db.get_balance(uid)
            await message.reply_text(
                bq(f"🔤 Dừng nối từ. Chuỗi đúng liên tiếp: <b>{sess['streak']}</b>. "
                f"Số dư: <b>{_fmt_bal(uid, bal)}</b>."),
                quote=True,
            )
        else:
            await message.reply_text(bq("Bạn không có ván nối từ nào đang chơi."), quote=True)
        return
    bal, _ = await _ensure_playable(uid)
    key = (message.chat.id, uid)
    start = random.choice(list(_WORDS))
    NT_SESSIONS[key] = {
        "current": start,
        "used": {start},
        "streak": 0,
        "ts": time.time(),
        "name": name,
    }
    await message.reply_text(
        "<blockquote expandable>🔤 <b>NỐI TỪ</b>\n"
        f"👤 Người chơi: <b>{name}</b>\n"
        f"💰 Số dư: <b>{_fmt_bal(uid, bal)}</b>\n"
        f"Bot ra từ: <b>{start}</b>"
        "</blockquote>",
        quote=True,
    )


async def _noitu_play(client, message: Message, uid: int, raw: str):
    key = (message.chat.id, uid)
    sess = NT_SESSIONS.get(key)
    if not sess:
        return False
    if time.time() - sess["ts"] > NT_TIMEOUT:
        NT_SESSIONS.pop(key, None)
        await message.reply_text(
            bq("🔤 Ván nối từ đã hết hạn (5 phút không chơi). Gõ /noitu để chơi lại."),
            quote=True,
        )
        return True
    sess["ts"] = time.time()
    word = _canon_word(raw)
    cur = sess["current"]
    last = cur.split()[1]
    if word is None:
        NT_SESSIONS.pop(key, None)
        await message.reply_text(
            "<blockquote expandable>🔤 <b>THUA!</b>\n"
            f"👤 Người chơi: <b>{sess.get('name', '')}</b>\n"
            f"Từ <b>{raw.strip()}</b> không có trong từ điển.\n"
            f"Chuỗi đúng liên tiếp: <b>{sess['streak']}</b>. Gõ /noitu để chơi lại."
            "</blockquote>",
            quote=True,
        )
        return True
    if word in sess["used"]:
        NT_SESSIONS.pop(key, None)
        await message.reply_text(
            "<blockquote expandable>🔤 <b>THUA!</b>\n"
            f"👤 Người chơi: <b>{sess.get('name', '')}</b>\n"
            f"Từ <b>{word}</b> đã dùng rồi.\n"
            f"Chuỗi đúng liên tiếp: <b>{sess['streak']}</b>. Gõ /noitu để chơi lại."
            "</blockquote>",
            quote=True,
        )
        return True
    if _strip(word.split()[0]) != _strip(last):
        NT_SESSIONS.pop(key, None)
        await message.reply_text(
            "<blockquote expandable>🔤 <b>THUA!</b>\n"
            f"👤 Người chơi: <b>{sess.get('name', '')}</b>\n"
            f"Từ phải bắt đầu bằng âm <b>{last}</b> (âm cuối của <b>{cur}</b>).\n"
            f"Chuỗi đúng liên tiếp: <b>{sess['streak']}</b>. Gõ /noitu để chơi lại."
            "</blockquote>",
            quote=True,
        )
        return True
    # Đúng: thưởng 5% số dư, bot nối tiếp.
    bal = await game_db.get_balance(uid)
    reward = max(10, int(bal * 0.05)) if not _is_owner(uid) else 0
    new = await game_db.add_balance(uid, reward) if reward else bal
    sess["used"].add(word)
    sess["streak"] += 1
    nxt = _bot_pick(word.split()[1], sess["used"])
    if nxt is None:
        NT_SESSIONS.pop(key, None)
        reward_txt = f"Thưởng: +{_fmt(reward)}  •  " if not _is_owner(uid) else ""
        await message.reply_text(
            "<blockquote expandable>🔤 <b>BẠN THẮNG VÁN NÀY!</b>\n"
            f"👤 Người chơi: <b>{sess.get('name', '')}</b>\n"
            f"Từ <b>{word}</b> đúng, bot không còn từ nào để nối tiếp.\n"
            f"{reward_txt}Số dư mới: <b>{_fmt_bal(uid, new)}</b>\n"
            f"Chuỗi đúng liên tiếp: <b>{sess['streak']}</b>. Gõ /noitu để chơi lại."
            "</blockquote>",
            quote=True,
        )
        return True
    sess["current"] = nxt
    sess["used"].add(nxt)
    reward_txt = f"+{_fmt(reward)} (5% số dư)  •  " if not _is_owner(uid) else ""
    await message.reply_text(
        "<blockquote expandable>🔤 <b>ĐÚNG!</b> "
        f"{reward_txt}Số dư: <b>{_fmt_bal(uid, new)}</b>\n"
        f"Bot nối: <b>{nxt}</b> — tới lượt bạn."
        "</blockquote>",
        quote=True,
    )
    return True


# ---------------------------------------------------------------- nổ hũ
# Quay bằng dice 🎰 thật của Telegram: value 1-64, value-1 viết cơ số 4
# cho 3 guồng, thứ tự biểu tượng mỗi guồng: BAR, 🍇, 🍋, 7️⃣.
# 64 = 7️⃣7️⃣7️⃣ NỔ HŨ x1000. 2 con giống nhau hoàn cược (x1).
NOHU_REEL = ["BAR", "🍇", "🍋", "7️⃣"]
NOHU_MULT = {"🍋": 5, "🍇": 10, "BAR": 25, "7️⃣": 1000}
NOHU_AMOUNTS = [5000, 50000, 500000]
_NOHU_SPINNING = set()


def _nohu_from_value(value: int):
    """Map dice 🎰 value 1-64 ra (3 biểu tượng, hệ số, nhãn)."""
    v = max(1, min(64, int(value))) - 1
    reels = [NOHU_REEL[v % 4], NOHU_REEL[(v // 4) % 4], NOHU_REEL[(v // 16) % 4]]
    if reels[0] == reels[1] == reels[2]:
        mult = NOHU_MULT[reels[0]]
        label = "💥 NỔ HŨ!!! 💥" if reels[0] == "7️⃣" else "🎉 THẮNG!"
        return reels, mult, label
    if len(set(reels)) == 2:
        return reels, 1, "😐 Hoàn cược"
    return reels, 0, "💸 Không trúng"



from PIL import Image, ImageDraw, ImageFilter

S = 2  # supersample ảnh casino
W, H = 1600, 1000


def _nohu_font(size):
    """Font serif đậm cho ảnh casino: DejaVu của matplotlib (có sẵn trên Render)."""
    from PIL import ImageFont
    candidates = []
    try:
        import matplotlib
        candidates.append(
            pathlib.Path(matplotlib.__file__).parent
            / "mpl-data" / "fonts" / "ttf" / "DejaVuSerif-Bold.ttf"
        )
    except Exception:
        pass
    candidates += [
        pathlib.Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"),
        pathlib.Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        pathlib.Path("/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf"),
    ]
    for c in candidates:
        if c.exists():
            return ImageFont.truetype(str(c), int(size * S))
    return ImageFont.load_default()


def _lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))

def _vgrad(size, top, mid, bot):
    w, h = size
    img = Image.new("RGB", (1, h))
    px = img.load()
    for y in range(h):
        t = y / max(1, h - 1)
        px[0, y] = _lerp(top, mid, t * 2) if t < 0.5 else _lerp(mid, bot, (t - 0.5) * 2)
    return img.resize((w, h))

def _rounded_mask(size, radius):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius=radius, fill=255)
    return m

def _paste_rounded(base, layer, xy, radius):
    base.paste(layer, xy, _rounded_mask(layer.size, radius))

def _gold_text(base, xy, text, fnt, anchor="mm", stroke=0):
    # gradient-filled text via mask
    d = ImageDraw.Draw(base)
    bbox = d.textbbox((0, 0), text, font=fnt, stroke_width=stroke)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    mask = Image.new("L", (tw + stroke * 2 + 8, th + stroke * 2 + 8), 0)
    md = ImageDraw.Draw(mask)
    md.text((-bbox[0] + stroke + 4, -bbox[1] + stroke + 4), text, font=fnt,
            fill=255, stroke_width=stroke, stroke_fill=255)
    grad = _vgrad(mask.size, (255, 246, 190), (255, 196, 64), (184, 110, 8))
    # anchor position
    x, y = xy
    if anchor == "mm":
        x -= mask.size[0] // 2; y -= mask.size[1] // 2
    base.paste(grad, (int(x), int(y)), mask)
    return (int(x), int(y), mask.size)

_BULB_GLOW = {}


def _bulb(base, cx, cy, r, lit=True):
    _ox, _oy = cx, cy
    _pad = int(r * 4.2)
    layer = Image.new("RGBA", (_pad * 2, _pad * 2), (0, 0, 0, 0))
    cx, cy = _pad, _pad
    key = (r, lit)
    if key not in _BULB_GLOW:
        glow = Image.new("RGBA", (r * 8, r * 8), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        for i in range(12, 0, -1):
            rr = r * i / 3.2
            a = int(10 + (12 - i) * 7) if lit else int(4 + (12 - i) * 2)
            gd.ellipse([r*4-rr, r*4-rr, r*4+rr, r*4+rr], fill=(255, 190, 70, a))
        _BULB_GLOW[key] = glow
    layer.alpha_composite(_BULB_GLOW[key], (int(cx - r * 4), int(cy - r * 4)))
    d = ImageDraw.Draw(layer, "RGBA")
    core = (255, 236, 170) if lit else (214, 150, 70)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=core + (255,),
              outline=(146, 90, 10, 255), width=max(2, r // 6))
    d.ellipse([cx - r * 0.45, cy - r * 0.55, cx + r * 0.05, cy - r * 0.1],
              fill=(255, 255, 245, 235))
    base.alpha_composite(layer, (int(_ox - _pad), int(_oy - _pad)))

def _chip(base, cx, cy, r, color):
    _ox, _oy = cx, cy
    _pad = int(r * 1.45)
    layer = Image.new("RGBA", (_pad * 2, _pad * 2), (0, 0, 0, 0))
    cx, cy = _pad, _pad
    d = ImageDraw.Draw(layer, "RGBA")
    d.ellipse([cx - r, cy - r + r // 5, cx + r, cy + r + r // 5], fill=(0, 0, 0, 120))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color + (255,),
              outline=(255, 240, 210, 255), width=int(3 * S))
    # edge notches
    for k in range(8):
        a = k * math.pi / 4 + 0.39
        x1, y1 = cx + math.cos(a) * r * 0.80, cy + math.sin(a) * r * 0.80
        x2, y2 = cx + math.cos(a) * r * 0.99, cy + math.sin(a) * r * 0.99
        d.line([x1, y1, x2, y2], fill=(255, 246, 225, 255), width=int(r * 0.20))
    d.ellipse([cx - r * 0.62, cy - r * 0.62, cx + r * 0.62, cy + r * 0.62],
              outline=(255, 226, 150, 255), width=int(3 * S))
    d.ellipse([cx - r * 0.62, cy - r * 0.62, cx + r * 0.62, cy + r * 0.62],
              fill=tuple(min(255, c + 28) for c in color) + (255,))
    d.ellipse([cx - r * 0.62, cy - r * 0.62, cx + r * 0.62, cy + r * 0.62],
              outline=(255, 226, 150, 255), width=int(3 * S))
    # star center
    pts = []
    for k in range(10):
        a = -math.pi / 2 + k * math.pi / 5
        rr = r * 0.40 if k % 2 == 0 else r * 0.17
        pts.append((cx + math.cos(a) * rr, cy + math.sin(a) * rr))
    d.polygon(pts, fill=(255, 232, 160, 255))
    base.alpha_composite(layer, (int(_ox - _pad), int(_oy - _pad)))

def _coin(base, cx, cy, r):
    _ox, _oy = cx, cy
    _pad = int(r * 1.45)
    layer = Image.new("RGBA", (_pad * 2, _pad * 2), (0, 0, 0, 0))
    cx, cy = _pad, _pad
    d = ImageDraw.Draw(layer, "RGBA")
    d.ellipse([cx - r, cy - r + r // 6, cx + r, cy + r + r // 6], fill=(0, 0, 0, 110))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(250, 196, 52, 255),
              outline=(160, 100, 6, 255), width=int(3 * S))
    d.ellipse([cx - r * 0.78, cy - r * 0.78, cx + r * 0.78, cy + r * 0.78],
              outline=(255, 240, 180, 255), width=int(3 * S))
    d.text((cx, cy), "$", font=_nohu_font( r * 0.95 / S), fill=(168, 104, 4, 255), anchor="mm")
    base.alpha_composite(layer, (int(_ox - _pad), int(_oy - _pad)))

def _casino_symbol(base, sym, cx, cy, box):
    d = ImageDraw.Draw(base, "RGBA")
    r = box / 2
    if sym == "BAR":
        w, h = r * 1.55, r * 0.78
        # plaque shadow + body
        d.rounded_rectangle([cx - w + 6*S, cy - h + 9*S, cx + w + 6*S, cy + h + 9*S],
                            radius=int(20*S), fill=(0, 0, 0, 130))
        plaque = _vgrad((int(w*2), int(h*2)), (52, 52, 66), (16, 16, 24), (4, 4, 10))
        _paste_rounded(base, plaque, (int(cx - w), int(cy - h)), int(20*S))
        d = ImageDraw.Draw(base, "RGBA")
        d.rounded_rectangle([cx - w, cy - h, cx + w, cy + h], radius=int(20*S),
                            outline=(255, 205, 80, 255), width=int(6*S))
        d.rounded_rectangle([cx - w + 10*S, cy - h + 10*S, cx + w - 10*S, cy + h - 10*S],
                            radius=int(14*S), outline=(255, 205, 80, 130), width=int(2*S))
        _gold_text(base, (cx, cy + 2*S), "BAR", _nohu_font( box * 0.52 / S))
    elif sym == "7️⃣":
        f = _nohu_font( box * 1.55 / S)
        d.text((cx + 7*S, cy + 10*S), "7", font=f, fill=(90, 6, 14, 200), anchor="mm")
        d.text((cx, cy), "7", font=f, fill=(204, 16, 32, 255), anchor="mm",
               stroke_width=int(5*S), stroke_fill=(255, 205, 80, 255))
    elif sym == "🍋":
        layer = Image.new("RGBA", (int(box*2.6), int(box*2.6)), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer, "RGBA")
        c = box * 1.3
        # body with gradient
        body = _vgrad((int(r*2.15), int(r*1.62)), (255, 240, 130), (252, 208, 40), (224, 158, 6))
        m = Image.new("L", body.size, 0)
        ImageDraw.Draw(m).ellipse([0, 0, body.size[0]-1, body.size[1]-1], fill=255)
        layer.paste(body, (int(c - r*1.075), int(c - r*0.81)), m)
        ld.ellipse([c - r*1.075, c - r*0.81, c + r*1.075, c + r*0.81],
                   outline=(176, 118, 4, 255), width=int(5*S))
        # tips
        for sx in (-1, 1):
            ld.ellipse([c + sx*r*1.02 - 16*S, c - 15*S, c + sx*r*1.02 + 16*S, c + 15*S],
                       fill=(246, 196, 32, 255), outline=(176, 118, 4, 255), width=int(4*S))
        # pores
        rng = random.Random(3)
        for _ in range(46):
            a = rng.uniform(0, 6.28); rr = rng.uniform(0.15, 0.92)
            x, y = c + math.cos(a) * r * 1.0 * rr, c + math.sin(a) * r * 0.74 * rr
            ld.ellipse([x-3*S, y-3*S, x+3*S, y+3*S], fill=(214, 160, 10, 130))
        # highlight
        hl = Image.new("RGBA", layer.size, (0,0,0,0))
        ImageDraw.Draw(hl).ellipse([c - r*0.78, c - r*0.66, c + r*0.05, c - r*0.08],
                                   fill=(255, 252, 205, 165))
        layer.alpha_composite(hl.filter(ImageFilter.GaussianBlur(9*S)))
        # leaf
        leaf = Image.new("RGBA", (int(r*1.05), int(r*0.62)), (0,0,0,0))
        lfd = ImageDraw.Draw(leaf, "RGBA")
        lfd.polygon([(4*S, r*0.50), (r*0.36, 4*S), (r*1.0, 5*S), (r*0.52, r*0.56)],
                    fill=(34, 148, 62, 255))
        lfd.line([8*S, r*0.48, r*0.98, 8*S], fill=(18, 96, 38, 255), width=int(4*S))
        layer.alpha_composite(leaf, (int(c - r*0.05), int(c - r*1.18)))
        layer = layer.rotate(22, resample=Image.BICUBIC, center=(c, c))
        base.alpha_composite(layer, (int(cx - c), int(cy - c)))
    else:  # grapes
        # stem + leaf
        d.line([cx, cy - r*0.92, cx + 20*S, cy - r*1.30], fill=(101, 67, 33, 255), width=int(11*S))
        leaf = Image.new("RGBA", (int(r*1.15), int(r*0.68)), (0,0,0,0))
        lfd = ImageDraw.Draw(leaf, "RGBA")
        lfd.polygon([(6*S, r*0.56), (r*0.38, 4*S), (r*1.1, 6*S), (r*0.6, r*0.62)],
                    fill=(34, 148, 62, 255))
        lfd.line([10*S, r*0.54, r*1.08, 9*S], fill=(18, 96, 38, 255), width=int(4*S))
        base.alpha_composite(leaf, (int(cx - r*0.12), int(cy - r*1.48)))
        d = ImageDraw.Draw(base, "RGBA")
        rows = [(-0.66, 3), (-0.24, 4), (0.20, 4), (0.62, 3), (1.00, 2), (1.32, 1)]
        cr = r * 0.335
        for oy, n in rows:
            for i in range(n):
                ox = (i - (n - 1) / 2) * cr * 1.78
                x, y = cx + ox, cy + oy * r
                berry = _vgrad((int(cr*2), int(cr*2)), (196, 130, 246), (124, 58, 190), (66, 24, 116))
                m = Image.new("L", berry.size, 0)
                ImageDraw.Draw(m).ellipse([0, 0, berry.size[0]-1, berry.size[1]-1], fill=255)
                base.paste(berry, (int(x - cr), int(y - cr)), m)
                d = ImageDraw.Draw(base, "RGBA")
                d.ellipse([x - cr, y - cr, x + cr, y + cr],
                          outline=(58, 20, 104, 255), width=int(3*S))
                d.ellipse([x - cr*0.52, y - cr*0.58, x - cr*0.10, y - cr*0.16],
                          fill=(238, 220, 255, 225))

def _sparkle(base, cx, cy, r, color=(255, 226, 130)):
    _ox, _oy = cx, cy
    _pad = int(r * 1.2)
    layer = Image.new("RGBA", (_pad * 2, _pad * 2), (0, 0, 0, 0))
    cx, cy = _pad, _pad
    d = ImageDraw.Draw(layer, "RGBA")
    d.polygon([(cx, cy - r), (cx + r*0.20, cy - r*0.20), (cx + r, cy),
               (cx + r*0.20, cy + r*0.20), (cx, cy + r), (cx - r*0.20, cy + r*0.20),
               (cx - r, cy), (cx - r*0.20, cy - r*0.20)], fill=color + (255,))
    base.alpha_composite(layer, (int(_ox - _pad), int(_oy - _pad)))


def _nohu_base(jackpot):
    w, h = W * S, H * S
    # background: deep casino red-black radial
    bg = Image.new("RGB", (w, h), (16, 3, 6))
    px = bg.load()
    cx0, cy0 = w / 2, h * 0.42
    maxd = math.hypot(cx0, cy0)
    small = Image.new("RGB", (400, 250))
    sp = small.load()
    for yy in range(250):
        for xx in range(400):
            dd = math.hypot(xx - 200, (yy - 105) * 1.25) / 250
            t = min(1.0, dd)
            sp[xx, yy] = _lerp((122, 14, 24), (10, 2, 5), t ** 0.8)
    bg = small.resize((w, h), Image.BICUBIC).convert("RGBA")
    d = ImageDraw.Draw(bg, "RGBA")
    # sunburst rays
    rays = Image.new("RGBA", (w // 4, h // 4), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rays)
    for k in range(36):
        a1 = k * math.pi / 18
        a2 = a1 + math.pi / 36
        R = w
        rd.polygon([(cx0/4, cy0/4), ((cx0 + math.cos(a1)*R)/4, (cy0 + math.sin(a1)*R)/4),
                    ((cx0 + math.cos(a2)*R)/4, (cy0 + math.sin(a2)*R)/4)],
                   fill=(255, 190, 80, 16 if jackpot else 10))
    bg.alpha_composite(rays.resize((w, h), Image.BICUBIC))
    d = ImageDraw.Draw(bg, "RGBA")
    # diamond pattern faint (tile nhỏ, ghép lặp)
    tile = Image.new("RGBA", (220*S, 220*S), (0, 0, 0, 0))
    td = ImageDraw.Draw(tile)
    for tx, ty in [(0, 0), (110*S, 0), (220*S, 0), (55*S, 110*S), (165*S, 110*S),
                   (0, 220*S), (110*S, 220*S), (220*S, 220*S)]:
        td.polygon([(tx, ty-16*S), (tx+16*S, ty), (tx, ty+16*S), (tx-16*S, ty)],
                   outline=(255, 200, 90, 26), width=int(2*S))
    for ty0 in range(0, h, 220*S):
        for tx0 in range(0, w, 220*S):
            bg.alpha_composite(tile, (tx0, ty0))
    # outer gold frames
    for inset, col, wd in [(26, (255, 205, 80), 7), (46, (150, 96, 14), 3), (58, (255, 220, 120), 2)]:
        d.rounded_rectangle([inset*S, inset*S, w - inset*S, h - inset*S],
                            radius=int(38*S), outline=col + (255,), width=int(wd*S))
    # corner ornaments
    for ccx, ccy in [(86, 86), (W-86, 86), (86, H-86), (W-86, H-86)]:
        _sparkle(bg, ccx*S, ccy*S, 30*S)
        d = ImageDraw.Draw(bg, "RGBA")
        d.ellipse([ccx*S-7*S, ccy*S-7*S, ccx*S+7*S, ccy*S+7*S], fill=(160, 16, 28, 255))
    # marquee bulbs around inner frame
    pts = []
    x1, y1, x2, y2 = 96, 96, W - 96, H - 96
    step = 92
    x = x1
    while x <= x2:
        pts.append((x, y1)); pts.append((x, y2)); x += step
    y = y1 + step
    while y < y2:
        pts.append((x1, y)); pts.append((x2, y)); y += step
    for i, (bx, by) in enumerate(pts):
        _bulb(bg, bx*S, by*S, 13*S, lit=(jackpot or i % 2 == 0))
    d = ImageDraw.Draw(bg, "RGBA")
    # title plaque
    pw, ph, pcy = 760, 196, 238
    px0, py0 = (W - pw)//2, pcy - ph//2
    d.rounded_rectangle([(px0+8)*S, (py0+14)*S, (px0+pw+8)*S, (py0+ph+14)*S],
                        radius=int(52*S), fill=(0, 0, 0, 150))
    plaque = _vgrad((pw*S, ph*S), (92, 8, 18), (52, 4, 12), (26, 2, 7))
    _paste_rounded(bg, plaque, (px0*S, py0*S), int(52*S))
    d = ImageDraw.Draw(bg, "RGBA")
    d.rounded_rectangle([px0*S, py0*S, (px0+pw)*S, (py0+ph)*S], radius=int(52*S),
                        outline=(255, 205, 80, 255), width=int(7*S))
    d.rounded_rectangle([(px0+16)*S, (py0+16)*S, (px0+pw-16)*S, (py0+ph-16)*S],
                        radius=int(40*S), outline=(255, 220, 130, 150), width=int(2*S))
    # title shadow + gold letters
    tf = _nohu_font( 132)
    _gold_text(bg, (W//2*S, pcy*S), "NỔ HŨ", tf, stroke=int(2*S))
    d = ImageDraw.Draw(bg, "RGBA")
    for sx in (px0 + 78, px0 + pw - 78):
        _sparkle(bg, sx*S, pcy*S, 34*S)
    d = ImageDraw.Draw(bg, "RGBA")
    # slot cabinet
    cw, ch, ctop = 1180, 430, 392
    cx1 = (W - cw)//2
    d.rounded_rectangle([(cx1+10)*S, (ctop+16)*S, (cx1+cw+10)*S, (ctop+ch+16)*S],
                        radius=int(46*S), fill=(0, 0, 0, 165))
    cab = _vgrad((cw*S, ch*S), (66, 66, 80), (26, 26, 36), (10, 10, 16))
    _paste_rounded(bg, cab, (cx1*S, ctop*S), int(46*S))
    d = ImageDraw.Draw(bg, "RGBA")
    d.rounded_rectangle([cx1*S, ctop*S, (cx1+cw)*S, (ctop+ch)*S], radius=int(46*S),
                        outline=(255, 205, 80, 255), width=int(7*S))
    # reel windows
    rw, rh, gap = 348, 344, 26
    rx0 = (W - (rw*3 + gap*2))//2
    ry = ctop + (ch - rh)//2
    for i in range(3):
            x = rx0 + i * (rw + gap)
            # gold bezel
            d.rounded_rectangle([(x-7)*S, (ry-7)*S, (x+rw+7)*S, (ry+rh+7)*S],
                                radius=int(34*S), fill=(196, 138, 30, 255))
            # cylindrical reel shading: bright center, dark top/bottom
            col_img = Image.new("RGB", (1, rh*S))
            cp = col_img.load()
            for yy in range(rh*S):
                t = yy / (rh*S)
                shade = math.sin(t * math.pi) ** 0.65
                cp[0, yy] = _lerp((168, 156, 138), (255, 252, 242), shade)
            reel = col_img.resize((rw*S, rh*S))
            _paste_rounded(bg, reel, (x*S, ry*S), int(28*S))
            d = ImageDraw.Draw(bg, "RGBA")
    rw, rh, gap = 348, 344, 26
    rx0 = (W - (rw*3 + gap*2))//2
    ry = 392 + (430 - rh)//2
    # payline markers
    for mx in (rx0 - 46, rx0 + rw*3 + gap*2 + 46):
        d.polygon([(mx*S, (ry+rh//2)*S), ((mx + (26 if mx < W//2 else -26))*S, (ry+rh//2-20)*S),
                   ((mx + (26 if mx < W//2 else -26))*S, (ry+rh//2+20)*S)],
                  fill=(230, 30, 44, 255), outline=(255, 205, 80, 255))
    # chips + coins bottom corners
    _chip(bg, 238*S, 884*S, 62*S, (196, 24, 40))
    _chip(bg, 352*S, 902*S, 50*S, (22, 128, 66))
    _chip(bg, (W-238)*S, 884*S, 62*S, (26, 26, 34))
    _chip(bg, (W-352)*S, 902*S, 50*S, (196, 24, 40))
    for (ccx, ccy, rr) in [(470, 902, 40), (540, 922, 32), (W-470, 902, 40), (W-540, 922, 32),
                           (W//2 - 52, 912, 36), (W//2 + 52, 912, 36), (W//2, 888, 42)]:
        _coin(bg, ccx*S, ccy*S, rr*S)
    if jackpot:
        for sx, sy, rr in [(210, 420, 44), (1390, 420, 44), (800, 356, 38),
                           (300, 760, 34), (1300, 760, 34)]:
            _sparkle(bg, sx*S, sy*S, rr*S)
    return bg



_NOHU_BASE_CACHE = {}


def _nohu_image(reels):
    """Ảnh kết quả phong cách casino: nền đỏ/đen, khung vàng đèn marquee,
    máy slot 3 ô guồng kính, chip/xu trang trí.
    Trong ảnh CHỈ có tên game + 3 biểu tượng kết quả."""
    import io
    from PIL import Image, ImageDraw
    jackpot = reels == ["7️⃣", "7️⃣", "7️⃣"]
    if jackpot not in _NOHU_BASE_CACHE:
        _NOHU_BASE_CACHE[jackpot] = _nohu_base(jackpot)
    bg = _NOHU_BASE_CACHE[jackpot].copy()
    rw, rh, gap = 348, 344, 26
    rx0 = (W - (rw*3 + gap*2))//2
    ry = 392 + (430 - rh)//2
    for i, sym in enumerate(reels):
        x = rx0 + i * (rw + gap)
        _casino_symbol(bg, sym, (x + rw//2)*S, (ry + rh//2)*S, int(198*S))
        d = ImageDraw.Draw(bg, "RGBA")
        # glass gloss diagonal
        gloss = Image.new("RGBA", (rw*S, rh*S), (0, 0, 0, 0))
        gd = ImageDraw.Draw(gloss)
        gd.polygon([(0, rh*S*0.52), (rw*S*0.62, 0), (rw*S, 0), (rw*S*0.30, rh*S)],
                   fill=(255, 255, 255, 34))
        gd.polygon([(0, rh*S*0.78), (rw*S*0.40, 0), (rw*S*0.58, 0), (rw*S*0.12, rh*S)],
                   fill=(255, 255, 255, 26))
        region = bg.crop((x*S, ry*S, (x+rw)*S, (ry+rh)*S))
        region.alpha_composite(gloss)
        bg.paste(region, (x*S, ry*S), _rounded_mask((rw*S, rh*S), int(28*S)))
        d = ImageDraw.Draw(bg, "RGBA")
        d.rounded_rectangle([x*S, ry*S, (x+rw)*S, (ry+rh)*S], radius=int(28*S),
                            outline=(120, 84, 16, 255), width=int(3*S))
    buf = io.BytesIO()
    buf.name = "nohu.png"
    bg.convert("RGB").resize((W, H), Image.LANCZOS).save(buf, "PNG")
    buf.seek(0)
    return buf


def _nohu_kb(uid: int):
    row = [
        InlineKeyboardButton(f"🎰 {_fmt(a)}", callback_data=f"nohu:spin:{a}:{uid}")
        for a in NOHU_AMOUNTS
    ]
    row.append(InlineKeyboardButton("🎰 ALL", callback_data=f"nohu:spin:all:{uid}"))
    return InlineKeyboardMarkup([
        row,
        [InlineKeyboardButton("❌ Thoát", callback_data=f"nohu:x:{uid}")],
    ])


def _nohu_menu_text(uid: int, balance: int, name: str = "") -> str:
    return (
        "<blockquote expandable>🎰 <b>NỔ HŨ</b>\n"
        f"💰 Số dư: <b>{_fmt_bal(uid, balance)}</b>\n"
        "<code>/nohu số_tiền</code> · <code>/nohu all</code>"
        "</blockquote>"
    )


async def _play_nohu(client, chat_id, uid: int, name: str, amount_txt: str,
                     send_error, reply_to=None):
    """Một ván nổ hũ: gửi dice 🎰 quay thật, chờ xong hiện kết quả."""
    if uid in _NOHU_SPINNING:
        await send_error(bq("🎰 Đang quay, chờ kết quả đã!"), None)
        return
    bal, _ = await _ensure_playable(uid)
    if amount_txt.strip().lower() in ("all", "tatca", "tất cả", "het", "hết") and bal <= 0:
        await send_error(
            bq("💸 Số dư của bạn đang là <b>0</b>, không có gì để cược all."),
            None,
        )
        return
    amount = _parse_amount(amount_txt, bal)
    if amount is None:
        # Thiếu/sai tiền cược: hỏi đúng tiền cược.
        await send_error(
            bq(_nohu_menu_text(uid, bal, name)), _nohu_kb(uid),
        )
        return
    if amount < MIN_BET and amount != bal:
        await send_error(bq(f"Cược tối thiểu là <b>{_fmt(MIN_BET)}</b>."), None)
        return
    if not _is_owner(uid) and amount > bal:
        await send_error(
            bq(
                f"Không đủ số dư! Bạn có {_fmt_bal(uid, bal)}, "
                f"cược tối đa {_fmt_bal(uid, bal)}."
            ),
            None,
        )
        return
    _NOHU_SPINNING.add(uid)
    try:
        dice_msg = await client.send_dice(
            chat_id, emoji="🎰", reply_to_message_id=reply_to
        )
        value = dice_msg.dice.value if dice_msg.dice else 1
        await asyncio.sleep(3)  # chờ animation quay xong
        reels, mult, label = _nohu_from_value(value)
        payout = amount * mult
        net = payout - amount
        new = await game_db.add_balance(uid, net)
        if mult > 1:
            delta_txt = f"+{_fmt(net)}"
        elif mult == 1:
            delta_txt = "±0"
        else:
            delta_txt = f"-{_fmt(amount)}"
        # Ảnh chỉ có tên game + kết quả; tiền/thông tin người chơi ở caption.
        caption = (
            "<blockquote expandable>"
            f"{label}\n"
            f"🎟 Cược: <b>{_fmt(amount)}</b> · Hệ số: <b>x{mult}</b>\n"
            f"💵 Nhận: <b>{_fmt(payout)}</b> (<b>{delta_txt}</b>)\n"
            f"💰 Số dư: <b>{_fmt_bal(uid, new)}</b>"
            "</blockquote>"
        )
        await client.send_photo(
            chat_id,
            _nohu_image(reels),
            caption=caption,
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton(
                        f"🔄 Quay tiếp {_fmt(amount)}",
                        callback_data=f"nohu:spin:{amount}:{uid}",
                    ),
                    InlineKeyboardButton("❌ Thoát", callback_data=f"nohu:x:{uid}"),
                ],
            ]),
            reply_to_message_id=dice_msg.id,
        )
    finally:
        _NOHU_SPINNING.discard(uid)


@app.on_message(filters.command(["nohu"], COMMAND_HANDLER))
@new_task
async def nohu_cmd(client, message: Message):
    uid, name = get_sender(message)
    if uid is None:
        return
    args = message.text.split()[1:] if message.text else []
    if not args:
        bal, _ = await _ensure_playable(uid)
        await message.reply_text(
            bq(_nohu_menu_text(uid, bal, name)), reply_markup=_nohu_kb(uid), quote=True
        )
        return

    async def send_error(text, reply_markup):
        await message.reply_text(text, reply_markup=reply_markup, quote=True)

    await _play_nohu(
        client, message.chat.id, uid, name, args[0], send_error,
        reply_to=message.id,
    )


@app.on_callback_query(filters.regex(r"^nohu:"))
@new_task
async def nohu_callback(client, query: CallbackQuery):
    parts = query.data.split(":")
    action = parts[1]
    uid = int(parts[-1])
    if not _owner_ok(query, uid):
        await query.answer("Đây không phải hũ của bạn!", show_alert=True)
        return
    if action == "x":
        await query.message.delete()
        return
    if action == "spin":
        await query.answer("🎰 Đang quay...")
        pname = await _resolve_name(client, uid)

        async def send_error(text, reply_markup):
            await client.send_message(
                query.message.chat.id, text, reply_markup=reply_markup
            )

        await _play_nohu(
            client, query.message.chat.id, uid, pname, parts[2], send_error
        )
        return

# ---------------------------------------------------------------- menu / bxh / add / sodu
def _menu_kb(uid: int):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🎲 Tài xỉu", callback_data=f"mg:tx:{uid}"),
            InlineKeyboardButton("🦀 Bầu cua", callback_data=f"mg:bc:{uid}"),
        ],
        [
            InlineKeyboardButton("🔤 Nối từ", callback_data=f"mg:noitu:{uid}"),
            InlineKeyboardButton("🎰 Nổ hũ", callback_data=f"mg:nohu:{uid}"),
        ],
        [
            InlineKeyboardButton("💰 Số dư", callback_data=f"mg:sodu:{uid}"),
            InlineKeyboardButton("🏆 Bảng xếp hạng", callback_data=f"mg:bxh:{uid}"),
        ],
    ])


def _menu_text(uid: int, balance: int, name: str = "") -> str:
    who = f"👤 Người chơi: <b>{name}</b>\n" if name else ""
    return (
        "<blockquote expandable>🎮 <b>MENU TRÒ CHƠI</b>\n"
        f"{who}"
        f"💰 Số dư: <b>{_fmt_bal(uid, balance)}</b>"
        "</blockquote>"
    )


@app.on_message(filters.command(["trochoi", "game", "minigame"], COMMAND_HANDLER))
@new_task
async def menu_cmd(client, message: Message):
    uid, name = get_sender(message)
    if uid is None:
        return
    bal, _ = await _ensure_playable(uid)
    await message.reply_text(bq(_menu_text(uid, bal, name)), reply_markup=_menu_kb(uid), quote=True)


@app.on_callback_query(filters.regex(r"^mg:"))
@new_task
async def menu_callback(client, query: CallbackQuery):
    parts = query.data.split(":")
    action = parts[1]
    uid = int(parts[-1])
    if not _owner_ok(query, uid):
        await query.answer("Đây không phải menu của bạn!", show_alert=True)
        return
    bal, _ = await _ensure_playable(uid)
    pname = await _resolve_name(client, uid)
    if action == "tx":
        await query.edit_message_text(_tx_help_text(uid, bal, pname), reply_markup=_tx_kb(uid, "choice"))
    elif action == "bc":
        key = (query.message.chat.id, uid)
        BC_SESSIONS[key] = {"bets": {}, "chip": BC_CHIPS[0], "msg_id": query.message.id, "start_bal": bal, "name": pname}
        await query.edit_message_text(
            _bc_text(uid, {}, BC_CHIPS[0], bal, pname),
            reply_markup=_bc_kb(uid, {}, BC_CHIPS[0]),
        )
    elif action == "noitu":
        start = random.choice(list(_WORDS))
        key = (query.message.chat.id, uid)
        NT_SESSIONS[key] = {"current": start, "used": {start}, "streak": 0, "ts": time.time(), "name": pname}
        await query.edit_message_text(
            "<blockquote expandable>🔤 <b>NỐI TỪ</b>\n"
            f"👤 Người chơi: <b>{pname}</b>\n"
            f"💰 Số dư: <b>{_fmt_bal(uid, bal)}</b>\n"
            f"Bot ra từ: <b>{start}</b></blockquote>"
        )
    elif action == "nohu":
        await query.edit_message_text(_nohu_menu_text(uid, bal, pname), reply_markup=_nohu_kb(uid))
    elif action == "sodu":
        rank = await game_db.get_rank(uid)
        await query.edit_message_text(
            "<blockquote expandable>💰 <b>SỐ DƯ</b>\n"
            f"👤 Người chơi: <b>{pname}</b>\n"
            f"Số dư: <b>{_fmt_bal(uid, bal)}</b>\n"
            f"Hạng: <b>#{rank}</b> toàn bot</blockquote>",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ Menu", callback_data=f"mg:back:{uid}")]
            ]),
        )
    elif action == "bxh":
        await query.edit_message_text(
            await _bxh_text(client, uid),
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ Menu", callback_data=f"mg:back:{uid}")]
            ]),
        )
    elif action == "back":
        await query.edit_message_text(_menu_text(uid, bal, pname), reply_markup=_menu_kb(uid))


_NAME_CACHE = {}


async def _resolve_name(client, user_id: int) -> str:
    if user_id in _NAME_CACHE:
        return _NAME_CACHE[user_id]
    name = None
    try:
        u = await client.get_users(user_id)
        name = u.first_name or u.username or str(user_id)
    except Exception:
        try:
            c = await client.get_chat(user_id)
            name = c.title or str(user_id)
        except Exception:
            name = str(user_id)
    _NAME_CACHE[user_id] = name
    return name


async def _bxh_text(client, uid: int) -> str:
    top = await game_db.top_balances(10)
    lines = ["<blockquote expandable>🏆 <b>BẢNG XẾP HẠNG SỐ TIỀN</b>"]
    if not top:
        lines.append("Chưa có ai chơi.")
    for i, row in enumerate(top, 1):
        name = await _resolve_name(client, row["user_id"])
        medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, f"{i}.")
        mark = " 👈 bạn" if row["user_id"] == uid else ""
        lines.append(f"{medal} {name} — <b>{_fmt_bal(row['user_id'], row['balance'])}</b>{mark}")
    rank = await game_db.get_rank(uid)
    bal = await game_db.get_balance(uid)
    if rank and rank > 10:
        lines.append(f"—\nHạng của bạn: <b>#{rank}</b> — {_fmt_bal(uid, bal)}")
    lines.append("</blockquote>")
    return "\n".join(lines)


@app.on_message(filters.command(["bxh", "bangxephang"], COMMAND_HANDLER))
@new_task
async def bxh_cmd(client, message: Message):
    uid, name = get_sender(message)
    if uid is None:
        return
    await message.reply_text(bq(await _bxh_text(client, uid)), quote=True)


@app.on_message(filters.command(["sodu", "balance"], COMMAND_HANDLER))
@new_task
async def sodu_cmd(client, message: Message):
    uid, name = get_sender(message)
    if uid is None:
        return
    bal, refilled = await _ensure_playable(uid)
    rank = await game_db.get_rank(uid)
    extra = "\n💸 Hết tiền nên bot cấp lại 500.000." if refilled else ""
    await message.reply_text(
        f"<blockquote expandable>💰 <b>SỐ DƯ</b>\n"
        f"👤 Người chơi: <b>{name}</b>\n"
        f"Số dư: <b>{_fmt_bal(uid, bal)}</b>\n"
        f"Hạng: <b>#{rank}</b> toàn bot{extra}</blockquote>",
        quote=True,
    )


@app.on_message(filters.command(["add"], COMMAND_HANDLER))
@new_task
async def add_cmd(client, message: Message):
    uid, name = get_sender(message)
    if uid is None:
        return
    args = message.text.split()[1:] if message.text else []
    target_id = None
    amount_txt = None
    # /add <amount> khi reply tin người khác
    if message.reply_to_message and len(args) == 1:
        r = message.reply_to_message
        target_id = r.from_user.id if r.from_user else (
            r.sender_chat.id if getattr(r, "sender_chat", None) else None
        )
        amount_txt = args[0]
    elif len(args) >= 2:
        raw = args[0].lstrip("@")
        if raw.lstrip("-").isdigit():
            target_id = int(raw)
        else:
            try:
                u = await client.get_users(raw)
                target_id = u.id
            except Exception:
                await message.reply_text(
                    bq(f"Không tìm thấy người chơi @{raw}."), quote=True
                )
                return
        amount_txt = args[1]
    elif len(args) == 1:
        # Thiếu một tham số: hỏi đúng tham số đó.
        key = (message.chat.id, uid)
        bal0, _ = await _ensure_playable(uid)
        parsed = _parse_amount(args[0], bal0)
        if parsed is not None and not args[0].startswith("@"):
            PENDING_CUSTOM[key] = {"game": "add", "amount": parsed}
            await message.reply_text(
                bq(f"💸 Add <b>{_fmt(parsed)}</b> cho ai? Gõ <code>@username</code> hoặc ID người nhận."),
                quote=True,
            )
        else:
            raw = args[0].lstrip("@")
            if raw.lstrip("-").isdigit():
                tid = int(raw)
            else:
                try:
                    tid = (await client.get_users(raw)).id
                except Exception:
                    await message.reply_text(bq(f"Không tìm thấy người chơi @{raw}."), quote=True)
                    return
            PENDING_CUSTOM[key] = {"game": "add", "target_id": tid}
            await message.reply_text(
                bq("💸 Add bao nhiêu? Gõ số tiền (vd: <code>50k</code>, <code>1m</code>)."),
                quote=True,
            )
        return
    else:
        await message.reply_text(
            bq(
                "Dùng: <code>/add @username số_tiền</code> hoặc "
                "<code>/add 123456789 số_tiền</code> (reply tin người nhận + "
            "<code>/add số_tiền</code> cũng được).",
            ),
            quote=True,
        )
        return
    if target_id is None:
        await message.reply_text(bq("Không xác định được người nhận."), quote=True)
        return
    bal, _ = await _ensure_playable(uid)
    amount = _parse_amount(amount_txt, bal)
    if amount is None:
        await message.reply_text(bq("Số tiền không hợp lệ."), quote=True)
        return
    ok, reason, sender_new, receiver_new = await game_db.transfer(
        uid, target_id, amount, is_owner=_is_owner(uid)
    )
    if not ok:
        await message.reply_text(bq(f"❌ {reason} Số dư của bạn: {_fmt_bal(uid, bal)}."), quote=True)
        return
    recv_name = await _resolve_name(client, target_id)
    await message.reply_text(
        "<blockquote expandable>💸 <b>ADD TIỀN THÀNH CÔNG</b>\n"
        f"Người nhận: <b>{recv_name}</b>\n"
        f"Số tiền: <b>{_fmt(amount)}</b>\n"
        f"Số dư của bạn còn: <b>{_fmt_bal(uid, sender_new)}</b>\n"
        f"Số dư người nhận: <b>{_fmt_bal(target_id, receiver_new)}</b>"
        "</blockquote>",
        quote=True,
    )


# ---------------------------------------------------------------- watcher: nhập tiền tùy chỉnh + nối từ
@app.on_message(filters.text & ~filters.regex(r"^[!/.]"), group=3)
@new_task
async def game_input_watcher(client, message: Message):
    uid, name = get_sender(message)
    if uid is None or not message.text:
        return
    key = (message.chat.id, uid)
    # 1) Nhập số tiền tùy chỉnh (tài xỉu / bầu cua)
    pend = PENDING_CUSTOM.get(key)
    if pend:
        PENDING_CUSTOM.pop(key, None)
        bal, _ = await _ensure_playable(uid)
        if pend["game"] == "add":
            target_id = pend.get("target_id")
            amount = pend.get("amount")
            if target_id is None:
                raw = message.text.strip().lstrip("@")
                if raw.lstrip("-").isdigit():
                    target_id = int(raw)
                else:
                    try:
                        target_id = (await client.get_users(raw)).id
                    except Exception:
                        await message.reply_text(bq(f"Không tìm thấy người chơi @{raw}."), quote=True)
                        return
            if amount is None:
                amount = _parse_amount(message.text, bal)
                if amount is None:
                    await message.reply_text(bq("Số tiền không hợp lệ."), quote=True)
                    return
            ok, reason, sender_new, receiver_new = await game_db.transfer(
                uid, target_id, amount, is_owner=_is_owner(uid)
            )
            if not ok:
                await message.reply_text(bq(f"❌ {reason} Số dư của bạn: {_fmt_bal(uid, bal)}."), quote=True)
                return
            recv_name = await _resolve_name(client, target_id)
            await message.reply_text(
                "<blockquote expandable>💸 <b>ADD TIỀN THÀNH CÔNG</b>\n"
                f"Người nhận: <b>{recv_name}</b>\n"
                f"Số tiền: <b>{_fmt(amount)}</b>\n"
                f"Số dư của bạn còn: <b>{_fmt_bal(uid, sender_new)}</b>\n"
                f"Số dư người nhận: <b>{_fmt_bal(target_id, receiver_new)}</b>"
                "</blockquote>",
                quote=True,
            )
            return
        amount = _parse_amount(message.text, bal)
        if amount is None:
            await message.reply_text(bq("Số tiền không hợp lệ, ván đã hủy."), quote=True)
            return
        if amount < MIN_BET:
            await message.reply_text(
                bq(f"Cược tối thiểu là <b>{_fmt(MIN_BET)}</b>."),
                quote=True,
            )
            return
        if pend["game"] == "tx":
            sess = TX_SESSIONS.get(key)
            if not sess:
                await message.reply_text(bq("Ván tài xỉu đã hết hạn, gõ /tx để chơi lại."), quote=True)
                return
            if not sess.get("choice"):
                sess["amount"] = amount
                sess["ts"] = time.time()
                bal2, _ = await _ensure_playable(uid)
                await message.reply_text(
                    f"<blockquote expandable>🎲 <b>TÀI XỈU</b>\n"
                    f"🎟 Cược: <b>{_fmt(amount)}</b>\n"
                    f"💰 Số dư: <b>{_fmt_bal(uid, bal2)}</b>\n"
                    "Cược Tài hay Xỉu?</blockquote>",
                    reply_markup=_tx_kb(uid, "choice"), quote=True,
                )
                return
            TX_SESSIONS.pop(key, None)
            await _play_tx(client, message, uid, name, sess["choice"], amount)
        else:
            sess = BC_SESSIONS.get(key)
            if not sess:
                await message.reply_text(bq("Ván bầu cua đã hết hạn, gõ /bc để chơi lại."), quote=True)
                return
            if sess.get("pending_symbol"):
                symbol = sess["pending_symbol"]
                if not await _bc_bet_and_roll(client, message.chat.id, uid, sess, symbol, amount):
                    bal3, _ = await _ensure_playable(uid)
                    await message.reply_text(
                        bq(f"Không đủ số dư! Bạn có {_fmt_bal(uid, bal3)}, cược tối đa {_fmt_bal(uid, bal3)}."),
                        quote=True,
                    )
                return
            sess["chip"] = amount
            await message.reply_text(
                bq(f"✏️ Mức cược đã đặt thành <b>{_fmt(amount)}</b>. "
                "Bấm vào các ô để đặt cược."),
                quote=True,
            )
        return
    # 2) Nối từ
    if key in NT_SESSIONS:
        await _noitu_play(client, message, uid, message.text)
