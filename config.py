"""Configuration constants. Override any of them via environment variables."""
from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()


def _env_int(key: str, default: int) -> int:
    raw = os.getenv(key)
    if raw is None or raw == "":
        return default
    return int(raw)


def _env_float(key: str, default: float) -> float:
    raw = os.getenv(key)
    if raw is None or raw == "":
        return default
    return float(raw)


def _env_int_empty_off(key: str, default: int) -> int:
    """Like _env_int, but distinguishes "unset" from "explicitly empty":
    an UNSET variable keeps the default, while an empty value (or "0") means
    the feature is switched OFF. Used for kill-switch thresholds where flipping
    the value in Render must disable the mechanism without a deploy.
    """
    raw = os.getenv(key)
    if raw is None:
        return default
    if raw.strip() == "":
        return 0
    return int(raw)


# --- Required secrets ---
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

# --- Webhook (Render) ---
PORT = os.getenv("PORT")
WEBHOOK_URL = os.getenv("WEBHOOK_URL")

# --- Gemini model ---
# Pinned to an exact model, never a floating "-latest" alias: on 2026-08-13
# Google repointed gemini-flash-lite-latest to a 3.x release whose thinking
# can't be fully disabled, and thinking tokens bill at the output rate —
# six days of that cost as much as a normal month. 2.5-flash-lite ships with
# thinking off and stays the cheapest audio-input model.
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite")
# SDK transport: "rest", "grpc" or "grpc_asyncio" (google-generativeai 0.8.5
# accepts it as genai.configure(transport=...)). Default is "rest" — the
# 2026-08-04 OOM incident experiment: the gRPC C-core keeps native buffer
# pools outside the Python GC and is the prime suspect for the ~0.7 MB-per-
# transcription RSS leak that has OOM-killed the service nine times since
# June. REST keeps the whole request in plain Python HTTP. Roll back by
# setting GEMINI_TRANSPORT=grpc in Render — a value change, not a deploy.
GEMINI_TRANSPORT = os.getenv("GEMINI_TRANSPORT") or "rest"
TRANSCRIBE_MAX_TOKENS = _env_int("TRANSCRIBE_MAX_TOKENS", 8192)
TRANSCRIBE_TEMPERATURE = _env_float("TRANSCRIBE_TEMPERATURE", 0.0)
# Fallback temperature for a single semantic retry when the first attempt
# tripped RECITATION (false-positive copyright refusal) or hit the loop
# detector. At temp=0.0 flash-lite is deterministic — the same audio
# reproduces the same refusal/loop — so a small jitter usually unblocks it.
TRANSCRIBE_RETRY_TEMPERATURE = _env_float("TRANSCRIBE_RETRY_TEMPERATURE", 0.3)
# Last-ditch retry temperature when both the deterministic attempt and the
# small-jitter attempt still degrade. A high T widens the next-token
# distribution enough to break stubborn pathological loops (seen on some
# noisy/short voice clips where flash-lite repeats at T=0.0 and T=0.3 alike).
TRANSCRIBE_RETRY_FINAL_TEMPERATURE = _env_float("TRANSCRIBE_RETRY_FINAL_TEMPERATURE", 1.0)

