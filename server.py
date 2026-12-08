#!/usr/bin/env python3
"""
mcp-telegram-topics — Model Context Protocol (MCP) Server for Telegram Forum Topics.
Enables Claude Desktop, Claude Code, and Anthropic AI agents to create, route, and manage Telegram supergroup forum threads.
"""

import os
import json
import urllib.request
import urllib.error
import logging
import time
from functools import wraps
from typing import Any, Callable, Optional


def get_log_level() -> int:
    """Read TELEGRAM_LOG_LEVEL, defaulting to WARNING so stdio MCP traffic stays clean."""
    raw = (os.environ.get("TELEGRAM_LOG_LEVEL") or "WARNING").strip().upper()
    level = getattr(logging, raw, None)
    return level if isinstance(level, int) else logging.WARNING


# Configure structured logging
logger = logging.getLogger("telegram-topics-mcp")
logger.setLevel(get_log_level())
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
    logger.addHandler(handler)


class TelegramAPIError(Exception):
    """Raised when Telegram API call fails."""
    pass


class ConfigError(Exception):
    """Raised when environment config is invalid."""
    pass


__version__ = "0.3.0"


try:
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations
    app: Any = MCPServer("telegram-topics-mcp")
except ImportError:
    class _DummyToolAnnotations:
        """Fallback lightweight mock when mcp package is not installed."""
        def __init__(self, **kwargs):
            for k, v in kwargs.items():
                setattr(self, k, v)

    ToolAnnotations = _DummyToolAnnotations  # type: ignore[misc,assignment]

    class _DummyMCPServer:
        """Fallback lightweight mock when mcp package is not installed."""
        def __init__(self, name: str = ""):
            self.name = name

        def tool(self, *args, **kwargs):
            def decorator(fn):
                return fn
            return decorator

        def run(self, **kwargs):
            raise RuntimeError("mcp package is not installed. Install with 'pip install mcp'.")

    app = _DummyMCPServer("telegram-topics-mcp")


def get_config() -> tuple[str, str]:
    """Load Telegram config. Raises ConfigError if invalid."""
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not bot_token or not chat_id:
        raise ConfigError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID environment variables.")
    logger.debug(f"Loaded Telegram config: chat_id={chat_id}")
    return bot_token, chat_id


RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_RETRY_WAIT_SECONDS = 60.0


def _retry_delay(
    error_body: str,
    attempt: int,
    backoff_factor: float = 1.5,
    headers: Any = None,
) -> float:
    """Seconds to wait: Telegram retry_after first, then Retry-After, then backoff.

    Every value is clamped to MAX_RETRY_WAIT_SECONDS: a 429 can carry
    retry_after=3600, and sleeping an hour would block the agent's turn.
    """
    candidates: list[float] = []
    try:
        retry_after = json.loads(error_body).get("parameters", {}).get("retry_after")
        if retry_after is not None:
            candidates.append(float(retry_after))
    except Exception:
        pass
    if headers is not None:
        try:
            header_value = headers.get("Retry-After")
        except AttributeError:
            header_value = None
        if header_value:
            try:
                candidates.append(float(str(header_value).strip()))
            except (TypeError, ValueError):
                pass
    if candidates:
        return min(max(0.0, candidates[0]), MAX_RETRY_WAIT_SECONDS)
    return min(backoff_factor ** (attempt - 1), MAX_RETRY_WAIT_SECONDS)


