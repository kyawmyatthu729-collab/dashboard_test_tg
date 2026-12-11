import os
import re
import math
import json
import random
import asyncio

# Python 3.14 Event Loop Fix for Pyrogram
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

import datetime
from urllib.parse import quote
from threading import Thread
from flask import Flask
import aiohttp
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from pyrogram import Client, filters
from pyrogram.enums import ParseMode, ChatMemberStatus
from pyrogram.types import InputMediaPhoto
from pyrogram.errors import MessageNotModified, FloodWait, UserNotParticipant

# ================= CONFIGURATION =================
API_ID = int(os.environ.get("API_ID", "123456"))
API_HASH = os.environ.get("API_HASH", "your_api_hash")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "your_bot_token")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

OWNER_ID = int(os.environ.get("OWNER_ID", "123456789"))
TARGET_GROUP_ID = int(os.environ.get("TARGET_GROUP_ID", "-1002672484902"))
TARGET_TOPIC_ID = int(os.environ.get("TARGET_TOPIC_ID", "0"))          # Billboard Topic ID
CELEBRATION_TOPIC_ID = int(os.environ.get("CELEBRATION_TOPIC_ID", "428589"))  # HBD/Anni Photo Post Topic
GENERAL_TOPIC_ID = int(os.environ.get("GENERAL_TOPIC_ID", "1"))        # General Chat Topic for Rotating Short Wishes
LOG_CHANNEL_ID = int(os.environ.get("LOG_CHANNEL_ID", "-1009876543210"))

MM_TZ = datetime.timezone(datetime.timedelta(hours=6, minutes=30))
BACKUP_FILE = "dashboard_backup.json"

# ================= FLASK KEEP-ALIVE =================
web_app = Flask(__name__)

@web_app.route("/")
def home():
    return "Owner-Controlled Topic Billboard Bot is Running!"

def run_flask():
    port = int(os.environ.get("PORT", 8080))
    web_app.run(host="0.0.0.0", port=port)

# ================= DEFAULT STATE =================
DEFAULT_STATE = {
    "pin_msg_id": None,
    "page_index": 0,
    "current_date": "",
    "wished_date": "",
    "posted_celebrations": [], # ["hbd_123", "rs_11_22"] — ယနေ့ ပို့စ်တင်ပြီးသား စာရင်း
    "celebration_links": {},   # {"hbd_123": "https://t.me/c/...", "rs_11_22": "https://t.me/c/..."}
    "last_wish_msgs": {},      # {"hbd_123": 9876, "rs_11_22": 9880}
    "wish_turn_index": 0,
    "last_wish_sent_ts": 0.0,
    "chat_counts": {},
    "birthdays": [],
    "relationships": []
}

state = DEFAULT_STATE.copy()

cache_data = {
    "market": "• 🪙 **Gold Spot:** `-`\n• ₿ **BTC:** `-` | **BNB:** `-`\n• 💎 **SOL:** `-` | **TON:** `-`",
    "football": "ယနေ့ ပွဲစဉ်များ မရှိသေးပါ ⚽",
    "history_date": "",
    "history_text": "",
    "debug_log": "Not run yet"
}

