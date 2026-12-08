# 📡 Telegram Topics MCP Server

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![MCP Standard](https://img.shields.io/badge/MCP-2.0-orange.svg)](https://modelcontextprotocol.io/)
[![Anthropic Claude](https://img.shields.io/badge/Claude-Desktop%20%26%20Code-purple.svg)](https://claude.ai/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![M8ven Score](https://m8ven.ai/badge/mcp/diptapradipta21-mcp-telegram-topics-1yd7n7?v=b8d4d7c80fc6b3d5175727d4ba87a5ec)](https://m8ven.ai/mcp/diptapradipta21-mcp-telegram-topics-1yd7n7?s=readme)

> **Official Model Context Protocol (MCP) server that empowers Claude Desktop, Claude Code, and autonomous AI agents to seamlessly route alerts, create topics, and manage Telegram supergroup forum threads.**

---

## 💡 Why This Exists
Modern AI workflows run continuous tasks: coding iterations, automated research, data scraping, and daily summaries. 
Routing all agent output into a single Telegram channel creates unreadable noise. 

Telegram **Forum Topics** solve this by creating dedicated sub-threads (e.g., `#engineering`, `#marketing`, `#financial-audits`).
This MCP server gives Claude **native tools** to:
1. **Send targeted updates** directly into the right topic thread (`send_topic_message`).
2. **Create new discussion threads** on the fly for new projects or incident tickets (`create_forum_topic`).
3. **Archive/Close topics** when tasks or sprints are completed (`close_forum_topic`).
4. **Resolve division tags** into specific `thread_id`s automatically (`list_registered_topics`).

---

## 🛠️ Available MCP Tools

| Tool | Parameters | Description |
| :--- | :--- | :--- |
| `send_topic_message` | `thread_id`, `message`, `parse_mode` | Posts formatted Markdown or text into a specific topic thread. Messages over Telegram's 4096-character limit are split into numbered parts automatically, and a split never leaves a fenced code block dangling: the chunk is closed and reopened so each part renders. `parse_mode` accepts `Markdown`, `MarkdownV2`, `HTML` (case-insensitive) or `None`; anything else is rejected before a request is made. |
| `create_forum_topic`| `name`, `icon_color`, `icon_custom_emoji_id` | Spawns a new forum topic in your Telegram supergroup. |
| `edit_forum_topic`  | `thread_id`, `name`, `icon_custom_emoji_id` | Renames a topic or updates its icon. |
| `close_forum_topic` | `thread_id` | Marks a topic as closed/archived. |
| `reopen_forum_topic`| `thread_id` | Reopens a closed forum topic. |
| `delete_forum_topic`| `thread_id` | Permanently deletes a topic and all its messages. |
| `pin_topic_message` | `thread_id`, `message_id`, `disable_notification` | Pins a key message inside a topic thread. |
| `unpin_all_topic_messages` | `thread_id` | Clears all pinned messages inside a topic thread. |
| `list_registered_topics` | *none* | Returns human-readable mapping from `TELEGRAM_TOPIC_MAP`. |

---

## 🚀 Setup & Integration

### 1. Prerequisites
- A Telegram Supergroup with **Topics enabled** (Group Settings → Topics: On).
- A Telegram Bot Token from [@BotFather](https://t.me/BotFather) added as an Administrator in the group with *Manage Topics* permission.
- Your Supergroup Chat ID (e.g., `-100xxxxxxxxxx`).

---

### 2. Integration with Claude Code CLI
Add this MCP server to your Claude Code workspace in one command:

```bash
claude mcp add telegram-topics -- python3 /path/to/server.py
```

Set environment variables in your terminal:
```bash
export TELEGRAM_BOT_TOKEN="your_bot_token"
export TELEGRAM_CHAT_ID="-100xxxxxxxxxx"
# Optional topic routing shortcut:
export TELEGRAM_TOPIC_MAP='{"ENGINEERING": 1760, "MARKETING": 137, "GENERAL": 1}'
# Optional: DEBUG / INFO / WARNING / ERROR (default WARNING)
export TELEGRAM_LOG_LEVEL="WARNING"
```

Diagnostics run from the same file: `python3 server.py --check` verifies the bot token and forum access, `--list-routes` prints the `TELEGRAM_TOPIC_MAP` mapping, `--send-test <thread_id>` posts a ping into a topic, and `--version` prints the release. A missing token or chat ID exits with code 2; a rejected token or unreachable API exits with code 1 and a one-line message. Neither path prints a traceback, so a cron wrapper can branch on the exit code alone.

---

### 3. Integration with Claude Desktop
Open your Claude Desktop configuration file:
* **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
* **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`

Add the server under `mcpServers`:

```json
{
  "mcpServers": {
    "telegram-topics": {
      "command": "python3",
      "args": ["/absolute/path/to/mcp-telegram-topics/server.py"],
      "env": {
        "TELEGRAM_BOT_TOKEN": "your_bot_token_here",
        "TELEGRAM_CHAT_ID": "-100xxxxxxxxxx",
        "TELEGRAM_TOPIC_MAP": "{\"DEV\": 1760, \"MARKETING\": 137}"
      }
    }
  }
}
```

Restart Claude Desktop. You will see the hammer icon 🔨 with Telegram tools active!

---

## 💬 Example Prompt in Claude

> *"Claude, analyze the bug in `auth.py`, fix it, and send a completion summary to our Engineering topic thread on Telegram."*

Claude will automatically:
1. Inspect the code and patch the issue.
2. Call `send_topic_message(thread_id=1760, message="✅ Fixed JWT expiration bug in auth.py")`.

---

## 🧪 Testing

```bash
python3 -m unittest discover tests -v
```

37 tests, no live bot and no network required: the Telegram API is mocked, and message splitting, retry budgeting and the CLI exit codes are unit-tested.

---

## 🔁 Reliability
- Transient Telegram failures (HTTP 429/500/502/503/504) retried up to 3 times, waiting the `parameters.retry_after` value on 429 — or the `Retry-After` HTTP header when the body carries no hint. Every wait is clamped to 60s: a 429 that asks for an hour would otherwise stall the agent mid-turn.
- Markdown rejected by Telegram ("can't parse entities") resends once as plain text instead of failing, and the result string notes that delivery fell back to plain text, so the caller knows formatting was lost.
- Long messages split on newlines, then spaces, then a hard cut, and code blocks are closed and reopened across the boundary.
- `thread_id` must be a positive integer; `0`, negatives and non-numeric values are refused locally instead of surfacing as a Telegram 400.
- `create_forum_topic` validates name length 1-128; `edit_forum_topic` requires a name or icon emoji.

---


## 📄 License
This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
