from datetime import datetime, timedelta
from re import findall
from re import sub as re_sub
from string import ascii_lowercase
from zoneinfo import ZoneInfo

from pyrogram import enums
from pyrogram.types import Message

from kaitokid import app
from kaitokid.vars import SUDO, TZ

# Giới hạn lượt dùng lệnh mỗi ngày (tính theo từng lệnh, theo giờ VN).
# Chủ bot (SUDO) không giới hạn; người khác tối đa 10 lượt/ngày/lệnh.
DAILY_LIMIT = 10


def rate_day():
    """Ngày hiện tại theo múi giờ của bot (mặc định giờ VN)."""
    return datetime.now(ZoneInfo(TZ)).date()


# Ngưỡng phân biệt tin nhắn ngắn/dài cho luật trích dẫn: tin ngắn dùng
# <blockquote> thường, tin dài dùng <blockquote expandable>.
BQ_SHORT_LEN = 400


def bq(text):
    """Bọc tin nhắn text vào định dạng trích dẫn (luật cứng của bot).

    Tin ngắn -> <blockquote> thường; tin dài -> <blockquote expandable>.
    Tin đã có <blockquote> ở đầu (hoặc gần đầu, vd: tiêu đề + __HELP__)
    thì giữ nguyên, không bọc lồng nhau.
    """
    if text is None:
        return ""
    s = str(text)
    if not s.strip():
        return s
    if "<blockquote" in s.lstrip()[:300]:
        return s
    if len(s) <= BQ_SHORT_LEN:
        return f"<blockquote>{s}</blockquote>"
    return f"<blockquote expandable>{s}</blockquote>"


async def is_daily_unlimited(ctx, user_id: int) -> bool:
    """Admin không giới hạn lượt dùng/ngày: chủ bot (SUDO), admin nhóm,
    và acc dùng kênh để nhắn (ID âm — đăng bằng kênh là đã có quyền admin
    kênh đó nên cũng được miễn)."""
    if user_id in SUDO:
        return True
    if user_id < 0:
        # Kênh: không xác định được user đứng sau, mà đăng bằng kênh
        # thì đã là admin kênh — miễn giới hạn.
        return True
    try:
        member = await ctx.chat.get_member(user_id)
        return member.status.value in ("administrator", "creator")
    except Exception:
        return False


def get_sender(message):
    """Trả về (id, tên hiển thị) của người/kênh/bot gửi tin.

    Tin nhắn từ acc thường/bot có message.from_user; tin từ acc dùng
    kênh để nhắn có message.sender_chat và from_user = None. Dùng hàm
    này thay cho message.from_user.id để mọi lệnh chạy được cả 3 dạng.
    """
    if message.from_user:
        u = message.from_user
        name = f"{u.first_name} {u.last_name or ''}".strip() or str(u.id)
        return u.id, name
    if message.sender_chat:
        c = message.sender_chat
        name = getattr(c, "title", None) or str(c.id)
        return c.id, name
    return None, None


def get_urls_from_text(text: str) -> bool:
    regex = r"""(?i)\b((?:https?://|www\d{0,3}[.]|[a-z0-9.\-]
                [.][a-z]{2,4}/)(?:[^\s()<>]+|\(([^\s()<>]+|(
                \([^\s()<>]+\)))*\))+(?:\(([^\s()<>]+|(\([^\
                ()<>]+\)))*\)|[^\s`!()\[\]{};:'".,<>?«»“”‘’]))""".strip()
    return [x[0] for x in findall(regex, text)]


def extract_urls(reply_markup):
    urls = []
    if reply_markup.inline_keyboard:
        buttons = reply_markup.inline_keyboard
        for i, row in enumerate(buttons):
            for j, button in enumerate(row):
                if button.url:
                    name = (
                        "\n~\nbutton"
                        if i * len(row) + j == 0
                        else f"button{i * len(row) + j + 1}"
                    )
                    urls.append((f"{name}", button.text, button.url))
    return urls


