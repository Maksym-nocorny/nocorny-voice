"""Other bots: who gets an answer, and what that answer looks like."""
from __future__ import annotations

import datetime
import importlib
from unittest.mock import AsyncMock, MagicMock

import pytest
from google.api_core import exceptions as google_exceptions
from telegram import CallbackQuery, Chat, Message, Update, User, Voice
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut

import cache
import gemini_service
import rate_limit
from gemini_service import GeminiResult
from tests.test_handlers import _make_update_context, _make_voice, _probe
from utils import bot_senders

PARTNER, STRANGER, HUMAN = 5001, 5002, 7
ANONYMOUS_ADMIN, CHANNEL_STAND_IN = 1087968824, 136817688
_DATE = datetime.datetime(2026, 12, 19, tzinfo=datetime.timezone.utc)
_VOICE = {"voice": Voice("f", "uf", duration=5)}


@pytest.fixture(autouse=True)
def _allowlist(monkeypatch):
    monkeypatch.setattr(bot_senders, "ALLOWED_BOT_IDS", frozenset({PARTNER}))
    bot_senders._logged.clear()
    cache.clear_all()
    rate_limit.reset()
    yield
    cache.clear_all()
    rate_limit.reset()


def _update(user_id: int, *, is_bot: bool, chat=None, sender_chat=None, field="message", **kwargs):
    chat = chat or Chat(id=user_id, type=Chat.PRIVATE)
    msg = Message(message_id=1, date=_DATE, chat=chat, sender_chat=sender_chat,
                  from_user=User(id=user_id, first_name="u", is_bot=is_bot),
                  **(kwargs or _VOICE))
    return Update(update_id=1, **{field: msg})


_GROUP = Chat(id=-100500, type=Chat.SUPERGROUP, title="g")


# --------------------------------------------------------------------- Who gets an answer


def test_people_are_never_dropped():
    assert bot_senders.should_drop(_update(HUMAN, is_bot=False)) is False
    assert bot_senders.should_drop(_update(HUMAN, is_bot=False, text="/start")) is False
    assert bot_senders.should_drop(_update(HUMAN, is_bot=False, chat=_GROUP)) is False


def test_unknown_bot_is_dropped_everywhere():
    assert bot_senders.should_drop(_update(STRANGER, is_bot=True)) is True
    assert bot_senders.should_drop(_update(STRANGER, is_bot=True, chat=_GROUP)) is True
    assert bot_senders.should_drop(_update(STRANGER, is_bot=True, text="/start")) is True


def test_allowed_bot_gets_answers_for_new_media_only():
    assert bot_senders.should_drop(_update(PARTNER, is_bot=True)) is False
    assert bot_senders.should_drop(_update(PARTNER, is_bot=True, chat=_GROUP)) is False
    # its words, commands and edits must not be able to start a loop
    assert bot_senders.should_drop(_update(PARTNER, is_bot=True, text="thanks")) is True
    assert bot_senders.should_drop(_update(PARTNER, is_bot=True, text="/start")) is True
    assert bot_senders.should_drop(_update(PARTNER, is_bot=True, field="edited_message")) is True


@pytest.mark.parametrize("stand_in, sender", [
    (ANONYMOUS_ADMIN, _GROUP),
    (CHANNEL_STAND_IN, Chat(id=-100777, type=Chat.CHANNEL, title="c")),
])
def test_anonymous_admins_and_channels_are_people(stand_in, sender):
    """Telegram writes them as bots (`is_bot` true); they were transcribed
    before and must stay transcribed."""
    u = _update(stand_in, is_bot=True, chat=_GROUP, sender_chat=sender)
    assert bot_senders.sender_bot_id(u) is None
    assert bot_senders.should_drop(u) is False


def test_button_press_under_our_own_message_is_a_person():
    ours = Message(message_id=1, date=_DATE, chat=Chat(id=HUMAN, type=Chat.PRIVATE),
                   from_user=User(id=1, first_name="us", is_bot=True), text="stats")
    press = Update(update_id=1, callback_query=CallbackQuery(
        id="1", from_user=User(id=HUMAN, first_name="u", is_bot=False),
        chat_instance="c", message=ours, data="stats:x"))
    assert bot_senders.should_drop(press) is False


def test_empty_allowlist_answers_no_bot(monkeypatch):
    monkeypatch.setattr(bot_senders, "ALLOWED_BOT_IDS", frozenset())
    assert bot_senders.should_drop(_update(PARTNER, is_bot=True)) is True