def make_telegram_request(endpoint: str, payload: dict, max_retries: int = 3) -> dict[str, Any]:
    """Execute Telegram API request, retrying 429/5xx and honouring retry_after."""
    bot_token, _ = get_config()
    url = f"https://api.telegram.org/bot{bot_token}/{endpoint}"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    logger.debug(f"Telegram API {endpoint}")
    start = time.perf_counter()
    for attempt in range(1, max_retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                result = json.loads(resp.read().decode("utf-8"))
                elapsed = time.perf_counter() - start
                logger.debug(f"Telegram API {endpoint} completed in {elapsed:.2f}s")
                return result
        except urllib.error.HTTPError as e:
            err_msg = e.read().decode("utf-8", errors="replace")
            try:
                error_detail = json.loads(err_msg).get("description", err_msg)
            except Exception:
                error_detail = err_msg
            if e.code in RETRYABLE_STATUS and attempt < max_retries:
                wait_time = _retry_delay(err_msg, attempt, headers=getattr(e, "headers", None))
                logger.warning(f"Transient HTTP {e.code}, retry {attempt}/{max_retries} in {wait_time}s")
                time.sleep(wait_time)
                continue
            logger.error(f"Telegram API {endpoint} failed: {error_detail}")
            raise TelegramAPIError(f"HTTP {e.code}: {error_detail}")
        except Exception as e:
            logger.error(f"Telegram API {endpoint} network error: {str(e)}")
            raise TelegramAPIError(f"Network error: {str(e)}")
    raise TelegramAPIError("Exhausted retries")


TELEGRAM_MAX_LEN = 4096
FENCE = "```"
VALID_PARSE_MODES = {"markdown": "Markdown", "markdownv2": "MarkdownV2", "html": "HTML"}


def normalize_parse_mode(parse_mode: Optional[str]) -> Optional[str]:
    """Map a caller's parse mode to Telegram's canonical spelling.

    Telegram only accepts 'Markdown', 'MarkdownV2' and 'HTML' verbatim, so
    'markdownv2' or 'html' would fail with a 400 that looks like a content bug.
    Unknown values raise ValueError instead of being forwarded blindly.
    """
    if not parse_mode:
        return None
    key = str(parse_mode).strip().lower()
    if key in ("none", "plain", "plaintext", "text"):
        return None
    if key not in VALID_PARSE_MODES:
        raise ValueError(
            f"parse_mode must be one of {sorted(VALID_PARSE_MODES)} or 'None', got {parse_mode!r}"
        )
    return VALID_PARSE_MODES[key]


def _fence_parity(text: str) -> int:
    """1 when a ``` fence is still open at the end of text, else 0."""
    return text.count(FENCE) % 2


def _choose_cut(text: str, budget: int) -> int:
    """Best break point within budget: newline, then space, then a hard cut."""
    cut = text.rfind("\n", 0, budget)
    if cut < budget // 2:
        cut = text.rfind(" ", 0, budget)
    if cut < budget // 2:
        cut = budget
    return max(1, cut)


def _chunk_len(text: str, reopened: bool) -> int:
    """Exact length text would occupy as one chunk, including fence padding."""
    prefix = FENCE + "\n" if reopened else ""
    closing = "\n" + FENCE if _fence_parity(prefix + text) else ""
    return len(prefix) + len(text) + len(closing)


def split_message(text: str, limit: int = TELEGRAM_MAX_LEN) -> list[str]:
    """Split text into Telegram-sized chunks without leaving a code fence dangling.

    Chunks break on newlines first, then spaces, then a hard cut. A chunk that
    would end inside a ``` block gets its own closing fence and the next chunk
    reopens it, so every part renders as valid Markdown on its own instead of
    failing with 'can not parse entities' and silently degrading to plain text.
    """
    if len(text) <= limit:
        return [text]
    min_limit = len(FENCE) * 2 + 4
    if limit <= min_limit:
        raise ValueError(f"limit must be greater than {min_limit} characters")

    parts: list[str] = []
    remaining = text
    reopened = False
    while _chunk_len(remaining, reopened) > limit:
        prefix = FENCE + "\n" if reopened else ""
        budget = limit - len(prefix)
        cut = _choose_cut(remaining, budget)
        body = remaining[:cut]
        closing = "\n" + FENCE if _fence_parity(prefix + body) else ""
        if len(prefix) + len(body.rstrip()) + len(closing) > limit:
            cut = _choose_cut(remaining, budget - len(closing))
            body = remaining[:cut]
            closing = "\n" + FENCE if _fence_parity(prefix + body) else ""
        chunk = prefix + body.rstrip() + closing
        if chunk.strip():
            parts.append(chunk)
        reopened = bool(closing)
        remaining = remaining[cut:].lstrip("\n")
    if remaining.strip():
        tail = (FENCE + "\n" if reopened else "") + remaining
        if _fence_parity(tail):
            tail += "\n" + FENCE
        parts.append(tail)
    return parts


def _coerce_thread_id(thread_id: Any) -> Optional[int]:
    """Return a positive integer thread id, or None when the value cannot be one."""
    if isinstance(thread_id, bool):
        return None
    try:
        value = int(str(thread_id).strip())
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _send_chunk(chat_id: str, thread_id: int, message: str, parse_mode: Optional[str]) -> tuple[int, bool]:
    """Send one already-sized chunk. Returns (message_id, used_plain_fallback)."""
    payload = {
        "chat_id": chat_id,
        "message_thread_id": thread_id,
        "text": message
    }
    canonical_mode = normalize_parse_mode(parse_mode)
    if canonical_mode:
        payload["parse_mode"] = canonical_mode

    plain_fallback = False
    try:
        res = make_telegram_request("sendMessage", payload)
    except TelegramAPIError as e:
        if "parse entities" not in str(e) or "parse_mode" not in payload:
            raise
        logger.warning("Retrying sendMessage without parse_mode: Telegram rejected the markup")
        payload.pop("parse_mode")
        plain_fallback = True
        res = make_telegram_request("sendMessage", payload)
    if not res.get("ok"):
        raise TelegramAPIError(f"Failed to send message: {res.get('error', 'Unknown error')}")
    return res["result"]["message_id"], plain_fallback


@app.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=True,
    )
)
def send_topic_message(thread_id: int, message: str, parse_mode: str = "Markdown") -> str:
    """
    Send a message or notification to a specific Telegram forum topic thread.

    Args:
        thread_id: The target forum topic message_thread_id.
        message: The text content to post (supports Markdown formatting).
        parse_mode: Formatting parser (default 'Markdown', or 'HTML', or 'None').
    """
    _, chat_id = get_config()
    if not message or not message.strip():
        raise ValueError("message must not be empty")

    thread = _coerce_thread_id(thread_id)
    if thread is None:
        return f"Failed to send message: thread_id must be a positive integer, got {thread_id!r}."

    chunks = split_message(message)
    ids: list[int] = []
    fallback = False
    for chunk in chunks:
        msg_id, chunk_fallback = _send_chunk(chat_id, thread, chunk, parse_mode)
        ids.append(msg_id)
        fallback = fallback or chunk_fallback

    note = " (sent as plain text: Telegram rejected the markup)" if fallback else ""
    if len(ids) == 1:
        return f"Successfully sent message (ID: {ids[0]}) to topic thread {thread}.{note}"
    joined = ", ".join(str(i) for i in ids)
    return f"Successfully sent message in {len(ids)} parts (IDs: {joined}) to topic thread {thread}.{note}"


