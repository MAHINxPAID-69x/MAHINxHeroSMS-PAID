from aiogram.types import (
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)


def _mk_reply_btn(
    text: str,
    icon_custom_emoji_id: str | None = None,
    style: str | None = None,
) -> KeyboardButton:
    kwargs: dict = {"text": text}
    if icon_custom_emoji_id:
        kwargs["icon_custom_emoji_id"] = icon_custom_emoji_id
    if style:
        kwargs["style"] = style
    try:
        return KeyboardButton(**kwargs)
    except TypeError:
        kwargs.pop("icon_custom_emoji_id", None)
        try:
            return KeyboardButton(**kwargs)
        except TypeError:
            return KeyboardButton(text=text)


def _mk_inline_btn(
    text: str,
    callback_data: str | None = None,
    copy_text: CopyTextButton | None = None,
    icon_custom_emoji_id: str | None = None,
    style: str | None = None,
) -> InlineKeyboardButton:
    kwargs: dict = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if copy_text is not None:
        kwargs["copy_text"] = copy_text
    if icon_custom_emoji_id:
        kwargs["icon_custom_emoji_id"] = icon_custom_emoji_id
    if style:
        kwargs["style"] = style
    try:
        return InlineKeyboardButton(**kwargs)
    except TypeError:
        kwargs.pop("icon_custom_emoji_id", None)
        try:
            return InlineKeyboardButton(**kwargs)
        except TypeError:
            fallback: dict = {"text": text}
            if callback_data is not None:
                fallback["callback_data"] = callback_data
            if copy_text is not None:
                fallback["copy_text"] = copy_text
            return InlineKeyboardButton(**fallback)


