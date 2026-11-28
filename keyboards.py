else:
            welcome_text = f"{EMOJI_TICK} <b>Welcome Back!</b> Select an option below:"
            try:
                await message.answer(
                    welcome_text,
                    reply_markup=kb.main_reply_menu(),
                    parse_mode="HTML",
                )
            except Exception:
                fallback_kb = ReplyKeyboardMarkup(
                    keyboard=[
                        [KeyboardButton(text="Bulk Buy Numbers"), KeyboardButton(text="Active Numbers")],
                        [KeyboardButton(text="Balance"), KeyboardButton(text="Profile")],
                    ],
                    resize_keyboard=True,
                )
                await message.answer(
                    welcome_text,
                    reply_markup=fallback_kb,
                    parse_mode="HTML",
                )