# --- Long-audio chunking (mitigates flash-lite hallucinations on long files) ---
# Files longer than this are split into chunks of the same length via ffmpeg.
# Set to 0 to disable chunking entirely. Threshold sits below the 3-4 min
# "danger zone" where flash-lite reliably looped into MAX_TOKENS at the prior
# 240s setting — chunking earlier avoids the loop preemptively instead of
# relying on the post-degrade fallback.
TRANSCRIBE_CHUNK_SEC = _env_int("TRANSCRIBE_CHUNK_SEC", 150)
# Max parallel Gemini transcribe calls when chunking. Keep modest to avoid rate limits.
TRANSCRIBE_CHUNK_CONCURRENCY = _env_int("TRANSCRIBE_CHUNK_CONCURRENCY", 3)
# Max media messages transcribed at once across ALL users. Raised 2 -> 5 on
# 2026-10-20 together with the local Whisper worker: with the heavy lifting on
# the worker this process mostly waits on the socket (the worker itself runs
# five decodes side by side; measured on its 8 GB host: shared model weights
# plus ~135 MB per decode). The Gemini path keeps its own, lower cap below.
# Still: download + ffmpeg probe/re-encode run before either path, and ffmpeg
# children count against the 512 MiB container limit but not mem_guard's RSS.
MAX_CONCURRENT_TRANSCRIPTIONS = max(1, _env_int("MAX_CONCURRENT_TRANSCRIPTIONS", 5))
# How many of those may be inside a Gemini call at once (worker down or
# tripped, STT_CLOUD_LANGS, fallback). This is the old global cap: each Gemini transcription spawns
# ffmpeg and holds the audio in memory, and the 512 MiB plan OOM-killed us at
# higher counts. Bounded separately so a worker outage never turns five slots
# into five Gemini jobs.
MAX_CONCURRENT_GEMINI = max(1, _env_int("MAX_CONCURRENT_GEMINI", 2))
# How many of those slots ONE user (one chat in groups) may hold at a time.
# Kept below the global cap so a user forwarding a backlog can never take
# every slot (2026-09-27: 11 voices from one user held the whole bot).
MAX_CONCURRENT_PER_USER = max(1, _env_int("MAX_CONCURRENT_PER_USER", 2))

# --- Which copy of the bot is this, and who talks to Telegram ---
# "m1": the primary, runs on the self-hosted box in polling mode (outbound
#       only, nothing to expose). Heartbeats into the database and keeps the
#       Telegram webhook deleted while it is alive.
# "render": the standby on Render, webhook mode. Sets the webhook only when
#       the primary's heartbeat is stale; drops it again once the primary is
#       back. Unset = the pre-2026-10-20 behaviour: plain webhook, no lease.
BOT_INSTANCE = (os.getenv("BOT_INSTANCE") or "").strip().lower()
BOT_HEARTBEAT_SEC = max(5.0, _env_float("BOT_HEARTBEAT_SEC", 30.0))
# Primary counts as gone after this long without a heartbeat (6 missed beats);
# never below three beats, or a healthy primary would look dead between beats.
BOT_STALE_SEC = max(3 * BOT_HEARTBEAT_SEC, _env_float("BOT_STALE_SEC", 180.0))
# Primary only: when this file exists (the dispatcher's low-battery marker) the
# primary hands over to the standby at once instead of dying with the battery.
BOT_STOP_FLAG_FILE = os.getenv("BOT_STOP_FLAG_FILE") or ""
# Primary: minimum gap between two cloud clean-ups (each logOut restarts the
# cloud's 10-minute lockout, so a reclaim must not be repeated every beat).
BOT_RECLAIM_MIN_GAP_SEC = _env_float("BOT_RECLAIM_MIN_GAP_SEC", 300.0)
# Primary (local Bot API), bot_lease backlog guard: updates sent during the
# standby's watch are never answered again, whatever their age (2026-11-20: 58
# voices the standby had answered were transcribed again six hours later).
# This age limit is the fallback for when the standby cannot say what it did
# (unreachable, just restarted, old format): older queued updates are dropped.
BOT_BACKLOG_MAX_AGE_SEC = _env_float("BOT_BACKLOG_MAX_AGE_SEC", 600.0)
# Standby only: it must never call the cloud while the primary is alive, so it
# cannot ask Telegram "who am I" at start-up; the id comes from the token and
# the username from here (what python-telegram-bot would have fetched).
BOT_USERNAME = os.getenv("BOT_USERNAME") or "NoCorny_voice_bot"
# Self-hosted Telegram Bot API server (tdlib/telegram-bot-api --local), e.g.
# http://127.0.0.1:8081. Lifts the cloud's 20 MB getFile limit; getFile then
# returns a path on the local disk. Empty = api.telegram.org. The primary
# logs the bot out of the cloud when this is set (Telegram: one server only).
TELEGRAM_API_BASE_URL = (os.getenv("TELEGRAM_API_BASE_URL") or "").rstrip("/")
# getFile on a local Bot API server first downloads the file from Telegram and
# only then answers — a 50 MB clip needs well over the default 15 s.
TELEGRAM_GETFILE_READ_TIMEOUT_SEC = _env_float(
    "TELEGRAM_GETFILE_READ_TIMEOUT_SEC", 180.0 if TELEGRAM_API_BASE_URL else 15.0)

