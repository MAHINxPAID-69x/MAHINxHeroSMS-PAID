import asyncio
import html
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardRemove,
)
from aiogram.utils.chat_action import ChatActionSender
from aiohttp import web
from api_client import HeroSMSClient, check_telegram_numbers
import database as db
import keyboards as kb
from states import BotStates

router = Router()
global_bot = None


def set_bot_instance(bot):
    global global_bot
    global_bot = bot


def get_bot_instance():
    return global_bot


ADMIN_ID = 7266067201
COLOMBIA_ID = 33
TG_SERVICE = "tg"

# Live Monitoring Telegram Group ID
OTP_LOG_GROUP_ID = -1004477485295

# Bangladesh Standard Time (UTC+6)
BD_TZ = timezone(timedelta(hours=6))

# Defaults
DEFAULT_MAX_PRICE = 0.145
DEFAULT_OPERATOR = "any"
DEFAULT_PREFIXES = ["57319"]

MENU_BUTTONS = [
    "Bulk Buy Numbers",
    "Active Numbers",
    "Balance",
    "Profile",
    "Users & Activity Analytics",
    "Buy Config (Operator/Price)",
    "Manage Excluded Prefixes",
    "Broadcast Message",
    "Ban / Unban User",
    "Unapprove / Revoke Access",
    "Extend User Subscription",
    "Toggle Maintenance",
    "Clear Cache",
    "Back to User Menu",
]

# --- OTP Group Emojis (Preserved) ---
EMOJI_USER = '<tg-emoji emoji-id="5397693616602755866">👤</tg-emoji>'
EMOJI_ID = '<tg-emoji emoji-id="5289967908309442996">🆔</tg-emoji>'
EMOJI_FLAG = '<tg-emoji emoji-id="5294010206974397371">🇨🇴</tg-emoji>'
EMOJI_CLOCK = '<tg-emoji emoji-id="5215394081911351762">⏰</tg-emoji>'
EMOJI_CHART = '<tg-emoji emoji-id="5231200819986047254">📊</tg-emoji>'
EMOJI_CARD = '<tg-emoji emoji-id="5206330150433595241">💳</tg-emoji>'

# --- Refreshed Custom Emojis for Bot UI & Checker ---
EMOJI_TICK = '<tg-emoji emoji-id="5283084125192590161">✅</tg-emoji>'
EMOJI_CROSS = '<tg-emoji emoji-id="5100304499056844996">❌</tg-emoji>'
EMOJI_WARN = '<tg-emoji emoji-id="5098337704682984714">⚠️</tg-emoji>'
EMOJI_BOX = '<tg-emoji emoji-id="5257812301399725616">📦</tg-emoji>'
EMOJI_KEY = '<tg-emoji emoji-id="5176966310920983412">🔑</tg-emoji>'
EMOJI_LOCK = '<tg-emoji emoji-id="5334379984760604198">🔒</tg-emoji>'
EMOJI_BAN = '<tg-emoji emoji-id="5100388225149310843">🚫</tg-emoji>'
EMOJI_PLANE = '<tg-emoji emoji-id="5165465711352223465">🛫</tg-emoji>'
EMOJI_SIREN = '<tg-emoji emoji-id="5257780484281997093">🚨</tg-emoji>'

# --- In-Memory Speed Cache, Activity & Concurrency Guards ---
USER_CACHE = {}
SETTINGS_CACHE = {}
PROCESSING_AIDS = set()
USER_LAST_ACTIVE: dict[int, float] = {}
USER_LAST_OTP_TIME: dict[int, str] = {}
ANALYTICS_MSG_GROUPS: dict[int, list[int]] = {}


def touch_user_activity(user_id: int):
    USER_LAST_ACTIVE[user_id] = time.time()


def is_user_online(user_id: int, window_sec: int = 1200) -> bool:
    last_ts = USER_LAST_ACTIVE.get(user_id)
    if not last_ts:
        return False
    return (time.time() - last_ts) <= window_sec


def clear_all_caches() -> tuple[int, int]:
    u_count = len(USER_CACHE)
    s_count = len(SETTINGS_CACHE)
    USER_CACHE.clear()
    SETTINGS_CACHE.clear()
    return u_count, s_count


async def get_cached_user(user_id: int):
    if user_id in USER_CACHE:
        return USER_CACHE[user_id]
    user = await db.get_user(user_id)
    if user:
        USER_CACHE[user_id] = user
    return user


def invalidate_user_cache(user_id: int):
    USER_CACHE.pop(user_id, None)


async def get_cached_setting(key: str, default: str = ""):
    if key in SETTINGS_CACHE:
        return SETTINGS_CACHE[key]
    val = await db.get_setting(key)
    if val is None:
        val = default
    SETTINGS_CACHE[key] = val
    return val


async def update_cached_setting(key: str, val: str):
    SETTINGS_CACHE[key] = val
    await db.set_setting(key, val)


async def get_active_operator() -> str:
    return await get_cached_setting("buy_operator", DEFAULT_OPERATOR)


async def get_active_max_price() -> float:
    val = await get_cached_setting("buy_max_price", str(DEFAULT_MAX_PRICE))
    try:
        return float(val)
    except Exception:
        return DEFAULT_MAX_PRICE


async def get_active_prefixes() -> list:
    val = await get_cached_setting("buy_excluded_prefixes", json.dumps(DEFAULT_PREFIXES))
    try:
        return json.loads(val)
    except Exception:
        return DEFAULT_PREFIXES


def is_prefix_excluded(phone: str, prefixes: list) -> bool:
    if not phone:
        return False
    clean_p = re.sub(r"[^\d]", "", str(phone))
    for pref in prefixes:
        clean_pref = re.sub(r"[^\d]", "", str(pref))
        if clean_pref and clean_p.startswith(clean_pref):
            return True
    return False


# --- Bangladesh Timezone (UTC+6) Daily, Yesterday & Last OTP Tracker ---
def get_bd_now() -> datetime:
    return datetime.now(BD_TZ)


def get_bd_date_keys() -> tuple[str, str]:
    now_bd = get_bd_now()
    today_str = now_bd.strftime("%Y-%m-%d")
    yesterday_str = (now_bd - timedelta(days=1)).strftime("%Y-%m-%d")
    return today_str, yesterday_str


async def record_bd_user_otp(user_id: int) -> int:
    """Records OTP strictly by Bangladesh Standard Time (resets 12:00 AM BD)."""
    now_bd = get_bd_now()
    today_str = now_bd.strftime("%Y-%m-%d")
    last_time_str = now_bd.strftime("%I:%M %p BD")
    USER_LAST_OTP_TIME[user_id] = last_time_str
    touch_user_activity(user_id)

    key = f"bd_otp_{today_str}_{user_id}"
    last_key = f"bd_last_otp_{user_id}"
    try:
        raw = await db.get_setting(key)
        curr = int(raw) if raw is not None else 0
    except Exception:
        curr = 0
    new_val = curr + 1
    await asyncio.gather(
        db.set_setting(key, str(new_val)),
        db.set_setting(last_key, last_time_str),
        return_exceptions=True,
    )
    try:
        await db.record_user_daily_otp(user_id)
    except Exception:
        pass
    return new_val


async def get_bd_user_otp_stats(user_id: int) -> tuple[int, int, str]:
    """Returns (today_otps_bd, yesterday_otps_bd, last_otp_time_str)."""
    today_str, yesterday_str = get_bd_date_keys()
    today_key = f"bd_otp_{today_str}_{user_id}"
    yest_key = f"bd_otp_{yesterday_str}_{user_id}"
    last_key = f"bd_last_otp_{user_id}"
    try:
        t_raw, y_raw, l_raw = await asyncio.gather(
            db.get_setting(today_key),
            db.get_setting(yest_key),
            db.get_setting(last_key),
            return_exceptions=True,
        )
        t_val = int(t_raw) if isinstance(t_raw, (str, int)) and str(t_raw).isdigit() else 0
        y_val = int(y_raw) if isinstance(y_raw, (str, int)) and str(y_raw).isdigit() else 0
        if t_val == 0 and t_raw is None:
            try:
                fallback_val = await db.get_user_daily_otp(user_id)
                t_val = int(fallback_val or 0)
            except Exception:
                t_val = 0

        last_str = USER_LAST_OTP_TIME.get(user_id)
        if not last_str and isinstance(l_raw, str) and l_raw.strip():
            last_str = l_raw.strip()
            USER_LAST_OTP_TIME[user_id] = last_str
        return t_val, y_val, (last_str or "Never")
    except Exception:
        return 0, 0, "Never"


async def auto_cancel_bad_number_worker(client: HeroSMSClient, aid: str, phone: str, user_id: int):
    await asyncio.sleep(125)
    try:
        r = await asyncio.wait_for(client.set_status(aid, 8), timeout=8.0)
        if (isinstance(r, str) and ("CANCEL" in r)) or (
            isinstance(r, dict) and r.get("status") == "success"
        ):
            await db.delete_activation(aid)
    except Exception as e:
        logging.warning(f"Auto-cancel worker error for {aid}: {e}")


async def forward_to_log_group(bot, user_id: int, phone: str, aid: str, code: str):
    clean_p = str(phone).lstrip("+").strip()
    now_bd_str = get_bd_now().strftime("%I:%M:%S %p BD")

    daily_count = await record_bd_user_otp(user_id)
    user = await get_cached_user(user_id)

    if user:
        name_str = html.escape(str(user.get("full_name") or "User"))
        user_mention = f"@{user['username']}" if user.get("username") else "No Username"
        user_label = f"<b>{name_str}</b> ({user_mention})"
    else:
        user_label = "<b>User</b>"

    group_msg = (
        f"{EMOJI_USER} <b>User:</b> {user_label}\n"
        f"{EMOJI_ID} <b>User ID:</b> <code>{user_id}</code>\n\n"
        f"{EMOJI_FLAG} <b>Number:</b> <code>+{clean_p}</code>\n"
        f"{EMOJI_CARD} <b>Activation ID:</b> <code>{aid}</code>\n\n"
        f"{EMOJI_CLOCK} <b>Time:</b> {now_bd_str}\n"
        f"{EMOJI_CHART} <b>Today OTPs (BD):</b> <b>{daily_count}</b>"
    )
    try:
        await bot.send_message(
            OTP_LOG_GROUP_ID,
            group_msg,
            reply_markup=kb.otp_copy_menu(code),
            parse_mode="HTML",
        )
    except Exception as e:
        logging.error(f"Failed to post in OTP log group {OTP_LOG_GROUP_ID}: {e}")


def format_tg_status(raw_status: any) -> tuple:
    if raw_status is None:
        return f"{EMOJI_WARN} Check Failed", False

    if isinstance(raw_status, bool):
        st = "occupied" if raw_status is True else "unoccupied"
    elif isinstance(raw_status, dict):
        st = str(
            raw_status.get("status")
            or raw_status.get("result")
            or raw_status.get("msg")
            or ""
        ).strip().lower()
    else:
        st = str(raw_status).strip().lower()

    if "api_error" in st or "check_failed" in st or not st:
        return f"{EMOJI_WARN} Check Failed", False

    fresh_signals = [
        "unoccupied", "not_registered", "unregistered",
        "free", "fresh", "available", "false", "0"
    ]
    if any(w in st for w in fresh_signals):
        if "banned" in st and not any(neg in st for neg in ["not", "un", "no", "non", "false"]):
            return f"{EMOJI_BAN} Banned", False
        return f"{EMOJI_TICK} Fresh", True

    if any(w in st for w in ["flood", "locked", "lock", "wait", "restricted", "2fa"]):
        return f"{EMOJI_LOCK} Locked", False
    if any(w in st for w in ["occupied", "registered", "taken", "used", "true", "1"]):
        return f"{EMOJI_CROSS} Registered", False
    if "banned" in st or "ban" in st:
        return f"{EMOJI_BAN} Banned", False

    clean = re.sub(r"phone_number_", "", st, flags=re.IGNORECASE).replace("_", " ").strip().title()
    return f"{EMOJI_WARN} {clean}", False