@app.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=True,
    )
)
def create_forum_topic(name: str, icon_color: int = 7322096, icon_custom_emoji_id: Optional[str] = None) -> str:
    """
    Create a new forum topic in the configured Telegram Supergroup.

    Args:
        name: Name/Title of the topic (1 to 128 characters).
        icon_color: Decimal RGB color code for topic icon (default 7322096 / light blue).
                    Colors: Blue (7322096), Amber (16775294), Emerald (9367192), Red (16766590), Purple (13338331).
        icon_custom_emoji_id: Optional Telegram custom emoji identifier.
    """
    name = (name or "").strip()
    if not 1 <= len(name) <= 128:
        return "Failed to create topic: name must be 1-128 characters after trimming whitespace."

    _, chat_id = get_config()
    payload = {
        "chat_id": chat_id,
        "name": name,
        "icon_color": icon_color
    }
    if icon_custom_emoji_id:
        payload["icon_custom_emoji_id"] = icon_custom_emoji_id

    res = make_telegram_request("createForumTopic", payload)
    if res.get("ok"):
        thread_id = res["result"]["message_thread_id"]
        return f"Created topic '{name}' with thread ID {thread_id}."
    return f"Failed to create topic: {res.get('error', 'Unknown error')}"


@app.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=True,
    )
)
def edit_forum_topic(thread_id: int, name: Optional[str] = None, icon_custom_emoji_id: Optional[str] = None) -> str:
    """
    Rename an existing forum topic or change its icon.

    Args:
        thread_id: The target forum topic message_thread_id.
        name: New title for the topic.
        icon_custom_emoji_id: New custom emoji ID for the icon.
    """
    if not name and not icon_custom_emoji_id:
        return "Failed to edit topic: pass name or icon_custom_emoji_id (Telegram rejects empty edits)."

    _, chat_id = get_config()
    payload = {"chat_id": chat_id, "message_thread_id": thread_id}
    if name:
        payload["name"] = name
    if icon_custom_emoji_id:
        payload["icon_custom_emoji_id"] = icon_custom_emoji_id

    res = make_telegram_request("editForumTopic", payload)
    if res.get("ok"):
        return f"Topic thread {thread_id} updated successfully."
    return f"Failed to edit topic: {res.get('error', 'Unknown error')}"