def main_reply_menu() -> ReplyKeyboardMarkup:
    keyboard = [
        [
            _mk_reply_btn("Bulk Buy Numbers", icon_custom_emoji_id="5257812301399725616", style="success"),
            _mk_reply_btn("Active Numbers", icon_custom_emoji_id="5289967908309442996", style="primary"),
        ],
        [
            _mk_reply_btn("Balance", icon_custom_emoji_id="5206330150433595241", style="success"),
            _mk_reply_btn("Profile", icon_custom_emoji_id="5397693616602755866", style="primary"),
        ],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def admin_reply_menu() -> ReplyKeyboardMarkup:
    keyboard = [
        [
            _mk_reply_btn("Users & Activity Analytics", icon_custom_emoji_id="5231200819986047254", style="primary"),
        ],
        [
            _mk_reply_btn("Buy Config (Operator/Price)", icon_custom_emoji_id="5176966310920983412", style="primary"),
            _mk_reply_btn("Manage Excluded Prefixes", icon_custom_emoji_id="5100388225149310843", style="primary"),
        ],
        [
            _mk_reply_btn("Broadcast Message", icon_custom_emoji_id="5165465711352223465", style="primary"),
            _mk_reply_btn("Extend User Subscription", icon_custom_emoji_id="5215394081911351762", style="success"),
        ],
        [
            _mk_reply_btn("Ban / Unban User", icon_custom_emoji_id="5100388225149310843", style="danger"),
            _mk_reply_btn("Unapprove / Revoke Access", icon_custom_emoji_id="5100304499056844996", style="danger"),
        ],
        [
            _mk_reply_btn("Toggle Maintenance", icon_custom_emoji_id="5334379984760604198", style="danger"),
            _mk_reply_btn("Clear Cache", icon_custom_emoji_id="5283084125192590161", style="success"),
        ],
        [
            _mk_reply_btn("Back to User Menu", icon_custom_emoji_id="5165465711352223465", style="primary"),
        ],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def admin_config_menu(current_op: str, current_price: float) -> InlineKeyboardMarkup:
    inline_keyboard = [
        [
            _mk_inline_btn(
                f"Operator: {current_op.upper()}",
                callback_data="cfg_set_operator",
                icon_custom_emoji_id="5176966310920983412",
                style="primary",
            ),
            _mk_inline_btn(
                f"Max Price: ${current_price:.3f}",
                callback_data="cfg_set_price",
                icon_custom_emoji_id="5206330150433595241",
                style="primary",
            ),
        ],
        [
            _mk_inline_btn("Any Operator", callback_data="cfg_op_any", icon_custom_emoji_id="5283084125192590161", style="success"),
            _mk_inline_btn("Claro Only", callback_data="cfg_op_claro", icon_custom_emoji_id="5294010206974397371", style="success"),
        ],
        [
            _mk_inline_btn("Movistar Only", callback_data="cfg_op_movistar", icon_custom_emoji_id="5294010206974397371", style="success"),
            _mk_inline_btn("Tigo Only", callback_data="cfg_op_tigo", icon_custom_emoji_id="5294010206974397371", style="success"),
        ],
        [
            _mk_inline_btn("Back", callback_data="menu_admin_close", icon_custom_emoji_id="5100304499056844996", style="danger"),
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=inline_keyboard)


def prefix_manage_menu() -> InlineKeyboardMarkup:
    inline_keyboard = [
        [
            _mk_inline_btn("Add Prefix", callback_data="pfx_add", icon_custom_emoji_id="5283084125192590161", style="success"),
            _mk_inline_btn("Remove Prefix", callback_data="pfx_remove", icon_custom_emoji_id="5100304499056844996", style="primary"),
        ],
        [
            _mk_inline_btn("Clear All", callback_data="pfx_clear_all", icon_custom_emoji_id="5100388225149310843", style="danger"),
            _mk_inline_btn("View All", callback_data="pfx_view", icon_custom_emoji_id="5231200819986047254", style="primary"),
        ],
        [
            _mk_inline_btn("Back", callback_data="menu_admin_close", icon_custom_emoji_id="5165465711352223465", style="primary"),
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=inline_keyboard)


def profile_menu() -> InlineKeyboardMarkup:
    inline_keyboard = [
        [
            _mk_inline_btn("Change API Key", callback_data="profile_change_key", icon_custom_emoji_id="5176966310920983412", style="primary"),
        ],
        [
            _mk_inline_btn("Back", callback_data="menu_main", icon_custom_emoji_id="5165465711352223465", style="primary"),
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=inline_keyboard)


def back_button(callback_data: str = "menu_main") -> InlineKeyboardMarkup:
    inline_keyboard = [
        [
            _mk_inline_btn("Back", callback_data=callback_data, icon_custom_emoji_id="5165465711352223465", style="primary"),
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=inline_keyboard)


def number_action_menu(activation_id: str) -> InlineKeyboardMarkup:
    inline_keyboard = [
        [
            _mk_inline_btn(
                "Refresh OTP",
                callback_data=f"refresh_{activation_id}",
                icon_custom_emoji_id="5283084125192590161",
                style="success",
            ),
            _mk_inline_btn(
                "Cancel Number",
                callback_data=f"single_cancel_{activation_id}",
                icon_custom_emoji_id="5100304499056844996",
                style="danger",
            ),
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=inline_keyboard)


def active_numbers_menu(activations: list) -> InlineKeyboardMarkup:
    inline_keyboard = []
    for act in activations:
        aid = str(act.get("activationId", ""))
        phone = str(act.get("phoneNumber", "Unknown"))
        if aid:
            inline_keyboard.append([
                _mk_inline_btn(
                    f"Cancel +{phone}",
                    callback_data=f"active_cancel_{aid}",
                    icon_custom_emoji_id="5100304499056844996",
                    style="danger",
                )
            ])

    inline_keyboard.append([
        _mk_inline_btn("Cancel All Active", callback_data="cancel_all_active", icon_custom_emoji_id="5100388225149310843", style="danger")
    ])
    inline_keyboard.append([
        _mk_inline_btn("Back", callback_data="menu_main", icon_custom_emoji_id="5165465711352223465", style="primary")
    ])
    return InlineKeyboardMarkup(inline_keyboard=inline_keyboard)


def otp_copy_menu(otp_code: str) -> InlineKeyboardMarkup:
    code_str = str(otp_code).strip()
    btn = _mk_inline_btn(
        code_str,
        copy_text=CopyTextButton(text=code_str),
        icon_custom_emoji_id="5283084125192590161",
        style="success",
    )
    return InlineKeyboardMarkup(inline_keyboard=[[btn]])


def approval_duration_menu(user_id: int) -> InlineKeyboardMarkup:
    inline_keyboard = [
        [
            _mk_inline_btn("1 Day", callback_data=f"appr_{user_id}_1", icon_custom_emoji_id="5215394081911351762", style="primary"),
            _mk_inline_btn("3 Days", callback_data=f"appr_{user_id}_3", icon_custom_emoji_id="5215394081911351762", style="primary"),
        ],
        [
            _mk_inline_btn("7 Days", callback_data=f"appr_{user_id}_7", icon_custom_emoji_id="5215394081911351762", style="primary"),
            _mk_inline_btn("30 Days", callback_data=f"appr_{user_id}_30", icon_custom_emoji_id="5215394081911351762", style="primary"),
            _mk_inline_btn("Lifetime", callback_data=f"appr_{user_id}_life", icon_custom_emoji_id="5283084125192590161", style="success"),
        ],
        [
            _mk_inline_btn("Reject", callback_data=f"appr_{user_id}_reject", icon_custom_emoji_id="5100304499056844996", style="danger"),
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=inline_keyboard)