# --- Local Whisper worker (self-hosted, connects to us over WebSocket) ---
# When the bot itself runs next to the worker (primary on the same box), it
# talks to the worker's local HTTP side instead: STT_LOCAL_URL, same token.
STT_LOCAL_URL = (os.getenv("STT_LOCAL_URL") or "").rstrip("/")
# The M1 at home runs scripts/stt_server.py from the dispatcher repo and dials
# wss://<WEBHOOK_URL>/stt/worker with `Authorization: Bearer STT_SERVER_TOKEN`.
# No worker connected (power cut, laptop asleep) -> every request goes to
# Gemini exactly as before. Empty token disables the endpoint entirely.
STT_SERVER_TOKEN = os.getenv("STT_SERVER_TOKEN") or ""
# Languages that bypass the worker and go straight to Gemini: pre-routed by the
# user's Telegram UI language / last detected language, and re-routed when the
# worker reports one of these after detection. Empty by default since
# 2026-11-02: Persian used to be here (own benchmark on 200 FLEURS clips, same
# engines as production: Whisper large-v3-turbo 21.7% WER vs 12.4% for
# gemini-2.5-flash-lite), but the owner chose to keep Persian speakers on the
# free local Whisper. Set STT_CLOUD_LANGS=fa to restore the old routing.
STT_CLOUD_LANGS = frozenset(
    s.strip().lower() for s in os.getenv("STT_CLOUD_LANGS", "").split(",") if s.strip()
)
# Wait budget for a worker result: base + per audio second, capped. WhisperKit
# turbo on the M1 runs ~6x real time plus queueing behind other jobs; past the
# cap the job is cancelled on the worker and Gemini takes over.
STT_TIMEOUT_BASE_SEC = _env_float("STT_TIMEOUT_BASE_SEC", 25.0)
STT_TIMEOUT_PER_AUDIO_SEC = _env_float("STT_TIMEOUT_PER_AUDIO_SEC", 0.6)
STT_TIMEOUT_MAX_SEC = _env_float("STT_TIMEOUT_MAX_SEC", 480.0)
# Circuit breaker: after this many worker timeouts in a row, skip the worker
# for the cooldown (a stuck decoder behind a healthy socket would otherwise
# make every request sit out the full budget before Gemini takes over).
STT_TRIP_AFTER_TIMEOUTS = max(1, _env_int("STT_TRIP_AFTER_TIMEOUTS", 2))
STT_TRIP_COOLDOWN_SEC = _env_float("STT_TRIP_COOLDOWN_SEC", 120.0)
# Audio whose loudest sample sits below this is treated as "nobody spoke"
# before any engine sees it (the worker runs a real voice detector on top;
# this ffmpeg check also covers the Gemini-only path). Pure silence from a
# phone mic measures around -90 dB, room tone -45..-60 dB, speech -5..-25 dB.
EMPTY_AUDIO_MAX_DB = _env_float("EMPTY_AUDIO_MAX_DB", -50.0)
# The probe decodes the whole file; on Render Free's fractional CPU a 30-minute
# file costs tens of seconds, and long recordings are never "accidentally
# empty". Files longer than this skip the probe (unknown duration still runs it).
EMPTY_AUDIO_PROBE_MAX_SEC = _env_int("EMPTY_AUDIO_PROBE_MAX_SEC", 120)
# Path to ffmpeg binary; resolved via PATH if just "ffmpeg".
FFMPEG_PATH = os.getenv("FFMPEG_PATH", "ffmpeg")

