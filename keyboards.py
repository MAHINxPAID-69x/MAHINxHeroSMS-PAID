from aiogram.types import (
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)


def _mk_reply_btn(text: str) -> KeyboardButton:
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
        for key in ("icon_custom_emoji_id", "style"):
            kwargs.pop(key, None)
        return InlineKeyboardButton(**kwargs)


def main_reply_menu() -> ReplyKeyboardMarkup:
    keyboard = [
        [_mk_reply_btn("Bulk Buy Numbers"), _mk_reply_btn("Active Numbers")],
        [_mk_reply_btn("Balance"), _mk_reply_btn("Profile")],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def admin_reply_menu() -> ReplyKeyboardMarkup:
    keyboard = [
        [_mk_reply_btn("Users & Activity Analytics")],
        [_mk_reply_btn("Buy Config (Operator/Price)"), _mk_reply_btn("Manage Excluded Prefixes")],
        [_mk_reply_btn("Broadcast Message"), _mk_reply_btn("Extend User Subscription")],
        [_mk_reply_btn("Ban / Unban User"), _mk_reply_btn("Unapprove / Revoke Access")],
        [_mk_reply_btn("Toggle Maintenance"), _mk_reply_btn("Clear Cache")],
        [_mk_reply_btn("Back to User Menu")],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)