async def is_allowed(user_id: int) -> bool:
    touch_user_activity(user_id)
    if user_id == ADMIN_ID:
        return True

    user = await get_cached_user(user_id)
    if not user or user.get("is_banned") or not user.get("is_approved"):
        return False

    exp = user.get("expiry_date")
    if exp and exp != "LIFETIME":
        try:
            exp_date = datetime.strptime(exp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > exp_date:
                await db.set_approval_status(user_id, False)
                invalidate_user_cache(user_id)
                bot = get_bot_instance()
                if bot:
                    await bot.send_message(
                        user_id,
                        f"{EMOJI_WARN} <b>Your Subscription Has Expired!</b>\n\nPlease contact Admin to renew your access.",
                        parse_mode="HTML",
                    )
                return False
        except Exception:
            pass

    maintenance = await get_cached_setting("maintenance", "0")
    if maintenance == "1":
        return False
    return True


async def background_check_and_update(
    bot,
    chat_id: int,
    message_id: int,
    aid: str,
    phone: str,
    cost_str: str,
    client: HeroSMSClient,
    user_id: int,
):
    try:
        check_res = await asyncio.wait_for(check_telegram_numbers([phone]), timeout=12.0)
        badge = "Fresh"
        is_fresh = True
        status_emoji = EMOJI_TICK

        if isinstance(check_res, dict):
            badge, is_fresh = format_tg_status(
                check_res.get(f"+{phone}") or check_res.get(phone)
            )
            if is_fresh:
                status_emoji = EMOJI_TICK
            elif any(x in badge for x in ["Banned", "Ban"]):
                status_emoji = EMOJI_BAN
            elif any(x in badge for x in ["Registered", "Occupied"]):
                status_emoji = EMOJI_CROSS
            elif any(x in badge for x in ["Locked", "Flood"]):
                status_emoji = EMOJI_LOCK
            else:
                status_emoji = EMOJI_WARN

        row = await db.get_activation(aid)
        if not row:
            return

        card_text = (
            f"{EMOJI_FLAG} <b>Number:</b> <code>+{phone}</code> {status_emoji}\n"
            f"{EMOJI_CARD} <b>Rate:</b> <code>{cost_str}</code>\n\n"
            f"{EMOJI_CARD} <b>OTP:</b> <b>Waiting for SMS...</b>"
        )
        try:
            await bot.edit_message_text(
                text=card_text,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=kb.number_action_menu(aid),
                parse_mode="HTML",
            )
        except Exception:
            pass

        if not is_fresh and any(x in badge for x in ["Registered", "Banned", "Locked"]):
            asyncio.create_task(auto_cancel_bad_number_worker(client, aid, phone, user_id))
    except Exception as e:
        logging.warning(f"Background check error for {phone}: {e}")


async def finalize_otp_delivery(
    bot,
    aid: str,
    user_id: int,
    phone: str,
    msg_id: int,
    cost_str: str,
    code: str,
    client: HeroSMSClient = None,
):
    if aid in PROCESSING_AIDS:
        return False
    PROCESSING_AIDS.add(aid)
    try:
        row = await db.get_activation(aid)
        if not row:
            return False

        await db.delete_activation(aid)

        rate_line = f"{EMOJI_CARD} <b>Rate:</b> <code>{cost_str}</code>\n\n" if cost_str else ""
        text = (
            f"{EMOJI_FLAG} <b>Number:</b> <code>+{phone}</code>\n"
            f"{rate_line}"
            f"{EMOJI_CARD} <b>OTP:</b> <b>{code}</b>"
        )
        if bot:
            if msg_id:
                try:
                    await bot.edit_message_text(
                        text=text,
                        chat_id=user_id,
                        message_id=msg_id,
                        reply_markup=kb.otp_copy_menu(code),
                        parse_mode="HTML",
                    )
                except Exception:
                    await bot.send_message(
                        user_id,
                        text,
                        reply_markup=kb.otp_copy_menu(code),
                        parse_mode="HTML",
                    )
            else:
                await bot.send_message(
                    user_id,
                    text,
                    reply_markup=kb.otp_copy_menu(code),
                    parse_mode="HTML",
                )

        await db.increment_user_stats(user_id, otps=1)
        if bot:
            await forward_to_log_group(bot, user_id, phone, aid, code)

        if client is None:
            user = await get_cached_user(user_id)
            if user and user.get("api_key"):
                client = HeroSMSClient(user["api_key"])
        if client:
            try:
                await asyncio.wait_for(client.set_status(aid, 6), timeout=6.0)
            except Exception:
                pass
        return True
    finally:
        PROCESSING_AIDS.discard(aid)


async def handle_herosms_webhook(request):
    data = {}
    try:
        if request.method == "POST":
            try:
                data = await request.json()
            except Exception:
                data = dict(await request.post())
        if not data:
            data = dict(request.query)
    except Exception:
        data = dict(request.query)

    action = data.get("action")
    aid = data.get("activationId") or data.get("id") or data.get("activation_id")
    raw_code = data.get("code") or data.get("smsCode") or data.get("text") or data.get("sms")

    if not action or not aid:
        return web.Response(text="Missing parameters", status=400)

    if (action == "STATUS_OK" or "STATUS_OK" in str(action)) and raw_code:
        match = re.search(r"\b\d{4,6}\b", str(raw_code))
        code = match.group(0) if match else str(raw_code).strip()
        aid_str = str(aid)

        row = await db.get_activation(aid_str)
        if row:
            bot = get_bot_instance()
            try:
                await finalize_otp_delivery(
                    bot=bot,
                    aid=aid_str,
                    user_id=row["user_id"],
                    phone=row["phone"],
                    msg_id=row["message_id"],
                    cost_str=row.get("cost") or "",
                    code=code,
                )
            except Exception as e:
                logging.error(f"Failed to process webhook OTP for {row['user_id']}: {e}")
        return web.Response(text="OK")
    return web.Response(text="Ignored")


async def poll_sms(bot, chat_id: int, activation_id: str, phone: str, client: HeroSMSClient):
    # 300 * 4s = 1200 seconds = Full 20 Minutes Polling
    for _ in range(300):
        await asyncio.sleep(4)
        row = await db.get_activation(activation_id)
        if not row:
            return

        try:
            res = await asyncio.wait_for(client.get_status(activation_id), timeout=8.0)
            if isinstance(res, str):
                if res.startswith("STATUS_OK:"):
                    code = res.split(":", 1)[1].strip()
                    await finalize_otp_delivery(
                        bot=bot,
                        aid=activation_id,
                        user_id=chat_id,
                        phone=phone,
                        msg_id=row["message_id"],
                        cost_str=row.get("cost") or "",
                        code=code,
                        client=client,
                    )
                    return
                elif res.startswith("STATUS_CANCEL"):
                    await db.delete_activation(activation_id)
                    return
        except Exception:
            pass


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        await state.clear()
        uid = message.from_user.id
        touch_user_activity(uid)
        uname = message.from_user.username
        fname = message.from_user.full_name

        is_appr = 1 if uid == ADMIN_ID else 0
        await db.add_user(uid, uname, fname, is_approved=is_appr)
        if uid == ADMIN_ID:
            await db.set_user_subscription(ADMIN_ID, days=None)
        invalidate_user_cache(uid)

        user = await get_cached_user(uid)
        if user and user.get("is_banned"):
            await message.answer(
                f"{EMOJI_BAN} <b>Access Denied:</b> You are banned from using this bot.",
                parse_mode="HTML",
            )
            return

        if not user or not user.get("is_approved"):
            await message.answer(
                f"{EMOJI_LOCK} <b>Access Restricted!</b>\n\n"
                "This is a private paid bot. Your approval request has been forwarded to the <b>Admin</b>.",
                parse_mode="HTML",
                reply_markup=ReplyKeyboardRemove(),
            )
            bot = get_bot_instance()
            if bot:
                username_str = f"@{uname}" if uname else "No Username"
                alert_text = (
                    f"{EMOJI_SIREN} <b>New Approval Request!</b>\n\n"
                    f"{EMOJI_USER} <b>Name:</b> {html.escape(fname or 'User')}\n"
                    f"{EMOJI_PLANE} <b>Username:</b> {username_str}\n"
                    f"{EMOJI_CARD} <b>User ID:</b> <code>{uid}</code>\n\n"
                    "<b>Select duration to approve:</b>"
                )
                await bot.send_message(
                    ADMIN_ID, alert_text, reply_markup=kb.approval_duration_menu(uid), parse_mode="HTML"
                )
            return

        if not await is_allowed(uid):
            return

        maintenance = await get_cached_setting("maintenance", "0")
        if maintenance == "1" and uid != ADMIN_ID:
            return await message.answer(
                f"{EMOJI_WARN} <b>Maintenance Mode:</b> Bot is currently under maintenance. Contact Admin.",
                parse_mode="HTML",
            )

        if not user.get("api_key"):
            await message.answer(
                f"{EMOJI_TICK} <b>Welcome to Premium Bot!</b>\n\nPlease send your <b>Activation API Key</b> to get started:",
                reply_markup=ReplyKeyboardRemove(),
                parse_mode="HTML",
            )
            await state.set_state(BotStates.waiting_for_api_key)
        else:
            await message.answer(
                f"{EMOJI_TICK} <b>Welcome Back!</b> Select an option below:",
                reply_markup=kb.main_reply_menu(),
                parse_mode="HTML",
            )


@router.callback_query(F.data.startswith("appr_"))
async def cb_approval_action(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return await callback.answer("Unauthorized", show_alert=True)

    parts = callback.data.split("_")
    target_id = int(parts[1])
    action = parts[2]

    if action == "reject":
        await db.set_approval_status(target_id, False)
        invalidate_user_cache(target_id)
        await callback.message.edit_text(
            callback.message.html_text + f"\n\n<b>STATUS: REJECTED {EMOJI_CROSS}</b>",
            parse_mode="HTML",
        )
        return await callback.answer("User Rejected")

    days_map = {"1": 1, "3": 3, "7": 7, "30": 30, "life": None}
    days = days_map.get(action)
    await db.set_user_subscription(target_id, days=days)
    invalidate_user_cache(target_id)

    exp_label = f"{days} Day{'s' if days > 1 else ''}" if days else "Lifetime"
    await callback.message.edit_text(
        callback.message.html_text + f"\n\n<b>STATUS: APPROVED ({exp_label}) {EMOJI_TICK}</b>",
        parse_mode="HTML",
    )
    await callback.answer(f"Approved for {exp_label}!")

    bot = get_bot_instance()
    if bot:
        try:
            await bot.send_message(
                target_id,
                f"{EMOJI_TICK} <b>Congratulations!</b>\n\n"
                f"Your account has been approved by Admin for <b>{exp_label}</b>!\n"
                f"Please send your <b>Activation API Key</b> to start using the bot:",
                reply_markup=ReplyKeyboardRemove(),
                parse_mode="HTML",
            )
        except Exception:
            pass


@router.message(BotStates.waiting_for_api_key)
async def process_api_key(message: Message, state: FSMContext):
    if not await is_allowed(message.from_user.id):
        await state.clear()
        return await message.answer(
            f"{EMOJI_LOCK} <b>Access Denied:</b> You are not approved yet.", parse_mode="HTML"
        )

    text = message.text.strip()
    if text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Action Cancelled.</b>", parse_mode="HTML"
        )

    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        api_key = text.strip("\"'").strip()
        client = HeroSMSClient(api_key)
        try:
            balance = await asyncio.wait_for(client.get_balance(), timeout=6.0)
        except Exception:
            balance = None

        if balance is not None:
            await db.update_api_key(message.from_user.id, api_key)
            invalidate_user_cache(message.from_user.id)
            await state.clear()
            await message.answer(
                f"{EMOJI_TICK} <b>API Key Saved Successfully!</b>\n"
                f"{EMOJI_CARD} <b>Current Balance:</b> <code>{balance:.4f} USD</code>",
                reply_markup=kb.main_reply_menu(),
                parse_mode="HTML",
            )
        else:
            await message.answer(
                f"{EMOJI_CROSS} <b>Invalid API Key!</b> Please check and try again.",
                parse_mode="HTML",
            )


@router.callback_query(F.data == "menu_main")
async def cb_menu_main(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    if not await is_allowed(callback.from_user.id):
        return
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.message.answer(
        f"{EMOJI_PLANE} <b>Main Menu:</b> Select an option below:",
        reply_markup=kb.main_reply_menu(),
        parse_mode="HTML",
    )


@router.message(F.text == "Profile")
async def text_profile(message: Message):
    if not await is_allowed(message.from_user.id):
        return
    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        user = await get_cached_user(message.from_user.id)
        if not user or not user.get("api_key"):
            return await message.answer(
                f"{EMOJI_WARN} Set your <b>API Key</b> first with /start", parse_mode="HTML"
            )
        client = HeroSMSClient(user["api_key"])
        try:
            balance = await asyncio.wait_for(client.get_balance(), timeout=5.0)
        except Exception:
            balance = None
        bal_str = f"<code>{balance:.4f} USD</code>" if balance is not None else "<code>N/A</code>"
        exp_str = user.get("expiry_date") or "Lifetime"
        daily_otp, yest_otp, last_otp = await get_bd_user_otp_stats(message.from_user.id)
        text = (
            f"{EMOJI_USER} <b>Account Profile</b>\n\n"
            f"{EMOJI_CARD} <b>Balance:</b> {bal_str}\n"
            f"{EMOJI_PLANE} <b>Subscription Expiry:</b> <code>{exp_str}</code>\n"
            f"{EMOJI_KEY} <b>API Key:</b> <code>{user['api_key'][:12]}...</code>\n"
            f"{EMOJI_BOX} <b>Total Purchased:</b> <b>{user.get('total_purchased', 0)}</b>\n"
            f"{EMOJI_CHART} <b>Today OTPs (BD):</b> <b>{daily_otp}</b> | Yesterday: <b>{yest_otp}</b> | Lifetime: <b>{user.get('total_otps', 0)}</b>\n"
            f"{EMOJI_CLOCK} <b>Last OTP:</b> <code>{last_otp}</code>"
        )
        await message.answer(text, reply_markup=kb.profile_menu(), parse_mode="HTML")


@router.callback_query(F.data == "profile_change_key")
async def cb_change_key(callback: CallbackQuery, state: FSMContext):
    if not await is_allowed(callback.from_user.id):
        return
    await callback.message.edit_text(
        f"{EMOJI_KEY} Please send your new <b>Activation API Key</b>:",
        reply_markup=kb.back_button(),
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_api_key)


@router.message(F.text == "Balance")
async def text_balance(message: Message):
    if not await is_allowed(message.from_user.id):
        return
    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        user = await get_cached_user(message.from_user.id)
        if not user or not user.get("api_key"):
            return await message.answer(
                f"{EMOJI_WARN} Set your <b>API Key</b> first.", parse_mode="HTML"
            )
        client = HeroSMSClient(user["api_key"])
        try:
            balance = await asyncio.wait_for(client.get_balance(), timeout=5.0)
        except Exception:
            balance = None
        if balance is not None:
            alert = (
                f"\n{EMOJI_WARN} <b>Warning:</b> Balance is below $0.50! Please recharge."
                if balance < 0.50
                else ""
            )
            await message.answer(
                f"{EMOJI_CARD} <b>Balance:</b> <code>{balance:.4f} USD</code>{alert}",
                parse_mode="HTML",
            )
        else:
            await message.answer(
                f"{EMOJI_CROSS} <b>Error fetching balance.</b> Please try again.",
                parse_mode="HTML",
            )


async def buy_single_number_process(
    bot,
    user_id: int,
    chat_id: int,
    service: str,
    country_id: int,
    client: HeroSMSClient,
) -> tuple[bool, float]:
    """Returns (success: bool, cost_amount: float)."""
    touch_user_activity(user_id)
    active_op, active_price, excluded_prefixes = await asyncio.gather(
        get_active_operator(),
        get_active_max_price(),
        get_active_prefixes(),
    )

    phone_exception_str = ",".join(excluded_prefixes[:20]) if excluded_prefixes else None
    try:
        init_bal = await asyncio.wait_for(client.get_balance(), timeout=4.0)
    except Exception:
        init_bal = None

    max_retries = 3
    res = None
    aid = ""
    phone = "Unknown"
    for attempt in range(max_retries):
        try:
            res = await asyncio.wait_for(
                client.get_number(
                    service=service,
                    country=country_id,
                    max_price=active_price,
                    phone_exception=phone_exception_str,
                    operator=active_op,
                ),
                timeout=6.0,
            )
        except Exception:
            return False, 0.0

        if not isinstance(res, dict) or "activationId" not in res:
            return False, 0.0

        aid = str(res["activationId"])
        phone = str(res.get("phoneNumber", "Unknown"))

        if is_prefix_excluded(phone, excluded_prefixes):
            try:
                await asyncio.wait_for(client.set_status(aid, 8), timeout=5.0)
            except Exception:
                pass
            await asyncio.sleep(0.2)
            continue

        break
    else:
        return False, 0.0

    await db.increment_user_stats(user_id, purchased=1)

    cost_val = res.get("cost")
    if cost_val is not None and str(cost_val).strip() != "":
        cost_num = float(cost_val)
        cost_str = f"${cost_num:.3f}"
    else:
        try:
            curr_bal = await asyncio.wait_for(client.get_balance(), timeout=4.0)
        except Exception:
            curr_bal = None
        if init_bal is not None and curr_bal is not None and (init_bal - curr_bal) > 0:
            cost_num = float(init_bal - curr_bal)
            cost_str = f"${cost_num:.3f}"
        else:
            cost_num = float(active_price)
            cost_str = f"${cost_num:.3f}"

    msg = await bot.send_message(
        chat_id,
        f"{EMOJI_FLAG} <b>Number:</b> <code>+{phone}</code>\n"
        f"{EMOJI_CARD} <b>Rate:</b> <code>{cost_str}</code>\n\n"
        f"{EMOJI_CARD} <b>OTP:</b> <b>Waiting for SMS...</b>",
        reply_markup=kb.number_action_menu(aid),
        parse_mode="HTML",
    )

    await db.save_activation(aid, user_id, phone, msg.message_id, cost=cost_str)

    asyncio.create_task(
        background_check_and_update(
            bot, chat_id, msg.message_id, aid, phone, cost_str, client, user_id
        )
    )
    asyncio.create_task(poll_sms(bot, chat_id, aid, phone, client))

    return True, cost_num


@router.callback_query(F.data.startswith("refresh_"))
async def cb_refresh_sms(callback: CallbackQuery):
    touch_user_activity(callback.from_user.id)
    aid = callback.data[len("refresh_"):]
    user = await get_cached_user(callback.from_user.id)
    if not user or not user.get("api_key"):
        return
    async with ChatActionSender.typing(bot=callback.bot, chat_id=callback.message.chat.id):
        client = HeroSMSClient(user["api_key"])
        try:
            res = await asyncio.wait_for(client.get_status(aid), timeout=6.0)
        except Exception:
            return await callback.answer("API Timeout. Try again.", show_alert=True)

        if isinstance(res, str):
            if res.startswith("STATUS_OK:"):
                code = res.split(":", 1)[1].strip()
                row = await db.get_activation(aid)
                phone = row["phone"] if row else "Unknown"
                cost_str = row.get("cost") if row else ""
                msg_id = row["message_id"] if row else callback.message.message_id

                delivered = await finalize_otp_delivery(
                    bot=callback.bot,
                    aid=aid,
                    user_id=callback.from_user.id,
                    phone=phone,
                    msg_id=msg_id,
                    cost_str=cost_str or "",
                    code=code,
                    client=client,
                )
                if not delivered and not row:
                    rate_line = f"{EMOJI_CARD} <b>Rate:</b> <code>{cost_str}</code>\n\n" if cost_str else ""
                    await callback.message.edit_text(
                        f"{EMOJI_FLAG} <b>Number:</b> <code>+{phone}</code>\n"
                        f"{rate_line}"
                        f"{EMOJI_CARD} <b>OTP:</b> <b>{code}</b>",
                        reply_markup=kb.otp_copy_menu(code),
                        parse_mode="HTML",
                    )
                await callback.answer("OTP Received!")
            elif res.startswith("STATUS_WAIT_CODE"):
                await callback.answer("Still waiting for OTP...", show_alert=True)
            elif res.startswith("STATUS_CANCEL"):
                await db.delete_activation(aid)
                await callback.message.edit_text(
                    f"{EMOJI_CROSS} <b>Activation Cancelled.</b>", parse_mode="HTML"
                )
            else:
                await callback.answer(f"Status: {res}", show_alert=True)
        else:
            await callback.answer("Error checking status.", show_alert=True)


@router.callback_query(F.data.startswith("single_cancel_"))
async def cb_cancel_single(callback: CallbackQuery):
    touch_user_activity(callback.from_user.id)
    aid = callback.data[len("single_cancel_"):]
    user = await get_cached_user(callback.from_user.id)
    if not user or not user.get("api_key"):
        return
    client = HeroSMSClient(user["api_key"])
    try:
        res = await asyncio.wait_for(client.set_status(aid, 8), timeout=6.0)
    except Exception:
        return await callback.answer("API Timeout. Try again.", show_alert=True)

    if isinstance(res, str) and (res.startswith("ACCESS_CANCEL") or res.startswith("STATUS_CANCEL")):
        await db.delete_activation(aid)
        await callback.message.edit_text(
            f"{EMOJI_TICK} <b>Cancelled.</b> Balance refunded.", parse_mode="HTML"
        )
    elif isinstance(res, str) and "EARLY_CANCEL_DENIED" in res:
        await callback.answer(
            "Cannot cancel within first 2 minutes. Auto-refund worker active.", show_alert=True
        )
    else:
        err = res.get("title", str(res)) if isinstance(res, dict) else str(res)
        await callback.answer(f"Error: {err}", show_alert=True)


@router.message(F.text == "Bulk Buy Numbers")
async def text_bulk_buy(message: Message, state: FSMContext):
    if not await is_allowed(message.from_user.id):
        return
    user = await get_cached_user(message.from_user.id)
    if not user or not user.get("api_key"):
        return await message.answer(
            f"{EMOJI_WARN} Please send your <b>Activation API Key</b> first.", parse_mode="HTML"
        )
    await message.answer(
        f"{EMOJI_BOX} <b>Bulk Purchase</b>\n\nEnter the quantity of numbers to buy (<b>1–50</b>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_bulk_amount)


@router.message(BotStates.waiting_for_bulk_amount)
async def process_bulk_amount(message: Message, state: FSMContext):
    text = message.text.strip()
    if text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Bulk Buy Cancelled.</b>", parse_mode="HTML"
        )

    try:
        amount = int(text)
        if amount < 1 or amount > 50:
            raise ValueError
    except Exception:
        await message.answer(
            f"{EMOJI_WARN} Enter a valid number between <b>1</b> and <b>50</b>.",
            parse_mode="HTML",
        )
        return

    await state.clear()
    user = await get_cached_user(message.from_user.id)
    if not user or not user.get("api_key"):
        return await message.answer(
            f"{EMOJI_WARN} Please set your <b>API Key</b> first.", parse_mode="HTML"
        )

    client = HeroSMSClient(user["api_key"])
    await message.answer(
        f"{EMOJI_PLANE} <b>Starting Bulk Purchase:</b> Ordering <b>{amount}</b> numbers...",
        parse_mode="HTML",
    )

    delivered_count = 0
    total_cost = 0.0
    for i in range(amount):
        success, item_cost = await buy_single_number_process(
            message.bot,
            message.from_user.id,
            message.chat.id,
            TG_SERVICE,
            COLOMBIA_ID,
            client,
        )
        if success:
            delivered_count += 1
            total_cost += item_cost
        else:
            break
        await asyncio.sleep(0.08)

    cost_line = f"\n{EMOJI_CARD} <b>Total Cost:</b> <code>${total_cost:.3f}</code>"
    if delivered_count == amount:
        await message.answer(
            f"{EMOJI_TICK} <b>Order Completed:</b> Successfully purchased all <b>{delivered_count}/{amount}</b> numbers!{cost_line}",
            parse_mode="HTML",
        )
    else:
        failed_count = amount - delivered_count
        await message.answer(
            f"{EMOJI_WARN} <b>Order Finished:</b> Delivered <b>{delivered_count}/{amount}</b> numbers (Stock unavailable or limit reached: <b>{failed_count}</b> failed).{cost_line}",
            parse_mode="HTML",
        )


@router.message(F.text == "Active Numbers")
async def text_active_numbers(message: Message):
    if not await is_allowed(message.from_user.id):
        return
    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        user = await get_cached_user(message.from_user.id)
        if not user or not user.get("api_key"):
            return await message.answer(
                f"{EMOJI_WARN} Set your <b>API Key</b> first.", parse_mode="HTML"
            )
        client = HeroSMSClient(user["api_key"])
        try:
            res = await asyncio.wait_for(client.get_active_activations(), timeout=6.0)
        except Exception:
            return await message.answer(
                f"{EMOJI_WARN} <b>API Timeout</b> fetching active numbers.", parse_mode="HTML"
            )

        if not (isinstance(res, dict) and res.get("status") == "success"):
            err = res.get("title", str(res)) if isinstance(res, dict) else str(res)
            return await message.answer(
                f"{EMOJI_CROSS} <b>Error:</b> {html.escape(err)}", parse_mode="HTML"
            )

        activations = res.get("data", [])
        if not activations:
            return await message.answer(
                f"{EMOJI_WARN} <b>No active numbers.</b>", parse_mode="HTML"
            )

        await message.answer(
            f"{EMOJI_ID} <b>Active Numbers ({len(activations)}):</b>",
            reply_markup=kb.active_numbers_menu(activations),
            parse_mode="HTML",
        )


@router.callback_query(F.data == "cancel_all_active")
async def cb_cancel_all_active(callback: CallbackQuery):
    if not await is_allowed(callback.from_user.id):
        return
    user = await get_cached_user(callback.from_user.id)
    client = HeroSMSClient(user["api_key"])
    try:
        res = await asyncio.wait_for(client.get_active_activations(), timeout=6.0)
    except Exception:
        return await callback.answer("API Timeout.", show_alert=True)

    if not (isinstance(res, dict) and res.get("status") == "success"):
        return await callback.answer("Failed to fetch active numbers.", show_alert=True)
    activations = res.get("data", [])
    if not activations:
        return await callback.answer("No active numbers to cancel.", show_alert=True)

    await callback.message.edit_text(
        f"{EMOJI_CLOCK} Cancelling <b>{len(activations)}</b> numbers... please wait.",
        parse_mode="HTML",
    )

    async def cancel_one(act):
        aid = str(act.get("activationId", ""))
        if not aid:
            return False
        try:
            r = await asyncio.wait_for(client.set_status(aid, 8), timeout=6.0)
            if (isinstance(r, str) and ("CANCEL" in r)) or (
                isinstance(r, dict) and r.get("status") == "success"
            ):
                await db.delete_activation(aid)
                return True
        except Exception:
            pass
        return False

    results = await asyncio.gather(*[cancel_one(a) for a in activations])
    ok = sum(1 for x in results if x)
    await callback.message.edit_text(
        f"{EMOJI_TICK} Cancelled <b>{ok}/{len(activations)}</b> numbers. Balance refunded.",
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("active_cancel_"))
async def cb_active_cancel(callback: CallbackQuery):
    touch_user_activity(callback.from_user.id)
    aid = callback.data[len("active_cancel_"):]
    user = await get_cached_user(callback.from_user.id)
    client = HeroSMSClient(user["api_key"])
    try:
        r = await asyncio.wait_for(client.set_status(aid, 8), timeout=6.0)
    except Exception:
        return await callback.answer("API Timeout.", show_alert=True)

    if isinstance(r, str) and ("CANCEL" in r):
        await db.delete_activation(aid)
        await callback.answer("Cancelled!", show_alert=True)
        res = await client.get_active_activations()
        if isinstance(res, dict) and res.get("status") == "success":
            acts = res.get("data", [])
            if not acts:
                await callback.message.edit_text(
                    f"{EMOJI_WARN} <b>No active numbers left.</b>", parse_mode="HTML"
                )
            else:
                await callback.message.edit_reply_markup(reply_markup=kb.active_numbers_menu(acts))
    elif isinstance(r, str) and "EARLY_CANCEL_DENIED" in r:
        await callback.answer("Cannot cancel within first 2 minutes.", show_alert=True)
    else:
        await callback.answer("Failed to cancel.", show_alert=True)


@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        f"{EMOJI_KEY} <b>Admin Control Panel Activated!</b>\n\nKeyboard switched to Admin tools:",
        reply_markup=kb.admin_reply_menu(),
        parse_mode="HTML",
    )


@router.message(F.text == "Back to User Menu")
async def back_to_user_menu(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        f"{EMOJI_PLANE} <b>Switched back to User Menu:</b>",
        reply_markup=kb.main_reply_menu(),
        parse_mode="HTML",
    )


@router.message(F.text == "Buy Config (Operator/Price)")
async def admin_buy_config(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    current_op = await get_active_operator()
    current_price = await get_active_max_price()
    text = (
        f"{EMOJI_KEY} <b>Live Purchase Configuration:</b>\n\n"
        f"{EMOJI_FLAG} <b>Target Operator:</b> <code>{current_op.upper()}</code>\n"
        f"{EMOJI_CARD} <b>Maximum Price:</b> <code>${current_price:.3f}</code>\n\n"
        f"Click below to change instantly:"
    )
    await message.answer(
        text, reply_markup=kb.admin_config_menu(current_op, current_price), parse_mode="HTML"
    )


@router.callback_query(F.data.startswith("cfg_op_"))
async def cb_config_quick_operator(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return await callback.answer("Unauthorized", show_alert=True)
    op = callback.data[len("cfg_op_"):]
    await update_cached_setting("buy_operator", op)
    await callback.answer(f"Operator set to: {op.upper()}", show_alert=True)
    current_price = await get_active_max_price()
    text = (
        f"{EMOJI_KEY} <b>Live Purchase Configuration:</b>\n\n"
        f"{EMOJI_FLAG} <b>Target Operator:</b> <code>{op.upper()}</code>\n"
        f"{EMOJI_CARD} <b>Maximum Price:</b> <code>${current_price:.3f}</code>\n\n"
        f"Click below to change instantly:"
    )
    await callback.message.edit_text(
        text, reply_markup=kb.admin_config_menu(op, current_price), parse_mode="HTML"
    )


@router.callback_query(F.data == "cfg_set_operator")
async def cb_cfg_set_op_manual(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await callback.message.edit_text(
        f"{EMOJI_KEY} Send the operator code (e.g. <code>claro</code>, <code>movistar</code>, <code>tigo</code>, or <code>any</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_operator)


@router.message(BotStates.waiting_for_operator)
async def process_manual_operator(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip().lower()
    if text in ["cancel", "back"] or message.text.strip() in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Operator setting cancelled.</b>", parse_mode="HTML"
        )

    await update_cached_setting("buy_operator", text)
    await state.clear()
    await message.answer(
        f"{EMOJI_TICK} Purchase operator updated to: <b>{text.upper()}</b>", parse_mode="HTML"
    )


@router.callback_query(F.data == "cfg_set_price")
async def cb_cfg_set_price(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await callback.message.edit_text(
        f"{EMOJI_CARD} Send the new <b>Max Price</b> in USD (e.g. <code>0.145</code>, <code>0.20</code>, <code>0.41</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_max_price)


@router.message(BotStates.waiting_for_max_price)
async def process_manual_max_price(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Max price update cancelled.</b>", parse_mode="HTML"
        )
    try:
        val = float(text)
        if val <= 0:
            raise ValueError
    except Exception:
        return await message.answer(
            f"{EMOJI_WARN} Please send a valid positive number:", parse_mode="HTML"
        )

    await update_cached_setting("buy_max_price", str(val))
    await state.clear()
    await message.answer(
        f"{EMOJI_TICK} Max purchase price set to: <b>${val:.3f}</b>", parse_mode="HTML"
    )


@router.callback_query(F.data == "menu_admin_close")
async def cb_admin_menu_close(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    try:
        await callback.message.delete()
    except Exception:
        pass


@router.message(F.text == "Manage Excluded Prefixes")
async def admin_manage_prefixes(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    prefixes = await get_active_prefixes()
    pref_str = ", ".join([f"<code>{p}</code>" for p in prefixes]) if prefixes else "<i>None</i>"
    text = (
        f"{EMOJI_BAN} <b>Excluded Prefixes Manager</b>\n\n"
        f"Currently Excluded (<b>{len(prefixes)}</b>):\n{pref_str}\n\n"
        f"Select an action below:"
    )
    await message.answer(text, reply_markup=kb.prefix_manage_menu(), parse_mode="HTML")


@router.callback_query(F.data == "pfx_view")
async def cb_pfx_view(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    prefixes = await get_active_prefixes()
    pref_str = "\n".join([f"• <code>{p}</code>" for p in prefixes]) if prefixes else "<i>No excluded prefixes</i>"
    await callback.message.answer(
        f"{EMOJI_CHART} <b>All Excluded Prefixes:</b>\n\n{pref_str}", parse_mode="HTML"
    )
    await callback.answer()


@router.callback_query(F.data == "pfx_add")
async def cb_pfx_add(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await callback.message.edit_text(
        f"{EMOJI_BAN} Send the prefix you want to exclude (e.g. <code>57319</code> or multiple separated by commas):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_add_prefix)


@router.message(BotStates.waiting_for_add_prefix)
async def process_add_prefix(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Action cancelled.</b>", parse_mode="HTML"
        )

    current = await get_active_prefixes()
    new_items = [re.sub(r"[^\d]", "", x) for x in text.split(",") if re.sub(r"[^\d]", "", x)]
    if not new_items:
        return await message.answer(
            f"{EMOJI_WARN} Please send valid numeric prefix(es):", parse_mode="HTML"
        )

    added = []
    for item in new_items:
        if item not in current:
            current.append(item)
            added.append(item)

    await update_cached_setting("buy_excluded_prefixes", json.dumps(current))
    await state.clear()
    await message.answer(
        f"{EMOJI_TICK} <b>Added Prefixes:</b> {', '.join(added)}\n"
        f"<b>Total Active:</b> <code>{len(current)}</code>",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "pfx_clear_all")
async def cb_pfx_clear_all(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    await update_cached_setting("buy_excluded_prefixes", json.dumps([]))
    await callback.message.edit_text(
        f"{EMOJI_TICK} <b>All excluded prefixes have been cleared!</b>", parse_mode="HTML"
    )
    await callback.answer("Cleared all prefixes!")


@router.callback_query(F.data == "pfx_remove")
async def cb_pfx_remove(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    current = await get_active_prefixes()
    pref_str = ", ".join([f"<code>{p}</code>" for p in current]) if current else "<i>None</i>"
    await callback.message.edit_text(
        f"Currently excluded: {pref_str}\n\n"
        "Send the prefix(es) you want to remove (e.g. <code>57319, 57350</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_remove_prefix)


@router.message(BotStates.waiting_for_remove_prefix)
async def process_remove_prefix(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Action cancelled.</b>", parse_mode="HTML"
        )

    current = await get_active_prefixes()
    raw_targets = re.findall(r"\d+", text)
    if not raw_targets:
        return await message.answer(
            f"{EMOJI_WARN} Please send valid numeric prefix(es):", parse_mode="HTML"
        )

    removed = []
    not_found = []
    for t in raw_targets:
        if t in current:
            current.remove(t)
            removed.append(t)
        else:
            not_found.append(t)

    await update_cached_setting("buy_excluded_prefixes", json.dumps(current))
    await state.clear()

    reply_lines = []
    if removed:
        reply_lines.append(f"{EMOJI_TICK} <b>Removed ({len(removed)}):</b> {', '.join(removed)}")
    if not_found:
        reply_lines.append(f"{EMOJI_WARN} <b>Not found:</b> {', '.join(not_found)}")
    reply_lines.append(f"<b>Remaining active:</b> <code>{len(current)}</code>")

    await message.answer("\n".join(reply_lines), parse_mode="HTML")


# --- Tag-Safe HTML Chunker (Prevents Unclosed Start Tag Errors) ---
def split_html_chunks(blocks: list[str], max_len: int = 3600) -> list[str]:
    chunks: list[str] = []
    current = ""
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= max_len:
            current = candidate
        else:
            if current:
                chunks.append(current)
            if len(block) <= max_len:
                current = block
            else:
                sub_current = ""
                for line in block.split("\n"):
                    sub_cand = f"{sub_current}\n{line}" if sub_current else line
                    if len(sub_cand) <= max_len:
                        sub_current = sub_cand
                    else:
                        if sub_current:
                            chunks.append(sub_current)
                        sub_current = line
                current = sub_current
    if current:
        chunks.append(current)
    return chunks


def _make_styled_inline_btn(text: str, callback_data: str, style: str) -> InlineKeyboardButton:
    try:
        return InlineKeyboardButton(text=text, callback_data=callback_data, style=style)
    except TypeError:
        return InlineKeyboardButton(text=text, callback_data=callback_data)


# --- Clean & Readable 3-in-1 Combo Analytics Builder ---
def analytics_action_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _make_styled_inline_btn(
                    "Refresh Analytics",
                    callback_data="admin_refresh_analytics",
                    style="success",
                ),
                _make_styled_inline_btn(
                    "Clear Cache",
                    callback_data="admin_clear_cache",
                    style="primary",
                ),
            ]
        ]
    )


async def build_analytics_report() -> tuple[list[str], float]:
    t_start = time.perf_counter()
    try:
        users = await asyncio.wait_for(db.get_approved_users(), timeout=5.0)
    except Exception as e:
        elapsed = time.perf_counter() - t_start
        return (
            [f"{EMOJI_CROSS} <b>Database Error:</b> Could not load users ({html.escape(str(e))})."],
            elapsed,
        )

    if not users:
        elapsed = time.perf_counter() - t_start
        return [f"{EMOJI_WARN} <b>No approved users found.</b>"], elapsed

    default_price = await get_active_max_price()

    async def fetch_user_metrics(u: dict):
        uid = u["user_id"]
        api_key = u.get("api_key")

        async def get_wallet_and_active() -> tuple[str, int, float]:
            if not api_key:
                return "N/A", 0, 0.0
            client = HeroSMSClient(api_key)
            bal_task = asyncio.wait_for(client.get_balance(), timeout=2.5)
            act_task = asyncio.wait_for(client.get_active_activations(), timeout=2.5)
            bal_res, act_res = await asyncio.gather(bal_task, act_task, return_exceptions=True)

            if isinstance(bal_res, (int, float)):
                bal_str = f"${float(bal_res):.3f}"
            else:
                bal_str = "N/A"

            active_cnt = 0
            hold_amt = 0.0
            if isinstance(act_res, dict) and act_res.get("status") == "success":
                acts = act_res.get("data") or []
                if isinstance(acts, list):
                    active_cnt = len(acts)
                    for a in acts:
                        try:
                            c = a.get("activationCost") or a.get("cost") or a.get("price")
                            hold_amt += float(c) if c is not None else float(default_price)
                        except Exception:
                            hold_amt += float(default_price)
            return bal_str, active_cnt, hold_amt

        results = await asyncio.gather(
            get_wallet_and_active(),
            get_bd_user_otp_stats(uid),
            return_exceptions=True,
        )
        if isinstance(results[0], tuple) and len(results[0]) == 3:
            bal_str, active_cnt, hold_amt = results[0]
        else:
            bal_str, active_cnt, hold_amt = "N/A", 0, 0.0

        if isinstance(results[1], tuple) and len(results[1]) == 3:
            today_otp, yest_otp, last_otp_str = results[1]
        else:
            today_otp, yest_otp, last_otp_str = 0, 0, "Never"

        return bal_str, active_cnt, hold_amt, today_otp, yest_otp, last_otp_str

    metrics_raw = await asyncio.gather(
        *[fetch_user_metrics(u) for u in users],
        return_exceptions=True,
    )

    metrics_list = []
    for item in metrics_raw:
        if isinstance(item, tuple) and len(item) == 6:
            metrics_list.append(item)
        else:
            metrics_list.append(("N/A", 0, 0.0, 0, 0, "Never"))

    total_bot_bought = sum(int(u.get("total_purchased") or 0) for u in users)
    total_bot_otps = sum(int(u.get("total_otps") or 0) for u in users)
    total_today_otps = sum(m[3] for m in metrics_list)
    total_yest_otps = sum(m[4] for m in metrics_list)
    total_active_nums = sum(m[1] for m in metrics_list)
    total_hold_bal = sum(m[2] for m in metrics_list)
    online_count = sum(1 for u in users if is_user_online(u["user_id"]))
    overall_success_rate = (
        (total_bot_otps / total_bot_bought * 100) if total_bot_bought > 0 else 0.0
    )

    now_utc = datetime.now(timezone.utc)
    now_bd_str = get_bd_now().strftime("%d %b %Y, %I:%M %p BD")

    header_block = (
        f"{EMOJI_CHART} <b>System-Wide Performance & Analytics</b>\n"
        f"{EMOJI_CLOCK} <code>{now_bd_str}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{EMOJI_USER} <b>Total Users:</b> <code>{len(users)}</code> (🟢 Online: <b>{online_count}</b>)\n"
        f"{EMOJI_BOX} <b>Active Numbers:</b> <code>{total_active_nums}</code> | <b>Hold:</b> <code>${total_hold_bal:.3f}</code>\n"
        f"{EMOJI_CARD} <b>Today OTPs (BD):</b> <b>{total_today_otps}</b>\n"
        f"{EMOJI_CARD} <b>Yesterday OTPs:</b> <b>{total_yest_otps}</b>\n"
        f"{EMOJI_TICK} <b>Lifetime:</b> <b>{total_bot_otps}/{total_bot_bought}</b> (<b>{overall_success_rate:.1f}%</b>)\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{EMOJI_USER} <b>User Activity Breakdown:</b>"
    )

    blocks = [header_block]

    for idx, (
        u,
        (user_bal_str, active_cnt, hold_amt, daily_otp, yest_otp, last_otp_str),
    ) in enumerate(zip(users, metrics_list), 1):
        uid = u["user_id"]
        uname = f"@{u['username']}" if u.get("username") else "No Username"
        total_purchased = int(u.get("total_purchased") or 0)
        total_otps = int(u.get("total_otps") or 0)
        user_success_rate = (
            (total_otps / total_purchased * 100) if total_purchased > 0 else 0.0
        )

        status_badge = "🟢 Online" if is_user_online(uid) else "⚪ Offline"

        exp = u.get("expiry_date")
        time_left_str = "Lifetime"
        if exp and exp != "LIFETIME":
            try:
                exp_date = datetime.strptime(exp, "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                )
                if exp_date > now_utc:
                    delta = exp_date - now_utc
                    time_left_str = f"{delta.days}d left"
                else:
                    time_left_str = "Expired"
            except Exception:
                pass

        full_name_clean = html.escape(str(u.get("full_name") or "User"))
        raw_key = str(u.get("api_key") or "").strip()
        api_display = f"<code>{html.escape(raw_key)}</code>" if raw_key else "<i>Not Set</i>"
        bal_display = "<code>N/A</code>" if user_bal_str == "N/A" else f"<b>{user_bal_str}</b>"
        hold_display = f"<code>${hold_amt:.3f}</code>" if user_bal_str != "N/A" else "<code>N/A</code>"

        user_block = (
            f"<b>{idx}. {full_name_clean}</b> ({uname}) • <b>{status_badge}</b>\n"
            f"   {EMOJI_ID} <b>ID:</b> <code>{uid}</code> | <b>Sub:</b> <code>{time_left_str}</code>\n"
            f"   {EMOJI_KEY} <b>API Key:</b> {api_display}\n"
            f"   {EMOJI_CARD} <b>Balance:</b> {bal_display} | <b>Active:</b> <b>{active_cnt}</b> (<b>Hold:</b> {hold_display})\n"
            f"   {EMOJI_BOX} <b>Today OTP:</b> <b>{daily_otp}</b>\n"
            f"   {EMOJI_BOX} <b>Yesterday OTP:</b> <b>{yest_otp}</b>\n"
            f"   {EMOJI_CHART} <b>Total:</b> <b>{total_otps}/{total_purchased}</b> (<b>{user_success_rate:.1f}%</b>)\n"
            f"   {EMOJI_CLOCK} <b>Last OTP:</b> <code>{last_otp_str}</code>"
        )
        blocks.append(user_block)

    elapsed = time.perf_counter() - t_start
    blocks.append(f"{EMOJI_CLOCK} <i>Updated in {elapsed:.2f}s</i>")
    logging.info(f"Analytics report generated in {elapsed:.2f}s for {len(users)} users")
    return split_html_chunks(blocks, max_len=3600), elapsed


@router.message(F.text == "Users & Activity Analytics")
async def admin_combined_analytics(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    try:
        async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
            chunks, _ = await build_analytics_report()
            markup = analytics_action_keyboard()
            sent_ids: list[int] = []
            for i, chunk in enumerate(chunks):
                sent_msg = await message.answer(
                    chunk,
                    reply_markup=markup if i == len(chunks) - 1 else None,
                    parse_mode="HTML",
                )
                sent_ids.append(sent_msg.message_id)
            if sent_ids:
                ANALYTICS_MSG_GROUPS[sent_ids[-1]] = sent_ids
    except Exception as e:
        logging.error(f"Analytics handler failed: {e}")
        await message.answer(
            f"{EMOJI_CROSS} <b>Analytics Error:</b> <code>{html.escape(str(e))}</code>",
            parse_mode="HTML",
        )


@router.callback_query(F.data == "admin_refresh_analytics")
async def cb_admin_refresh_analytics(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return await callback.answer("Unauthorized", show_alert=True)
    await callback.answer("Refreshing in place...")
    try:
        chunks, _ = await build_analytics_report()
        markup = analytics_action_keyboard()
        chat_id = callback.message.chat.id
        anchor_id = callback.message.message_id
        msg_ids = ANALYTICS_MSG_GROUPS.get(anchor_id) or [anchor_id]

        for i in range(min(len(chunks), len(msg_ids))):
            is_last = i == len(chunks) - 1
            try:
                await callback.bot.edit_message_text(
                    text=chunks[i],
                    chat_id=chat_id,
                    message_id=msg_ids[i],
                    reply_markup=markup if is_last else None,
                    parse_mode="HTML",
                )
            except Exception:
                pass

        if len(msg_ids) > len(chunks):
            for extra_id in msg_ids[len(chunks) :]:
                try:
                    await callback.bot.delete_message(chat_id=chat_id, message_id=extra_id)
                except Exception:
                    pass
            ANALYTICS_MSG_GROUPS[msg_ids[len(chunks) - 1]] = msg_ids[: len(chunks)]

        elif len(chunks) > len(msg_ids):
            new_ids = list(msg_ids)
            for i in range(len(msg_ids), len(chunks)):
                is_last = i == len(chunks) - 1
                extra_msg = await callback.bot.send_message(
                    chat_id=chat_id,
                    text=chunks[i],
                    reply_markup=markup if is_last else None,
                    parse_mode="HTML",
                )
                new_ids.append(extra_msg.message_id)
            ANALYTICS_MSG_GROUPS[new_ids[-1]] = new_ids
    except Exception as e:
        logging.warning(f"Analytics in-place refresh failed: {e}")


@router.callback_query(F.data == "admin_clear_cache")
async def cb_admin_clear_cache(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return await callback.answer("Unauthorized", show_alert=True)
    u_count, s_count = clear_all_caches()
    logging.info(f"Admin cleared cache ({u_count} users, {s_count} settings)")
    await callback.answer(
        f"Cache cleared! ({u_count} users, {s_count} settings refreshed)",
        show_alert=True,
    )


@router.message(F.text == "Clear Cache")
@router.message(Command("clearcache"))
async def cmd_admin_clear_cache(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    u_count, s_count = clear_all_caches()
    await message.answer(
        f"{EMOJI_TICK} <b>Cache Cleared Successfully!</b>\n"
        f"Cleared <code>{u_count}</code> user entries & <code>{s_count}</code> settings.",
        parse_mode="HTML",
    )


@router.message(F.text == "Toggle Maintenance")
async def admin_toggle_maint(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    current = await get_cached_setting("maintenance", "0")
    new_val = "0" if current == "1" else "1"
    await update_cached_setting("maintenance", new_val)
    status_label = (
        f"ENABLED (Users Locked {EMOJI_CROSS})"
        if new_val == "1"
        else f"DISABLED (Normal Mode {EMOJI_TICK})"
    )
    await message.answer(
        f"{EMOJI_WARN} <b>Maintenance Mode</b> is now: <b>{status_label}</b>",
        parse_mode="HTML",
    )


@router.message(F.text == "Ban / Unban User")
async def admin_req_ban(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        f"{EMOJI_BAN} Send the <b>User ID</b> to Ban / Unban (or send <code>cancel</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_ban_id)


@router.message(BotStates.waiting_for_ban_id)
async def process_ban_id(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Ban/Unban action cancelled.</b>", parse_mode="HTML"
        )

    try:
        target = int(text)
    except Exception:
        return await message.answer(
            f"{EMOJI_WARN} Invalid ID. Send a numeric <b>User ID</b>:", parse_mode="HTML"
        )

    user = await get_cached_user(target)
    if not user:
        return await message.answer(
            f"{EMOJI_CROSS} User not found in database. Try another ID:", parse_mode="HTML"
        )

    new_status = not bool(user.get("is_banned"))
    await db.set_ban_status(target, new_status)
    invalidate_user_cache(target)
    label = f"BANNED {EMOJI_BAN}" if new_status else f"UNBANNED {EMOJI_TICK}"
    await message.answer(
        f"User <code>{target}</code> is now <b>{label}</b>.", parse_mode="HTML"
    )
    await state.clear()


@router.message(F.text == "Unapprove / Revoke Access")
async def admin_revoke_access_req(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        f"{EMOJI_LOCK} Send the <b>User ID</b> to revoke access (or send <code>cancel</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_unapprove_id)


@router.message(BotStates.waiting_for_unapprove_id)
async def process_unapprove_id(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Unapprove action cancelled.</b>", parse_mode="HTML"
        )

    try:
        target = int(text)
    except Exception:
        return await message.answer(
            f"{EMOJI_WARN} Invalid ID. Send a numeric <b>User ID</b>:", parse_mode="HTML"
        )

    await db.set_approval_status(target, False)
    invalidate_user_cache(target)
    await message.answer(
        f"{EMOJI_LOCK} Access revoked for user <code>{target}</code>.", parse_mode="HTML"
    )
    bot = get_bot_instance()
    if bot:
        try:
            await bot.send_message(
                target,
                f"{EMOJI_WARN} <b>Access Revoked:</b> Your bot access has been revoked by the Admin.",
                reply_markup=ReplyKeyboardRemove(),
                parse_mode="HTML",
            )
        except Exception:
            pass
    await state.clear()


@router.message(F.text == "Extend User Subscription")
async def admin_extend_user_req(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        f"{EMOJI_CLOCK} Send the <b>User ID</b> to extend subscription (or send <code>cancel</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_extend_id)


@router.message(BotStates.waiting_for_extend_id)
async def process_extend_user_id(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Extend action cancelled.</b>", parse_mode="HTML"
        )

    try:
        target = int(text)
    except Exception:
        return await message.answer(
            f"{EMOJI_WARN} Invalid ID. Send a numeric <b>User ID</b>:", parse_mode="HTML"
        )

    user = await get_cached_user(target)
    if not user:
        return await message.answer(
            f"{EMOJI_CROSS} User not found. Try another ID:", parse_mode="HTML"
        )

    await state.update_data(extend_target_id=target)
    await message.answer(
        f"{EMOJI_USER} User <code>{target}</code> selected.\nNow send the number of <b>days</b> to add (e.g. <code>1</code>, <code>3</code>, <code>7</code>, <code>30</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_extend_days)


@router.message(BotStates.waiting_for_extend_days)
async def process_extend_days(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Extend action cancelled.</b>", parse_mode="HTML"
        )

    try:
        days = int(text)
        if days <= 0:
            raise ValueError
    except Exception:
        return await message.answer(
            f"{EMOJI_WARN} Enter a positive number of days:", parse_mode="HTML"
        )

    data = await state.get_data()
    target = data.get("extend_target_id")
    await state.clear()

    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        new_exp = await db.extend_user_subscription(target, days)
        invalidate_user_cache(target)
        if new_exp:
            await message.answer(
                f"{EMOJI_TICK} Subscription extended by <b>{days} days</b> for <code>{target}</code>!\n"
                f"<b>New Expiry:</b> <code>{new_exp}</code>",
                parse_mode="HTML",
            )
            bot = get_bot_instance()
            if bot:
                try:
                    await bot.send_message(
                        target,
                        f"{EMOJI_TICK} <b>Subscription Extended!</b>\n\nYour access has been extended by <b>{days} days</b>.\n<b>Valid until:</b> <code>{new_exp}</code>",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
        else:
            await message.answer(
                f"{EMOJI_CROSS} <b>Failed to extend subscription.</b>", parse_mode="HTML"
            )


@router.message(F.text == "Broadcast Message")
async def admin_req_broadcast(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        f"{EMOJI_PLANE} Send the message to broadcast (or type <code>cancel</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_broadcast)


@router.message(BotStates.waiting_for_broadcast)
async def process_broadcast(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    if message.text.strip().lower() in ["cancel", "back"] or message.text.strip() in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Broadcast cancelled.</b>", parse_mode="HTML"
        )

    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        users = await db.get_all_users()
        sent = 0
        for uid in users:
            try:
                await message.bot.send_message(
                    uid,
                    f"{EMOJI_PLANE} <b>Announcement:</b>\n\n{message.text}",
                    parse_mode="HTML",
                )
                sent += 1
                await asyncio.sleep(0.05)
            except Exception:
                pass
        await message.answer(
            f"{EMOJI_TICK} Broadcast sent to <b>{sent}</b> users.", parse_mode="HTML"
        )
        await state.clear()


@router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery):
    await callback.answer()import asyncio
import html
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardRemove,
)
from aiogram.utils.chat_action import ChatActionSender
from aiohttp import web
from api_client import HeroSMSClient, check_telegram_numbers
import database as db
import keyboards as kb
from states import BotStates

router = Router()
global_bot = None


def set_bot_instance(bot):
    global global_bot
    global_bot = bot


def get_bot_instance():
    return global_bot


ADMIN_ID = 7266067201
COLOMBIA_ID = 33
TG_SERVICE = "tg"

# Live Monitoring Telegram Group ID
OTP_LOG_GROUP_ID = -1004477485295

# Bangladesh Standard Time (UTC+6)
BD_TZ = timezone(timedelta(hours=6))

# Defaults
DEFAULT_MAX_PRICE = 0.145
DEFAULT_OPERATOR = "any"
DEFAULT_PREFIXES = ["57319"]

MENU_BUTTONS = [
    "Bulk Buy Numbers",
    "Active Numbers",
    "Balance",
    "Profile",
    "Users & Activity Analytics",
    "Buy Config (Operator/Price)",
    "Manage Excluded Prefixes",
    "Broadcast Message",
    "Ban / Unban User",
    "Unapprove / Revoke Access",
    "Extend User Subscription",
    "Toggle Maintenance",
    "Clear Cache",
    "Back to User Menu",
]

# --- OTP Group Emojis (Preserved) ---
EMOJI_USER = '<tg-emoji emoji-id="5397693616602755866">👤</tg-emoji>'
EMOJI_ID = '<tg-emoji emoji-id="5289967908309442996">🆔</tg-emoji>'
EMOJI_FLAG = '<tg-emoji emoji-id="5294010206974397371">🇨🇴</tg-emoji>'
EMOJI_CLOCK = '<tg-emoji emoji-id="5215394081911351762">⏰</tg-emoji>'
EMOJI_CHART = '<tg-emoji emoji-id="5231200819986047254">📊</tg-emoji>'
EMOJI_CARD = '<tg-emoji emoji-id="5206330150433595241">💳</tg-emoji>'

# --- Refreshed Custom Emojis for Bot UI & Checker ---
EMOJI_TICK = '<tg-emoji emoji-id="5283084125192590161">✅</tg-emoji>'
EMOJI_CROSS = '<tg-emoji emoji-id="5100304499056844996">❌</tg-emoji>'
EMOJI_WARN = '<tg-emoji emoji-id="5098337704682984714">⚠️</tg-emoji>'
EMOJI_BOX = '<tg-emoji emoji-id="5257812301399725616">📦</tg-emoji>'
EMOJI_KEY = '<tg-emoji emoji-id="5176966310920983412">🔑</tg-emoji>'
EMOJI_LOCK = '<tg-emoji emoji-id="5334379984760604198">🔒</tg-emoji>'
EMOJI_BAN = '<tg-emoji emoji-id="5100388225149310843">🚫</tg-emoji>'
EMOJI_PLANE = '<tg-emoji emoji-id="5165465711352223465">🛫</tg-emoji>'
EMOJI_SIREN = '<tg-emoji emoji-id="5257780484281997093">🚨</tg-emoji>'

# --- In-Memory Speed Cache, Activity & Concurrency Guards ---
USER_CACHE = {}
SETTINGS_CACHE = {}
PROCESSING_AIDS = set()
USER_LAST_ACTIVE: dict[int, float] = {}
USER_LAST_OTP_TIME: dict[int, str] = {}
ANALYTICS_MSG_GROUPS: dict[int, list[int]] = {}


def touch_user_activity(user_id: int):
    USER_LAST_ACTIVE[user_id] = time.time()


def is_user_online(user_id: int, window_sec: int = 1200) -> bool:
    last_ts = USER_LAST_ACTIVE.get(user_id)
    if not last_ts:
        return False
    return (time.time() - last_ts) <= window_sec


def clear_all_caches() -> tuple[int, int]:
    u_count = len(USER_CACHE)
    s_count = len(SETTINGS_CACHE)
    USER_CACHE.clear()
    SETTINGS_CACHE.clear()
    return u_count, s_count


async def get_cached_user(user_id: int):
    if user_id in USER_CACHE:
        return USER_CACHE[user_id]
    user = await db.get_user(user_id)
    if user:
        USER_CACHE[user_id] = user
    return user


def invalidate_user_cache(user_id: int):
    USER_CACHE.pop(user_id, None)


async def get_cached_setting(key: str, default: str = ""):
    if key in SETTINGS_CACHE:
        return SETTINGS_CACHE[key]
    val = await db.get_setting(key)
    if val is None:
        val = default
    SETTINGS_CACHE[key] = val
    return val


async def update_cached_setting(key: str, val: str):
    SETTINGS_CACHE[key] = val
    await db.set_setting(key, val)


async def get_active_operator() -> str:
    return await get_cached_setting("buy_operator", DEFAULT_OPERATOR)


async def get_active_max_price() -> float:
    val = await get_cached_setting("buy_max_price", str(DEFAULT_MAX_PRICE))
    try:
        return float(val)
    except Exception:
        return DEFAULT_MAX_PRICE


async def get_active_prefixes() -> list:
    val = await get_cached_setting("buy_excluded_prefixes", json.dumps(DEFAULT_PREFIXES))
    try:
        return json.loads(val)
    except Exception:
        return DEFAULT_PREFIXES


def is_prefix_excluded(phone: str, prefixes: list) -> bool:
    if not phone:
        return False
    clean_p = re.sub(r"[^\d]", "", str(phone))
    for pref in prefixes:
        clean_pref = re.sub(r"[^\d]", "", str(pref))
        if clean_pref and clean_p.startswith(clean_pref):
            return True
    return False


# --- Bangladesh Timezone (UTC+6) Daily, Yesterday & Last OTP Tracker ---
def get_bd_now() -> datetime:
    return datetime.now(BD_TZ)


def get_bd_date_keys() -> tuple[str, str]:
    now_bd = get_bd_now()
    today_str = now_bd.strftime("%Y-%m-%d")
    yesterday_str = (now_bd - timedelta(days=1)).strftime("%Y-%m-%d")
    return today_str, yesterday_str


async def record_bd_user_otp(user_id: int) -> int:
    """Records OTP strictly by Bangladesh Standard Time (resets 12:00 AM BD)."""
    now_bd = get_bd_now()
    today_str = now_bd.strftime("%Y-%m-%d")
    last_time_str = now_bd.strftime("%I:%M %p BD")
    USER_LAST_OTP_TIME[user_id] = last_time_str
    touch_user_activity(user_id)

    key = f"bd_otp_{today_str}_{user_id}"
    last_key = f"bd_last_otp_{user_id}"
    try:
        raw = await db.get_setting(key)
        curr = int(raw) if raw is not None else 0
    except Exception:
        curr = 0
    new_val = curr + 1
    await asyncio.gather(
        db.set_setting(key, str(new_val)),
        db.set_setting(last_key, last_time_str),
        return_exceptions=True,
    )
    try:
        await db.record_user_daily_otp(user_id)
    except Exception:
        pass
    return new_val


async def get_bd_user_otp_stats(user_id: int) -> tuple[int, int, str]:
    """Returns (today_otps_bd, yesterday_otps_bd, last_otp_time_str)."""
    today_str, yesterday_str = get_bd_date_keys()
    today_key = f"bd_otp_{today_str}_{user_id}"
    yest_key = f"bd_otp_{yesterday_str}_{user_id}"
    last_key = f"bd_last_otp_{user_id}"
    try:
        t_raw, y_raw, l_raw = await asyncio.gather(
            db.get_setting(today_key),
            db.get_setting(yest_key),
            db.get_setting(last_key),
            return_exceptions=True,
        )
        t_val = int(t_raw) if isinstance(t_raw, (str, int)) and str(t_raw).isdigit() else 0
        y_val = int(y_raw) if isinstance(y_raw, (str, int)) and str(y_raw).isdigit() else 0
        if t_val == 0 and t_raw is None:
            try:
                fallback_val = await db.get_user_daily_otp(user_id)
                t_val = int(fallback_val or 0)
            except Exception:
                t_val = 0

        last_str = USER_LAST_OTP_TIME.get(user_id)
        if not last_str and isinstance(l_raw, str) and l_raw.strip():
            last_str = l_raw.strip()
            USER_LAST_OTP_TIME[user_id] = last_str
        return t_val, y_val, (last_str or "Never")
    except Exception:
        return 0, 0, "Never"


async def auto_cancel_bad_number_worker(client: HeroSMSClient, aid: str, phone: str, user_id: int):
    await asyncio.sleep(125)
    try:
        r = await asyncio.wait_for(client.set_status(aid, 8), timeout=8.0)
        if (isinstance(r, str) and ("CANCEL" in r)) or (
            isinstance(r, dict) and r.get("status") == "success"
        ):
            await db.delete_activation(aid)
    except Exception as e:
        logging.warning(f"Auto-cancel worker error for {aid}: {e}")


async def forward_to_log_group(bot, user_id: int, phone: str, aid: str, code: str):
    clean_p = str(phone).lstrip("+").strip()
    now_bd_str = get_bd_now().strftime("%I:%M:%S %p BD")

    daily_count = await record_bd_user_otp(user_id)
    user = await get_cached_user(user_id)

    if user:
        name_str = html.escape(str(user.get("full_name") or "User"))
        user_mention = f"@{user['username']}" if user.get("username") else "No Username"
        user_label = f"<b>{name_str}</b> ({user_mention})"
    else:
        user_label = "<b>User</b>"

    group_msg = (
        f"{EMOJI_USER} <b>User:</b> {user_label}\n"
        f"{EMOJI_ID} <b>User ID:</b> <code>{user_id}</code>\n\n"
        f"{EMOJI_FLAG} <b>Number:</b> <code>+{clean_p}</code>\n"
        f"{EMOJI_CARD} <b>Activation ID:</b> <code>{aid}</code>\n\n"
        f"{EMOJI_CLOCK} <b>Time:</b> {now_bd_str}\n"
        f"{EMOJI_CHART} <b>Today OTPs (BD):</b> <b>{daily_count}</b>"
    )
    try:
        await bot.send_message(
            OTP_LOG_GROUP_ID,
            group_msg,
            reply_markup=kb.otp_copy_menu(code),
            parse_mode="HTML",
        )
    except Exception as e:
        logging.error(f"Failed to post in OTP log group {OTP_LOG_GROUP_ID}: {e}")


def format_tg_status(raw_status: any) -> tuple:
    if raw_status is None:
        return f"{EMOJI_WARN} Check Failed", False

    if isinstance(raw_status, bool):
        st = "occupied" if raw_status is True else "unoccupied"
    elif isinstance(raw_status, dict):
        st = str(
            raw_status.get("status")
            or raw_status.get("result")
            or raw_status.get("msg")
            or ""
        ).strip().lower()
    else:
        st = str(raw_status).strip().lower()

    if "api_error" in st or "check_failed" in st or not st:
        return f"{EMOJI_WARN} Check Failed", False

    fresh_signals = [
        "unoccupied", "not_registered", "unregistered",
        "free", "fresh", "available", "false", "0"
    ]
    if any(w in st for w in fresh_signals):
        if "banned" in st and not any(neg in st for neg in ["not", "un", "no", "non", "false"]):
            return f"{EMOJI_BAN} Banned", False
        return f"{EMOJI_TICK} Fresh", True

    if any(w in st for w in ["flood", "locked", "lock", "wait", "restricted", "2fa"]):
        return f"{EMOJI_LOCK} Locked", False
    if any(w in st for w in ["occupied", "registered", "taken", "used", "true", "1"]):
        return f"{EMOJI_CROSS} Registered", False
    if "banned" in st or "ban" in st:
        return f"{EMOJI_BAN} Banned", False

    clean = re.sub(r"phone_number_", "", st, flags=re.IGNORECASE).replace("_", " ").strip().title()
    return f"{EMOJI_WARN} {clean}", False


async def is_allowed(user_id: int) -> bool:
    touch_user_activity(user_id)
    if user_id == ADMIN_ID:
        return True

    user = await get_cached_user(user_id)
    if not user or user.get("is_banned") or not user.get("is_approved"):
        return False

    exp = user.get("expiry_date")
    if exp and exp != "LIFETIME":
        try:
            exp_date = datetime.strptime(exp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > exp_date:
                await db.set_approval_status(user_id, False)
                invalidate_user_cache(user_id)
                bot = get_bot_instance()
                if bot:
                    await bot.send_message(
                        user_id,
                        f"{EMOJI_WARN} <b>Your Subscription Has Expired!</b>\n\nPlease contact Admin to renew your access.",
                        parse_mode="HTML",
                    )
                return False
        except Exception:
            pass

    maintenance = await get_cached_setting("maintenance", "0")
    if maintenance == "1":
        return False
    return True


async def background_check_and_update(
    bot,
    chat_id: int,
    message_id: int,
    aid: str,
    phone: str,
    cost_str: str,
    client: HeroSMSClient,
    user_id: int,
):
    try:
        check_res = await asyncio.wait_for(check_telegram_numbers([phone]), timeout=12.0)
        badge = "Fresh"
        is_fresh = True
        status_emoji = EMOJI_TICK

        if isinstance(check_res, dict):
            badge, is_fresh = format_tg_status(
                check_res.get(f"+{phone}") or check_res.get(phone)
            )
            if is_fresh:
                status_emoji = EMOJI_TICK
            elif any(x in badge for x in ["Banned", "Ban"]):
                status_emoji = EMOJI_BAN
            elif any(x in badge for x in ["Registered", "Occupied"]):
                status_emoji = EMOJI_CROSS
            elif any(x in badge for x in ["Locked", "Flood"]):
                status_emoji = EMOJI_LOCK
            else:
                status_emoji = EMOJI_WARN

        row = await db.get_activation(aid)
        if not row:
            return

        card_text = (
            f"{EMOJI_FLAG} <b>Number:</b> <code>+{phone}</code> {status_emoji}\n"
            f"{EMOJI_CARD} <b>Rate:</b> <code>{cost_str}</code>\n\n"
            f"{EMOJI_CARD} <b>OTP:</b> <b>Waiting for SMS...</b>"
        )
        try:
            await bot.edit_message_text(
                text=card_text,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=kb.number_action_menu(aid),
                parse_mode="HTML",
            )
        except Exception:
            pass

        if not is_fresh and any(x in badge for x in ["Registered", "Banned", "Locked"]):
            asyncio.create_task(auto_cancel_bad_number_worker(client, aid, phone, user_id))
    except Exception as e:
        logging.warning(f"Background check error for {phone}: {e}")


async def finalize_otp_delivery(
    bot,
    aid: str,
    user_id: int,
    phone: str,
    msg_id: int,
    cost_str: str,
    code: str,
    client: HeroSMSClient = None,
):
    if aid in PROCESSING_AIDS:
        return False
    PROCESSING_AIDS.add(aid)
    try:
        row = await db.get_activation(aid)
        if not row:
            return False

        await db.delete_activation(aid)

        rate_line = f"{EMOJI_CARD} <b>Rate:</b> <code>{cost_str}</code>\n\n" if cost_str else ""
        text = (
            f"{EMOJI_FLAG} <b>Number:</b> <code>+{phone}</code>\n"
            f"{rate_line}"
            f"{EMOJI_CARD} <b>OTP:</b> <b>{code}</b>"
        )
        if bot:
            if msg_id:
                try:
                    await bot.edit_message_text(
                        text=text,
                        chat_id=user_id,
                        message_id=msg_id,
                        reply_markup=kb.otp_copy_menu(code),
                        parse_mode="HTML",
                    )
                except Exception:
                    await bot.send_message(
                        user_id,
                        text,
                        reply_markup=kb.otp_copy_menu(code),
                        parse_mode="HTML",
                    )
            else:
                await bot.send_message(
                    user_id,
                    text,
                    reply_markup=kb.otp_copy_menu(code),
                    parse_mode="HTML",
                )

        await db.increment_user_stats(user_id, otps=1)
        if bot:
            await forward_to_log_group(bot, user_id, phone, aid, code)

        if client is None:
            user = await get_cached_user(user_id)
            if user and user.get("api_key"):
                client = HeroSMSClient(user["api_key"])
        if client:
            try:
                await asyncio.wait_for(client.set_status(aid, 6), timeout=6.0)
            except Exception:
                pass
        return True
    finally:
        PROCESSING_AIDS.discard(aid)


async def handle_herosms_webhook(request):
    data = {}
    try:
        if request.method == "POST":
            try:
                data = await request.json()
            except Exception:
                data = dict(await request.post())
        if not data:
            data = dict(request.query)
    except Exception:
        data = dict(request.query)

    action = data.get("action")
    aid = data.get("activationId") or data.get("id") or data.get("activation_id")
    raw_code = data.get("code") or data.get("smsCode") or data.get("text") or data.get("sms")

    if not action or not aid:
        return web.Response(text="Missing parameters", status=400)

    if (action == "STATUS_OK" or "STATUS_OK" in str(action)) and raw_code:
        match = re.search(r"\b\d{4,6}\b", str(raw_code))
        code = match.group(0) if match else str(raw_code).strip()
        aid_str = str(aid)

        row = await db.get_activation(aid_str)
        if row:
            bot = get_bot_instance()
            try:
                await finalize_otp_delivery(
                    bot=bot,
                    aid=aid_str,
                    user_id=row["user_id"],
                    phone=row["phone"],
                    msg_id=row["message_id"],
                    cost_str=row.get("cost") or "",
                    code=code,
                )
            except Exception as e:
                logging.error(f"Failed to process webhook OTP for {row['user_id']}: {e}")
        return web.Response(text="OK")
    return web.Response(text="Ignored")


async def poll_sms(bot, chat_id: int, activation_id: str, phone: str, client: HeroSMSClient):
    # 300 * 4s = 1200 seconds = Full 20 Minutes Polling
    for _ in range(300):
        await asyncio.sleep(4)
        row = await db.get_activation(activation_id)
        if not row:
            return

        try:
            res = await asyncio.wait_for(client.get_status(activation_id), timeout=8.0)
            if isinstance(res, str):
                if res.startswith("STATUS_OK:"):
                    code = res.split(":", 1)[1].strip()
                    await finalize_otp_delivery(
                        bot=bot,
                        aid=activation_id,
                        user_id=chat_id,
                        phone=phone,
                        msg_id=row["message_id"],
                        cost_str=row.get("cost") or "",
                        code=code,
                        client=client,
                    )
                    return
                elif res.startswith("STATUS_CANCEL"):
                    await db.delete_activation(activation_id)
                    return
        except Exception:
            pass


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        await state.clear()
        uid = message.from_user.id
        touch_user_activity(uid)
        uname = message.from_user.username
        fname = message.from_user.full_name

        is_appr = 1 if uid == ADMIN_ID else 0
        await db.add_user(uid, uname, fname, is_approved=is_appr)
        if uid == ADMIN_ID:
            await db.set_user_subscription(ADMIN_ID, days=None)
        invalidate_user_cache(uid)

        user = await get_cached_user(uid)
        if user and user.get("is_banned"):
            await message.answer(
                f"{EMOJI_BAN} <b>Access Denied:</b> You are banned from using this bot.",
                parse_mode="HTML",
            )
            return

        if not user or not user.get("is_approved"):
            await message.answer(
                f"{EMOJI_LOCK} <b>Access Restricted!</b>\n\n"
                "This is a private paid bot. Your approval request has been forwarded to the <b>Admin</b>.",
                parse_mode="HTML",
                reply_markup=ReplyKeyboardRemove(),
            )
            bot = get_bot_instance()
            if bot:
                username_str = f"@{uname}" if uname else "No Username"
                alert_text = (
                    f"{EMOJI_SIREN} <b>New Approval Request!</b>\n\n"
                    f"{EMOJI_USER} <b>Name:</b> {html.escape(fname or 'User')}\n"
                    f"{EMOJI_PLANE} <b>Username:</b> {username_str}\n"
                    f"{EMOJI_CARD} <b>User ID:</b> <code>{uid}</code>\n\n"
                    "<b>Select duration to approve:</b>"
                )
                await bot.send_message(
                    ADMIN_ID, alert_text, reply_markup=kb.approval_duration_menu(uid), parse_mode="HTML"
                )
            return

        if not await is_allowed(uid):
            return

        maintenance = await get_cached_setting("maintenance", "0")
        if maintenance == "1" and uid != ADMIN_ID:
            return await message.answer(
                f"{EMOJI_WARN} <b>Maintenance Mode:</b> Bot is currently under maintenance. Contact Admin.",
                parse_mode="HTML",
            )

        if not user.get("api_key"):
            await message.answer(
                f"{EMOJI_TICK} <b>Welcome to Premium Bot!</b>\n\nPlease send your <b>Activation API Key</b> to get started:",
                reply_markup=ReplyKeyboardRemove(),
                parse_mode="HTML",
            )
            await state.set_state(BotStates.waiting_for_api_key)
        else:
            await message.answer(
                f"{EMOJI_TICK} <b>Welcome Back!</b> Select an option below:",
                reply_markup=kb.main_reply_menu(),
                parse_mode="HTML",
            )


@router.callback_query(F.data.startswith("appr_"))
async def cb_approval_action(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return await callback.answer("Unauthorized", show_alert=True)

    parts = callback.data.split("_")
    target_id = int(parts[1])
    action = parts[2]

    if action == "reject":
        await db.set_approval_status(target_id, False)
        invalidate_user_cache(target_id)
        await callback.message.edit_text(
            callback.message.html_text + f"\n\n<b>STATUS: REJECTED {EMOJI_CROSS}</b>",
            parse_mode="HTML",
        )
        return await callback.answer("User Rejected")

    days_map = {"1": 1, "3": 3, "7": 7, "30": 30, "life": None}
    days = days_map.get(action)
    await db.set_user_subscription(target_id, days=days)
    invalidate_user_cache(target_id)

    exp_label = f"{days} Day{'s' if days > 1 else ''}" if days else "Lifetime"
    await callback.message.edit_text(
        callback.message.html_text + f"\n\n<b>STATUS: APPROVED ({exp_label}) {EMOJI_TICK}</b>",
        parse_mode="HTML",
    )
    await callback.answer(f"Approved for {exp_label}!")

    bot = get_bot_instance()
    if bot:
        try:
            await bot.send_message(
                target_id,
                f"{EMOJI_TICK} <b>Congratulations!</b>\n\n"
                f"Your account has been approved by Admin for <b>{exp_label}</b>!\n"
                f"Please send your <b>Activation API Key</b> to start using the bot:",
                reply_markup=ReplyKeyboardRemove(),
                parse_mode="HTML",
            )
        except Exception:
            pass


@router.message(BotStates.waiting_for_api_key)
async def process_api_key(message: Message, state: FSMContext):
    if not await is_allowed(message.from_user.id):
        await state.clear()
        return await message.answer(
            f"{EMOJI_LOCK} <b>Access Denied:</b> You are not approved yet.", parse_mode="HTML"
        )

    text = message.text.strip()
    if text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Action Cancelled.</b>", parse_mode="HTML"
        )

    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        api_key = text.strip("\"'").strip()
        client = HeroSMSClient(api_key)
        try:
            balance = await asyncio.wait_for(client.get_balance(), timeout=6.0)
        except Exception:
            balance = None

        if balance is not None:
            await db.update_api_key(message.from_user.id, api_key)
            invalidate_user_cache(message.from_user.id)
            await state.clear()
            await message.answer(
                f"{EMOJI_TICK} <b>API Key Saved Successfully!</b>\n"
                f"{EMOJI_CARD} <b>Current Balance:</b> <code>{balance:.4f} USD</code>",
                reply_markup=kb.main_reply_menu(),
                parse_mode="HTML",
            )
        else:
            await message.answer(
                f"{EMOJI_CROSS} <b>Invalid API Key!</b> Please check and try again.",
                parse_mode="HTML",
            )


@router.callback_query(F.data == "menu_main")
async def cb_menu_main(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    if not await is_allowed(callback.from_user.id):
        return
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.message.answer(
        f"{EMOJI_PLANE} <b>Main Menu:</b> Select an option below:",
        reply_markup=kb.main_reply_menu(),
        parse_mode="HTML",
    )


@router.message(F.text == "Profile")
async def text_profile(message: Message):
    if not await is_allowed(message.from_user.id):
        return
    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        user = await get_cached_user(message.from_user.id)
        if not user or not user.get("api_key"):
            return await message.answer(
                f"{EMOJI_WARN} Set your <b>API Key</b> first with /start", parse_mode="HTML"
            )
        client = HeroSMSClient(user["api_key"])
        try:
            balance = await asyncio.wait_for(client.get_balance(), timeout=5.0)
        except Exception:
            balance = None
        bal_str = f"<code>{balance:.4f} USD</code>" if balance is not None else "<code>N/A</code>"
        exp_str = user.get("expiry_date") or "Lifetime"
        daily_otp, yest_otp, last_otp = await get_bd_user_otp_stats(message.from_user.id)
        text = (
            f"{EMOJI_USER} <b>Account Profile</b>\n\n"
            f"{EMOJI_CARD} <b>Balance:</b> {bal_str}\n"
            f"{EMOJI_PLANE} <b>Subscription Expiry:</b> <code>{exp_str}</code>\n"
            f"{EMOJI_KEY} <b>API Key:</b> <code>{user['api_key'][:12]}...</code>\n"
            f"{EMOJI_BOX} <b>Total Purchased:</b> <b>{user.get('total_purchased', 0)}</b>\n"
            f"{EMOJI_CHART} <b>Today OTPs (BD):</b> <b>{daily_otp}</b> | Yesterday: <b>{yest_otp}</b> | Lifetime: <b>{user.get('total_otps', 0)}</b>\n"
            f"{EMOJI_CLOCK} <b>Last OTP:</b> <code>{last_otp}</code>"
        )
        await message.answer(text, reply_markup=kb.profile_menu(), parse_mode="HTML")


@router.callback_query(F.data == "profile_change_key")
async def cb_change_key(callback: CallbackQuery, state: FSMContext):
    if not await is_allowed(callback.from_user.id):
        return
    await callback.message.edit_text(
        f"{EMOJI_KEY} Please send your new <b>Activation API Key</b>:",
        reply_markup=kb.back_button(),
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_api_key)


@router.message(F.text == "Balance")
async def text_balance(message: Message):
    if not await is_allowed(message.from_user.id):
        return
    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        user = await get_cached_user(message.from_user.id)
        if not user or not user.get("api_key"):
            return await message.answer(
                f"{EMOJI_WARN} Set your <b>API Key</b> first.", parse_mode="HTML"
            )
        client = HeroSMSClient(user["api_key"])
        try:
            balance = await asyncio.wait_for(client.get_balance(), timeout=5.0)
        except Exception:
            balance = None
        if balance is not None:
            alert = (
                f"\n{EMOJI_WARN} <b>Warning:</b> Balance is below $0.50! Please recharge."
                if balance < 0.50
                else ""
            )
            await message.answer(
                f"{EMOJI_CARD} <b>Balance:</b> <code>{balance:.4f} USD</code>{alert}",
                parse_mode="HTML",
            )
        else:
            await message.answer(
                f"{EMOJI_CROSS} <b>Error fetching balance.</b> Please try again.",
                parse_mode="HTML",
            )


async def buy_single_number_process(
    bot,
    user_id: int,
    chat_id: int,
    service: str,
    country_id: int,
    client: HeroSMSClient,
) -> tuple[bool, float]:
    """Returns (success: bool, cost_amount: float)."""
    touch_user_activity(user_id)
    active_op, active_price, excluded_prefixes = await asyncio.gather(
        get_active_operator(),
        get_active_max_price(),
        get_active_prefixes(),
    )

    phone_exception_str = ",".join(excluded_prefixes[:20]) if excluded_prefixes else None
    try:
        init_bal = await asyncio.wait_for(client.get_balance(), timeout=4.0)
    except Exception:
        init_bal = None

    max_retries = 3
    res = None
    aid = ""
    phone = "Unknown"
    for attempt in range(max_retries):
        try:
            res = await asyncio.wait_for(
                client.get_number(
                    service=service,
                    country=country_id,
                    max_price=active_price,
                    phone_exception=phone_exception_str,
                    operator=active_op,
                ),
                timeout=6.0,
            )
        except Exception:
            return False, 0.0

        if not isinstance(res, dict) or "activationId" not in res:
            return False, 0.0

        aid = str(res["activationId"])
        phone = str(res.get("phoneNumber", "Unknown"))

        if is_prefix_excluded(phone, excluded_prefixes):
            try:
                await asyncio.wait_for(client.set_status(aid, 8), timeout=5.0)
            except Exception:
                pass
            await asyncio.sleep(0.2)
            continue

        break
    else:
        return False, 0.0

    await db.increment_user_stats(user_id, purchased=1)

    cost_val = res.get("cost")
    if cost_val is not None and str(cost_val).strip() != "":
        cost_num = float(cost_val)
        cost_str = f"${cost_num:.3f}"
    else:
        try:
            curr_bal = await asyncio.wait_for(client.get_balance(), timeout=4.0)
        except Exception:
            curr_bal = None
        if init_bal is not None and curr_bal is not None and (init_bal - curr_bal) > 0:
            cost_num = float(init_bal - curr_bal)
            cost_str = f"${cost_num:.3f}"
        else:
            cost_num = float(active_price)
            cost_str = f"${cost_num:.3f}"

    msg = await bot.send_message(
        chat_id,
        f"{EMOJI_FLAG} <b>Number:</b> <code>+{phone}</code>\n"
        f"{EMOJI_CARD} <b>Rate:</b> <code>{cost_str}</code>\n\n"
        f"{EMOJI_CARD} <b>OTP:</b> <b>Waiting for SMS...</b>",
        reply_markup=kb.number_action_menu(aid),
        parse_mode="HTML",
    )

    await db.save_activation(aid, user_id, phone, msg.message_id, cost=cost_str)

    asyncio.create_task(
        background_check_and_update(
            bot, chat_id, msg.message_id, aid, phone, cost_str, client, user_id
        )
    )
    asyncio.create_task(poll_sms(bot, chat_id, aid, phone, client))

    return True, cost_num


@router.callback_query(F.data.startswith("refresh_"))
async def cb_refresh_sms(callback: CallbackQuery):
    touch_user_activity(callback.from_user.id)
    aid = callback.data[len("refresh_"):]
    user = await get_cached_user(callback.from_user.id)
    if not user or not user.get("api_key"):
        return
    async with ChatActionSender.typing(bot=callback.bot, chat_id=callback.message.chat.id):
        client = HeroSMSClient(user["api_key"])
        try:
            res = await asyncio.wait_for(client.get_status(aid), timeout=6.0)
        except Exception:
            return await callback.answer("API Timeout. Try again.", show_alert=True)

        if isinstance(res, str):
            if res.startswith("STATUS_OK:"):
                code = res.split(":", 1)[1].strip()
                row = await db.get_activation(aid)
                phone = row["phone"] if row else "Unknown"
                cost_str = row.get("cost") if row else ""
                msg_id = row["message_id"] if row else callback.message.message_id

                delivered = await finalize_otp_delivery(
                    bot=callback.bot,
                    aid=aid,
                    user_id=callback.from_user.id,
                    phone=phone,
                    msg_id=msg_id,
                    cost_str=cost_str or "",
                    code=code,
                    client=client,
                )
                if not delivered and not row:
                    rate_line = f"{EMOJI_CARD} <b>Rate:</b> <code>{cost_str}</code>\n\n" if cost_str else ""
                    await callback.message.edit_text(
                        f"{EMOJI_FLAG} <b>Number:</b> <code>+{phone}</code>\n"
                        f"{rate_line}"
                        f"{EMOJI_CARD} <b>OTP:</b> <b>{code}</b>",
                        reply_markup=kb.otp_copy_menu(code),
                        parse_mode="HTML",
                    )
                await callback.answer("OTP Received!")
            elif res.startswith("STATUS_WAIT_CODE"):
                await callback.answer("Still waiting for OTP...", show_alert=True)
            elif res.startswith("STATUS_CANCEL"):
                await db.delete_activation(aid)
                await callback.message.edit_text(
                    f"{EMOJI_CROSS} <b>Activation Cancelled.</b>", parse_mode="HTML"
                )
            else:
                await callback.answer(f"Status: {res}", show_alert=True)
        else:
            await callback.answer("Error checking status.", show_alert=True)


@router.callback_query(F.data.startswith("single_cancel_"))
async def cb_cancel_single(callback: CallbackQuery):
    touch_user_activity(callback.from_user.id)
    aid = callback.data[len("single_cancel_"):]
    user = await get_cached_user(callback.from_user.id)
    if not user or not user.get("api_key"):
        return
    client = HeroSMSClient(user["api_key"])
    try:
        res = await asyncio.wait_for(client.set_status(aid, 8), timeout=6.0)
    except Exception:
        return await callback.answer("API Timeout. Try again.", show_alert=True)

    if isinstance(res, str) and (res.startswith("ACCESS_CANCEL") or res.startswith("STATUS_CANCEL")):
        await db.delete_activation(aid)
        await callback.message.edit_text(
            f"{EMOJI_TICK} <b>Cancelled.</b> Balance refunded.", parse_mode="HTML"
        )
    elif isinstance(res, str) and "EARLY_CANCEL_DENIED" in res:
        await callback.answer(
            "Cannot cancel within first 2 minutes. Auto-refund worker active.", show_alert=True
        )
    else:
        err = res.get("title", str(res)) if isinstance(res, dict) else str(res)
        await callback.answer(f"Error: {err}", show_alert=True)


@router.message(F.text == "Bulk Buy Numbers")
async def text_bulk_buy(message: Message, state: FSMContext):
    if not await is_allowed(message.from_user.id):
        return
    user = await get_cached_user(message.from_user.id)
    if not user or not user.get("api_key"):
        return await message.answer(
            f"{EMOJI_WARN} Please send your <b>Activation API Key</b> first.", parse_mode="HTML"
        )
    await message.answer(
        f"{EMOJI_BOX} <b>Bulk Purchase</b>\n\nEnter the quantity of numbers to buy (<b>1–50</b>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_bulk_amount)


@router.message(BotStates.waiting_for_bulk_amount)
async def process_bulk_amount(message: Message, state: FSMContext):
    text = message.text.strip()
    if text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Bulk Buy Cancelled.</b>", parse_mode="HTML"
        )

    try:
        amount = int(text)
        if amount < 1 or amount > 50:
            raise ValueError
    except Exception:
        await message.answer(
            f"{EMOJI_WARN} Enter a valid number between <b>1</b> and <b>50</b>.",
            parse_mode="HTML",
        )
        return

    await state.clear()
    user = await get_cached_user(message.from_user.id)
    if not user or not user.get("api_key"):
        return await message.answer(
            f"{EMOJI_WARN} Please set your <b>API Key</b> first.", parse_mode="HTML"
        )

    client = HeroSMSClient(user["api_key"])
    await message.answer(
        f"{EMOJI_PLANE} <b>Starting Bulk Purchase:</b> Ordering <b>{amount}</b> numbers...",
        parse_mode="HTML",
    )

    delivered_count = 0
    total_cost = 0.0
    for i in range(amount):
        success, item_cost = await buy_single_number_process(
            message.bot,
            message.from_user.id,
            message.chat.id,
            TG_SERVICE,
            COLOMBIA_ID,
            client,
        )
        if success:
            delivered_count += 1
            total_cost += item_cost
        else:
            break
        await asyncio.sleep(0.08)

    cost_line = f"\n{EMOJI_CARD} <b>Total Cost:</b> <code>${total_cost:.3f}</code>"
    if delivered_count == amount:
        await message.answer(
            f"{EMOJI_TICK} <b>Order Completed:</b> Successfully purchased all <b>{delivered_count}/{amount}</b> numbers!{cost_line}",
            parse_mode="HTML",
        )
    else:
        failed_count = amount - delivered_count
        await message.answer(
            f"{EMOJI_WARN} <b>Order Finished:</b> Delivered <b>{delivered_count}/{amount}</b> numbers (Stock unavailable or limit reached: <b>{failed_count}</b> failed).{cost_line}",
            parse_mode="HTML",
        )


@router.message(F.text == "Active Numbers")
async def text_active_numbers(message: Message):
    if not await is_allowed(message.from_user.id):
        return
    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        user = await get_cached_user(message.from_user.id)
        if not user or not user.get("api_key"):
            return await message.answer(
                f"{EMOJI_WARN} Set your <b>API Key</b> first.", parse_mode="HTML"
            )
        client = HeroSMSClient(user["api_key"])
        try:
            res = await asyncio.wait_for(client.get_active_activations(), timeout=6.0)
        except Exception:
            return await message.answer(
                f"{EMOJI_WARN} <b>API Timeout</b> fetching active numbers.", parse_mode="HTML"
            )

        if not (isinstance(res, dict) and res.get("status") == "success"):
            err = res.get("title", str(res)) if isinstance(res, dict) else str(res)
            return await message.answer(
                f"{EMOJI_CROSS} <b>Error:</b> {html.escape(err)}", parse_mode="HTML"
            )

        activations = res.get("data", [])
        if not activations:
            return await message.answer(
                f"{EMOJI_WARN} <b>No active numbers.</b>", parse_mode="HTML"
            )

        await message.answer(
            f"{EMOJI_ID} <b>Active Numbers ({len(activations)}):</b>",
            reply_markup=kb.active_numbers_menu(activations),
            parse_mode="HTML",
        )


@router.callback_query(F.data == "cancel_all_active")
async def cb_cancel_all_active(callback: CallbackQuery):
    if not await is_allowed(callback.from_user.id):
        return
    user = await get_cached_user(callback.from_user.id)
    client = HeroSMSClient(user["api_key"])
    try:
        res = await asyncio.wait_for(client.get_active_activations(), timeout=6.0)
    except Exception:
        return await callback.answer("API Timeout.", show_alert=True)

    if not (isinstance(res, dict) and res.get("status") == "success"):
        return await callback.answer("Failed to fetch active numbers.", show_alert=True)
    activations = res.get("data", [])
    if not activations:
        return await callback.answer("No active numbers to cancel.", show_alert=True)

    await callback.message.edit_text(
        f"{EMOJI_CLOCK} Cancelling <b>{len(activations)}</b> numbers... please wait.",
        parse_mode="HTML",
    )

    async def cancel_one(act):
        aid = str(act.get("activationId", ""))
        if not aid:
            return False
        try:
            r = await asyncio.wait_for(client.set_status(aid, 8), timeout=6.0)
            if (isinstance(r, str) and ("CANCEL" in r)) or (
                isinstance(r, dict) and r.get("status") == "success"
            ):
                await db.delete_activation(aid)
                return True
        except Exception:
            pass
        return False

    results = await asyncio.gather(*[cancel_one(a) for a in activations])
    ok = sum(1 for x in results if x)
    await callback.message.edit_text(
        f"{EMOJI_TICK} Cancelled <b>{ok}/{len(activations)}</b> numbers. Balance refunded.",
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("active_cancel_"))
async def cb_active_cancel(callback: CallbackQuery):
    touch_user_activity(callback.from_user.id)
    aid = callback.data[len("active_cancel_"):]
    user = await get_cached_user(callback.from_user.id)
    client = HeroSMSClient(user["api_key"])
    try:
        r = await asyncio.wait_for(client.set_status(aid, 8), timeout=6.0)
    except Exception:
        return await callback.answer("API Timeout.", show_alert=True)

    if isinstance(r, str) and ("CANCEL" in r):
        await db.delete_activation(aid)
        await callback.answer("Cancelled!", show_alert=True)
        res = await client.get_active_activations()
        if isinstance(res, dict) and res.get("status") == "success":
            acts = res.get("data", [])
            if not acts:
                await callback.message.edit_text(
                    f"{EMOJI_WARN} <b>No active numbers left.</b>", parse_mode="HTML"
                )
            else:
                await callback.message.edit_reply_markup(reply_markup=kb.active_numbers_menu(acts))
    elif isinstance(r, str) and "EARLY_CANCEL_DENIED" in r:
        await callback.answer("Cannot cancel within first 2 minutes.", show_alert=True)
    else:
        await callback.answer("Failed to cancel.", show_alert=True)


@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        f"{EMOJI_KEY} <b>Admin Control Panel Activated!</b>\n\nKeyboard switched to Admin tools:",
        reply_markup=kb.admin_reply_menu(),
        parse_mode="HTML",
    )


@router.message(F.text == "Back to User Menu")
async def back_to_user_menu(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        f"{EMOJI_PLANE} <b>Switched back to User Menu:</b>",
        reply_markup=kb.main_reply_menu(),
        parse_mode="HTML",
    )


@router.message(F.text == "Buy Config (Operator/Price)")
async def admin_buy_config(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    current_op = await get_active_operator()
    current_price = await get_active_max_price()
    text = (
        f"{EMOJI_KEY} <b>Live Purchase Configuration:</b>\n\n"
        f"{EMOJI_FLAG} <b>Target Operator:</b> <code>{current_op.upper()}</code>\n"
        f"{EMOJI_CARD} <b>Maximum Price:</b> <code>${current_price:.3f}</code>\n\n"
        f"Click below to change instantly:"
    )
    await message.answer(
        text, reply_markup=kb.admin_config_menu(current_op, current_price), parse_mode="HTML"
    )


@router.callback_query(F.data.startswith("cfg_op_"))
async def cb_config_quick_operator(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return await callback.answer("Unauthorized", show_alert=True)
    op = callback.data[len("cfg_op_"):]
    await update_cached_setting("buy_operator", op)
    await callback.answer(f"Operator set to: {op.upper()}", show_alert=True)
    current_price = await get_active_max_price()
    text = (
        f"{EMOJI_KEY} <b>Live Purchase Configuration:</b>\n\n"
        f"{EMOJI_FLAG} <b>Target Operator:</b> <code>{op.upper()}</code>\n"
        f"{EMOJI_CARD} <b>Maximum Price:</b> <code>${current_price:.3f}</code>\n\n"
        f"Click below to change instantly:"
    )
    await callback.message.edit_text(
        text, reply_markup=kb.admin_config_menu(op, current_price), parse_mode="HTML"
    )


@router.callback_query(F.data == "cfg_set_operator")
async def cb_cfg_set_op_manual(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await callback.message.edit_text(
        f"{EMOJI_KEY} Send the operator code (e.g. <code>claro</code>, <code>movistar</code>, <code>tigo</code>, or <code>any</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_operator)


@router.message(BotStates.waiting_for_operator)
async def process_manual_operator(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip().lower()
    if text in ["cancel", "back"] or message.text.strip() in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Operator setting cancelled.</b>", parse_mode="HTML"
        )

    await update_cached_setting("buy_operator", text)
    await state.clear()
    await message.answer(
        f"{EMOJI_TICK} Purchase operator updated to: <b>{text.upper()}</b>", parse_mode="HTML"
    )


@router.callback_query(F.data == "cfg_set_price")
async def cb_cfg_set_price(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await callback.message.edit_text(
        f"{EMOJI_CARD} Send the new <b>Max Price</b> in USD (e.g. <code>0.145</code>, <code>0.20</code>, <code>0.41</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_max_price)


@router.message(BotStates.waiting_for_max_price)
async def process_manual_max_price(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Max price update cancelled.</b>", parse_mode="HTML"
        )
    try:
        val = float(text)
        if val <= 0:
            raise ValueError
    except Exception:
        return await message.answer(
            f"{EMOJI_WARN} Please send a valid positive number:", parse_mode="HTML"
        )

    await update_cached_setting("buy_max_price", str(val))
    await state.clear()
    await message.answer(
        f"{EMOJI_TICK} Max purchase price set to: <b>${val:.3f}</b>", parse_mode="HTML"
    )


@router.callback_query(F.data == "menu_admin_close")
async def cb_admin_menu_close(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    try:
        await callback.message.delete()
    except Exception:
        pass


@router.message(F.text == "Manage Excluded Prefixes")
async def admin_manage_prefixes(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    prefixes = await get_active_prefixes()
    pref_str = ", ".join([f"<code>{p}</code>" for p in prefixes]) if prefixes else "<i>None</i>"
    text = (
        f"{EMOJI_BAN} <b>Excluded Prefixes Manager</b>\n\n"
        f"Currently Excluded (<b>{len(prefixes)}</b>):\n{pref_str}\n\n"
        f"Select an action below:"
    )
    await message.answer(text, reply_markup=kb.prefix_manage_menu(), parse_mode="HTML")


@router.callback_query(F.data == "pfx_view")
async def cb_pfx_view(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    prefixes = await get_active_prefixes()
    pref_str = "\n".join([f"• <code>{p}</code>" for p in prefixes]) if prefixes else "<i>No excluded prefixes</i>"
    await callback.message.answer(
        f"{EMOJI_CHART} <b>All Excluded Prefixes:</b>\n\n{pref_str}", parse_mode="HTML"
    )
    await callback.answer()


@router.callback_query(F.data == "pfx_add")
async def cb_pfx_add(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await callback.message.edit_text(
        f"{EMOJI_BAN} Send the prefix you want to exclude (e.g. <code>57319</code> or multiple separated by commas):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_add_prefix)


@router.message(BotStates.waiting_for_add_prefix)
async def process_add_prefix(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Action cancelled.</b>", parse_mode="HTML"
        )

    current = await get_active_prefixes()
    new_items = [re.sub(r"[^\d]", "", x) for x in text.split(",") if re.sub(r"[^\d]", "", x)]
    if not new_items:
        return await message.answer(
            f"{EMOJI_WARN} Please send valid numeric prefix(es):", parse_mode="HTML"
        )

    added = []
    for item in new_items:
        if item not in current:
            current.append(item)
            added.append(item)

    await update_cached_setting("buy_excluded_prefixes", json.dumps(current))
    await state.clear()
    await message.answer(
        f"{EMOJI_TICK} <b>Added Prefixes:</b> {', '.join(added)}\n"
        f"<b>Total Active:</b> <code>{len(current)}</code>",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "pfx_clear_all")
async def cb_pfx_clear_all(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    await update_cached_setting("buy_excluded_prefixes", json.dumps([]))
    await callback.message.edit_text(
        f"{EMOJI_TICK} <b>All excluded prefixes have been cleared!</b>", parse_mode="HTML"
    )
    await callback.answer("Cleared all prefixes!")


@router.callback_query(F.data == "pfx_remove")
async def cb_pfx_remove(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    current = await get_active_prefixes()
    pref_str = ", ".join([f"<code>{p}</code>" for p in current]) if current else "<i>None</i>"
    await callback.message.edit_text(
        f"Currently excluded: {pref_str}\n\n"
        "Send the prefix(es) you want to remove (e.g. <code>57319, 57350</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_remove_prefix)


@router.message(BotStates.waiting_for_remove_prefix)
async def process_remove_prefix(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Action cancelled.</b>", parse_mode="HTML"
        )

    current = await get_active_prefixes()
    raw_targets = re.findall(r"\d+", text)
    if not raw_targets:
        return await message.answer(
            f"{EMOJI_WARN} Please send valid numeric prefix(es):", parse_mode="HTML"
        )

    removed = []
    not_found = []
    for t in raw_targets:
        if t in current:
            current.remove(t)
            removed.append(t)
        else:
            not_found.append(t)

    await update_cached_setting("buy_excluded_prefixes", json.dumps(current))
    await state.clear()

    reply_lines = []
    if removed:
        reply_lines.append(f"{EMOJI_TICK} <b>Removed ({len(removed)}):</b> {', '.join(removed)}")
    if not_found:
        reply_lines.append(f"{EMOJI_WARN} <b>Not found:</b> {', '.join(not_found)}")
    reply_lines.append(f"<b>Remaining active:</b> <code>{len(current)}</code>")

    await message.answer("\n".join(reply_lines), parse_mode="HTML")


# --- Tag-Safe HTML Chunker (Prevents Unclosed Start Tag Errors) ---
def split_html_chunks(blocks: list[str], max_len: int = 3600) -> list[str]:
    chunks: list[str] = []
    current = ""
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= max_len:
            current = candidate
        else:
            if current:
                chunks.append(current)
            if len(block) <= max_len:
                current = block
            else:
                sub_current = ""
                for line in block.split("\n"):
                    sub_cand = f"{sub_current}\n{line}" if sub_current else line
                    if len(sub_cand) <= max_len:
                        sub_current = sub_cand
                    else:
                        if sub_current:
                            chunks.append(sub_current)
                        sub_current = line
                current = sub_current
    if current:
        chunks.append(current)
    return chunks


def _make_styled_inline_btn(text: str, callback_data: str, style: str) -> InlineKeyboardButton:
    try:
        return InlineKeyboardButton(text=text, callback_data=callback_data, style=style)
    except TypeError:
        return InlineKeyboardButton(text=text, callback_data=callback_data)


# --- Clean & Readable 3-in-1 Combo Analytics Builder ---
def analytics_action_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _make_styled_inline_btn(
                    "Refresh Analytics",
                    callback_data="admin_refresh_analytics",
                    style="success",
                ),
                _make_styled_inline_btn(
                    "Clear Cache",
                    callback_data="admin_clear_cache",
                    style="primary",
                ),
            ]
        ]
    )


async def build_analytics_report() -> tuple[list[str], float]:
    t_start = time.perf_counter()
    try:
        users = await asyncio.wait_for(db.get_approved_users(), timeout=5.0)
    except Exception as e:
        elapsed = time.perf_counter() - t_start
        return (
            [f"{EMOJI_CROSS} <b>Database Error:</b> Could not load users ({html.escape(str(e))})."],
            elapsed,
        )

    if not users:
        elapsed = time.perf_counter() - t_start
        return [f"{EMOJI_WARN} <b>No approved users found.</b>"], elapsed

    default_price = await get_active_max_price()

    async def fetch_user_metrics(u: dict):
        uid = u["user_id"]
        api_key = u.get("api_key")

        async def get_wallet_and_active() -> tuple[str, int, float]:
            if not api_key:
                return "N/A", 0, 0.0
            client = HeroSMSClient(api_key)
            bal_task = asyncio.wait_for(client.get_balance(), timeout=2.5)
            act_task = asyncio.wait_for(client.get_active_activations(), timeout=2.5)
            bal_res, act_res = await asyncio.gather(bal_task, act_task, return_exceptions=True)

            if isinstance(bal_res, (int, float)):
                bal_str = f"${float(bal_res):.3f}"
            else:
                bal_str = "N/A"

            active_cnt = 0
            hold_amt = 0.0
            if isinstance(act_res, dict) and act_res.get("status") == "success":
                acts = act_res.get("data") or []
                if isinstance(acts, list):
                    active_cnt = len(acts)
                    for a in acts:
                        try:
                            c = a.get("activationCost") or a.get("cost") or a.get("price")
                            hold_amt += float(c) if c is not None else float(default_price)
                        except Exception:
                            hold_amt += float(default_price)
            return bal_str, active_cnt, hold_amt

        results = await asyncio.gather(
            get_wallet_and_active(),
            get_bd_user_otp_stats(uid),
            return_exceptions=True,
        )
        if isinstance(results[0], tuple) and len(results[0]) == 3:
            bal_str, active_cnt, hold_amt = results[0]
        else:
            bal_str, active_cnt, hold_amt = "N/A", 0, 0.0

        if isinstance(results[1], tuple) and len(results[1]) == 3:
            today_otp, yest_otp, last_otp_str = results[1]
        else:
            today_otp, yest_otp, last_otp_str = 0, 0, "Never"

        return bal_str, active_cnt, hold_amt, today_otp, yest_otp, last_otp_str

    metrics_raw = await asyncio.gather(
        *[fetch_user_metrics(u) for u in users],
        return_exceptions=True,
    )

    metrics_list = []
    for item in metrics_raw:
        if isinstance(item, tuple) and len(item) == 6:
            metrics_list.append(item)
        else:
            metrics_list.append(("N/A", 0, 0.0, 0, 0, "Never"))

    total_bot_bought = sum(int(u.get("total_purchased") or 0) for u in users)
    total_bot_otps = sum(int(u.get("total_otps") or 0) for u in users)
    total_today_otps = sum(m[3] for m in metrics_list)
    total_yest_otps = sum(m[4] for m in metrics_list)
    total_active_nums = sum(m[1] for m in metrics_list)
    total_hold_bal = sum(m[2] for m in metrics_list)
    online_count = sum(1 for u in users if is_user_online(u["user_id"]))
    overall_success_rate = (
        (total_bot_otps / total_bot_bought * 100) if total_bot_bought > 0 else 0.0
    )

    now_utc = datetime.now(timezone.utc)
    now_bd_str = get_bd_now().strftime("%d %b %Y, %I:%M %p BD")

    header_block = (
        f"{EMOJI_CHART} <b>System-Wide Performance & Analytics</b>\n"
        f"{EMOJI_CLOCK} <code>{now_bd_str}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{EMOJI_USER} <b>Total Users:</b> <code>{len(users)}</code> (🟢 Online: <b>{online_count}</b>)\n"
        f"{EMOJI_BOX} <b>Active Numbers:</b> <code>{total_active_nums}</code> | <b>Hold:</b> <code>${total_hold_bal:.3f}</code>\n"
        f"{EMOJI_CARD} <b>Today OTPs (BD):</b> <b>{total_today_otps}</b>\n"
        f"{EMOJI_CARD} <b>Yesterday OTPs:</b> <b>{total_yest_otps}</b>\n"
        f"{EMOJI_TICK} <b>Lifetime:</b> <b>{total_bot_otps}/{total_bot_bought}</b> (<b>{overall_success_rate:.1f}%</b>)\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{EMOJI_USER} <b>User Activity Breakdown:</b>"
    )

    blocks = [header_block]

    for idx, (
        u,
        (user_bal_str, active_cnt, hold_amt, daily_otp, yest_otp, last_otp_str),
    ) in enumerate(zip(users, metrics_list), 1):
        uid = u["user_id"]
        uname = f"@{u['username']}" if u.get("username") else "No Username"
        total_purchased = int(u.get("total_purchased") or 0)
        total_otps = int(u.get("total_otps") or 0)
        user_success_rate = (
            (total_otps / total_purchased * 100) if total_purchased > 0 else 0.0
        )

        status_badge = "🟢 Online" if is_user_online(uid) else "⚪ Offline"

        exp = u.get("expiry_date")
        time_left_str = "Lifetime"
        if exp and exp != "LIFETIME":
            try:
                exp_date = datetime.strptime(exp, "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                )
                if exp_date > now_utc:
                    delta = exp_date - now_utc
                    time_left_str = f"{delta.days}d left"
                else:
                    time_left_str = "Expired"
            except Exception:
                pass

        full_name_clean = html.escape(str(u.get("full_name") or "User"))
        raw_key = str(u.get("api_key") or "").strip()
        api_display = f"<code>{html.escape(raw_key)}</code>" if raw_key else "<i>Not Set</i>"
        bal_display = "<code>N/A</code>" if user_bal_str == "N/A" else f"<b>{user_bal_str}</b>"
        hold_display = f"<code>${hold_amt:.3f}</code>" if user_bal_str != "N/A" else "<code>N/A</code>"

        user_block = (
            f"<b>{idx}. {full_name_clean}</b> ({uname}) • <b>{status_badge}</b>\n"
            f"   {EMOJI_ID} <b>ID:</b> <code>{uid}</code> | <b>Sub:</b> <code>{time_left_str}</code>\n"
            f"   {EMOJI_KEY} <b>API Key:</b> {api_display}\n"
            f"   {EMOJI_CARD} <b>Balance:</b> {bal_display} | <b>Active:</b> <b>{active_cnt}</b> (<b>Hold:</b> {hold_display})\n"
            f"   {EMOJI_BOX} <b>Today OTP:</b> <b>{daily_otp}</b>\n"
            f"   {EMOJI_BOX} <b>Yesterday OTP:</b> <b>{yest_otp}</b>\n"
            f"   {EMOJI_CHART} <b>Total:</b> <b>{total_otps}/{total_purchased}</b> (<b>{user_success_rate:.1f}%</b>)\n"
            f"   {EMOJI_CLOCK} <b>Last OTP:</b> <code>{last_otp_str}</code>"
        )
        blocks.append(user_block)

    elapsed = time.perf_counter() - t_start
    blocks.append(f"{EMOJI_CLOCK} <i>Updated in {elapsed:.2f}s</i>")
    logging.info(f"Analytics report generated in {elapsed:.2f}s for {len(users)} users")
    return split_html_chunks(blocks, max_len=3600), elapsed


@router.message(F.text == "Users & Activity Analytics")
async def admin_combined_analytics(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    try:
        async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
            chunks, _ = await build_analytics_report()
            markup = analytics_action_keyboard()
            sent_ids: list[int] = []
            for i, chunk in enumerate(chunks):
                sent_msg = await message.answer(
                    chunk,
                    reply_markup=markup if i == len(chunks) - 1 else None,
                    parse_mode="HTML",
                )
                sent_ids.append(sent_msg.message_id)
            if sent_ids:
                ANALYTICS_MSG_GROUPS[sent_ids[-1]] = sent_ids
    except Exception as e:
        logging.error(f"Analytics handler failed: {e}")
        await message.answer(
            f"{EMOJI_CROSS} <b>Analytics Error:</b> <code>{html.escape(str(e))}</code>",
            parse_mode="HTML",
        )


@router.callback_query(F.data == "admin_refresh_analytics")
async def cb_admin_refresh_analytics(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return await callback.answer("Unauthorized", show_alert=True)
    await callback.answer("Refreshing in place...")
    try:
        chunks, _ = await build_analytics_report()
        markup = analytics_action_keyboard()
        chat_id = callback.message.chat.id
        anchor_id = callback.message.message_id
        msg_ids = ANALYTICS_MSG_GROUPS.get(anchor_id) or [anchor_id]

        for i in range(min(len(chunks), len(msg_ids))):
            is_last = i == len(chunks) - 1
            try:
                await callback.bot.edit_message_text(
                    text=chunks[i],
                    chat_id=chat_id,
                    message_id=msg_ids[i],
                    reply_markup=markup if is_last else None,
                    parse_mode="HTML",
                )
            except Exception:
                pass

        if len(msg_ids) > len(chunks):
            for extra_id in msg_ids[len(chunks) :]:
                try:
                    await callback.bot.delete_message(chat_id=chat_id, message_id=extra_id)
                except Exception:
                    pass
            ANALYTICS_MSG_GROUPS[msg_ids[len(chunks) - 1]] = msg_ids[: len(chunks)]

        elif len(chunks) > len(msg_ids):
            new_ids = list(msg_ids)
            for i in range(len(msg_ids), len(chunks)):
                is_last = i == len(chunks) - 1
                extra_msg = await callback.bot.send_message(
                    chat_id=chat_id,
                    text=chunks[i],
                    reply_markup=markup if is_last else None,
                    parse_mode="HTML",
                )
                new_ids.append(extra_msg.message_id)
            ANALYTICS_MSG_GROUPS[new_ids[-1]] = new_ids
    except Exception as e:
        logging.warning(f"Analytics in-place refresh failed: {e}")


@router.callback_query(F.data == "admin_clear_cache")
async def cb_admin_clear_cache(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return await callback.answer("Unauthorized", show_alert=True)
    u_count, s_count = clear_all_caches()
    logging.info(f"Admin cleared cache ({u_count} users, {s_count} settings)")
    await callback.answer(
        f"Cache cleared! ({u_count} users, {s_count} settings refreshed)",
        show_alert=True,
    )


@router.message(F.text == "Clear Cache")
@router.message(Command("clearcache"))
async def cmd_admin_clear_cache(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    u_count, s_count = clear_all_caches()
    await message.answer(
        f"{EMOJI_TICK} <b>Cache Cleared Successfully!</b>\n"
        f"Cleared <code>{u_count}</code> user entries & <code>{s_count}</code> settings.",
        parse_mode="HTML",
    )


@router.message(F.text == "Toggle Maintenance")
async def admin_toggle_maint(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    current = await get_cached_setting("maintenance", "0")
    new_val = "0" if current == "1" else "1"
    await update_cached_setting("maintenance", new_val)
    status_label = (
        f"ENABLED (Users Locked {EMOJI_CROSS})"
        if new_val == "1"
        else f"DISABLED (Normal Mode {EMOJI_TICK})"
    )
    await message.answer(
        f"{EMOJI_WARN} <b>Maintenance Mode</b> is now: <b>{status_label}</b>",
        parse_mode="HTML",
    )


@router.message(F.text == "Ban / Unban User")
async def admin_req_ban(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        f"{EMOJI_BAN} Send the <b>User ID</b> to Ban / Unban (or send <code>cancel</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_ban_id)


@router.message(BotStates.waiting_for_ban_id)
async def process_ban_id(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Ban/Unban action cancelled.</b>", parse_mode="HTML"
        )

    try:
        target = int(text)
    except Exception:
        return await message.answer(
            f"{EMOJI_WARN} Invalid ID. Send a numeric <b>User ID</b>:", parse_mode="HTML"
        )

    user = await get_cached_user(target)
    if not user:
        return await message.answer(
            f"{EMOJI_CROSS} User not found in database. Try another ID:", parse_mode="HTML"
        )

    new_status = not bool(user.get("is_banned"))
    await db.set_ban_status(target, new_status)
    invalidate_user_cache(target)
    label = f"BANNED {EMOJI_BAN}" if new_status else f"UNBANNED {EMOJI_TICK}"
    await message.answer(
        f"User <code>{target}</code> is now <b>{label}</b>.", parse_mode="HTML"
    )
    await state.clear()


@router.message(F.text == "Unapprove / Revoke Access")
async def admin_revoke_access_req(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        f"{EMOJI_LOCK} Send the <b>User ID</b> to revoke access (or send <code>cancel</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_unapprove_id)


@router.message(BotStates.waiting_for_unapprove_id)
async def process_unapprove_id(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Unapprove action cancelled.</b>", parse_mode="HTML"
        )

    try:
        target = int(text)
    except Exception:
        return await message.answer(
            f"{EMOJI_WARN} Invalid ID. Send a numeric <b>User ID</b>:", parse_mode="HTML"
        )

    await db.set_approval_status(target, False)
    invalidate_user_cache(target)
    await message.answer(
        f"{EMOJI_LOCK} Access revoked for user <code>{target}</code>.", parse_mode="HTML"
    )
    bot = get_bot_instance()
    if bot:
        try:
            await bot.send_message(
                target,
                f"{EMOJI_WARN} <b>Access Revoked:</b> Your bot access has been revoked by the Admin.",
                reply_markup=ReplyKeyboardRemove(),
                parse_mode="HTML",
            )
        except Exception:
            pass
    await state.clear()


@router.message(F.text == "Extend User Subscription")
async def admin_extend_user_req(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        f"{EMOJI_CLOCK} Send the <b>User ID</b> to extend subscription (or send <code>cancel</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_extend_id)


@router.message(BotStates.waiting_for_extend_id)
async def process_extend_user_id(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Extend action cancelled.</b>", parse_mode="HTML"
        )

    try:
        target = int(text)
    except Exception:
        return await message.answer(
            f"{EMOJI_WARN} Invalid ID. Send a numeric <b>User ID</b>:", parse_mode="HTML"
        )

    user = await get_cached_user(target)
    if not user:
        return await message.answer(
            f"{EMOJI_CROSS} User not found. Try another ID:", parse_mode="HTML"
        )

    await state.update_data(extend_target_id=target)
    await message.answer(
        f"{EMOJI_USER} User <code>{target}</code> selected.\nNow send the number of <b>days</b> to add (e.g. <code>1</code>, <code>3</code>, <code>7</code>, <code>30</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_extend_days)


@router.message(BotStates.waiting_for_extend_days)
async def process_extend_days(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip()
    if text.lower() in ["cancel", "back"] or text in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Extend action cancelled.</b>", parse_mode="HTML"
        )

    try:
        days = int(text)
        if days <= 0:
            raise ValueError
    except Exception:
        return await message.answer(
            f"{EMOJI_WARN} Enter a positive number of days:", parse_mode="HTML"
        )

    data = await state.get_data()
    target = data.get("extend_target_id")
    await state.clear()

    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        new_exp = await db.extend_user_subscription(target, days)
        invalidate_user_cache(target)
        if new_exp:
            await message.answer(
                f"{EMOJI_TICK} Subscription extended by <b>{days} days</b> for <code>{target}</code>!\n"
                f"<b>New Expiry:</b> <code>{new_exp}</code>",
                parse_mode="HTML",
            )
            bot = get_bot_instance()
            if bot:
                try:
                    await bot.send_message(
                        target,
                        f"{EMOJI_TICK} <b>Subscription Extended!</b>\n\nYour access has been extended by <b>{days} days</b>.\n<b>Valid until:</b> <code>{new_exp}</code>",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
        else:
            await message.answer(
                f"{EMOJI_CROSS} <b>Failed to extend subscription.</b>", parse_mode="HTML"
            )


@router.message(F.text == "Broadcast Message")
async def admin_req_broadcast(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        f"{EMOJI_PLANE} Send the message to broadcast (or type <code>cancel</code>):",
        parse_mode="HTML",
    )
    await state.set_state(BotStates.waiting_for_broadcast)


@router.message(BotStates.waiting_for_broadcast)
async def process_broadcast(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    if message.text.strip().lower() in ["cancel", "back"] or message.text.strip() in MENU_BUTTONS:
        await state.clear()
        return await message.answer(
            f"{EMOJI_WARN} <b>Broadcast cancelled.</b>", parse_mode="HTML"
        )

    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        users = await db.get_all_users()
        sent = 0
        for uid in users:
            try:
                await message.bot.send_message(
                    uid,
                    f"{EMOJI_PLANE} <b>Announcement:</b>\n\n{message.text}",
                    parse_mode="HTML",
                )
                sent += 1
                await asyncio.sleep(0.05)
            except Exception:
                pass
        await message.answer(
            f"{EMOJI_TICK} Broadcast sent to <b>{sent}</b> users.", parse_mode="HTML"
        )
        await state.clear()


@router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery):
    await callback.answer()