# --- Hallucination / loop detection ---
# Reject responses whose output token rate exceeds this (real speech tops out
# around 5-7 tokens/sec; >8 means the model is repeating itself).
TRANSCRIBE_MAX_OUT_PER_SEC = _env_float("TRANSCRIBE_MAX_OUT_PER_SEC", 8.0)
# Reject responses whose output is at this fraction of MAX_TOKENS — likely truncated runaway.
TRANSCRIBE_MAX_OUT_FRACTION = _env_float("TRANSCRIBE_MAX_OUT_FRACTION", 0.95)

# --- Pricing (Google AI paid-tier rates per 1M tokens). Set to 0 to hide cost in /stats. ---
# Audio input is 3× text input on gemini-2.5-flash-lite (Standard tier). For voice/audio
# transcription almost all prompt tokens are audio (Gemini tariffs audio at 32 t/s),
# so a single rate would undercount cost ~3×.
PRICE_PER_1M_INPUT_TOKENS = _env_float("PRICE_PER_1M_INPUT_TOKENS", 0.10)
PRICE_PER_1M_AUDIO_INPUT_TOKENS = _env_float("PRICE_PER_1M_AUDIO_INPUT_TOKENS", 0.30)
PRICE_PER_1M_OUTPUT_TOKENS = _env_float("PRICE_PER_1M_OUTPUT_TOKENS", 0.40)

# --- Retry on transient Gemini errors ---
GEMINI_RETRY_ATTEMPTS = _env_int("GEMINI_RETRY_ATTEMPTS", 2)
GEMINI_RETRY_BASE_DELAY = _env_float("GEMINI_RETRY_BASE_DELAY", 1.0)

# Rate limits (429) get their own, longer ladder. On the free tier
# ResourceExhausted also means "no spare capacity right now", and such a window
# lasts minutes: on 30.07-31.07.2026 a 4.5-hour wave killed 15 transcriptions
# while requests a minute apart still went through. 4 attempts at base 2.0 wait
# 2+4+8+16 ≈ 30 s (plus jitter) before the user is told to try later — the user
# is already watching a "transcribing" status, so a slow answer beats a refusal.
# 5xx keeps the short ladder above: _transcribe_one retries those again, so a
# long inner wait would multiply there.
GEMINI_RATE_LIMIT_RETRY_ATTEMPTS = _env_int("GEMINI_RATE_LIMIT_RETRY_ATTEMPTS", 4)
GEMINI_RATE_LIMIT_RETRY_BASE_DELAY = _env_float("GEMINI_RATE_LIMIT_RETRY_BASE_DELAY", 2.0)

# --- Media limits ---
MAX_DURATION_SEC = _env_int("MAX_DURATION_SEC", 1800)        # 30 min
MAX_FILE_SIZE_MB = _env_int("MAX_FILE_SIZE_MB", 20)

# --- Per-user rate limit ---
RATE_LIMIT_REQUESTS = _env_int("RATE_LIMIT_REQUESTS", 5)
RATE_LIMIT_WINDOW_SEC = _env_int("RATE_LIMIT_WINDOW_SEC", 60)

# --- Other bots ---
# Ids of the bots we answer (comma-separated), see utils/bot_senders.py. Empty =
# no bot gets an answer. Needs Bot-to-Bot Communication Mode on our side and on
# theirs. Set the same value on every instance: the standby serves them too.
ALLOWED_BOT_IDS = frozenset(
    int(s) for s in os.getenv("ALLOWED_BOT_IDS", "").replace(" ", "").split(",") if s.isdecimal()
)