app = Client("dashboard_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)
owner_only = filters.user(OWNER_ID)

def get_http_session():
    connector = aiohttp.TCPConnector(ssl=False, limit=15)
    headers = {
        "User-Agent": "MyanmarDashboardBot/1.0 (https://github.com/myanmar-dashboard-bot)",
        "Accept": "application/json"
    }
    return aiohttp.ClientSession(connector=connector, headers=headers)

# ================= USER RESOLVER & LINK BUILDERS =================
def clean_md(text: str) -> str:
    return re.sub(r"[\[\]\*_`~#]", "", str(text)).strip() or "User"

def user_link(uid: int, name: str) -> str:
    safe_name = clean_md(name)
    return f"[{safe_name}](tg://user?id={uid})"

def build_topic_post_link(msg_id: int, topic_id: int = CELEBRATION_TOPIC_ID) -> str:
    raw_chat_id = str(TARGET_GROUP_ID)
    if raw_chat_id.startswith("-100"):
        raw_chat_id = raw_chat_id[4:]
    elif raw_chat_id.startswith("-"):
        raw_chat_id = raw_chat_id[1:]
    if topic_id and topic_id > 1:
        return f"https://t.me/c/{raw_chat_id}/{topic_id}/{msg_id}"
    return f"https://t.me/c/{raw_chat_id}/{msg_id}"

async def resolve_user_target(target: str):
    clean_target = target.strip()
    if clean_target.startswith("@"):
        clean_target = clean_target[1:]

    if clean_target.isdigit():
        uid_str = clean_target
        if uid_str in state["chat_counts"]:
            info = state["chat_counts"][uid_str]
            return int(uid_str), info["name"], info.get("username", "")
    else:
        for uid_str, info in state["chat_counts"].items():
            if info.get("username", "").lower() == clean_target.lower():
                return int(uid_str), info["name"], info.get("username", "")

    try:
        query_val = int(clean_target) if clean_target.isdigit() else clean_target
        u = await app.get_users(query_val)
        return u.id, (u.first_name or "User"), (u.username or "")
    except Exception:
        if clean_target.isdigit():
            return int(clean_target), f"User_{clean_target[-4:]}", ""
        return None, None, None

# ================= AUTO-CLEANUP FOR DEPARTED MEMBERS =================
async def is_user_in_group(uid: int) -> bool:
    try:
        member = await app.get_chat_member(TARGET_GROUP_ID, uid)
        if member.status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
            return False
        return True
    except UserNotParticipant:
        return False
    except Exception:
        return True

async def remove_departed_user_records(uid: int) -> bool:
    changed = False
    before_b = len(state["birthdays"])
    state["birthdays"] = [b for b in state["birthdays"] if int(b["uid"]) != uid]
    if len(state["birthdays"]) != before_b:
        changed = True

    before_r = len(state["relationships"])
    state["relationships"] = [
        r for r in state["relationships"]
        if int(r["uid1"]) != uid and int(r["uid2"]) != uid
    ]
    if len(state["relationships"]) != before_r:
        changed = True

    if str(uid) in state["chat_counts"]:
        del state["chat_counts"][str(uid)]
        changed = True

    return changed

async def cleanup_all_departed_members() -> int:
    uids_to_check = set()
    for b in state["birthdays"]:
        uids_to_check.add(int(b["uid"]))
    for r in state["relationships"]:
        uids_to_check.add(int(r["uid1"]))
        uids_to_check.add(int(r["uid2"]))

    removed_users = 0
    any_changed = False
    for uid in uids_to_check:
        if not await is_user_in_group(uid):
            if await remove_departed_user_records(uid):
                removed_users += 1
                any_changed = True
        await asyncio.sleep(0.2)

    if any_changed:
        await save_backup_to_log(f"Auto Cleanup ({removed_users} departed members removed)")
    return removed_users

# ================= EXACT MYANMAR CALENDAR & 12-MONTH FESTIVALS =================
def to_myanmar_digits(num: int) -> str:
    mm_digits = "၀၁၂၃၄၅၆၇၈၉"
    return "".join(mm_digits[int(d)] for d in str(num))

FIXED_OBSERVANCES = {
    (1, 1): "🎆 နှစ်သစ်ကူးနေ့ (New Year's Day)",
    (1, 4): "🇲🇲 မြန်မာ့လွတ်လပ်ရေးနေ့ (Independence Day)",
    (2, 2): "🌿 ကမ္ဘာ့ရေတိမ်ဒေသများနေ့ (World Wetlands Day)",
    (2, 4): "🎗️ ကမ္ဘာ့ကင်ဆာရောဂါတိုက်ဖျက်ရေးနေ့ (World Cancer Day)",
    (2, 12): "🇲🇲 ပြည်ထောင်စုနေ့ (Union Day)",
    (2, 13): "🇲🇲 မြန်မာနိုင်ငံကလေးများနေ့ (ဗိုလ်ချုပ်မွေးနေ့)",
    (2, 14): "💝 ချစ်သူများနေ့ (Valentine's Day)",
    (2, 21): "🗣️ အပြည်ပြည်ဆိုင်ရာ မိခင်ဘာသာစကားနေ့",
    (3, 2): "🌾 တောင်သူလယ်သမားနေ့ (Peasants' Day)",
    (3, 3): "🐾 ကမ္ဘာ့တောရိုင်းတိရစ္ဆာန်များနေ့ (World Wildlife Day)",
    (3, 8): "👩 အပြည်ပြည်ဆိုင်ရာ အမျိုးသမီးများနေ့ (Women's Day)",
    (3, 20): "😊 အပြည်ပြည်ဆိုင်ရာ ပျော်ရွှင်မှုနေ့ (Day of Happiness)",
    (3, 21): "🌲 ကမ္ဘာ့သစ်တောများနေ့ (World Forestry Day)",
    (3, 22): "💧 ကမ္ဘာ့ရေသယံဇာတနေ့ (World Water Day)",
    (3, 27): "🎖️ တပ်မတော်နေ့ (Armed Forces Day)",
    (4, 1): "🤡 ဧပြီဖူးလ်နေ့ (April Fools' Day)",
    (4, 7): "🏥 ကမ္ဘာ့ကျန်းမာရေးနေ့ (World Health Day)",
    (4, 13): "💦 မဟာသင်္ကြန် အကြိုနေ့",
    (4, 14): "💦 မဟာသင်္ကြန် အကျနေ့",
    (4, 15): "💦 မဟာသင်္ကြန် အကြတ်နေ့",
    (4, 16): "💦 မဟာသင်္ကြန် အတက်နေ့",
    (4, 17): "🎊 မြန်မာနှစ်ဆန်းတစ်ရက်နေ့",
    (4, 22): "🌍 ကမ္ဘာမြေနေ့ (Earth Day)",
    (4, 23): "📚 ကမ္ဘာ့စာအုပ်နှင့် မူပိုင်ခွင့်နေ့",
    (5, 1): "👷 ကမ္ဘာ့အလုပ်သမားနေ့ (May Day)",
    (5, 3): "📰 ကမ္ဘာ့စာနယ်ဇင်းလွတ်လပ်ခွင့်နေ့",
    (5, 8): "⛑️ ကမ္ဘာ့ကြက်ခြေနီနေ့ (World Red Cross Day)",
    (5, 15): "👨‍👩‍👧‍👦 အပြည်ပြည်ဆိုင်ရာ မိသားစုများနေ့",
    (5, 31): "🚭 ကမ္ဘာ့ဆေးလိပ်မသောက်ရေးနေ့",
    (6, 5): "🌱 ကမ္ဘာ့ပတ်ဝန်းကျင်ထိန်းသိမ်းရေးနေ့",
    (6, 8): "🌊 ကမ္ဘာ့သမုဒ္ဒရာများနေ့ (World Oceans Day)",
    (6, 14): "🩸 ကမ္ဘာ့သွေးလှူရှင်များနေ့ (World Blood Donor Day)",
    (6, 21): "🎶 ကမ္ဘာ့ဂီတနေ့ / အပြည်ပြည်ဆိုင်ရာ ယောဂနေ့",
    (6, 26): "🚫 အပြည်ပြည်ဆိုင်ရာ မူးယစ်ဆေးဝါးတိုက်ဖျက်ရေးနေ့",
    (7, 11): "👥 ကမ္ဘာ့လူဦးရေနေ့ (World Population Day)",
    (7, 19): "🕯️ မြန်မာ့အာဇာနည်နေ့ (Martyrs' Day)",
    (7, 30): "🤝 အပြည်ပြည်ဆိုင်ရာ မိတ်ဆွေသူငယ်ချင်းများနေ့",
    (8, 12): "🧑 အပြည်ပြည်ဆိုင်ရာ လူငယ်များနေ့ (Youth Day)",
    (8, 19): "📸 ကမ္ဘာ့ဓာတ်ပုံပညာနေ့ (World Photography Day)",
    (9, 8): "📖 နိုင်ငံတကာ စာတတ်မြောက်ရေးနေ့",
    (9, 21): "🕊️ အပြည်ပြည်ဆိုင်ရာ ငြိမ်းချမ်းရေးနေ့ (Peace Day)",
    (9, 27): "✈️ ကမ္ဘာ့ခရီးသွားလုပ်ငန်းနေ့ (World Tourism Day)",
    (10, 1): "☕ အပြည်ပြည်ဆိုင်ရာ ကော်ဖီနေ့ / သက်ကြီးရွယ်အိုများနေ့",
    (10, 4): "🐕 ကမ္ဘာ့တိရစ္ဆာန်များနေ့ (World Animal Day)",
    (10, 5): "👩‍🏫 ကမ္ဘာ့ဆရာများနေ့ (World Teachers' Day)",
    (10, 10): "🧠 ကမ္ဘာ့စိတ်ကျန်းမာရေးနေ့ (Mental Health Day)",
    (10, 16): "🍚 ကမ္ဘာ့စားနပ်ရိက္ခာနေ့ (World Food Day)",
    (10, 24): "🇺🇳 ကုလသမဂ္ဂနေ့ (United Nations Day)",
    (10, 31): "🎃 ဟယ်လိုဝင်းနေ့ (Halloween)",
    (11, 14): "🩺 ကမ္ဘာ့ဆီးချိုရောဂါကာကွယ်ရေးနေ့",
    (11, 19): "👨 အပြည်ပြည်ဆိုင်ရာ အမျိုးသားများနေ့ (Men's Day)",
    (11, 20): "🧒 ကမ္ဘာ့ကလေးများနေ့ (Universal Children's Day)",
    (11, 21): "📺 ကမ္ဘာ့ရုပ်မြင်သံကြားနေ့ (World Television Day)",
    (12, 1): "🎗️ ကမ္ဘာ့ခုခံအားကျဆင်းမှုရောဂါတိုက်ဖျက်ရေးနေ့ (AIDS Day)",
    (12, 3): "♿ အပြည်ပြည်ဆိုင်ရာ မသန်စွမ်းသူများနေ့",
    (12, 10): "⚖️ အပြည်ပြည်ဆိုင်ရာ လူ့အခွင့်အရေးနေ့",
    (12, 25): "🎄 ခရစ္စမတ်နေ့ (Christmas Day)",
    (12, 31): "🥂 နှစ်ဟောင်းကြိုဆိုနှုတ်ဆက်ပွဲ (New Year's Eve)"
}

# မြန်မာ ၁၂ လ အပြည့်အစုံ (တန်ခူး မှ တပေါင်း အထိ)
MYANMAR_LUNAR_FESTIVALS = {
    (1, 15): "💦 တန်ခူးလပြည့် (အတာရေသဘင် / နှစ်သစ်ကူးအခါတော်နေ့)",
    (2, 15): "🌳 ကဆုန်လပြည့် (ဗုဒ္ဓနေ့ / ညောင်ရေသွန်းပွဲ)",
    (3, 15): "📜 နယုန်လပြည့် (မဟာသမယအခါတော်နေ့ / စာပြန်ပွဲ)",
    (4, 15): "☸️ ဝါဆိုလပြည့် (ဓမ္မစကြာအခါတော်နေ့ / ပဉ္စင်းခံပွဲ)",
    (5, 15): "🙏 ဝါခေါင်လပြည့် (မေတ္တာအခါတော်နေ့ / စာရေးတံမဲပွဲ)",
    (6, 15): "🪷 တော်သလင်းလပြည့် (ဂရုဓမ္မအခါတော်နေ့ / လှေပြိုင်ပွဲ)",
    (7, 14): "🪔 သီတင်းကျွတ် မီးထွန်းပွဲ အဖိတ်နေ့",
    (7, 15): "🪔 သီတင်းကျွတ်လပြည့် (အဘိဓမ္မာအခါတော်နေ့ / မီးထွန်းပွဲ)",
    (7, 16): "🪔 သီတင်းကျွတ် လပြည့်ကျော် ၁ ရက်",
    (8, 14): "🏮 တန်ဆောင်တိုင် မီးထွန်းပွဲ အဖိတ်နေ့",
    (8, 15): "🏮 တန်ဆောင်မုန်းလပြည့် (သာမညဖလအခါတော်နေ့ / ကထိန်ပွဲ)",
    (8, 25): "🇲🇲 အမျိုးသားအောင်ပွဲနေ့ (National Day)",
    (9, 1): "✍️ နတ်တော်လဆန်း ၁ ရက် (စာဆိုတော်နေ့)",
    (9, 15): "📖 နတ်တော်လပြည့် (ဓမ္မစာဆိုတော်များနေ့)",
    (10, 15): "🐎 ပြာသိုလပြည့် (မြင်းခင်းသဘင်ပွဲ / ရှင်တစ်ထောင်အခါတော်နေ့)",
    (11, 15): "🍚 တပို့တွဲလပြည့် (ထမနဲပွဲ / ဩဝါဒပါတိမောက်နေ့)",
    (12, 15): "🏖️ တပေါင်းလပြည့် (သဲပုံစေတီပွဲ / မြတ်ဗုဒ္ဓပြည်တော်ဝင်နေ့)"
}

def get_calendar_and_observance(dt: datetime.datetime) -> str:
    y, m, d = dt.year, dt.month, dt.day
    a = (14 - m) // 12
    y_j = y + 4800 - a
    m_j = m + 12 * a - 3
    jdn = d + (153 * m_j + 2) // 5 + 365 * y_j + y_j // 4 - y_j // 100 + y_j // 400 - 32045

    def to_jdn(yy, mm_g, dd_g):
        aa = (14 - mm_g) // 12
        yy_j = yy + 4800 - aa
        mm_j = mm_g + 12 * aa - 3
        return dd_g + (153 * mm_j + 2) // 5 + 365 * yy_j + yy_j // 4 - yy_j // 100 + yy_j // 400 - 32045

    YEAR_TABLE = {
        1386: (to_jdn(2024, 4, 9), 0, 0),
        1387: (to_jdn(2025, 3, 29), 0, 0),
        1388: (to_jdn(2026, 3, 19), 1, 0),
        1389: (to_jdn(2027, 4, 7), 0, 0),
        1390: (to_jdn(2028, 3, 26), 0, 0),
        1391: (to_jdn(2029, 3, 16), 1, 1),
        1392: (to_jdn(2030, 4, 4), 0, 0),
        1393: (to_jdn(2031, 3, 25), 1, 0),
        1394: (to_jdn(2032, 4, 12), 0, 0),
        1395: (to_jdn(2033, 4, 1), 0, 0),
    }

    my = y - 638
    if my in YEAR_TABLE and jdn < YEAR_TABLE[my][0]:
        my -= 1

    if my in YEAR_TABLE:
        tg1, watat, wte = YEAR_TABLE[my]
    else:
        SY = 1577917828.0 / 4320000.0
        MO = 1954168.050623
        my = math.floor((jdn - 0.5 - MO) / SY)
        tg1 = round(MO + SY * my) - 13
        watat, wte = 0, 0

    dd = jdn - tg1 + 1

    if watat == 0:
        months_days = [
            (1, "တန်ခူး", 29), (2, "ကဆုန်", 30), (3, "နယုန်", 29),
            (4, "ဝါဆို", 30), (5, "ဝါခေါင်", 29), (6, "တော်သလင်း", 30),
            (7, "သီတင်းကျွတ်", 29), (8, "တန်ဆောင်မုန်း", 30), (9, "နတ်တော်", 29),
            (10, "ပြာသို", 30), (11, "တပို့တွဲ", 29), (12, "တပေါင်း", 30),
        ]
    else:
        nayon_days = 30 if wte == 1 else 29
        months_days = [
            (1, "တန်ခူး", 29), (2, "ကဆုန်", 30), (3, "နယုန်", nayon_days),
            (0, "ပထမဝါဆို", 30), (4, "ဒုတိယဝါဆို", 30), (5, "ဝါခေါင်", 29),
            (6, "တော်သလင်း", 30), (7, "သီတင်းကျွတ်", 29), (8, "တန်ဆောင်မုန်း", 30),
            (9, "နတ်တော်", 29), (10, "ပြာသို", 30), (11, "တပို့တွဲ", 29),
            (12, "တပေါင်း", 30),
        ]

    mm = 8
    m_str = "တန်ဆောင်မုန်း"
    md = 1
    rem = dd
    for m_idx, name, days_in_m in months_days:
        if rem <= days_in_m:
            mm = m_idx
            m_str = name
            md = rem
            break
        rem -= days_in_m

    if md == 15:
        phase_str = "လပြည့်နေ့"
    elif md >= 29 and (
        (mm in [1, 3, 5, 7, 9, 11] and not (mm == 3 and wte == 1)) or md == 30
    ):
        phase_str = "လကွယ်နေ့"
    elif md < 15:
        phase_str = f"လဆန်း {to_myanmar_digits(md)} ရက်"
    else:
        phase_str = f"လဆုတ် {to_myanmar_digits(md - 15)} ရက်"

    lines = [f"🌙 မြန်မာသက္ကရာဇ် {to_myanmar_digits(my)} ခုနှစ်၊ {m_str}{phase_str}"]

    events = []
    if (mm, md) in MYANMAR_LUNAR_FESTIVALS:
        events.append(MYANMAR_LUNAR_FESTIVALS[(mm, md)])
    if (dt.month, dt.day) in FIXED_OBSERVANCES:
        events.append(FIXED_OBSERVANCES[(dt.month, dt.day)])

    is_sabbath = md in [8, 15, 23] or "လကွယ်" in phase_str
    if events:
        obs_line = f"🎊 **ယနေ့ အထိမ်းအမှတ်:** {' | '.join(events)}"
        if is_sabbath and md != 15:
            obs_line += " (📿 ဥပုသ်နေ့)"
        lines.append(obs_line)
    elif is_sabbath:
        lines.append("📿 **ယနေ့ ဥပုသ်နေ့ ဖြစ်ပါသည်**")

    if cache_data.get("history_text"):
        lines.append("")
        lines.append(f"📜 **သမိုင်းထဲက ဒီနေ့:** {cache_data['history_text']}")

    return "\n".join(lines)

# ================= AUTOMATIC & MANUAL STATE PERSISTENCE =================
async def load_state():
    global state
    try:
        async for msg in app.get_chat_history(LOG_CHANNEL_ID, limit=15):
            if msg.document and msg.document.file_name == BACKUP_FILE:
                path = await app.download_media(msg)
                with open(path, "r", encoding="utf-8") as f:
                    state.update(json.load(f))
                os.remove(path)
                print("✅ State restored from Telegram Log Channel.")
                return
    except Exception as e:
        print(f"⚠️ Load state error: {e}")

async def save_backup_to_log(caption_text: str, keep_local: bool = False):
    with open(BACKUP_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    try:
        await app.send_document(LOG_CHANNEL_ID, document=BACKUP_FILE, caption=caption_text)
    except Exception as e:
        print(f"⚠️ Log Channel backup err: {e}")
    finally:
        if not keep_local and os.path.exists(BACKUP_FILE):
            os.remove(BACKUP_FILE)

# ================= BIRTHDAY & ANNIVERSARY HELPERS =================
def get_now():
    return datetime.datetime.now(MM_TZ)

MONTH_MAP = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12
}

def get_today_birthdays(now: datetime.datetime):
    today_bdays = []
    for b in state["birthdays"]:
        m_num = MONTH_MAP.get(b["month"].capitalize(), 1)
        if int(b["day"]) == now.day and m_num == now.month:
            today_bdays.append(b)
    return today_bdays

def get_today_anniversaries(now: datetime.datetime):
    today_annis = []
    for r in state["relationships"]:
        m_num = MONTH_MAP.get(r["month"].capitalize(), 1)
        if int(r["day"]) == now.day and m_num == now.month:
            yrs = now.year - int(r["year"])
            today_annis.append((yrs, r))
    return today_annis

def get_birthday_line(now: datetime.datetime) -> str:
    today_bdays = get_today_birthdays(now)
    if today_bdays:
        names = ", ".join([f"**{user_link(b['uid'], b['name'])}**" for b in today_bdays])
        return f"🎂 **Today's HBD:** 🎉 {names} 🥳"
    return "🎂 ယနေ့မွေးနေ့ရှင်စာရင်း မရှိပါ"

def get_anniversary_line(now: datetime.datetime) -> str:
    today_annis = get_today_anniversaries(now)
    if not today_annis:
        return ""
    pairs = []
    for yrs, r in today_annis:
        p1 = user_link(r["uid1"], r["name1"])
        p2 = user_link(r["uid2"], r["name2"])
        yr_txt = f" ({yrs} နှစ်ပြည့်)" if yrs > 0 else ""
        pairs.append(f"**{p1}** ❤️ **{p2}**{yr_txt}")
    return f"💑 **Happy Anniversary:** 🎉 {', '.join(pairs)} 🥂"

# ================= MYANMAR ON THIS DAY (MY WIKI + GEMINI + TRANSLATE BACKUP) =================
MM_MONTHS_WIKI = [
    "", "ဇန်နဝါရီ", "ဖေဖော်ဝါရီ", "မတ်", "ဧပြီ", "မေ", "ဇွန်",
    "ဇူလိုင်", "ဩဂုတ်", "စက်တင်ဘာ", "အောက်တိုဘာ", "နိုဝင်ဘာ", "ဒီဇင်ဘာ"
]

async def translate_en_to_my(session, text: str) -> str:
    if GEMINI_API_KEY:
        try:
            g_url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
            payload = {
                "contents": [{
                    "parts": [{
                        "text": (
                            "အောက်ပါ သမိုင်းဖြစ်ရပ်စာကြောင်းကို မြန်မာဘာသာသို့ သဘာဝကျကျနှင့် "
                            "တိုတိုရှင်းရှင်း (စာကြောင်း ၁ ကြောင်းစာခန့်သာ) ဘာသာပြန်ပေးပါ။ "
                            "ဘာသာပြန်စာသားတစ်ခုတည်းကိုသာ ပြန်ဖြေပါ၊ အခြားရှင်းလင်းချက် လုံးဝမထည့်ပါနှင့်-\n\n"
                            f"{text}"
                        )
                    }]
                }]
            }
            async with session.post(g_url, json=payload, timeout=12) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    ans = data["candidates"][0]["content"]["parts"][0]["text"]
                    cleaned = clean_md(ans)
                    if cleaned and cleaned != "User":
                        return cleaned
        except Exception as e:
            print(f"⚠️ Gemini Translate ERR: {e}")

    try:
        t_url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=my&dt=t&q={quote(text)}"
        async with session.get(t_url, timeout=10) as resp:
            if resp.status == 200:
                data = await resp.json()
                translated = "".join(part[0] for part in data[0] if part[0])
                cleaned = clean_md(translated)
                if cleaned and cleaned != "User":
                    return cleaned
    except Exception as e:
        print(f"⚠️ Backup Translate ERR: {e}")

    return ""

async def fetch_myanmar_wiki_event(session, now: datetime.datetime) -> str:
    title = f"{MM_MONTHS_WIKI[now.month]}_{to_myanmar_digits(now.day)}"
    url = f"https://my.wikipedia.org/w/api.php?action=query&prop=extracts&explaintext=1&titles={quote(title)}&format=json"
    try:
        async with session.get(url, timeout=10) as resp:
            if resp.status == 200:
                data = await resp.json()
                pages = data.get("query", {}).get("pages", {})
                for page_id, page_data in pages.items():
                    if page_id == "-1":
                        return ""
                    extract = page_data.get("extract", "")
                    if "== ဖြစ်ရပ်များ ==" in extract:
                        part = extract.split("== ဖြစ်ရပ်များ ==")[1].split("==")[0]
                        lines = [ln.strip() for ln in part.splitlines() if ln.strip() and len(ln.strip()) <= 160]
                        if lines:
                            chosen = random.choice(lines)
                            chosen = re.sub(r"^\*\s*", "", chosen)
                            return f"🇲🇲 {clean_md(chosen)}"
    except Exception:
        pass
    return ""

async def fetch_on_this_day(session, now: datetime.datetime):
    date_key = now.strftime("%m-%d")
    if cache_data.get("history_date") == date_key and cache_data.get("history_text"):
        return

    mm_wiki_res = await fetch_myanmar_wiki_event(session, now)
    if mm_wiki_res:
        cache_data["history_date"] = date_key
        cache_data["history_text"] = mm_wiki_res
        return

    mm_keywords = ["myanmar", "burma", "rangoon", "yangon", "mandalay", "u thant", "aung san", "bagan"]
    try:
        url = f"https://en.wikipedia.org/api/rest_v1/feed/onthisday/events/{now.month:02d}/{now.day:02d}"
        async with session.get(url, timeout=15) as resp:
            if resp.status == 200:
                data = await resp.json()
                events = data.get("events", [])
                if not events:
                    return

                mm_events = []
                short_world = []
                for ev in events:
                    year = str(ev.get("year", ""))
                    text = ev.get("text", "").strip()
                    if not text or len(text) > 130:
                        continue
                    if any(k in text.lower() for k in mm_keywords):
                        mm_events.append((year, text, "🇲🇲"))
                    elif year.isdigit() and int(year) >= 1850:
                        short_world.append((year, text, "🌍"))

                pool = mm_events if mm_events else short_world
                if not pool:
                    ev = events[0]
                    pool = [(str(ev.get("year", "")), ev.get("text", "")[:125], "🌍")]

                year, en_text, flag = random.choice(pool[:8])
                my_text = await translate_en_to_my(session, en_text)
                if my_text:
                    mm_year = to_myanmar_digits(int(year)) if year.isdigit() else year
                    cache_data["history_date"] = date_key
                    cache_data["history_text"] = f"{flag} **({mm_year} ခုနှစ်)** {my_text}"
    except Exception as e:
        print(f"⚠️ History ERR: {e}")

# ================= DAILY FOOTBALL (PRIORITY ORDER, FULL DAY MATCHES) =================
async def fetch_daily_football(session, now: datetime.datetime) -> tuple:
    yest_str = (now - datetime.timedelta(days=1)).strftime("%Y%m%d")
    today_str = now.strftime("%Y%m%d")
    query_dates = [yest_str, today_str]

    leagues = [
        ("🏴󠁧󠁢󠁥󠁮󠁧󠁿 Premier League", "eng.1"),
        ("🏆 Champions League", "uefa.champions"),
        ("🇪🇸 La Liga", "esp.1"),
        ("🇮🇹 Serie A", "ita.1"),
        ("🇩🇪 Bundesliga", "ger.1")
    ]

    window_start = now - datetime.timedelta(hours=14)
    window_end = now + datetime.timedelta(hours=20)

    league_sections = []
    total_count = 0

    for league_title, code in leagues:
        live_lines = []
        finished_lines = []
        upcoming_lines = []
        seen_ids = set()

        for d_str in query_dates:
            try:
                f_url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{code}/scoreboard?dates={d_str}"
                async with session.get(f_url, timeout=10) as resp:
                    if resp.status == 200:
                        f_data = await resp.json()
                        for ev in f_data.get("events", []):
                            ev_id = ev.get("id")
                            if ev_id in seen_ids:
                                continue
                            seen_ids.add(ev_id)

                            try:
                                utc_dt = datetime.datetime.strptime(ev["date"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=datetime.timezone.utc)
                                mm_dt = utc_dt.astimezone(MM_TZ)
                            except Exception:
                                mm_dt = now

                            if not (window_start <= mm_dt <= window_end):
                                continue

                            status_type = ev["status"]["type"]["state"]
                            comp = ev["competitions"][0]["competitors"]
                            home_c = next((c for c in comp if c.get("homeAway") == "home"), comp[0])
                            away_c = next((c for c in comp if c.get("homeAway") == "away"), comp[1])

                            home = home_c["team"]["abbreviation"]
                            away = away_c["team"]["abbreviation"]
                            h_score = home_c.get("score", "0")
                            a_score = away_c.get("score", "0")
                            detail = ev["status"]["type"]["shortDetail"]

                            if status_type == "in":
                                live_lines.append(f"• 🔴 **{home} {h_score} - {a_score} {away}** `[{detail}]`")
                            elif status_type == "post":
                                finished_lines.append(f"• ✅ **{home} {h_score} - {a_score} {away}** `(FT)`")
                            elif status_type == "pre":
                                mm_time = mm_dt.strftime("%I:%M %p")
                                upcoming_lines.append(f"• ⏳ {home} vs {away} `({mm_time})`")
            except Exception:
                pass

        matches = live_lines + finished_lines + upcoming_lines
        if matches:
            total_count += len(matches)
            league_sections.append(f"**{league_title}**\n" + "\n".join(matches))

    if not league_sections:
        return 0, "ယနေ့ ပွဲစဉ်များ မရှိသေးပါ ⚽"

    full_text = "\n\n".join(league_sections)
    if len(full_text) > 3600:
        full_text = full_text[:3550] + "\n..."
    return total_count, full_text

# ================= EXTERNAL DATA UPDATER =================
async def update_external_data() -> str:
    logs = []
    now = get_now()
    async with get_http_session() as session:
        await fetch_on_this_day(session, now)
        logs.append(f"📜 History: {'OK' if cache_data['history_text'] else 'Empty'}")

        market_ok = False
        try:
            b_url = 'https://api.binance.com/api/v3/ticker/price?symbols=["PAXGUSDT","BTCUSDT","BNBUSDT","SOLUSDT","TONUSDT"]'
            async with session.get(b_url, timeout=12) as resp:
                if resp.status == 200:
                    arr = await resp.json()
                    prices = {item["symbol"]: float(item["price"]) for item in arr}
                    gold = prices.get("PAXGUSDT")
                    btc = prices.get("BTCUSDT")
                    bnb = prices.get("BNBUSDT")
                    sol = prices.get("SOLUSDT")
                    ton = prices.get("TONUSDT")

                    g_str = f"${gold:,.0f}/oz" if gold else "-"
                    btc_str = f"${btc:,.0f}" if btc else "-"
                    bnb_str = f"${bnb:,.0f}" if bnb else "-"
                    sol_str = f"${sol:,.2f}" if sol else "-"
                    ton_str = f"${ton:,.2f}" if ton else "-"

                    cache_data["market"] = (
                        f"• 🪙 **Gold Spot:** `{g_str}`\n"
                        f"• ₿ **BTC:** `{btc_str}` | **BNB:** `{bnb_str}`\n"
                        f"• 💎 **SOL:** `{sol_str}` | **TON:** `{ton_str}`"
                    )
                    market_ok = True
                    logs.append("💹 Market (Binance): OK")
                else:
                    logs.append(f"💹 Binance HTTP {resp.status}")
        except Exception as e:
            logs.append(f"💹 Binance ERR: {e}")

        if not market_ok:
            try:
                cg_url = "https://api.coingecko.com/api/v3/simple/price?ids=pax-gold,bitcoin,binancecoin,solana,the-open-network&vs_currencies=usd"
                async with session.get(cg_url, timeout=12) as resp:
                    if resp.status == 200:
                        d = await resp.json()
                        gold = d.get("pax-gold", {}).get("usd")
                        btc = d.get("bitcoin", {}).get("usd")
                        bnb = d.get("binancecoin", {}).get("usd")
                        sol = d.get("solana", {}).get("usd")
                        ton = d.get("the-open-network", {}).get("usd")

                        g_str = f"${gold:,.0f}/oz" if gold else "-"
                        btc_str = f"${btc:,.0f}" if btc else "-"
                        bnb_str = f"${bnb:,.0f}" if bnb else "-"
                        sol_str = f"${sol:,.2f}" if sol else "-"
                        ton_str = f"${ton:,.2f}" if ton else "-"

                        cache_data["market"] = (
                            f"• 🪙 **Gold Spot:** `{g_str}`\n"
                            f"• ₿ **BTC:** `{btc_str}` | **BNB:** `{bnb_str}`\n"
                            f"• 💎 **SOL:** `{sol_str}` | **TON:** `{ton_str}`"
                        )
                        market_ok = True
                        logs.append("💹 Market (CoinGecko): OK")
            except Exception as e:
                logs.append(f"💹 CoinGecko ERR: {e}")

        f_count, f_text = await fetch_daily_football(session, now)
        cache_data["football"] = f_text
        logs.append(f"⚽ Football ({now.strftime('%d %b')}): {f_count} matches OK")

    summary = "\n".join(logs)
    cache_data["debug_log"] = summary
    print(summary)
    return summary

# ================= CELEBRATION PHOTO POSTS (TOPIC 428589) & ROTATING SHORT WISHES (TOPIC 1) =================
HBD_LONG_TEMPLATES = [
    "ဒီနေ့ဟာ {mention} ({uname}) ရဲ့  မွေးနေ့လေး ဖြစ်ပါတယ်! 🎂\n\nမွေးနေ့မှစ၍ နောင်နှစ်ပေါင်းများစွာတိုင် စိတ်ချမ်းသာ ကိုယ်ကျန်းမာစွာနဲ့ လိုအင်ဆန္ဒတွေ အားလုံး တစ်လုံးတစ်ဝတည်း ပြည့်ဝပါစေလို့ **Admin Team မှ** ဆုတောင်းဂုဏ်ပြုပေးလိုက်ပါတယ် 🥂✨",
    "ပျော်ရွှင်စရာ မွေးနေ့လေး ဖြစ်ပါစေ {mention} ({uname}) ရေ! 🥳🎈\n\nဘဝခရီးလမ်းတစ်လျှောက် အခက်အခဲမှန်သမျှ ကျော်လွှားနိုင်ပြီး အောင်မြင်မှုတွေ၊ ပျော်ရွှင်မှုတွေ အမြဲပိုင်ဆိုင်နိုင်ပါစေလို့ **Admin Team မှ** ဂုဏ်ပြုဆုတောင်းပေးလိုက်ပါတယ် 🌟🎂",
    "Happy Birthday ပါ {mention} ({uname})! 🎊🎁\n\nဒီမွေးနေ့ရက်မြတ်လေးကစပြီး ကျန်းမာရွှင်လန်းခြင်း၊ ချစ်ခင်ရသူတွေနဲ့အတူ ပျော်ရွှင်စရာ နေ့ရက်များစွာ ဖြတ်သန်းနိုင်ခြင်းတို့နဲ့ ပြည့်စုံပါစေလို့ **Admin Team မှ** ဆုမွန်ကောင်း တောင်းပေးလိုက်ပါတယ် 💖✨",
    "Happy Birthday ပါ {mention} ({uname}) ရေ! 🕯️🍰\n\nမျှော်မှန်းထားတဲ့ ရည်မှန်းချက် ပန်းတိုင်တိုင်းကို အမြန်ဆုံး လျှောက်လှမ်းနိုင်ပြီး စိတ်၏ချမ်းသာခြင်း၊ ကိုယ်၏ကျန်းမာခြင်းတို့နဲ့ အမြဲပြည့်စုံပါစေလို့ **Admin Team မှ** ဂုဏ်ပြုဆုတောင်းပေးလိုက်ပါတယ် 🥂🌟",
    "ဒီနေ့ကျရောက်တဲ့ မွေးနေ့ရက်မြတ်မှာ {mention} ({uname}) တစ်ယောက် အပျော်ရွှင်ဆုံး ဖြစ်ပါစေ! 🎉💐\n\nအရာရာတိုင်း အဆင်ပြေချောမွေ့ပြီး ကံကောင်းခြင်း လက်ဆောင်မွန်တွေ အမြဲရရှိပိုင်ဆိုင်နိုင်ပါစေလို့ **Admin Team မှ** ဆုတောင်းဂုဏ်ပြုပေးလိုက်ပါတယ် 🎂✨",
    "Special Birthday Wishes to {mention} ({uname})! 🥳✨\n\nနှစ်သစ်တစ်နှစ် တိုးလာတာနဲ့အမျှ အောင်မြင်မှုအသစ်တွေ၊ ပျော်ရွှင်စရာ အမှတ်တရကောင်းတွေ အများကြီး ပိုင်ဆိုင်နိုင်ပါစေလို့ **Admin Team မှ** ဂုဏ်ပြုဆုတောင်းပေးလိုက်ပါတယ် 🎁🥂"
]

# General Chat (Topic 1) ထဲကျမည့် စာတိုများ (Random ရွေးထုတ်ပေးမည်)
HBD_SHORT_TEMPLATES = [
    "🎂 မွေးနေ့မှာ ပျော်ရွှင်ပါစေ {link} ရေ 🎉",
    "🥳 Happy Birthday ပါ {link} ရေ 🥂✨",
    "🎂 ပျော်ရွှင်စရာ မွေးနေ့လေး ဖြစ်ပါစေ {link} 💖",
    "🎈 မွေးနေ့မှစ၍ လိုအင်ဆန္ဒတွေ ပြည့်ဝပါစေ {link} 🌟",
    "🍰 Happy Birthday to you {link} 🥳🎁",
    "🎊 မွေးနေ့မင်္ဂလာပါ {link} ရေ၊ အမြဲပျော်ရွှင်ပါစေ ✨",
    "💐 ဒီနေ့မွေးနေ့ရှင် {link} တစ်ယောက် အပျော်ရွှင်ဆုံးဖြစ်ပါစေ 🎂",
    "🥂 ကျန်းမာပျော်ရွှင်ပြီး အောင်မြင်မှုတွေ ပိုင်ဆိုင်ပါစေ {link} ရေ 🎉",
    "🎁 Happy Birthday {link}! မွေးနေ့ဆုတောင်းများစွာ ပို့သလိုက်ပါတယ် 💖",
    "🌟 နှစ်သစ်တစ်နှစ်မှာ ကံကောင်းခြင်းတွေချည်း ကြုံတွေ့ပါစေ {link} ရေ 🥳",
    "🎂 ချစ်ခင်ရသူတွေနဲ့အတူ ပျော်ရွှင်စရာ မွေးနေ့လေး ဖြတ်သန်းနိုင်ပါစေ {link} 🎈",
    "✨ စိတ်ချမ်းသာ ကိုယ်ကျန်းမာနဲ့ ပြည့်စုံပါစေ မွေးနေ့ရှင် {link} ရေ 🍰",
    "🥳 ဒီနေ့ရဲ့ အထူးခြားဆုံး မွေးနေ့ရှင် {link} ကို ဂုဏ်ပြုလိုက်ပါတယ် 🎊",
    "💖 ရည်မှန်းချက်တွေ အားလုံး အမြန်ဆုံး ပြည့်ဝပါစေ {link} ရေ 🎂",
    "🎉 ပျော်ရွှင်စရာ မွေးနေ့ရက်မြတ်လေး ဖြစ်ပါစေ {link} 🥂🌟"
]

ANNI_SHORT_TEMPLATES = [
    "💑 Happy Anniversary ပါ {link1} ❤️ {link2} တို့ရေ 🥂✨",
    "💖 ထာဝရ ပျော်ရွှင်ချစ်ခင်ကြပါစေ {link1} ❤️ {link2} 🌹",
    "🥂 နှစ်ပတ်လည်နေ့လေးမှာ ပျော်ရွှင်ကြပါစေ {link1} ❤️ {link2} 💕",
    "💞 နောင်နှစ်ပေါင်းများစွာတိုင် လက်တွဲမြဲကြပါစေ {link1} ❤️ {link2} ✨",
    "💐 Happy Anniversary to {link1} ❤️ {link2}! အမြဲချစ်ခင်ကြပါစေ 🎉",
    "💍 ချစ်ခြင်းမေတ္တာတွေ အမြဲတိုးပွားနေပါစေ {link1} ❤️ {link2} 🥂",
    "✨ ဒီနေ့နှစ်ပတ်လည်နေ့လေးကစပြီး အမြဲပျော်ရွှင်ကြပါစေ {link1} ❤️ {link2} 💖",
    "🌹 အခက်အခဲမှန်သမျှ အတူတူ ကျော်ဖြတ်နိုင်ကြပါစေ {link1} ❤️ {link2} 💕",
    "🎊 ဂုဏ်ယူပါတယ် {link1} ❤️ {link2} တို့ရေ၊ Happy Anniversary ပါ 🥂",
    "💝 အေးချမ်းပျော်ရွှင်တဲ့ နှစ်ပတ်လည်နေ့လေး ဖြစ်ပါစေ {link1} ❤️ {link2} 🌟"
]

async def get_user_profile_photo_file(uid: int, tag: str):
    try:
        async for photo in app.get_chat_photos(uid, limit=1):
            os.makedirs("tmp_pfp", exist_ok=True)
            file_path = os.path.join("tmp_pfp", f"{tag}_{uid}.jpg")
            downloaded = await app.download_media(photo.file_id, file_name=file_path)
            return downloaded
    except Exception as e:
        print(f"⚠️ PFP fetch err ({uid}): {e}")
    return None

async def send_daily_celebrations(now: datetime.datetime):
    today_key = now.strftime("%Y-%m-%d")
    date_display = now.strftime("%d %b %Y")

    # ရက်အသစ်ပြောင်းလျှင် ယနေ့ မှတ်တမ်းဟောင်းများကို Reset လုပ်မည်
    if state.get("wished_date") != today_key:
        state["wished_date"] = today_key
        state["posted_celebrations"] = []
        state["celebration_links"] = {}
        state["last_wish_msgs"] = {}
        state["wish_turn_index"] = 0
        state["last_wish_sent_ts"] = 0.0

    posted_list = state.setdefault("posted_celebrations", [])
    today_bdays = get_today_birthdays(now)
    today_annis = get_today_anniversaries(now)
    topic_arg = {"reply_to_message_id": CELEBRATION_TOPIC_ID} if CELEBRATION_TOPIC_ID else {}
    any_new_posted = False

    # 1. မတင်ရသေးသော မွေးနေ့ရှင် တစ်ဦးချင်းစီအတွက် Profile ပုံ + မတူညီသော ဆုတောင်းစာဖြင့် Topic 428589 သို့ ပို့ခြင်း
    shuffled_wishes = HBD_LONG_TEMPLATES.copy()
    random.shuffle(shuffled_wishes)

    for idx, b in enumerate(today_bdays):
        uid = int(b["uid"])
        hbd_key = f"hbd_{uid}"
        if hbd_key in posted_list:
            continue

        name = b["name"]
        uname_str = f"@{b['username']}" if b.get("username") else f"ID: `{uid}`"
        mention = f"**{user_link(uid, name)}**"
        template = shuffled_wishes[idx % len(shuffled_wishes)]
        wish_body = template.format(mention=mention, uname=uname_str)

        caption = (
            f"🎂🎉 **HAPPY BIRTHDAY!** 🎉🎂\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📅 **Date:** `{date_display}`\n"
            f"👤 **Name:** {mention}\n"
            f"🆔 **Account:** {uname_str}\n\n"
            f"{wish_body}"
        )

        pfp_path = await get_user_profile_photo_file(uid, "hbd")
        sent_msg = None
        try:
            if pfp_path and os.path.exists(pfp_path):
                sent_msg = await app.send_photo(
                    TARGET_GROUP_ID,
                    photo=pfp_path,
                    caption=caption,
                    parse_mode=ParseMode.MARKDOWN,
                    **topic_arg
                )
            else:
                sent_msg = await app.send_message(
                    TARGET_GROUP_ID,
                    caption,
                    parse_mode=ParseMode.MARKDOWN,
                    **topic_arg
                )
        except Exception as e:
            print(f"⚠️ HBD Send ERR ({uid}): {e}")
        finally:
            if pfp_path and os.path.exists(pfp_path):
                os.remove(pfp_path)

        posted_list.append(hbd_key)
        any_new_posted = True
        if sent_msg:
            state.setdefault("celebration_links", {})[hbd_key] = build_topic_post_link(sent_msg.id, CELEBRATION_TOPIC_ID)
        await asyncio.sleep(1.0)

    # 2. မတင်ရသေးသော Anniversary အတွဲများအတွက် Profile ပုံ ၂ ပုံယူပြီး Topic 428589 သို့ ပို့ခြင်း
    for yrs, r in today_annis:
        uid1, name1 = int(r["uid1"]), r["name1"]
        uid2, name2 = int(r["uid2"]), r["name2"]
        pair_key = f"rs_{uid1}_{uid2}"
        if pair_key in posted_list:
            continue

        u1_str = f"@{r['user1']}" if r.get("user1") else f"ID: `{uid1}`"
        u2_str = f"@{r['user2']}" if r.get("user2") else f"ID: `{uid2}`"
        p1 = f"**{user_link(uid1, name1)}**"
        p2 = f"**{user_link(uid2, name2)}**"
        yr_txt = f"**{yrs} နှစ်ပြည့်**" if yrs > 0 else "အထူး"
        yr_badge = f" ({yrs} နှစ်ပြည့်)" if yrs > 0 else ""

        caption = (
            f"💑🥂 **HAPPY ANNIVERSARY!** 🥂💑\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📅 **Date:** `{date_display}`{yr_badge}\n"
            f"💞 **Couple:** {p1} ({u1_str}) ❤️ {p2} ({u2_str})\n\n"
            f"ဒီနေ့ဟာ {p1} နဲ့ {p2} တို့ရဲ့ {yr_txt} နှစ်ပတ်လည်နေ့လေး ဖြစ်ပါတယ်!\n\n"
            f"နောင်နှစ်ပေါင်းများစွာတိုင်အောင် အခုလိုပဲ ပျော်ပျော်ရွှင်ရွှင် ချစ်ချစ်ခင်ခင်နဲ့ လက်တွဲသွားနိုင်ကြပါစေလို့ **Admin Team မှ** ဂုဏ်ပြုဆုတောင်းပေးလိုက်ပါတယ် 💖✨"
        )

        pfp1 = await get_user_profile_photo_file(uid1, "rs1")
        pfp2 = await get_user_profile_photo_file(uid2, "rs2")
        valid_photos = [p for p in (pfp1, pfp2) if p and os.path.exists(p)]
        sent_msg = None

        try:
            if len(valid_photos) >= 2:
                media = [
                    InputMediaPhoto(valid_photos[0], caption=caption, parse_mode=ParseMode.MARKDOWN),
                    InputMediaPhoto(valid_photos[1])
                ]
                sent_list = await app.send_media_group(
                    TARGET_GROUP_ID,
                    media=media,
                    **topic_arg
                )
                if sent_list:
                    sent_msg = sent_list[0]
            elif len(valid_photos) == 1:
                sent_msg = await app.send_photo(
                    TARGET_GROUP_ID,
                    photo=valid_photos[0],
                    caption=caption,
                    parse_mode=ParseMode.MARKDOWN,
                    **topic_arg
                )
            else:
                sent_msg = await app.send_message(
                    TARGET_GROUP_ID,
                    caption,
                    parse_mode=ParseMode.MARKDOWN,
                    **topic_arg
                )
        except Exception as e:
            print(f"⚠️ Anni Send ERR: {e}")
        finally:
            for p in valid_photos:
                if os.path.exists(p):
                    os.remove(p)

        posted_list.append(pair_key)
        any_new_posted = True
        if sent_msg:
            state.setdefault("celebration_links", {})[pair_key] = build_topic_post_link(sent_msg.id, CELEBRATION_TOPIC_ID)
        await asyncio.sleep(1.0)

    if any_new_posted:
        await save_backup_to_log(f"Celebrations Posted ({today_key})")

# ================= GENERAL TOPIC (ID 1) ROTATING SHORT WISHES =================
async def send_rotating_short_wish():
    now = get_now()
    today_bdays = get_today_birthdays(now)
    today_annis = get_today_anniversaries(now)

    items = []
    for b in today_bdays:
        items.append(("hbd", f"hbd_{b['uid']}", b))
    for yrs, r in today_annis:
        items.append(("rs", f"rs_{r['uid1']}_{r['uid2']}", r))

    if not items:
        return

    # ၁ ယောက်/၁ တွဲတည်းဆို မိနစ် ၃၀ (1800s)၊ ၂ ယောက်နှင့်အထက်ဆို ၁၅ မိနစ် (900s) ခြားမည်
    interval_sec = 1800 if len(items) == 1 else 900
    now_ts = now.timestamp()
    if now_ts - state.get("last_wish_sent_ts", 0.0) < (interval_sec - 30):
        return

    turn = state.get("wish_turn_index", 0) % len(items)
    kind, key, data = items[turn]
    state["wish_turn_index"] = (turn + 1) % len(items)

    # နောက်တစ်ကြိမ် သူ့အလှည့်ပြန်ရောက်မှ သူ့စာအဟောင်းကို ဖျက်မည်
    old_msg_id = state.get("last_wish_msgs", {}).get(key)
    if old_msg_id:
        try:
            await app.delete_messages(TARGET_GROUP_ID, old_msg_id)
        except Exception:
            pass

    post_link = state.get("celebration_links", {}).get(key, "")

    if kind == "hbd":
        uid = int(data["uid"])
        safe_name = clean_md(data["name"])
        target_url = post_link if post_link else f"tg://user?id={uid}"
        linked_name = f"**[{safe_name}]({target_url})**"
        text = random.choice(HBD_SHORT_TEMPLATES).format(link=linked_name)
    else:
        uid1, uid2 = int(data["uid1"]), int(data["uid2"])
        safe_n1 = clean_md(data["name1"])
        safe_n2 = clean_md(data["name2"])
        url1 = post_link if post_link else f"tg://user?id={uid1}"
        url2 = post_link if post_link else f"tg://user?id={uid2}"
        l1 = f"**[{safe_n1}]({url1})**"
        l2 = f"**[{safe_n2}]({url2})**"
        text = random.choice(ANNI_SHORT_TEMPLATES).format(link1=l1, link2=l2)

    gen_arg = {"reply_to_message_id": GENERAL_TOPIC_ID} if GENERAL_TOPIC_ID and GENERAL_TOPIC_ID > 1 else {}
    try:
        sent = await app.send_message(
            TARGET_GROUP_ID,
            text,
            parse_mode=ParseMode.MARKDOWN,
            disable_web_page_preview=True,
            **gen_arg
        )
        state.setdefault("last_wish_msgs", {})[key] = sent.id
        state["last_wish_sent_ts"] = now_ts
    except Exception as e:
        print(f"⚠️ Short wish send ERR: {e}")

async def check_daily_rollover(now: datetime.datetime):
    today_key = now.strftime("%Y-%m-%d")
    if state["current_date"] and state["current_date"] != today_key:
        await cleanup_all_departed_members()

        if state["chat_counts"]:
            sorted_yest = sorted(state["chat_counts"].items(), key=lambda x: x[1]["count"], reverse=True)[:3]
            medals = ["🥇", "🥈", "🥉"]
            lines = "\n".join([f"{medals[i]} **{user_link(int(uid), u['name'])}** — `{u['count']} msgs`" for i, (uid, u) in enumerate(sorted_yest)])
            try:
                topic_arg = {"reply_to_message_id": TARGET_TOPIC_ID} if TARGET_TOPIC_ID else {}
                await app.send_message(
                    TARGET_GROUP_ID,
                    f"🌟 **မနေ့က ({state['current_date']}) စကားအများဆုံးပြောခဲ့သူများ** 🌟\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"{lines}\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"ဒီနေ့အတွက် စာရင်းအသစ် ပြန်စပါပြီ! 🎉",
                    parse_mode=ParseMode.MARKDOWN,
                    **topic_arg
                )
            except Exception as e:
                print(f"⚠️ Top3 Send ERR: {e}")
        state["chat_counts"] = {}
        state["current_date"] = today_key
        await save_backup_to_log(f"Auto Daily Backup: {today_key}")
    elif not state["current_date"]:
        state["current_date"] = today_key

    await send_daily_celebrations(now)

# ================= 2-PAGE AUTO-ROTATING RENDERER =================
PAGES = ["home", "football"]

def render_page(page_idx: int) -> str:
    now = get_now()
    date_str = now.strftime("%d %b %Y (%a)")
    page_key = PAGES[page_idx % len(PAGES)]

    if page_key == "home":
        cal_info = get_calendar_and_observance(now)
        bday_line = get_birthday_line(now)
        anni_line = get_anniversary_line(now)
        events_block = f"{bday_line}\n{anni_line}" if anni_line else bday_line

        sorted_chatters = sorted(state["chat_counts"].items(), key=lambda x: x[1]["count"], reverse=True)[:5]
        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
        if sorted_chatters:
            chat_lines = "\n".join([f"{medals[i]} **{user_link(int(uid), u['name'])}** — `{u['count']} msgs`" for i, (uid, u) in enumerate(sorted_chatters)])
        else:
            chat_lines = "_ဒီနေ့ စကားပြောသူ မရှိသေးပါ_"

        return (
            f"📌 **GROUP LIVE BOARD** `[1/2 • 🏠 Home]`\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📅 **{date_str}**\n"
            f"{cal_info}\n\n"
            f"{events_block}\n\n"
            f"📊 **Global Gold & Crypto Prices**\n"
            f"{cache_data['market']}\n\n"
            f"🏆 **Today's Top Chatters**\n"
            f"{chat_lines}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🔄 _စာမျက်နှာ အလိုအလျောက် ပြောင်းလဲပြသနေသည်_"
        )

    elif page_key == "football":
        return (
            f"⚽ **FOOTBALL LIVE & SCORES** `[2/2 • {now.strftime('%d %b')}]`\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{cache_data['football']}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🔄 _စာမျက်နှာ အလိုအလျောက် ပြောင်းလဲပြသနေသည်_"
        )

# ================= BOARD SPAWN & ROTATION =================
async def spawn_new_board():
    old_id = state.get("pin_msg_id")
    if old_id:
        try:
            await app.delete_messages(TARGET_GROUP_ID, old_id)
        except Exception:
            pass

    await update_external_data()
    state["page_index"] = 0
    if not state["current_date"]:
        state["current_date"] = get_now().strftime("%Y-%m-%d")

    topic_arg = {"reply_to_message_id": TARGET_TOPIC_ID} if TARGET_TOPIC_ID else {}
    sent = await app.send_message(
        chat_id=TARGET_GROUP_ID,
        text=render_page(0),
        parse_mode=ParseMode.MARKDOWN,
        **topic_arg
    )
    try:
        await sent.pin(disable_notification=True)
    except Exception:
        pass

    state["pin_msg_id"] = sent.id
    await save_backup_to_log(f"Auto Backup (Board Init): {get_now().strftime('%Y-%m-%d %H:%M')}")

async def rotate_board_page():
    await check_daily_rollover(get_now())
    msg_id = state.get("pin_msg_id")
    if not msg_id:
        return
    state["page_index"] = (state.get("page_index", 0) + 1) % len(PAGES)
    try:
        await app.edit_message_text(
            chat_id=TARGET_GROUP_ID,
            message_id=msg_id,
            text=render_page(state["page_index"]),
            parse_mode=ParseMode.MARKDOWN
        )
    except MessageNotModified:
        pass
    except FloodWait as e:
        await asyncio.sleep(e.value)
    except Exception as e:
        print(f"⚠️ Rotate edit ERR: {e}")
        if "MESSAGE_ID_INVALID" in str(e) or "Message to edit not found" in str(e):
            await spawn_new_board()

# ================= MEMBER SELF-SERVICE BIRTHDAY (/myhbd) =================
@app.on_message(filters.command(["myhbd", "sethbd"]) & filters.chat(TARGET_GROUP_ID))
async def member_self_add_birthday(client, message):
    if not message.from_user or message.from_user.is_bot:
        return

    uid = message.from_user.id
    name = message.from_user.first_name or "User"
    uname = message.from_user.username or ""

    if uid != OWNER_ID:
        already_exists = any(int(b["uid"]) == uid for b in state["birthdays"])
        if already_exists:
            return await message.reply(
                f"⚠️ {user_link(uid, name)} ၏ မွေးနေ့ကို စာရင်းသွင်းပြီးသား ဖြစ်ပါသည်။\n"
                f"_(ရက်စွဲမှားယွင်းပါက Owner ထံ ဆက်သွယ်၍ စာရင်းဖျက်ခိုင်းပြီးမှ ပြန်ထည့်ပါ)_",
                parse_mode=ParseMode.MARKDOWN
            )

    parts = message.text.split()
    if len(parts) < 3:
        return await message.reply(
            "📌 **မိမိမွေးနေ့ ထည့်သွင်းနည်း:**\n"
            "• `/myhbd 25 Dec` _(ရက်နှင့် လအတိုကောက် Jan မှ Dec အထိ)_\n"
            "⚠️ _တစ်ကြိမ်သာ ထည့်ခွင့်ရှိသောကြောင့် မှန်ကန်စွာ ရိုက်ထည့်ပါ_"
        )

    day, month = parts[1], parts[2].capitalize()[:3]
    if month not in MONTH_MAP or not day.isdigit() or not (1 <= int(day) <= 31):
        return await message.reply("❌ ရက် (1-31) နှင့် လအတိုကောက် (`Jan` မှ `Dec`) မှန်ကန်စွာ ထည့်ပါ။ ဥပမာ- `/myhbd 25 Dec`")

    state["birthdays"] = [b for b in state["birthdays"] if int(b["uid"]) != uid]
    state["birthdays"].append({"uid": uid, "name": name, "username": uname, "day": int(day), "month": month})
    await save_backup_to_log(f"Auto Backup (Self HBD): {name}")
    await message.reply(
        f"✅ {user_link(uid, name)} ၏ မွေးနေ့ (`{day} {month}`) ကို စာရင်းသွင်းလိုက်ပါပြီ 🎂",
        parse_mode=ParseMode.MARKDOWN
    )
    await send_daily_celebrations(get_now())

# ================= OWNER-ONLY COMMANDS =================
@app.on_message(filters.command(["board", "initdash"]) & owner_only)
async def cmd_spawn_board(client, message):
    await spawn_new_board()
    if message.chat.id == TARGET_GROUP_ID:
        try:
            await message.delete()
        except Exception:
            pass
    else:
        await message.reply("✅ သတ်မှတ်ထားသော Topic အခန်းထဲတွင် Board အသစ် ထုတ်ပြီး Pin တင်လိုက်ပါပြီ။")

@app.on_message(filters.command("testapi") & owner_only)
async def cmd_test_api(client, message):
    wait_msg = await message.reply("⏳ API များအားလုံးကို စမ်းသပ်ဆွဲယူနေပါသည်...")
    status_report = await update_external_data()
    await wait_msg.edit_text(
        f"🔍 **API Diagnostic Report**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{status_report}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"**Market Preview:**\n{cache_data['market']}\n\n"
        f"**Football Preview:**\n{cache_data['football']}"
    )

@app.on_message(filters.command("syncmembers") & owner_only)
async def cmd_sync_members(client, message):
    wait_msg = await message.reply("⏳ Group ထဲတွင် မရှိတော့သော အကောင့်များကို စစ်ဆေးဖယ်ရှားနေပါသည်...")
    removed_count = await cleanup_all_departed_members()
    await wait_msg.edit_text(f"✅ စစ်ဆေးပြီးပါပြီ — Group မှ ထွက်သွားသူ **{removed_count} ဦး** ၏ စာရင်းများကို ဖျက်လိုက်ပါပြီ။")

# 1. Manual Unified Backup & Restore (/backupboard & /restore)
@app.on_message(filters.command(["backupboard", "backuphbd", "backuprs"]) & owner_only)
async def cmd_manual_backup(client, message):
    now_str = get_now().strftime("%Y-%m-%d %H:%M")
    caption = (
        f"📦 **Dashboard Manual Backup** (`{now_str}`)\n"
        f"• မွေးနေ့စာရင်း: `{len(state['birthdays'])} ဦး`\n"
        f"• အတွဲစာရင်း: `{len(state['relationships'])} တွဲ`\n"
        f"_(ပြန်သွင်းလိုပါက ဒီဖိုင်ကို Reply ပြန်ပြီး `/restore` ရိုက်ပါ)_"
    )
    await save_backup_to_log(f"Manual Backup: {now_str}", keep_local=True)
    await message.reply_document(document=BACKUP_FILE, caption=caption)
    if os.path.exists(BACKUP_FILE):
        os.remove(BACKUP_FILE)

@app.on_message(filters.command(["restore", "restorehbd", "restorers"]) & owner_only)
async def cmd_manual_restore(client, message):
    replied = message.reply_to_message
    if not replied or not replied.document or not replied.document.file_name.endswith(".json"):
        return await message.reply("⚠️ `dashboard_backup.json` ဖိုင်ကို Reply ပြန်ပြီး `/restore` လို့ ရိုက်ပါ။")
    path = await app.download_media(replied)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("Invalid backup JSON format")
        state.update(data)
        await save_backup_to_log(f"Restored Backup: {get_now().strftime('%Y-%m-%d %H:%M')}")
        await message.reply(
            f"✅ Restore အောင်မြင်ပါသည်!\n"
            f"• မွေးနေ့စာရင်း: **{len(state['birthdays'])} ဦး**\n"
            f"• အတွဲစာရင်း: **{len(state['relationships'])} တွဲ**"
        )
    except Exception as e:
        await message.reply(f"❌ ဖိုင်ဖတ်ရာတွင် အမှားရှိနေပါသည်: `{e}`")
    finally:
        if os.path.exists(path):
            os.remove(path)

# 2. Owner Unlimited Birthday Management (/addhbd, /hbdlist, /delhbd)
@app.on_message(filters.command("addhbd") & owner_only)
async def add_birthday(client, message):
    parts = message.text.split()
    replied = message.reply_to_message

    if replied and replied.from_user and len(parts) >= 3:
        day, month = parts[1], parts[2].capitalize()[:3]
        uid = replied.from_user.id
        name = replied.from_user.first_name or "User"
        uname = replied.from_user.username or ""
    elif len(parts) >= 4:
        day, month, target = parts[1], parts[2].capitalize()[:3], parts[3]
        uid, name, uname = await resolve_user_target(target)
        if not uid:
            return await message.reply(f"❌ `{target}` အကောင့်ကို ရှာမတွေ့ပါ။")
    else:
        return await message.reply(
            "📌 **မွေးနေ့ထည့်သွင်းနည်း:**\n"
            "• `/addhbd 25 Dec @username`\n"
            "• `/addhbd 25 Dec 123456789`\n"
            "• သို့မဟုတ် ထိုသူ၏ စာကို Reply ပြန်ပြီး `/addhbd 25 Dec`"
        )

    if month not in MONTH_MAP or not day.isdigit() or not (1 <= int(day) <= 31):
        return await message.reply("❌ ရက် (1-31) နှင့် လအတိုကောက် (`Jan` မှ `Dec`) မှန်ကန်စွာ ထည့်ပါ။")

    state["birthdays"] = [b for b in state["birthdays"] if int(b["uid"]) != uid]
    state["birthdays"].append({"uid": uid, "name": name, "username": uname, "day": int(day), "month": month})
    await save_backup_to_log(f"Auto Backup (Owner Add HBD): {name}")
    await message.reply(f"✅ {user_link(uid, name)} ရဲ့ မွေးနေ့ (`{day} {month}`) ကို စာရင်းသွင်းပြီး Log Channel တွင် သိမ်းဆည်းပြီးပါပြီ။", parse_mode=ParseMode.MARKDOWN)
    await send_daily_celebrations(get_now())

@app.on_message(filters.command("hbdlist") & owner_only)
async def list_birthdays(client, message):
    if not state["birthdays"]:
        return await message.reply("🎂 မွေးနေ့စာရင်းထဲတွင် မည်သူမျှ မရှိသေးပါ။")
    sorted_bdays = sorted(state["birthdays"], key=lambda b: (MONTH_MAP.get(b["month"], 13), int(b["day"])))
    state["birthdays"] = sorted_bdays
    lines = ["🎂 **Group မွေးနေ့စာရင်းများ**", "━━━━━━━━━━━━━━━━━━━━━━"]
    for i, b in enumerate(sorted_bdays, 1):
        u_txt = f" (@{b['username']})" if b.get("username") else ""
        lines.append(f"{i}. {user_link(b['uid'], b['name'])}{u_txt} — `{b['day']} {b['month']}`")
    lines.append("\n_(ဖျက်လိုပါက `/delhbd နံပါတ်` သို့မဟုတ် `/delhbd @username` ရိုက်ပါ)_")
    await message.reply("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

@app.on_message(filters.command("delhbd") & owner_only)
async def delete_birthday(client, message):
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        return await message.reply("ဖျက်လိုသော နံပါတ်စဉ်၊ `@username` သို့မဟုတ် နာမည်ထည့်ပါ။ ဥပမာ- `/delhbd @mgmg`")
    query = parts[1].strip()
    clean_q = query[1:].lower() if query.startswith("@") else query.lower()

    if query.isdigit() and 1 <= int(query) <= len(state["birthdays"]):
        removed = state["birthdays"].pop(int(query) - 1)
        await save_backup_to_log(f"Auto Backup (Del HBD): {removed['name']}")
        return await message.reply(f"🗑️ **{clean_md(removed['name'])}** ကို မွေးနေ့စာရင်းမှ ဖျက်လိုက်ပါပြီ။ _(ထိုသူ ကိုယ်တိုင် `/myhbd` ဖြင့် ပြန်ထည့်နိုင်ပါပြီ)_")

    before_len = len(state["birthdays"])
    state["birthdays"] = [
        b for b in state["birthdays"]
        if b["name"].lower() != clean_q
        and str(b["uid"]) != clean_q
        and b.get("username", "").lower() != clean_q
    ]
    if len(state["birthdays"]) == before_len:
        return await message.reply(f"❌ `{query}` ဖြင့် မွေးနေ့စာရင်း မတွေ့ပါ။ (`/hbdlist` ဖြင့် ပြန်စစ်ပါ)")
    await save_backup_to_log(f"Auto Backup (Del HBD): {query}")
    await message.reply(f"🗑️ **{clean_md(query)}** ကို မွေးနေ့စာရင်းမှ ဖျက်လိုက်ပါပြီ။ _(ထိုသူ ကိုယ်တိုင် `/myhbd` ဖြင့် ပြန်ထည့်နိုင်ပါပြီ)_")

# 3. Relationship Management (/addrs, /rslist, /delrs)
@app.on_message(filters.command("addrs") & owner_only)
async def add_relationship(client, message):
    parts = message.text.split()
    if len(parts) < 6:
        return await message.reply(
            "📌 **အတွဲစာရင်း ထည့်သွင်းနည်း:**\n"
            "`/addrs 14 Feb 2025 @user1 @user2`\n"
            "_(စတွဲတဲ့ရက် လ ခုနှစ် + `@username` သို့မဟုတ် User ID ၂ ခု)_"
        )
    day, month, year = parts[1], parts[2].capitalize()[:3], parts[3]
    target1, target2 = parts[4], parts[5]

    if month not in MONTH_MAP or not day.isdigit() or not year.isdigit():
        return await message.reply("❌ ရက်စွဲပုံစံ မှားယွင်းနေပါသည်။ ဥပမာ- `14 Feb 2025`")

    uid1, name1, user1 = await resolve_user_target(target1)
    if not uid1:
        return await message.reply(f"❌ `{target1}` အကောင့်ကို ရှာမတွေ့ပါ။")

    uid2, name2, user2 = await resolve_user_target(target2)
    if not uid2:
        return await message.reply(f"❌ `{target2}` အကောင့်ကို ရှာမတွေ့ပါ။")

    state["relationships"] = [
        r for r in state["relationships"]
        if int(r["uid1"]) not in (uid1, uid2) and int(r["uid2"]) not in (uid1, uid2)
    ]
    state["relationships"].append({
        "uid1": uid1, "name1": name1, "user1": user1,
        "uid2": uid2, "name2": name2, "user2": user2,
        "day": int(day), "month": month, "year": int(year)
    })
    await save_backup_to_log(f"Auto Backup (Add RS): {name1} & {name2}")
    p1 = user_link(uid1, name1)
    p2 = user_link(uid2, name2)
    await message.reply(f"💑 {p1} ❤️ {p2} အတွဲကို (`{day} {month} {year}`) မှစတင်၍ စာရင်းသွင်းပြီး Log Channel တွင် သိမ်းဆည်းပြီးပါပြီ။", parse_mode=ParseMode.MARKDOWN)
    await send_daily_celebrations(get_now())

@app.on_message(filters.command("rslist") & owner_only)
async def list_relationships(client, message):
    if not state["relationships"]:
        return await message.reply("💑 အတွဲစာရင်းထဲတွင် မည်သူမျှ မရှိသေးပါ။")
    now = get_now().date()
    lines = ["💑 **Group အတွဲစာရင်းများ**", "━━━━━━━━━━━━━━━━━━━━━━"]
    for i, r in enumerate(state["relationships"], 1):
        p1 = user_link(r["uid1"], r["name1"])
        p2 = user_link(r["uid2"], r["name2"])
        start_d = datetime.date(int(r["year"]), MONTH_MAP[r["month"]], int(r["day"]))
        days_together = max(0, (now - start_d).days)
        lines.append(f"{i}. {p1} ❤️ {p2} — `{r['day']} {r['month']} {r['year']}` ({days_together} ရက်)")
    lines.append("\n_(ဖြုတ်လိုပါက `/delrs နံပါတ်` သို့မဟုတ် `/delrs @username` ရိုက်ပါ)_")
    await message.reply("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

@app.on_message(filters.command("delrs") & owner_only)
async def delete_relationship(client, message):
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        return await message.reply("ဖြုတ်လိုသော နံပါတ်စဉ်၊ `@username` သို့မဟုတ် နာမည်ထည့်ပါ။ ဥပမာ- `/delrs @mgmg`")
    query = parts[1].strip()
    clean_q = query[1:].lower() if query.startswith("@") else query.lower()

    if query.isdigit() and 1 <= int(query) <= len(state["relationships"]):
        removed = state["relationships"].pop(int(query) - 1)
        await save_backup_to_log(f"Auto Backup (Del RS): {removed['name1']} & {removed['name2']}")
        return await message.reply(f"💔 **{clean_md(removed['name1'])} & {clean_md(removed['name2'])}** အတွဲကို စာရင်းမှ ဖြုတ်လိုက်ပါပြီ။")

    kept = []
    removed_pairs = []
    for r in state["relationships"]:
        match_p1 = (
            r["name1"].lower() == clean_q
            or str(r["uid1"]) == clean_q
            or r.get("user1", "").lower() == clean_q
        )
        match_p2 = (
            r["name2"].lower() == clean_q
            or str(r["uid2"]) == clean_q
            or r.get("user2", "").lower() == clean_q
        )
        if match_p1 or match_p2:
            removed_pairs.append(f"{clean_md(r['name1'])} & {clean_md(r['name2'])}")
        else:
            kept.append(r)

    if not removed_pairs:
        return await message.reply(f"❌ `{query}` ဖြင့် အတွဲစာရင်း မတွေ့ပါ။ (`/rslist` ဖြင့် ပြန်စစ်ပါ)")

    state["relationships"] = kept
    await save_backup_to_log(f"Auto Backup (Del RS): {', '.join(removed_pairs)}")
    await message.reply(f"💔 **{', '.join(removed_pairs)}** အတွဲကို စာရင်းမှ ဖြုတ်လိုက်ပါပြီ။")

# ================= LEFT MEMBER CLEANUP & MESSAGE COUNTER =================
@app.on_message(filters.chat(TARGET_GROUP_ID) & filters.left_chat_member)
async def on_member_leave(client, message):
    left_user = message.left_chat_member
    if not left_user:
        return
    if await remove_departed_user_records(left_user.id):
        await save_backup_to_log(f"Auto Cleanup (Member Left): {left_user.first_name or left_user.id}")

@app.on_message(filters.chat(TARGET_GROUP_ID) & ~filters.service)
async def count_messages(client, message):
    if not message.from_user or message.from_user.is_bot:
        return
    uid_int = message.from_user.id
    uid = str(uid_int)
    name = message.from_user.first_name or "User"
    uname = message.from_user.username or ""

    if uid not in state["chat_counts"]:
        state["chat_counts"][uid] = {"name": name, "username": uname, "count": 0}
    state["chat_counts"][uid]["name"] = name
    state["chat_counts"][uid]["username"] = uname
    state["chat_counts"][uid]["count"] += 1

    for b in state["birthdays"]:
        if int(b["uid"]) == uid_int:
            b["name"] = name
            b["username"] = uname
    for r in state["relationships"]:
        if int(r["uid1"]) == uid_int:
            r["name1"] = name
            r["user1"] = uname
        if int(r["uid2"]) == uid_int:
            r["name2"] = name
            r["user2"] = uname

# ================= SCHEDULER & MAIN =================
async def start_scheduler():
    scheduler = AsyncIOScheduler(timezone=MM_TZ)
    scheduler.add_job(rotate_board_page, "interval", minutes=2)
    scheduler.add_job(update_external_data, "interval", minutes=15)
    scheduler.add_job(send_rotating_short_wish, "interval", minutes=5)
    scheduler.start()

async def main():
    Thread(target=run_flask, daemon=True).start()
    await app.start()
    await load_state()
    await update_external_data()
    await start_scheduler()
    print("🚀 Final 2-Page Owner-Controlled Billboard Bot Started Successfully!")
    await asyncio.Event().wait()

if __name__ == "__main__":
    loop.run_until_complete(main())
