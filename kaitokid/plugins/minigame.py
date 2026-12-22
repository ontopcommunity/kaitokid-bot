"""Mini game KaitoKid: tài xỉu, bầu cua, nối từ, nổ hũ.

Lệnh: /tx, /bc, /noitu, /nohu, /trochoi (menu), /bxh, /add, /sodu.
Số dư lưu ở kk_game_balance (database/game_db.py); người chơi mới
được cấp 500.000, hết tiền thì chơi lại được cấp 500.000.
Từ vựng nối từ lấy từ repo tuvungvn (assets/tuvung.txt, 70.446 từ
2 âm tiết). Không có __MODULE__/__HELP__ riêng — phần hướng dẫn
nằm trong module TròChơi (fungame.py).
"""
import asyncio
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


async def _play_tx(message: Message, uid: int, name: str, choice: str, amount: int):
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
    d, total, result = _roll_tx()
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
    await message.reply_text(bq(text), reply_markup=_tx_kb(uid, "after"), quote=True)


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
    if len(args) >= 2:
        choice = args[0].lower()
        if choice not in ("tai", "xiu", "tài", "xỉu"):
            await message.reply_text(
                bq("Cửa cược phải là <b>tài</b> hoặc <b>xỉu</b>. Ví dụ: <code>/tx tài 100</code>"),
                quote=True,
            )
            return
        choice = "tai" if choice in ("tai", "tài") else "xiu"
        amount = _parse_amount(args[1], bal)
        if amount is None:
            await message.reply_text(bq("Số tiền cược không hợp lệ."), quote=True)
            return
        await _play_tx(message, uid, name, choice, amount)
        return
    # /tx không tham số: hiện hướng dẫn + chọn cửa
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
        if not sess or not sess.get("choice") or time.time() - sess.get("ts", 0) > SESSION_TTL:
            TX_SESSIONS.pop(key, None)
            await _safe_answer(query, "Ván đã hết hạn, gõ /tx để chơi lại.", show_alert=True)
            return
        bal, _ = await _ensure_playable(uid)
        amount = bal if parts[2] == "all" else int(parts[2])
        pname = await _resolve_name(client, uid)
        await query.message.delete()
        await _play_tx(query.message, uid, pname, sess["choice"], amount)
        TX_SESSIONS.pop(key, None)
        return
    if action == "cu":
        sess = TX_SESSIONS.get(key)
        if not sess or not sess.get("choice"):
            await _safe_answer(query, "Chọn cửa Tài/Xỉu trước đã!", show_alert=True)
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


@app.on_message(filters.command(["bc"], COMMAND_HANDLER))
@new_task
async def bc_cmd(client, message: Message):
    uid, name = get_sender(message)
    if uid is None:
        return
    bal, _ = await _ensure_playable(uid)
    key = (message.chat.id, uid)
    BC_SESSIONS[key] = {"bets": {}, "chip": BC_CHIPS[0], "msg_id": None, "start_bal": bal, "name": name}
    sent = await message.reply_text(
        bq(_bc_text(uid, {}, BC_CHIPS[0], bal, name)),
        reply_markup=_bc_kb(uid, {}, BC_CHIPS[0]),
        quote=True,
    )
    BC_SESSIONS[key]["msg_id"] = sent.id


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
    if action == "roll":
        if not sess["bets"]:
            await query.answer("Đặt cược vào ít nhất một ô trước đã!", show_alert=True)
            return
        dice = [random.choice([k for k, _ in BC_SYMBOLS]) for _ in range(3)]
        counts = {k: dice.count(k) for k, _ in BC_SYMBOLS}
        total_bet = sum(sess["bets"].values())
        total_back = 0
        detail = []
        for key, label in BC_SYMBOLS:
            b = sess["bets"].get(key, 0)
            if not b:
                continue
            c = counts[key]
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
        await query.edit_message_text(
            text,
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("🔄 Chơi tiếp", callback_data=f"mg:bc:{uid}"),
                    InlineKeyboardButton("❌ Thoát", callback_data=f"bc:x:{uid}"),
                ],
            ]),
        )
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



def _nohu_font(size):
    """Font đậm cho ảnh kết quả: DejaVu của matplotlib (có sẵn trên Render)."""
    from PIL import ImageFont
    candidates = []
    try:
        import matplotlib
        candidates.append(
            pathlib.Path(matplotlib.__file__).parent
            / "mpl-data" / "fonts" / "ttf" / "DejaVuSans-Bold.ttf"
        )
    except Exception:
        pass
    candidates += [
        pathlib.Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        pathlib.Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ]
    for c in candidates:
        if c.exists():
            return ImageFont.truetype(str(c), size)
    return ImageFont.load_default()