def test_ignored_bot_is_logged_once_per_reason(caplog):
    with caplog.at_level("INFO", logger="utils.bot_senders"):
        for _ in range(5):
            bot_senders.should_drop(_update(STRANGER, is_bot=True))
            bot_senders.should_drop(_update(PARTNER, is_bot=True, text="hi"))
            bot_senders.should_drop(_update(PARTNER, is_bot=True))
    lines = [r.getMessage() for r in caplog.records if "bot_sender_ignored" in r.getMessage()]
    assert len(lines) == 2
    assert f"bot_id={STRANGER}" in lines[0] and "not_in_ALLOWED_BOT_IDS" in lines[0]
    assert f"bot_id={PARTNER}" in lines[1] and "not_new_media" in lines[1]


def test_allowlist_env_survives_junk(monkeypatch):
    import config
    try:
        monkeypatch.setenv("ALLOWED_BOT_IDS", " 11, ,x,-5, 22 ,")
        assert importlib.reload(config).ALLOWED_BOT_IDS == frozenset({11, 22})
        # "" rather than delenv: load_dotenv() would fill it in from a local .env
        monkeypatch.setenv("ALLOWED_BOT_IDS", "")
        assert importlib.reload(config).ALLOWED_BOT_IDS == frozenset()
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_update_processor_predicate(monkeypatch):
    """Both instances drop foreign bots; only the primary asks the backlog guard."""
    import bot
    guard = MagicMock(return_value="guard verdict")
    monkeypatch.setattr(bot.bot_lease, "backlog_drop", guard)
    for instance in (bot.bot_lease.PRIMARY, bot.bot_lease.STANDBY, ""):
        monkeypatch.setattr(bot, "BOT_INSTANCE", instance)
        assert bot._drop_update(_update(STRANGER, is_bot=True)) is True
    guard.assert_not_called()
    assert bot._drop_update(_update(HUMAN, is_bot=False)) is False
    monkeypatch.setattr(bot, "BOT_INSTANCE", bot.bot_lease.PRIMARY)
    assert bot._drop_update(_update(HUMAN, is_bot=False)) == "guard verdict"
    assert bot._drop_update(_update(PARTNER, is_bot=True)) == "guard verdict"


async def test_the_real_application_drops_foreign_bots(monkeypatch):
    """Through main(): the gate is only worth something if it is wired in."""
    import bot
    built = []
    monkeypatch.setattr(bot, "BOT_INSTANCE", "")
    monkeypatch.setattr(bot, "PORT", None)
    monkeypatch.setattr(bot, "setup_logging", lambda: None)
    monkeypatch.setattr(bot.Application, "run_polling", lambda self, **kw: built.append(self))
    bot.main()
    handled = []

    async def handle(who):
        handled.append(who)
    for who, is_bot in ((STRANGER, True), (PARTNER, True), (HUMAN, False)):
        await built[0].update_processor.process_update(_update(who, is_bot=is_bot), handle(who))
    assert handled == [PARTNER, HUMAN]


# --------------------------------------------------------------------- What the answer looks like


@pytest.fixture
def engine(monkeypatch):
    """No worker, loud audio, Gemini answers "the text"."""
    import audio_probe
    import stt_remote
    monkeypatch.setattr(audio_probe, "measure", _probe(-20.0))
    monkeypatch.setattr(stt_remote, "is_available", lambda: False)
    spy = AsyncMock(return_value=GeminiResult(text="the text", prompt_tokens=1,
                                              candidates_tokens=1, total_tokens=2))
    monkeypatch.setattr(gemini_service, "transcribe", spy)
    return spy


def _bot_context(**kw):
    update, context, status, _ = _make_update_context(**(kw or {"voice": _make_voice()}))
    update.effective_user.id = PARTNER
    update.effective_user.is_bot = True
    update.effective_user.language_code = None
    update.effective_message = update.message
    update.message.sender_chat = None
    return update, context, status


def _answers(update):
    return [c.args[0] for c in update.message.reply_text.await_args_list]


async def _handle(update, context):
    from handlers import transcribe as t
    await t.handle_message(update, context)