# --- Cache ---
# L1 lives in-process; on Render Free (512Mi) a large L1 adds to the RSS that
# OOM-killed the service on 2026-06-13. Keep it small — L2 (Neon Postgres) backs
# every miss, so a tight cap costs an extra DB lookup, not a Gemini call.
CACHE_MAX_SIZE = _env_int("CACHE_MAX_SIZE", 200)
CACHE_TTL_SEC = _env_int("CACHE_TTL_SEC", 86400)             # 24h (L1, in-memory)
CACHE_L2_TTL_DAYS = _env_int("CACHE_L2_TTL_DAYS", 14)        # L2, Neon Postgres

# --- Telegram ---
TELEGRAM_MAX_MESSAGE_LEN = _env_int("TELEGRAM_MAX_MESSAGE_LEN", 4000)

# --- Keep-alive (Render Free anti-sleep) ---
# Render Free spins the web service down after ~15 min idle; the cold start
# (~25-40s) outlives Telegram's ~15s callback TTL and makes /stats buttons return
# "Query is too old". Self-ping the public URL to stay warm. 300s leaves a wide
# margin under the 15-min timeout even if a ping or two is dropped. This pings the
# bot's OWN URL only — never the DB, so it costs zero Neon compute hours.
KEEP_ALIVE_INTERVAL_SEC = _env_float("KEEP_ALIVE_INTERVAL_SEC", 300.0)

# --- Memory guard (controlled restart before Render's 512Mi OOM kill) ---
# Render Free OOM-kills the process at 512 MiB with no drain: transcriptions
# in flight die silently (Telegram never resends an update the webhook already
# ACKed). Nine OOM kills in Jun-Aug 2026 trace to a slow leak of ~0.7 MB per
# transcription (see dispatcher incident 2026-08-04-oom-restart.md). Until the
# leak itself is fixed, utils/mem_guard.py watches our RSS and — once it
# crosses the threshold AND nothing is in flight — exits cleanly so Render
# restarts us at a provably quiet moment instead of the kernel killing us at a
# random one. Unset -> 400 (guard on by default); 0 or empty -> guard off.
# Both knobs work from Render env without a deploy.
MEM_GUARD_THRESHOLD_MB = _env_int_empty_off("MEM_GUARD_THRESHOLD_MB", 400)
MEM_GUARD_CHECK_INTERVAL_SEC = _env_float("MEM_GUARD_CHECK_INTERVAL_SEC", 300.0)
# Restart-loop brake: the guard never fires during the first N seconds of a
# process's life. Even a threshold misconfigured below the ~120 MB baseline
# degrades to one clean restart per this interval, never a tight crash loop.
MEM_GUARD_MIN_UPTIME_SEC = _env_float("MEM_GUARD_MIN_UPTIME_SEC", 1800.0)

# --- Analytics (Neon Postgres) ---
# Set DATABASE_URL to enable analytics. Bot runs fine without it (track() becomes a no-op).
DATABASE_URL = os.getenv("DATABASE_URL") or None
# Telegram user_id allowed to invoke /stats. Required only if DATABASE_URL is set.
ADMIN_USER_ID = _env_int("ADMIN_USER_ID", 0) or None
ANALYTICS_QUEUE_SIZE = _env_int("ANALYTICS_QUEUE_SIZE", 2000)
ANALYTICS_BATCH_SIZE = _env_int("ANALYTICS_BATCH_SIZE", 100)
ANALYTICS_FLUSH_INTERVAL_SEC = _env_float("ANALYTICS_FLUSH_INTERVAL_SEC", 1800.0)
ANALYTICS_HEARTBEAT_INTERVAL_SEC = _env_int("ANALYTICS_HEARTBEAT_INTERVAL_SEC", 0)
ANALYTICS_RETENTION_DAYS = _env_int("ANALYTICS_RETENTION_DAYS", 90)
