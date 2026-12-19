"""Messages written by other bots.

With Bot-to-Bot Communication Mode on, Telegram hands us private messages from
any bot that has the mode on too and, because our privacy mode is off, every
message other bots post in our groups. Answering those by default is a trap: a
text-to-speech bot in the same group would read our transcript aloud, we would
transcribe that voice, and so on without end.

So the rule is an allowlist. A bot gets an answer only if its id is in
ALLOWED_BOT_IDS, and only for media; everything else from a bot is dropped
before it takes a transcription slot, without a word back.
"""
from __future__ import annotations

import logging
from typing import Optional

from cachetools import TTLCache

from config import ALLOWED_BOT_IDS

logger = logging.getLogger(__name__)

# One log line per bot and reason per hour: enough to find out why somebody's
# bot gets no answer, without a line for every message of a chatty group bot.
_logged: TTLCache = TTLCache(maxsize=1000, ttl=3600)


def sender_bot_id(update: object) -> Optional[int]:
    """Id of the bot that wrote this update's message; None for people.

    Anonymous admins and channels post in groups through Telegram's stand-in
    accounts (GroupAnonymousBot, Channel_Bot): `is_bot` is True there although
    a person is speaking. Telegram marks those messages with `sender_chat`.
    """
    user = getattr(update, "effective_user", None)
    if getattr(user, "is_bot", False) is not True:
        return None
    message = getattr(update, "effective_message", None)
    if getattr(message, "sender_chat", None) is not None:
        return None
    return user.id


def should_drop(update: object) -> bool:
    """True = written by a bot and not ours to answer."""
    bot_id = sender_bot_id(update)
    if bot_id is None:
        return False
    if bot_id not in ALLOWED_BOT_IDS:
        reason = "not_in_ALLOWED_BOT_IDS"
    else:
        # An allowed bot: new media only. Its texts, commands and edits stay
        # unanswered, so whatever it says to our reply cannot start a loop.
        message = getattr(update, "message", None)
        if message is not None and (
                message.voice or message.audio or message.video or message.video_note):
            return False
        reason = "not_new_media"
    if (bot_id, reason) not in _logged:
        _logged[(bot_id, reason)] = True
        logger.info("bot_sender_ignored bot_id=%s chat_type=%s reason=%s", bot_id,
                    getattr(getattr(update, "effective_chat", None), "type", None), reason)
    return True