@app.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=True,
    )
)
def close_forum_topic(thread_id: int) -> str:
    """
    Close an active forum topic (marks it as completed/archived).

    Args:
        thread_id: The target forum topic message_thread_id.
    """
    _, chat_id = get_config()
    res = make_telegram_request("closeForumTopic", {"chat_id": chat_id, "message_thread_id": thread_id})
    if res.get("ok"):
        return f"Topic thread {thread_id} closed."
    return f"Failed to close topic: {res.get('error', 'Unknown error')}"


@app.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=True,
    )
)
def reopen_forum_topic(thread_id: int) -> str:
    """
    Reopen a previously closed forum topic.

    Args:
        thread_id: The target forum topic message_thread_id.
    """
    _, chat_id = get_config()
    res = make_telegram_request("reopenForumTopic", {"chat_id": chat_id, "message_thread_id": thread_id})
    if res.get("ok"):
        return f"Topic thread {thread_id} reopened."
    return f"Failed to reopen topic: {res.get('error', 'Unknown error')}"


@app.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=True,
        open_world_hint=True,
    )
)
def delete_forum_topic(thread_id: int) -> str:
    """
    Permanently delete a forum topic and all its messages.

    Args:
        thread_id: The target forum topic message_thread_id to delete.
    """
    _, chat_id = get_config()
    res = make_telegram_request("deleteForumTopic", {"chat_id": chat_id, "message_thread_id": thread_id})
    if res.get("ok"):
        return f"Topic thread {thread_id} permanently deleted."
    return f"Failed to delete topic: {res.get('error', 'Unknown error')}"


@app.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=True,
    )
)
def pin_topic_message(thread_id: int, message_id: int, disable_notification: bool = False) -> str:
    """
    Pin a key message within a forum topic thread.

    Args:
        thread_id: The forum topic message_thread_id.
        message_id: The message ID to pin.
        disable_notification: If True, pin silently without notifying members.
    """
    _, chat_id = get_config()
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "disable_notification": disable_notification
    }
    res = make_telegram_request("pinChatMessage", payload)
    if res.get("ok"):
        return f"Message {message_id} successfully pinned in topic thread {thread_id}."
    return f"Failed to pin message: {res.get('error', 'Unknown error')}"


@app.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=True,
        open_world_hint=True,
    )
)
def unpin_all_topic_messages(thread_id: int) -> str:
    """
    Clear and unpin all pinned messages inside a forum topic.

    Args:
        thread_id: The forum topic message_thread_id.
    """
    _, chat_id = get_config()
    res = make_telegram_request("unpinAllForumTopicMessages", {"chat_id": chat_id, "message_thread_id": thread_id})
    if res.get("ok"):
        return f"All messages unpinned in topic thread {thread_id}."
    return f"Failed to unpin messages: {res.get('error', 'Unknown error')}"