@pytest.mark.parametrize("chat_type", ["private", "supergroup"])
async def test_bot_gets_one_message_the_transcript(engine, chat_type):
    update, context, status = _bot_context(chat_type=chat_type, voice=_make_voice())
    await _handle(update, context)
    assert _answers(update) == ["the text"]          # no "Downloading...", no edits
    assert update.message.reply_text.await_args.kwargs["do_quote"] is True
    status.edit_text.assert_not_awaited()
    # the same file again: from the cache, in the same shape
    again, context, _ = _bot_context(chat_type=chat_type, voice=_make_voice())
    await _handle(again, context)
    assert _answers(again) == ["the text"]
    engine.assert_awaited_once()


@pytest.mark.parametrize("chat_type", ["private", "supergroup"])
async def test_bot_is_told_about_silence(engine, monkeypatch, chat_type):
    import audio_probe
    monkeypatch.setattr(audio_probe, "measure", _probe(-80.0))
    update, context, _ = _bot_context(chat_type=chat_type, voice=_make_voice())
    await _handle(update, context)
    [answer] = _answers(update)
    assert answer.startswith("[error] ") and "no speech" in answer


@pytest.mark.parametrize("failure", [
    gemini_service.RateLimitedError("x"),
    gemini_service.ProcessingFailedError("x"),
    gemini_service.TranscriptionDegradedError("x"),
    google_exceptions.Forbidden("x"),
    RuntimeError("x"),
])
async def test_every_failure_reaches_the_bot_marked(engine, failure):
    engine.side_effect = failure
    update, context, _ = _bot_context()
    await _handle(update, context)
    [answer] = _answers(update)
    assert answer.startswith("[error] ")


@pytest.mark.parametrize("failure", [BadRequest("File is too big"), TimedOut(), BadRequest("odd")])
async def test_download_failure_reaches_the_bot_marked(engine, failure, monkeypatch):
    from handlers import transcribe as t
    monkeypatch.setattr(t, "_DOWNLOAD_RETRY_SLEEP_SEC", 0)
    update, context, _ = _bot_context()
    context.bot.get_file = AsyncMock(side_effect=failure)
    await _handle(update, context)
    [answer] = _answers(update)
    assert answer.startswith("[error] ")
    engine.assert_not_awaited()


async def test_too_long_file_is_refused_marked(engine):
    update, context, _ = _bot_context(voice=_make_voice(duration=5000))
    await _handle(update, context)
    [answer] = _answers(update)
    assert answer.startswith("[error] ") and "too long" in answer


async def test_hammering_bot_hears_too_fast_once_then_nothing(engine):
    """It may re-send the moment it gets our answer: one notice per window, so
    the two bots cannot ping-pong."""
    said = []
    for i in range(30):
        update, context, _ = _bot_context(voice=_make_voice(file_unique_id=f"u{i}"))
        await _handle(update, context)
        said += _answers(update)
    assert said.count("the text") == rate_limit._default.max_requests
    assert sum(s.startswith("[error] ") for s in said) == 1
    assert len(said) == rate_limit._default.max_requests + 1


# --------------------------------------------------------------------- Telegram misbehaves


@pytest.fixture
def waits(monkeypatch):
    """Sleeps between send attempts, recorded instead of slept."""
    from handlers import transcribe as t
    slept = []

    async def fake_sleep(sec):
        slept.append(sec)
    monkeypatch.setattr(t.asyncio, "sleep", fake_sleep)
    return slept


def _telegram(update, *script):
    """reply_text follows the script (an exception or "ok"), then takes all."""
    steps, delivered = list(script), []

    async def reply_text(text, **kw):
        step = steps.pop(0) if steps else "ok"
        if isinstance(step, Exception):
            raise step
        delivered.append(text)
    update.message.reply_text = AsyncMock(side_effect=reply_text)
    return delivered


async def test_flood_control_delays_the_answer_not_loses_it(engine, waits):
    update, context, _ = _bot_context()
    delivered = _telegram(update, RetryAfter(7), RetryAfter(3))
    await _handle(update, context)
    assert delivered == ["the text"] and waits == [7.5, 3.5]
    # a bot that has cleaned up its own message still gets the text
    assert update.message.reply_text.await_args.kwargs["allow_sending_without_reply"] is True


async def test_longest_flood_wait_is_still_sat_out(engine, waits):
    update, context, _ = _bot_context()
    delivered = _telegram(update, RetryAfter(60))
    await _handle(update, context)
    assert delivered == ["the text"]