async def alpha_to_int(user_id_alphabet: str) -> int:
    alphabet = list(ascii_lowercase)[:10]
    # 'k' marks a negative id (channels): positive ids only ever encode
    # to a-j, so this stays backward compatible with stored karma keys.
    negative = user_id_alphabet.startswith("k")
    if negative:
        user_id_alphabet = user_id_alphabet[1:]
    user_id = ""
    for i in user_id_alphabet:
        index = alphabet.index(i)
        user_id += str(index)
    value = int(user_id)
    return -value if negative else value


async def int_to_alpha(user_id: int) -> str:
    alphabet = list(ascii_lowercase)[:10]
    # Negative ids (channels) used to crash here: str(-123) contains '-'
    # and int('-') raises ValueError. Encode the sign as a 'k' prefix.
    negative = user_id < 0
    user_id = str(abs(user_id))
    encoded = "".join(alphabet[int(i)] for i in user_id)
    return ("k" + encoded) if negative else encoded


async def extract_userid(message, text: str):
    """
    NOT TO BE USED OUTSIDE THIS FILE
    """

    def is_int(text: str):
        try:
            int(text)
        except ValueError:
            return False
        return True

    text = text.strip()

    if is_int(text):
        return int(text)

    entities = message.entities
    if len(entities) < 2:
        return (await app.get_users(text)).id
    entity = entities[1]
    if entity.type == enums.MessageEntityType.TEXT_MENTION:
        return entity.user.id
    if entity.type == enums.MessageEntityType.MENTION:
        return (await app.get_users(text)).id
    return None


async def extract_user_and_reason(message, sender_chat=False):
    args = message.text.strip().split()
    text = message.text
    user = None
    reason = None
    if message.reply_to_message:
        reply = message.reply_to_message
        # if reply to a message and no reason is given
        if reply.from_user:
            id_ = reply.from_user.id

        elif reply.sender_chat and reply.sender_chat != message.chat.id and sender_chat:
            id_ = reply.sender_chat.id
        else:
            return None, None
        reason = None if len(args) < 2 else text.split(None, 1)[1]
        return id_, reason

    # if not reply to a message and no reason is given
    if len(args) == 2:
        user = text.split(None, 1)[1]
        return await extract_userid(message, user), None

    # if reason is given
    if len(args) > 2:
        user, reason = text.split(None, 2)[1:]
        return await extract_userid(message, user), reason

    return user, reason


async def extract_user(message):
    return (await extract_user_and_reason(message))[0]


async def time_converter(message: Message, time_value: str) -> datetime:
    unit = ["m", "h", "d"]  # m == minutes | h == hours | d == days
    check_unit = "".join(list(filter(time_value[-1].lower().endswith, unit)))
    currunt_time = datetime.now()
    time_digit = time_value[:-1]
    if not time_digit.isdigit():
        return await message.reply_text(bq("Thời gian chỉ định không đúng"))
    if check_unit == "m":
        temp_time = currunt_time + timedelta(minutes=int(time_digit))
    elif check_unit == "h":
        temp_time = currunt_time + timedelta(hours=int(time_digit))
    elif check_unit == "d":
        temp_time = currunt_time + timedelta(days=int(time_digit))
    else:
        return await message.reply_text(bq("Thời gian chỉ định không đúng."))
    return temp_time


def extract_text_and_keyb(ikb, text: str, row_width: int = 2):
    keyboard = {}
    try:
        text = text.strip()
        text = text.removeprefix("`")
        text = text.removesuffix("`")
        text, keyb = text.split("~")

        keyb = findall(r"\[.+\,.+\]", keyb)
        for btn_str in keyb:
            btn_str = re_sub(r"[\[\]]", "", btn_str)
            btn_str = btn_str.split(",")
            btn_txt, btn_url = btn_str[0], btn_str[1].strip()

            if not get_urls_from_text(btn_url):
                continue
            keyboard[btn_txt] = btn_url
        keyboard = ikb(keyboard, row_width)
    except Exception:
        return
    return text, keyboard