@app.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def list_registered_topics() -> str:
    """
    List known topic mappings from TELEGRAM_TOPIC_MAP environment variable (if configured).
    Helpful for Claude to route messages by division name rather than raw ID.
    """
    topic_map_raw = os.environ.get("TELEGRAM_TOPIC_MAP", "").strip()
    if not topic_map_raw or topic_map_raw == "{}":
        return "No predefined topic mappings configured in TELEGRAM_TOPIC_MAP. Use integer thread_ids directly."
    try:
        mapping = json.loads(topic_map_raw)
        if not mapping:
            return "No predefined topic mappings configured in TELEGRAM_TOPIC_MAP. Use integer thread_ids directly."
        formatted = [f"- {name}: Thread ID {tid}" for name, tid in mapping.items()]
        return "Registered Topic Routing:\n" + "\n".join(formatted)
    except Exception as e:
        return f"Error parsing TELEGRAM_TOPIC_MAP: {e}"


@app.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=True,
    )
)
def check_bot_health() -> str:
    """
    Verify Telegram Bot API authentication and Supergroup forum permissions.
    """
    bot_info = make_telegram_request("getMe", {})
    if not bot_info.get("ok"):
        return f"Bot auth failure: {bot_info.get('error', 'Unknown error')}"

    bot_user = bot_info.get("result", {}).get("username", "unknown")

    _, chat_id = get_config()
    chat_info = make_telegram_request("getChat", {"chat_id": chat_id})
    if not chat_info.get("ok"):
        return f"Bot authenticated as @{bot_user}, but chat access failed: {chat_info.get('error', 'Unknown error')}"

    chat = chat_info.get("result", {})
    title = chat.get("title", str(chat_id))
    is_forum = chat.get("is_forum", False)
    return f"Bot Healthy: @{bot_user} connected to supergroup '{title}' (Chat ID: {chat_id}, Forum Enabled: {is_forum})."


def main() -> None:
    import argparse
    import sys
    parser = argparse.ArgumentParser(description="mcp-telegram-topics MCP Server & Diagnostic CLI")
    parser.add_argument("--check", action="store_true", help="Verify bot token and target chat forum permissions")
    parser.add_argument("--list-routes", action="store_true", help="Print mapped forum topics from TELEGRAM_TOPIC_MAP")
    parser.add_argument("--send-test", type=int, metavar="THREAD_ID", help="Send a test message to the specified thread ID")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON for diagnostic checks")
    parser.add_argument("--version", action="version", version=f"mcp-telegram-topics {__version__}")
    args = parser.parse_args()

    if args.check:
        try:
            res = check_bot_health()
        except TelegramAPIError as exc:
            res = f"Bot auth failure: {exc}"
        ok = res.startswith("Bot Healthy")
        if args.json:
            print(json.dumps({"ok": ok, "detail": res}, indent=2))
        else:
            print("[*] Checking Telegram Bot API and forum topic permissions...")
            print(res)
        sys.exit(0 if ok else 1)

    if args.list_routes:
        res = list_registered_topics()
        if args.json:
            topic_map_raw = os.environ.get("TELEGRAM_TOPIC_MAP", "{}").strip()
            try:
                mapping = json.loads(topic_map_raw)
            except Exception:
                mapping = {}
            print(json.dumps({"registered_topics": mapping}, indent=2))
        else:
            print(res)
        sys.exit(0)

    if args.send_test is not None:
        try:
            res = send_topic_message(args.send_test, "Ping from mcp-telegram-topics CLI diagnostic")
        except TelegramAPIError as exc:
            res = f"Failed to send message: {exc}"
        ok = res.startswith("Successfully sent message")
        if args.json:
            print(json.dumps({"ok": ok, "detail": res}, indent=2))
        else:
            print(f"[*] Sending test message to thread {args.send_test}...")
            print(res)
        sys.exit(0 if ok else 1)

    app.run(transport="stdio")


if __name__ == "__main__":
    import sys

    try:
        main()
    except ConfigError as exc:
        print(f"[-] Configuration error: {exc}", file=sys.stderr)
        print("    Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, then retry.", file=sys.stderr)
        sys.exit(2)