def _draw_symbol(d, img, sym, cx, cy, box):
    """Vẽ biểu tượng guồng bằng hình khối, không phụ thuộc font emoji."""
    from PIL import Image, ImageDraw
    r = box // 2
    if sym == "BAR":
        d.rounded_rectangle([cx - int(r*1.18), cy - r // 2, cx + int(r*1.18), cy + r // 2],
                            radius=18, fill=(18, 18, 28))
        d.text((cx, cy), "BAR", font=_nohu_font(int(box * 0.44)),
               fill=(255, 255, 255), anchor="mm")
    elif sym == "7️⃣":
        d.text((cx + 4, cy + 6), "7", font=_nohu_font(int(box * 1.25)),
               fill=(120, 10, 20), anchor="mm")
        d.text((cx, cy), "7", font=_nohu_font(int(box * 1.25)),
               fill=(225, 30, 45), anchor="mm")
    elif sym == "🍋":
        layer = Image.new("RGBA", (box * 2, box * 2), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        ld.ellipse([box - r, box - int(r * 0.72), box + r, box + int(r * 0.72)],
                   fill=(250, 205, 40), outline=(214, 160, 10), width=6)
        ld.ellipse([box - r + 18, box - int(r * 0.5), box - 10, box - 6],
                   fill=(255, 238, 150))
        ld.ellipse([box + 6, box - int(r * 0.95), box + int(r * 0.85),
                    box - int(r * 0.45)], fill=(46, 160, 67))
        layer = layer.rotate(-24, resample=Image.BICUBIC, center=(box, box))
        img.paste(layer, (cx - box, cy - box), layer)
    else:  # 🍇
        d.line([cx, cy - r, cx + 14, cy - r - 26], fill=(101, 67, 33), width=9)
        d.ellipse([cx + 8, cy - r - 34, cx + r - 6, cy - r + 8],
                  fill=(46, 160, 67))
        rows = [(0, -int(r * 0.62), 3), (0, -int(r * 0.2), 4),
                (0, int(r * 0.24), 3), (0, int(r * 0.66), 2),
                (0, int(r * 1.02), 1)]
        cr = int(r * 0.34)
        for _, oy, n in rows:
            for i in range(n):
                ox = int((i - (n - 1) / 2) * cr * 1.72)
                d.ellipse([cx + ox - cr, cy + oy - cr, cx + ox + cr, cy + oy + cr],
                          fill=(124, 58, 190), outline=(84, 32, 140), width=4)
                d.ellipse([cx + ox - cr // 2, cy + oy - cr // 2,
                           cx + ox - cr // 6, cy + oy - cr // 6],
                          fill=(205, 170, 245))


def _nohu_image(reels):
    """Ảnh kết quả phong cách KaitoKid: đêm, trăng, mũ chóp trắng.
    Trong ảnh CHỈ có tên game + 3 biểu tượng kết quả."""
    import io
    from PIL import Image, ImageDraw
    W, H = 1200, 800
    img = Image.new("RGB", (W, H), (11, 14, 42))
    d = ImageDraw.Draw(img, "RGBA")
    # bầu trời đêm xanh tím theo dải
    for i in range(16):
        t = i / 15
        col = (int(11 + 34 * t), int(14 + 16 * t), int(42 + 58 * t))
        d.rectangle([0, H * i // 16, W, H * (i + 1) // 16], fill=col)
    # sao (cố định theo kết quả)
    rng = random.Random("".join(reels))
    for _ in range(130):
        x, y = rng.randrange(W), rng.randrange(int(H * 0.72))
        rr = rng.choice([1, 1, 2, 2, 3])
        d.ellipse([x - rr, y - rr, x + rr, y + rr], fill=(255, 255, 235, 220))
    # trăng lớn góc phải + quầng sáng
    mx, my, mr = 1010, 150, 105
    for rr, a in [(mr + 52, 36), (mr + 30, 52), (mr + 14, 76)]:
        d.ellipse([mx - rr, my - rr, mx + rr, my + rr], fill=(250, 240, 200, a))
    d.ellipse([mx - mr, my - mr, mx + mr, my + mr], fill=(252, 244, 205))
    for ox, oy, rr in [(-38, -22, 17), (28, 34, 13), (44, -40, 10), (-8, 52, 9)]:
        d.ellipse([mx + ox - rr, my + oy - rr, mx + ox + rr, my + oy + rr],
                  fill=(238, 226, 182))
    # mũ chóp trắng nghiêng bên trái tiêu đề (KaitoKid)
    hat = Image.new("RGBA", (340, 300), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hat)
    hd.polygon([(105, 235), (125, 45), (235, 45), (255, 235)], fill=(250, 250, 252))
    hd.rectangle([118, 185, 242, 228], fill=(38, 92, 200))
    hd.ellipse([28, 218, 332, 268], fill=(250, 250, 252))
    hd.ellipse([28, 218, 332, 268], outline=(190, 196, 215), width=4)
    hat = hat.rotate(14, resample=Image.BICUBIC)
    img.paste(hat, (36, 26), hat)
    d = ImageDraw.Draw(img, "RGBA")
    # tiêu đề tên game
    title_font = _nohu_font(118)
    d.text((W // 2 + 5, 158), "NỔ HŨ", font=title_font,
           fill=(90, 40, 130), anchor="mm")
    d.text((W // 2, 152), "NỔ HŨ", font=title_font,
           fill=(255, 205, 60), anchor="mm", stroke_width=3,
           stroke_fill=(120, 70, 0))
    # 3 ô guồng
    jackpot = reels == ["7️⃣", "7️⃣", "7️⃣"]
    card_w, card_h, gap, top = 300, 320, 44, 300
    x0 = (W - (card_w * 3 + gap * 2)) // 2
    for i, sym in enumerate(reels):
        x = x0 + i * (card_w + gap)
        d.rounded_rectangle([x + 8, top + 12, x + card_w + 8, top + card_h + 12],
                            radius=42, fill=(0, 0, 0, 110))
        d.rounded_rectangle([x, top, x + card_w, top + card_h], radius=42,
                            fill=(252, 250, 244),
                            outline=(255, 190, 40) if jackpot else (120, 130, 200),
                            width=10 if jackpot else 6)
        d.rounded_rectangle([x + 18, top + 18, x + card_w - 18, top + 92],
                            radius=30, fill=(255, 255, 255, 90))
        _draw_symbol(d, img, sym, x + card_w // 2, top + card_h // 2, 190)
        d = ImageDraw.Draw(img, "RGBA")
    # tia lấp lánh khi nổ hũ
    if jackpot:
        for sx, sy in [(150, 300), (1050, 330), (600, 262), (210, 640), (990, 640)]:
            d.polygon([(sx, sy - 30), (sx + 8, sy - 8), (sx + 30, sy),
                       (sx + 8, sy + 8), (sx, sy + 30), (sx - 8, sy + 8),
                       (sx - 30, sy), (sx - 8, sy - 8)], fill=(255, 220, 90))
    # mái nhà thành phố dưới đáy
    rng2 = random.Random(7)
    x = -10
    while x < W:
        bw = rng2.randrange(70, 150)
        bh = rng2.randrange(46, 118)
        d.rectangle([x, H - bh, x + bw, H], fill=(7, 8, 24))
        for _ in range(bw // 22):
            wx = x + rng2.randrange(8, max(9, bw - 14))
            wy = H - bh + rng2.randrange(10, max(11, bh - 14))
            d.rectangle([wx, wy, wx + 7, wy + 10], fill=(255, 214, 110, 230))
        x += bw + rng2.randrange(2, 14)
    buf = io.BytesIO()
    buf.name = "nohu.png"
    img.save(buf, "PNG")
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
        await send_error(
            bq(
                "Số tiền cược không hợp lệ. Dùng <code>/nohu số_tiền</code> "
                "(vd: <code>/nohu 50k</code>) hoặc <code>/nohu all</code>."
            ),
            None,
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
            if not sess or not sess.get("choice"):
                await message.reply_text(bq("Ván tài xỉu đã hết hạn, gõ /tx để chơi lại."), quote=True)
                return
            TX_SESSIONS.pop(key, None)
            await _play_tx(message, uid, name, sess["choice"], amount)
        else:
            sess = BC_SESSIONS.get(key)
            if not sess:
                await message.reply_text(bq("Ván bầu cua đã hết hạn, gõ /bc để chơi lại."), quote=True)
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