async def test_restarting_bot_api_server_is_sat_out(engine, waits):
    update, context, _ = _bot_context()
    delivered = _telegram(update, *[NetworkError("httpx.ConnectError")] * 3)
    await _handle(update, context)
    assert delivered == ["the text"] and sum(waits) > 40


async def test_refused_text_turns_into_an_error(engine, waits):
    update, context, _ = _bot_context()
    delivered = _telegram(update, BadRequest("message text is empty"))
    await _handle(update, context)
    assert len(delivered) == 1 and delivered[0].startswith("[error] ")


async def test_no_parts_after_a_lost_one(engine, waits):
    engine.return_value = GeminiResult(text="word " * 3000, prompt_tokens=1,
                                       candidates_tokens=1, total_tokens=2)
    update, context, _ = _bot_context()
    delivered = _telegram(update, "ok", *[TimedOut()] * 4)
    await _handle(update, context)
    assert [d.split("] ")[0] for d in delivered] == ["[1/5"]


async def test_flood_control_on_a_cached_answer(engine, waits):
    cache.store_transcription("uniq_a", "cached text", "en")
    update, context, _ = _bot_context()
    delivered = _telegram(update, RetryAfter(2))
    await _handle(update, context)
    assert delivered == ["cached text"]


async def test_flood_control_on_an_error(engine, waits):
    engine.side_effect = RuntimeError("x")
    update, context, _ = _bot_context()
    delivered = _telegram(update, RetryAfter(2), TimedOut())
    await _handle(update, context)
    assert len(delivered) == 1 and delivered[0].startswith("[error] ")


async def test_timeout_repeats_the_text_and_never_adds_an_error(engine, waits):
    update, context, _ = _bot_context()
    delivered = _telegram(update, TimedOut())
    await _handle(update, context)
    assert delivered == ["the text"]


@pytest.mark.parametrize("problem, tries", [
    (Forbidden("bot was blocked"), 1),                                      # hopeless
    (BadRequest("chat not found"), 2),                                      # the text, the error
    (RetryAfter(3600), 1),                                                  # too long to sit out
    (TimedOut(), 4),
])
async def test_undeliverable_answer_ends_quietly(engine, waits, problem, tries):
    update, context, _ = _bot_context()
    delivered = _telegram(update, *[problem] * 10)
    await _handle(update, context)
    assert delivered == [] and update.message.reply_text.await_count == tries


async def test_long_text_comes_in_numbered_parts_that_join_back(engine, waits):
    words = " ".join(f"word{i}" for i in range(2000))
    engine.return_value = GeminiResult(text=words, prompt_tokens=1, candidates_tokens=1,
                                       total_tokens=2)
    update, context, _ = _bot_context()
    delivered = _telegram(update, "ok", RetryAfter(1))
    await _handle(update, context)
    n = len(delivered)
    assert n > 1 and all(len(p) <= 4000 for p in delivered)
    bodies = [p.removeprefix(f"[{i}/{n}] ") for i, p in enumerate(delivered, 1)]
    assert all(b != p for b, p in zip(bodies, delivered))      # every part is numbered
    assert " ".join(bodies) == words


def test_text_without_spaces_is_cut_not_lost():
    from handlers.transcribe import _split_for_bot
    text = "\u5b57" * 9001
    parts = _split_for_bot(text, 3400)
    assert [len(p) for p in parts] == [3400, 3400, 2201] and "".join(parts) == text
    assert _split_for_bot("a b", 3400) == ["a b"]


def test_allowed_bot_is_counted_in_stats(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from analytics import tracker
    monkeypatch.setattr(tracker, "ALLOWED_BOT_IDS", frozenset({PARTNER}))
    monkeypatch.setattr(tracker._state, "queue", asyncio.Queue(maxsize=10))
    chat = SimpleNamespace(id=1, type="private", title=None)
    for bot_id in (PARTNER, STRANGER, ANONYMOUS_ADMIN):
        tracker.track("transcribe_success", chat=chat,
                      user=SimpleNamespace(id=bot_id, is_bot=True, username="b", first_name="b",
                                           last_name=None, language_code=None))
    assert tracker._state.queue.qsize() == 1
    assert tracker._state.queue.get_nowait().user_id == PARTNER


async def test_people_still_see_the_status_message(engine):
    update, context, status, _ = _make_update_context(voice=_make_voice())
    await _handle(update, context)
    assert _answers(update) == ["Downloading media..."]
    assert status.edit_text.await_args_list[-1].args[0] == "the text"
