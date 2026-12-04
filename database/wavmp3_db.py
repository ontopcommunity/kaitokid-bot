from database import execute, fetchrow


# Chuyển file WAV sang MP3 theo từng nhóm (mặc định TẮT).
async def is_wavmp3_enabled(chat_id: int) -> bool:
    row = await fetchrow(
        "SELECT enabled FROM kk_wavmp3 WHERE chat_id = $1", chat_id
    )
    return bool(row and row["enabled"])


async def set_wavmp3(chat_id: int, enabled: bool) -> None:
    await execute(
        "INSERT INTO kk_wavmp3 (chat_id, enabled) VALUES ($1, $2) "
        "ON CONFLICT (chat_id) DO UPDATE SET enabled = EXCLUDED.enabled",
        chat_id,
        enabled,
    )


async def toggle_wavmp3(chat_id: int) -> bool:
    row = await fetchrow(
        "SELECT enabled FROM kk_wavmp3 WHERE chat_id = $1", chat_id
    )
    new_state = not (row and row["enabled"])
    await set_wavmp3(chat_id, new_state)
    return new_state
