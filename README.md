# PilothouseAI

**Your personal AI pilothouse: chat with free models through LiteLLM and steer every Claude Code session from your phone or PC.**

PilothouseAI is a self-hosted web interface with two pages:

* **`/` - chat with free (and cheap) LLMs** through one [LiteLLM](https://github.com/BerriAI/litellm) gateway: agents, tools,
  recursive subagents, images, voice input, read-aloud.
* **`/claude/live` - every local Claude Code session in one place**, from your phone or PC: read live, write, approve tool
  calls with buttons, create / fork / roll back / delete sessions, choose the account of each session, get push notifications.

It is a personal tool made public. "Claude Code" is named here only to say what it works with. PilothouseAI is an independent project: it is not affiliated with Anthropic and is not endorsed or approved by Anthropic. Claude and Claude Code are trademarks of Anthropic, PBC. The interface starts the unmodified Claude Code program; every sign-in is done by Claude Code itself in Anthropic's own flow, and PilothouseAI does not copy or pass on login tokens. Use each account within its provider's terms. It runs on your own machine, there is no cloud part.

**User guide:** [docs/GUIDE.md](docs/GUIDE.md) explains every feature, the Settings window, the automatic behaviours and common problems.

> [!NOTE]
> **No instruction files are included, on purpose.** The author's own rules for sessions (`CLAUDE.md` files) are not part of this
> repository. In the author's experience current Claude models work better without a long rule set. Anthropic's
> [best practices](https://code.claude.com/docs/en/best-practices) point the same way: much of the older advice was a workaround for
> things earlier models could not do reliably, and every line of `CLAUDE.md` takes some attention on every task. Start without
> instructions and add a line to your own `CLAUDE.md` only when you see that it is needed. What is worth keeping is described in
> [Working with many sessions](#working-with-many-sessions).

![Claude sessions page on a PC](docs/img/claude-page-desktop.png)

| Session list on a PC | Session list on a phone |
|---|---|
| ![Session list on a PC](docs/img/session-list-desktop.png) | ![Session list on a phone](docs/img/session-list-phone.png) |

_Screenshots from a test install with synthetic sessions._

## Eight things to try first

**1. The status file, shown as a checklist.** Ask a session to keep its plan in `STATUS.md`, in the project folder or its `.claude`
folder. The **Checklist** tab shows it, on the PC and on the phone, with a colour for every state, a search box and an "Open only" switch.

```markdown
## Needs the owner
1. ⚠ Choose the database: A or B
## In progress
2. [~] Import of old records
## Done
3. [x] Login page
## Later
4. [ ] Export to PDF
5. ⛔ Release, blocked by item 1
```

`[x]` done, `[~]` in progress, `[ ]` not started, `⛔` blocked, `⚠` needs you. These are five of the seven states; the tab also knows
"waiting for deploy" and "postponed" (see [What is in](#what-is-in)).

![The Checklist tab with a STATUS.md file: coloured states, sections and a search box](docs/img/checklist-tab-desktop.png)

*The Checklist tab (right) shows `STATUS.md` with a colour for every state; the answer in the middle uses the colour marks of point 4.*

**2. The side panel.** Next to the conversation: **Images**, **Files** and **Links** of the conversation, the session's **Subagents** with everything
they did, the commands the session ran (**Terminal**), and the **Checklist**. On a phone, swipe inward from the right edge.

**3. The work of subagents, in the open.** Claude Code can give parts of a task to subagents. The **Subagents** tab lists every
subagent of the session with its model, whether it is working or finished, how long it took and, while it works, what it is doing now. Open one to
read its task, every step with the command and its result, and its final report. It is read-only.

**4. Colours in the text.** Answers and opened `.md` files can carry simple marks, so the important part is visible at a glance:

| Written by the session | Shown as |
|---|---|
| `:green[done]` `:orange[in progress]` `:red[failed]` (also `blue`, `gray`, `purple`) | coloured text |
| `==42 ms==` | highlighted text |
| `:big[...]` `:small[...]` | larger / smaller text |
| `> [!WARNING]` and the lines below it (also `NOTE`, `TIP`, `IMPORTANT`, `CAUTION`) | a coloured box |

Claude does not know these colour marks by itself. Tell the session once, or, if you want them always, make it one of the few lines in your own `CLAUDE.md`:
"In answers use `:green[...]`, `:orange[...]`, `:red[...]` for states and `==...==` for the key number." In a terminal the marks show as plain text.

![An answer with colour marks: coloured text, a highlighted number, big and small text, a table and Warning and Note boxes](docs/img/colour-markup-desktop.png)

*How the marks look on the page. GitHub does not render them, so the table above shows them as source text only.*

**5. Sessions write to each other, waking the other one or not.** The *bridge* (the local service behind the Claude page) gives every
session it runs a small set of tools called `interface`. With `send_message` one session writes to another and chooses how:

| `wake` | What happens |
|---|---|
| `auto` (default) or `now` | A sleeping session is started and gets the message at once; a session already running on the page gets it too. If the session is open in the Claude desktop app, the message waits in its mailbox (a list the bridge keeps for it). |
| `later` | The message only goes to the mailbox and nothing is started. The other session reads it on its next run. |

Use `later` for reports and notes: waking a session with a long conversation costs tokens. Use `auto` when the other session has to act now.

**6. Work goes on after a usage limit.** When a session stops at the 5-hour or weekly limit, **auto-continue** sends it "continue"
by itself after the limit resets, so a long task goes on overnight without you. It is on by default, acts once per stop and at most 3 times in
24 hours per session, and never touches sessions on a paid API key. It does not extend or bypass any limit. Switch: **Settings ->
Sessions -> Continue after the usage limit**, or `[bridge] limit_auto_continue` in `config.toml`.

**7. Several accounts, one conversation.** If you have more than one Claude account, for example a private one and one from work, you can
change the account of a session in the middle of the conversation: menu **"..." -> Session options -> Account -> Change**. The switch
happens when the current turn ends, and the next message continues the same conversation under the other account. All accounts share one local history,
so nothing is copied or lost. **Use** in **Settings -> Accounts and limits** changes the common account for all sessions at once. Use each account within its provider's terms.

**8. Full screen, and a message box with adjustable height.** The four-corner button in the top bar of the Claude page hides all bars and
leaves the conversation and the message box, on the PC and on the phone. On a phone a two-finger swipe down brings the menu back for
a moment; **Esc** or the small round button at the top right ends the mode. Drag the handle on the top edge of the message box to make it
taller for a long text; a double-click on the handle resets it.

## Defaults

The installer writes `config.toml` with the **login on** (`[web] auth_enabled = true`). The template
`config.example.toml` used by a manual install has `auth_enabled = false`; the web server then starts only on a loopback address such as
127.0.0.1. The file viewer serves nothing (`[fs] roots = []`). The automatic behaviours default to unattended work with many sessions:
console sessions run in Claude Code **auto mode** (`[console] permission_default = "auto"`: most tool calls run without asking);
**auto-continue** after a usage limit is on (`[bridge] limit_auto_continue = true`; never for sessions on a paid API key); the page offers
an **Auto-approve** switch for sessions created by other sessions (`[bridge] spawn_auto_allowed = true`; it starts as Manual, at most
5 automatic sessions per hour). **The Claude page warns you**: on load it shows a notice "Automatic behaviours are on" with every automatic
behaviour that is switched on (sessions switched to auto mode on the page included) and how to switch it off; it shows again whenever
that list changes, and the "..." menu item "Automatic behaviours" opens it at any time. When the bridge is not up yet or a state cannot
be read, the page asks again later and never treats the unknown part as off. Set `permission_default = "manual"` (an omitted key means
`auto`), `limit_auto_continue = false` and `spawn_auto_allowed = false` for the cautious setup.

## What is in

### Chat page (`web/`)

**Models and agents**
* Models of Groq, OpenRouter, Gemini, NVIDIA NIM and DeepSeek: the web server reads each provider's live model list with your key. The gateway
  calls only the models listed in `web/config.yaml` (4 free ones by default): add an entry for every other model you want to use.
* Agents Strategist, Coder, Reviewer and Solo; provider and model selectors with a "free only (OpenRouter)" filter and an effort setting.
* **Review by free models:** `scripts/ask_model.py` sends a prompt (from a file or stdin) to one gateway model, so a Claude session can have its work
  checked by a free model before delivery; exit code 4 means the gateway answered with an error, with something that is not an answer, or the model returned no text (guide chapter [Review by free models](docs/GUIDE.md#14-review-by-free-models)).
* Tools: read / write / list / grep / shell with an allow-list and one-shot approvals; web search and page fetch (off until you switch
  **Internet access** on in Settings); image analysis; a read-aloud tool when text to speech is on. Subagents up to `[subagents] max_depth`
  levels deep (default 5).
* Gateway timeout for slow free models (`[litellm] timeout`, default 300 s, allowed 10-3600).
* **Prompt-injection marks**: tool data sent to the model (web pages, files, command output, subagent answers) is wrapped as data; when it
  looks like instructions to the model, a warning is its first line and the tool row shows a mark. Your message and the answer are never blocked.

**Conversations**
* Chat list: search, your own groups (drag and drop), archive, recoverable trash.
* Fork a chat from any answer, roll it back to a point, repeat the last answer, stop a running answer on the server.
* The chat works in your home folder until you change **Project folder** in Settings; "always allowed" shell commands are kept there too.
* Image upload and vision.
* Side panel: Images, Files and Links of the chat (only what the conversation shared, not paths inside tool output; a file name opens the
  read-only viewer only inside `[fs] roots`), Subagents, Terminal (read-only list of the commands the model ran). Message time at the
  left of every bubble, "time, then date".
* **Settings window** of the chat page: Voice, Notifications, Chat and data, Security, Trash.

**Voice**
* Voice input: transcription through a model, with a fallback model, a language choice and a choice of microphone on a long press of the
  button. With `[stt]` set, a small local engine can answer too (see [Voice input](#voice-input)).
* Optional text to speech with a sentence player (voice, voice speed and playback speed 0.5-2.0). One read-aloud request may hold up
  to 12 000 characters; a longer text is refused.

**Login and notifications**
* Login with password, optional TOTP and passkeys (WebAuthn), 10 one-time backup codes, remembered devices (a remembered device skips the
  code for 30 days), token revocation.
* Web Push notifications (approvals, finished turns) implemented with the `cryptography` package only (RFC 8291 + VAPID). The sound of a finished answer is one octave higher for sessions whose title starts with executor, helper or analyst (your own pattern: see the [guide](docs/GUIDE.md#92-notifications)); the notification settings have two Listen buttons.

### Claude page (`web/claude_bridge.py` + `bridge/`)

**Sessions and the bridge**
* Lists all sessions of every account profile: desktop-app sessions and plain `claude` history files.
* **Console mode**: the bridge runs a session headless (`claude --input-format stream-json --output-format stream-json`), shows
  the stream live (text, thinking, tool calls and results, background tasks) and turns permission requests into buttons.
* **Console hosts**: the process that owns `claude.exe` is a separate small host, so restarting the bridge does not end your sessions
  (the bridge re-attaches and replays the host's event log).
* **New session** window: project folder (with a default), group, title, first message, optional **Without instructions**.
* **Take over** a session that a terminal or background process holds: when it is idle, or at once.
* **Session creation**: a new session waits up to 90 s for a late start and is never created twice; messages to a session open in the
  desktop app go to its mailbox.
* `interface` **MCP server**: sessions can list, read, message, wake, rename and group each other, set a model or an account, ask to
  create a session and read their own context size (`my_context`).
* Terminal fork / copy detection (shared message uuids), real fork, recoverable trash, account profiles
  (`CLAUDE_CONFIG_DIR`) with shared history, image preview, attachments, your own groups and session titles
* **Relay session** (spare, off by default): messages can go through a desktop-app session instead of a console process.
* Groups: drag and drop of groups and sessions (also in the free-model chat), order kept (conflict-safe), renamed groups keep their
  old names, marks on collapsed groups and per session (approval, usage limit, working)
* Open a session in a terminal on the PC (`claude --resume`, Windows Terminal when installed) and change a session's working folder.
  The terminal window opens on the host PC's desktop, under the same Windows user as the bridge (never on the device you browse from):
  anyone who can log in to the page can start it. It is refused while another process (this page's console, the desktop app or a
  terminal) already continues that session; `[bridge] terminal = "off"` keeps only the command to copy

**Reading and writing in a session**
* **Who wrote this**: every message is labelled "You (from this page)", "You (typed in the terminal / app)", "Subagent report",
  a mailbox message or the sending session
* Chat view: text written mid-turn shown as a message (never read aloud) and the "Working" block folded; message time always visible;
  colour markup (callouts, highlight, colours, small text; one renderer for both pages); list numbers kept; quote of selected text;
  "/" command menu; model selector from `[claude] models` and an effort level selector per session, the chosen model stays, an "answered by" mark
* Approval alert (sound, toast, vibration, mute switch); see-through toasts, swipe to dismiss, identical ones merged
* Search with options; a hit opens the session with a "k / N" bar and up / down navigation
* Rewind to a message: edit the message and continue from there; optionally restore the files the session itself edited after that point
  (Claude Code's file checkpoints; files changed by anyone else are listed and never touched); a failed restart keeps your text
* **Without instructions**: a per-session switch that stops a session from loading or reading `CLAUDE.md` files.
* **Attachments up to 1 GB** per file, sent in 8 MB parts with a progress line (see Security notes).
* **Mermaid diagrams**: a ` ```mermaid ` block in an answer or an opened `.md` file is drawn with a library served by your own server.
* Focus (full-screen) mode on any device; on a phone it also hides the session header and a two-finger swipe down brings the top menu
  back. Edge swipes for the side panels, 32 px buttons, the top bar in one row with a "..." menu.

**Side panel, checklist and files**
* Side panel: Images (also pictures the session read), Files and Links of the conversation (a file name opens the read-only viewer when it
  lies inside `[fs] roots`), Subagents (summary and full read-only view, "started from" link), Terminal (read-only list of the commands it ran)
* **Checklist tab**: the session's todo list and its `STATUS*.md` plan (from the session folder or its `.claude` folder; parent folders
  and a worktree's main checkout only inside `[fs] roots`): coloured states (7: done, waiting for deploy, in progress, postponed, not
  started, blocked, needs the owner), item numbers, colour and bold markup, search (words, `#7`, `line 14`), "Open only" and line-number toggles
* **File viewer** (off until `[fs] roots` is set, see "File viewer"): Windows paths, `file:///` links and markdown links to files in
  messages open in a read-only viewer when they lie inside the roots (otherwise they stay plain text); `.md` files get Formatted /
  Source / Raw views with line numbers and colour markup. On a phone or in an installed app a file link opens inside the page; Back closes it.

**Accounts and limits**
* **Accounts**: one common switch for all sessions ("Use" asks for confirmation, then offers to restart the running ones); **Move ALL
  sessions to the active account** moves every pinned session at once; a session can
  use its own account (menu "..." -> Session options -> Account); a "Sign in" / "Sign in again" button opens the login window on the PC; the
  header badge shows the account of the open session and warns when the common account is signed out. Child sessions (create_session,
  fork) start on the account their parent is pinned to (a child of a session that follows the common account follows it too). Creating a child on a paid
  API account always needs your **Create**; after that it works on the paid profile without a second question. **Duplicate-login guard:** a sign-in that lands on the e-mail of another named profile (the browser
  was signed in to that account) is undone at once with `claude auth logout` and the page says why (never for the `default` profile, which is the desktop app's own login; and only a warning when the bridge does not know the profile's earlier e-mail); switching a session or the common account to
  such a profile is refused (409); Limits and Settings show the e-mail and a red duplicate line. The guard is listed in the automatic-behaviours notice.
* **Login watch**: a banner and one push notification when an account's login has ended or ends within 3 days.
* **API-key accounts** (paid, per session only): add one with a pasted key or a Claude Console login; set / replace / remove / check the
  key in Settings. Each API account has a free-text "Key note" (max 120 characters, for example the workspace or project the key is for; shown only in Settings). Use only keys issued to you or to your organisation. An account signed in
  with a key shows "signed in with an API key". The key is never shown again (see Security notes).
* **Usage limits**: the menu has one **Limits** line (the active account); the 5-hour and weekly usage of every account and the reset
  time, read from the console messages, are in **Settings -> Accounts and limits**.
  A "Retry after limit" button resends a message to every session the limit stopped. **Auto-continue** (send it by itself once the
  limit resets; once per stop, at most 3 times in 24 hours per session) is **on by default** (`[bridge] limit_auto_continue = true`);
  set it to `false`, or use **Settings -> Sessions** or the button above the session list, to turn it off. It never sends anything
  before the reset and does not extend or bypass any limit.
* **Settings window** (menu "..." -> Settings): one window with categories (Voice, Notifications, Chat and data, Sessions, Accounts and
  limits, Connectors and plugins, Security, Trash) and a search box; on a phone the categories show as a list first.
* **Speech recognition engine** (Settings -> Voice): the cloud model by default, or the optional local TinyASR program (Russian, English and
  Azerbaijani; "auto" is treated as Russian there); see [docs/stt-engines.md](docs/stt-engines.md).
* **Connectors and plugins** of the active Claude profile (MCP servers, plugins, marketplaces) are managed in Settings. They run code
  as you in every later session: add only what you trust.

**Speed and reliability**
* **Reliable link to the bridge**: keep-alive connections; a request that broke after it was sent is **never resent** (the page says
  it may have been delivered)
* **Fast bridge restart**: a read cache in SQLite (see "Bridge read cache"); the bridge reads only the new parts of chat files
* Memory guard: a new console process is refused with a clear message when free commit memory is below `[console] min_free_commit_mb`
  (default 2048 MB); an idle console process is closed after `idle_close_minutes` (default 120 minutes) and starts again on the next message
* **Data saver** (see "Data saver"): only new messages, empty "nothing changed" answers, compression, rarer polls in a hidden tab,
  images on tap on the phone

## Working with many sessions

This is how the author works with many sessions on several projects. It is a habit, not a feature: nothing here is enforced by the
program, and small projects need none of it.

**A list of found issues.** The one file worth having from the first day. A new session does not know what the previous one learned,
so it repeats the same mistakes. Keep `FOUND-ISSUES.md` in the project, one line per problem:

```markdown
- 2026-11-03 | Export wrote broken JSON | the shell added a BOM to the file | write it from Python as UTF-8 without BOM
```

Date, what happened, the cause, what to do instead. Add only causes that were really checked, and delete lines that no longer apply.
One line in `CLAUDE.md` is enough: "Read `FOUND-ISSUES.md` before you start; add a line when you find a new problem."

**Roles.**

| Role | What it does |
|---|---|
| **Orchestrator** | One session above all projects. Keeps the common rules and the session journal, helps projects that share a resource. Does not do project work. |
| **Lead** | One per project. Plans, splits the work, checks the results, talks to you, keeps `STATUS.md`. |
| **Executor** | Gets one bounded task from the lead, does it, reports back with the test results. |

Sessions talk through the `interface` tools (see [Eight things to try first](#eight-things-to-try-first)). When a session asks for a new
session, a card appears on the page and, by default, nothing starts until you press **Create**.

**The session journal ("HR").** One file, for example `HR.md`, says who works on what: project, session title, session id, role, since
when, and who replaced whom. Before messaging a session of another project, look up the current lead there. When a lead changes,
only the journal changes; nobody has to be told.

**Handing over to a successor.** A very long conversation costs more with every turn, and details get lost when it is
summarised. So the work moves to a new session on purpose, before that happens:

1. **When:** at the end of a stage, not in the middle of a task. The author does it at about 300 thousand tokens of context for a lead
   and 100-150 thousand for an executor. A session can ask for its own size with the `my_context` tool. If little work is left,
   finishing it is cheaper than a handover.
2. **Before:** finish the step, commit and push, bring `STATUS.md` and `FOUND-ISSUES.md` up to date.
3. **The handover text:** the goal, the owner's decisions and the reasons for them, what is done and how it was checked, what is *not*
   checked, open questions, exact paths and commands, the next step.
4. **A review:** another Claude session, or a different model, reads only this text and says what a newcomer would not understand. Fix that first.
5. **The switch:** create a new session with this text as its first message and enter it in the journal. From now on only the successor leads;
   the old session stays for questions and is archived later.

**Review by free models.** Before a session hands work over, a free model checks it, and the paid tokens go to decisions. A helper script and a
ready rule for `CLAUDE.md` are in the guide chapter [Review by free models](docs/GUIDE.md#14-review-by-free-models); the program does not enforce it.

## Not ported / later

PilothouseAI started as a personal tool. Some parts of the original are not in this repository yet, and some things are planned that exist
nowhere yet. The order is not a promise.

### In the original, not ported yet

* **Cloud text-to-speech** as an opt-in (it would send the text to an outside service). The speech client here sends no API key, reads only
  text with Russian letters and accepts only the five Silero voice names (see "Text to speech").
* **Rendered HTML reports with a "Run scripts" click**: the file viewer shows `.html` files as plain text for now; a rendered view comes only
  together with a sandbox (a separate opaque origin, scripts start only after a click, no access to the login token or the API).
* **"Open in VLC"** for media files.
* **Allowing a folder for the file viewer from the page**: `[fs] roots` can only be set in `config.toml` (or the `FS_ROOTS` variable) for now.
* A **terminal launcher** that lists the sessions of all folders and opens one in a terminal.
* A **browser-driven end-to-end test** suite (the published tests are unit tests with a stand-in for the page, and server tests with fakes).
* **Full-screen (focus) mode on the free-model chat page** (the Claude page has it).
* **Console hosts started with a lowered token** (no administrator rights) when the bridge itself runs elevated. This is a smaller thing than
  the separate Windows user below: the session stays the same Windows user, so the bridge token stays readable.
* `interface` tools to **archive / unarchive a session** and to **run an interactive program**.
* An **installable page** (web app manifest). The service worker exists; there is no manifest file.
* A **second local speech engine** (faster-whisper), next to TinyASR.
* **Relative links between `.md` files** in the file viewer (links with an absolute path or `file:///` already work).
* **Windows paths with spaces in chat messages**: in the original a path with spaces opens when the whole path is in backticks; a bare path stops
  at the first space there too, and this version has neither. For now write it as a `file:///` link with `%20`
  for each space, for example `file:///D:/my%20notes/plan.md`.

Will not be ported: the **desktop runner**, which starts programs on the PC's desktop at a session's request. It depends on one machine.
(The chat tool `game_control` is only a client of your own MCP server set in `[mcp] game_cmd`; none is shipped.)

### Planned, exists nowhere yet

* **Sessions under a separate restricted Windows user**, so that a session cannot read the bridge token (see "Same Windows user (known limit)" in
  Security notes).

Terms: the *bridge* is the local Windows service behind the Claude page (see Architecture); the *gateway* is the LiteLLM proxy the chat
page talks to. User guide: [docs/GUIDE.md](docs/GUIDE.md). Diagrams of the parts and of the message flow: [docs/architecture.md](docs/architecture.md).
An article on why and how it is built: [docs/article-en.md](docs/article-en.md) (English), [docs/habr-article.md](docs/habr-article.md) (Russian).

## Architecture

```mermaid
flowchart LR
  P["Phone / PC browser"] -->|"HTTPS via VPN or proxy"| W["web/server.py<br/>FastAPI, login + 2FA"]
  W -->|"OpenAI API"| L["LiteLLM gateway"] --> M["LLM providers"]
  W -->|"X-Bridge-Token"| B["bridge/bridge_service.py<br/>127.0.0.1 only"]
  B --> H1["console_host.py<br/>owns claude(.exe) #1"]
  B --> H2["console_host.py<br/>owns claude(.exe) #N"]
  H1 -.->|"MCP: interface"| B
  W -->|"Web Push"| P
  W -.->|"optional"| T["TTS service (Silero)"]
```

| Part | Folder | Notes |
|---|---|---|
| Web server | `web/` | FastAPI, one process, plain JS/HTML pages (no build step) |
| Bridge | `bridge/` | Python standard library only; **Windows only** (see below) |
| Launcher | `run.py`, `scripts/` | reads `config.toml`, starts / stops / supervises the services |

## Platform support

| Component | Windows | Linux / macOS |
|---|---|---|
| Chat page, login / 2FA, push, TTS client | yes | yes |
| LiteLLM gateway | yes | yes |
| Installer | `install.ps1` / `install.cmd` | `install.sh` |
| Claude page + bridge | yes (primary target) | **no**: the bridge refuses to start. Console hosts use Windows job objects (`CREATE_BREAKAWAY_FROM_JOB`), process-inspection APIs and PowerShell. |
| `scripts/*.ps1`, Task Scheduler installer, `bridge_watchdog.py` | yes | no (`run.py` works everywhere; use systemd / launchd for supervision) |

Without the bridge the Claude page still loads. While the bridge does not answer, it shows "Bridge not reachable (retrying…)" and the hint to run
`python run.py start bridge` in the install folder (`python run.py status` shows whether it answers). Set `[bridge] enabled = false` in the config when you do not want a bridge.

## Install

Requirements: **Python 3.10+** (the installer checks and tells you where to get it). Nothing is installed system-wide and no
administrator rights are needed. For the Claude page: Windows plus an installed and logged-in Claude Code (`claude`); without it the
free-models chat still works.

**Windows** - get the project (git clone, or download the ZIP and unpack it), then either double-click `install.cmd`, or:

```powershell
git clone https://github.com/FaigBagirov/PilothouseAI ; cd PilothouseAI
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

(`install.cmd` just runs `install.ps1` with `-ExecutionPolicy Bypass` for that one script; your machine's policy is not changed.)

**Linux / macOS**

```bash
git clone https://github.com/FaigBagirov/PilothouseAI && cd PilothouseAI
./install.sh
```

The installer works in the folder it is in (or in `-InstallDir DIR` / `--install-dir DIR`, where it copies the program first).
It asks, step by step (every question has a default; Enter accepts it):

1. LiteLLM gateway - installed into its own environment `venv-litellm` (large download; needed for the chat page unless you bring your own gateway, see Manual install).
2. Ports - web 8085, bridge 8786, LiteLLM 8090 (Enter keeps them). On Linux / macOS only the web and LiteLLM ports are asked (the bridge is Windows only).
   When you choose another web port, the installer prints the real address at the end.
3. Provider API keys (Groq, Gemini, OpenRouter, NVIDIA, DeepSeek) - typed input is hidden, Enter skips a key. They go into `.env` only.
4. A web password - hidden, asked twice; Enter generates a random one and shows it once. Only a salted PBKDF2 hash is stored
   (`WEB_SIMPLE_PASSWORD_HASH`), never the password.
5. Optional Russian text-to-speech (Silero, local; PyTorch CPU build, or CUDA if an NVIDIA GPU is found; the model is CC BY-NC).
   Declined = the pages hide every read-aloud control.
6. Optional start at logon (Windows Task Scheduler task for the current user / systemd user service / launchd agent) - default **no**.
7. Optional desktop and Start menu shortcuts (Windows) or an application-menu entry (Linux) - default **no**.
8. "Start PilothouseAI now?" - default **yes**.

It also creates the bridge token (owner-only file) and a random gateway key (`LITELLM_MASTER_KEY`), looks for Claude Code
(`claude` on PATH or in the usual folders; a warning if missing), and writes `config.toml` from `config.example.toml`.
**Run it again any time to update**: the code and packages are refreshed, your `config.toml`, `.env`, keys and data are kept unless you
pass `-ResetConfig` or type a new value.

Where things go (inside the install folder; nothing elsewhere except the optional task / shortcuts):

| What | Where |
|---|---|
| Settings (no secrets) | `config.toml` |
| Secrets: provider keys, gateway key, password hash | `.env` (owner-only) |
| Chats, logs, bridge state + token, push keys, TTS model | `data/` |
| Python environments | `venv/` (web + launcher), `venv-litellm/`, `tts/venv/` |
| What the installer registered (for the uninstaller) | `.pilothouse-install.json` |
| Start / stop helpers | `scripts/PilothouseAI.cmd`, `scripts/Stop-PilothouseAI.cmd` (Windows), `scripts/pilothouseai.sh` |

Non-interactive (CI, scripts) - nothing is asked, secrets come from the environment:

```powershell
$env:PILOTHOUSE_WEB_PASSWORD = "..."; $env:GROQ_API_KEY = "..."
.\install.ps1 -NonInteractive -ImportEnvKeys -InstallDir D:\Apps\PilothouseAI -WebPort 8085 -Litellm yes -Tts no -Autostart no -Shortcuts no -Start
```

```bash
PILOTHOUSE_WEB_PASSWORD=... GROQ_API_KEY=... ./install.sh --non-interactive --import-env-keys --install-dir ~/PilothouseAI --litellm yes --tts no --start
```

Provider keys found in the environment (`GROQ_API_KEY` ...) are copied into `.env` only when you pass `-ImportEnvKeys` / `--import-env-keys`; otherwise they are ignored (add them later by editing `.env` or re-running interactively). Without `PILOTHOUSE_WEB_PASSWORD` a random password is generated and printed once. Other switches: `-Bridge auto|on|off`, `-BridgePort`, `-LitellmPort`, `-TtsPort`, `-NoAuth` (login off; the web
server then starts only on a loopback address such as 127.0.0.1 and refuses any other `[web] host`), `-TtsDevice auto|cpu|cuda`, `-DryRunSystem` (show the scheduled task instead of creating it), `-Python <path>`;
`Get-Help .\install.ps1 -Detailed` / `./install.sh --help` list them.

**Uninstall**: `.\uninstall.ps1` / `./uninstall.sh` stops the services this install started, removes the scheduled task and shortcuts it
registered, deletes the environments and, after asking, your chats / `config.toml` / `.env`. `-Yes -KeepData` keeps those; `-DryRun` only
shows what would go. Python, Claude Code and your Claude sessions are never touched. A checkout you installed in place keeps its program files.

**Install notes (known small issues)**
* **Python not on PATH**: the installer stops with a message saying where to get Python. If Python is installed but not on PATH, pass
  its path: `.\install.ps1 -Python C:\path\to\python.exe` (`./install.sh --python /path/to/python3`).
* **A port already in use**: `run.py status` checks only whether something answers on the configured port. If another program already
  uses a default port (8085, 8786, 8090), `status` may show `answers=True` for a service that is off or was never started, and
  `run.py start` leaves that port alone ("already answers"). Choose another port in `config.toml` (or with the installer's port question).
* **Install folder copy**: with `-InstallDir` / `--install-dir` the installer does not copy `THIRD-PARTY-NOTICES.md` (the Mermaid notice); keep
  the file from the source folder when you pass the copy on.
* **Favicon**: the pages have no favicon, so the browser console shows one 404 for `/favicon.ico`. It is cosmetic.

### Manual install

```powershell
python -m venv venv
venv\Scripts\python -m pip install -r requirements.txt
venv\Scripts\python -m pip install -r requirements-litellm.txt    # only if you want run.py to start the gateway

copy config.example.toml config.toml        # edit what you need; every key is optional
copy .env.example .env                      # put provider keys here, never in config.toml
# the gateway key: .env.example ships a placeholder value, so make a random one (the web server sends it to the gateway)
venv\Scripts\python scripts\ph_setup.py gen-key --file .env --name LITELLM_MASTER_KEY --prefix sk-ph-
# login password, stored only as a salted hash; this also restricts .env to your user (best effort, see Security notes)
$env:PH_IN_WEB_PASSWORD = "..."
venv\Scripts\python scripts\ph_setup.py set-password --file .env
Remove-Item Env:PH_IN_WEB_PASSWORD
# then set [web] auth_enabled = true in config.toml (without a login the web server runs only on 127.0.0.1)

venv\Scripts\python run.py start            # or: scripts\start.ps1
venv\Scripts\python run.py status
```

Open `http://127.0.0.1:<[web] port>/` (chat) and `http://127.0.0.1:<[web] port>/claude/live` (Claude sessions); the default port is 8085.
Stop with `run.py stop` / `scripts\stop.ps1`; it only stops processes it started (pid files in `<data_dir>/run`).
If the port 8085 is taken, set `[web] port` (the manual install has no installer to print the real address).
When the gateway cannot start with the message "litellm not found": `run.py` starts a plain `litellm` from PATH, and the packages of
`requirements-litellm.txt` went into `venv`, whose `Scripts` folder is not on PATH. Set `[litellm] command` to the full path of that
program, for example `command = 'D:\PilothouseAI\venv\Scripts\litellm.exe'` (the installer does this itself for its `venv-litellm`).
**No bundled gateway?** Set `[litellm] enabled = false` and `[litellm] url = "http://host:port/v1"`; the key the web server sends is
`LITELLM_MASTER_KEY`. The chat page needs a gateway either way; the Claude page does not.
Logs: `<data_dir>/logs/*.log` and, for the bridge, `<data_dir>/bridge/logs/bridge.log`.

Start at logon (optional, nothing is registered unless you run it):

```powershell
scripts\install-task.ps1 -DryRun            # shows the task
scripts\install-task.ps1                    # at logon of the current user; -Trigger Boot / -LogonType S4U|Password for other setups
scripts\install-task.ps1 -Remove
```

The task runs `run.py supervise`, which restarts a stopped service within 30 s.
`bridge/bridge_watchdog.py` is an optional extra checker that restarts only the bridge after 3 failed `/health?brief=1` checks in a row; a bridge that does not answer but still uses CPU is treated as busy and gets 10 checks (`--busy-fails`) before a restart. The process facts come from Windows calls, not PowerShell, so it works at 100 % CPU.

Register the `interface` MCP server in your Claude profiles so desktop-app sessions get the same session tools as console sessions.
The easy way: press **Install session tools** on the account row (Settings -> Accounts and limits). By hand:
`bridge\install_iface_mcp.ps1 -DryRun`, then without `-DryRun` (once per profile, `-ConfigDir <profile dir>`). Its default bridge address is
`http://127.0.0.1:8786`; pass `-Url http://127.0.0.1:<bridge port>` when your bridge port is another.
Pass `-TokenFile <data_dir>/bridge/state/bridge_token.key -MetaFile <data_dir>/web/claude_meta.json` when you did not set `BRIDGE_DIR` / `WEB_SIMPLE_DATA_DIR`
(`python run.py env bridge` shows the real values).

### Isolated trial run

To try a new version next to a working install, install it into its own folder with other ports:

```powershell
.\install.ps1 -InstallDir D:\Apps\PH-test -WebPort 8185 -BridgePort 8886 -LitellmPort 8190 -Autostart no -Shortcuts no
```

Its `config.toml`, `.env` and data stay in that folder; remove it with the `uninstall.ps1` in it. To keep its Claude page away from your real
Claude profiles and sessions, point these keys of its `config.toml` at empty folders of your own: `[claude] config_dir`, `accounts_root`,
`app_data_dir`, and `[bridge] user_home` (where the session history is read). `[bridge] send_allow` (a list of session ids) limits the page to
writing into those sessions only; while it is set, account, key, sign-in and auto-continue changes are refused. Use `-Bridge off` when you
only want the chat page. `python run.py --config <file> ...` (or the environment variable `PILOTHOUSE_CONFIG`) starts a service set from another
config file, and `python run.py run <service>` runs one service in the foreground.

## Configuration

One file: `config.toml` (template with every key and default: [`config.example.toml`](config.example.toml)).
Secrets live in the environment or `.env` ([`.env.example`](.env.example)). The services themselves only read environment variables, so you can also start
`python server.py` (in `web/`) and `python bridge_service.py` (in `bridge/`) by hand (not via a bare `uvicorn server:app`, see Security notes); `python run.py env web` prints the variables the launcher would set.

| Section | Keys |
|---|---|
| `[general]` | `data_dir`, `env_file`, `python` |
| `[web]` | `host`, `port`, `data_dir`, `default_workdir`, `default_model`, `auth_enabled`, `trusted_proxy`, `local_key_routes`, `web_access_enabled`, `token_refresh_after`, `twofa_file`, `raise_priority` (`true` = the web server raises its own priority to above normal on Windows; default `false`), `gzip` (default true), `thread_delta` (default true), `data_saver` (`auto` / `on` / `off`, default `auto`), `images_on_tap` (`phone` / `always` / `never`, default `phone`). Env: `WEB_GZIP`, `WEB_THREAD_DELTA`, `WEB_DATA_SAVER`, `WEB_IMAGES_ON_TAP` (see [Data saver](#data-saver)) |
| `[litellm]` | `enabled`, `host`, `port`, `url`, `config`, `command`, `timeout` (seconds the chat waits for one gateway answer, default 300, allowed 10-3600; env `GATEWAY_TIMEOUT`; keep `request_timeout` in `web/config.yaml` at least as long) |
| `[stt]` | `tinyasr_exe`, `tinyasr_models`, `local_python`, `local_tmp` (optional local speech recognition with TinyASR; all empty = cloud only; see [docs/stt-engines.md](docs/stt-engines.md)) |
| `[models]` | `transcribe` (voice input, default `groq/whisper-large-v3-turbo`, Groq free tier), `transcribe_fallback` (tried once when the main model fails and, with `[stt]` set, before the local engine answers; default `gemini/gemini-2.5-flash-lite`, Google free tier; `off` = none), `transcribe_language` (default `auto`), `transcribe_prompt` (optional Whisper hint, default empty), `transcribe_max_mb` (default and maximum 25), `analyze_image`. Env: `TRANSCRIBE_MODEL`, `TRANSCRIBE_FALLBACK_MODEL`, `TRANSCRIBE_LANGUAGE`, `TRANSCRIBE_PROMPT`, `TRANSCRIBE_MAX_MB` (see [Voice input](#voice-input)) |
| `[subagents]` | `max_depth`, `max_steps` |
| `[tts]` | `enabled`, `url`, `port`, `device`, `python`, `model_dir` (off unless enabled or `url` is set), `rate_per_min` (read-aloud requests per client and minute, default 60, 0 = no limit; env `TTS_RATE_PER_MIN`) |
| `[mcp]` | `cmd`, `game_cmd` (an optional second MCP server), `wait_cmd` (optional MCP servers for the chat agents) |
| `[push]` | `vapid_subject`, `extra_hosts`, `vapid_file`, `subs_file` |
| `[images]` | `roots` (extra folders whose images the Claude page may show) |
| `[checklist]` | `words` (heading phrases that give a section its state, `"phrase=state"`; empty = English defaults). Env: `CHECKLIST_WORDS` (JSON list) |
| `[fs]` | `roots` (folders the read-only file viewer may serve; **empty = nothing is served**, the default), `private` (extra files / folders never served), `max_file_mb` (default 2048). Env: `FS_ROOTS`, `FS_PRIVATE`, `FS_MAX_FILE_MB` |
| `[claude]` | `exe`, `config_dir` (default profile / `CLAUDE_CONFIG_DIR`), `accounts_root`, `app_data_dir` (desktop app data folder; empty = detected), `models` (the session model selector, `"id"` or `"id=Label"`; an id is `claude-<name>` or `fable` / `opus` / `sonnet` / `haiku`, optional `[1m]`, other ids are skipped with a log line; empty = the CLI aliases `opus` / `sonnet` / `haiku`), `models_from_docs` (default `false`; `true` adds the newest full model ids read from Anthropic's public docs page, one plain GET per 24 h, no data sent, cached) |
| `[bridge]` | `enabled`, `host`, `port`, `dir`, `user_home`, `token_file`, `trash_dir`, `uploads_dir`, `meta_file`, `protected_paths`, `max_threads`, `keepalive_idle_s`, `pool_stats_s`, `pool_log`, `send_allow`, `read_cache`, `read_cache_path`, `read_cache_max_mb`, `sessions_ttl_s`, `raise_priority` (`true` = the bridge runs above normal priority and its console processes below normal; default `false`), `spawn_auto_allowed` (default true), `app_live_s`, `limit_auto_continue` (default true), `limit_retry_text`, `pass_env_api_key` (default false), `terminal` ("Open in terminal": `auto` = Windows Terminal when installed, else a console window; `console`; `off` = only show the command to copy; default `auto`) |
| `[console]` | `auto` (automatic take-over of idle sessions, default off), `auto_idle_seconds` (default 60), `rival_policy`, `permission_default` (default `auto`, also when the key is omitted), `idle_close_minutes`, `thinking_display`, `strict_mcp`, `interface_mcp`, `host_log_mb`, `no_instructions_excludes` and `no_instructions_deny_read` (extra rules for a session switched to "without instructions"), `min_free_commit_mb` |

Environment-only settings: `LITELLM_MASTER_KEY`, provider keys (`GROQ_API_KEY`, `OPENROUTER_API_KEY`, ...), `WEB_SIMPLE_PASSWORD_HASH` (recommended; made by the installer or `scripts/ph_setup.py set-password`; a plain `WEB_SIMPLE_PASSWORD` still works but is not recommended), `WEB_SIMPLE_JWT_SECRET`.

### Data saver

An open Claude page polls the server. To keep that cheap on mobile data:
- **ETag / 304**: the session list and the thread answer carry an ETag; when nothing changed the server answers an empty 304. The validator
  is bound to the session, to the login token of the request and to the server process, so it never matches another session or login.
  Answers are `Cache-Control: private, no-store`; the service worker does not cache anything.
- **Thread delta** (`thread_delta`): the page asks only for what changed since the thread it holds. When an item it holds is gone
  (rewind, rollback, a forked or rotated transcript) or the server no longer knows its version, the server sends the whole thread instead.
  The page also asks for the whole thread every 60th poll.
- **Fewer polls**: Data saver (Settings -> Chat and data, default from `data_saver`) slows the thread poll from 3 s to 12 s and the list from 10 s to 45 s;
  an idle session is polled every 4th tick after 20 polls without a change; a hidden tab polls only the session list (every 15 s, 60 s
  with Data saver); the console status follows Data saver (2 s -> 10 s).
- **Images on tap** (`images_on_tap`): thumbnails show the file name and "tap to load" instead of downloading by themselves.
- **gzip** (`gzip`) for answers of 1 KB and more.

Behind a reverse proxy: weak validators (`W/"..."`, as nginx makes them) still match. Apache `mod_deflate` appends `-gzip` to the ETag,
so no poll ever matches: every poll is then a full answer (no error and no loop, just no saving). Use `DeflateAlterETag NoChange`, or turn
compression off in the proxy and keep `[web] gzip = true`.

### Bridge read cache

The bridge reads every session transcript to build the session list and to find forks and copies. To avoid reading them all again after
each restart it keeps what it derives from them in one SQLite file (`[bridge] read_cache_path`, default `<bridge dir>/state/read_cache.sqlite`):
session and message ids, timestamps, byte offsets with SHA-1 hashes of the bytes around them, and the list rows (title of at most 80
characters, working folder, model, a first prompt of at most 400 characters). Message bodies are not stored. After a restart only the bytes
appended since are read. A transcript whose size, modification time or file id changed in any other way than growing (or whose first bytes or
the bytes before the stored offset differ) is read again whole. A damaged database, or one written by another schema version, is deleted and
rebuilt (after 3 failed rebuilds the cache switches itself off until the next start and the bridge reads the files directly). Set
`read_cache = false` to switch it off. Deleting the file is always safe. `GET /health` shows the byte counters (`read_bytes`) and the cache size
(`read_cache`).

### Text to speech

Off by default: with TTS off the pages hide every read-aloud control (speaker buttons, auto-play switch, player bar) and the model is not offered the speech tool. With TTS on, auto-play of answers is off until you switch it on (per device).

Two ways to turn it on:

* **Bundled Silero server** (`tts/silero_server.py`, an OpenAI-compatible `/v1/audio/speech` on 127.0.0.1, CPU or CUDA PyTorch): choose it in the installer, or set `[tts] enabled = true` and `python` to an environment that has `torch` and `lameenc` (`tts/requirements-tts.txt`); `run.py` then starts it with the other services and the first start downloads the 140 MB model (CC BY-NC 4.0, non-commercial use).
* **Your own server**: `[tts] url` = any endpoint that takes `POST {"input", "voice", "speed"}` without a key and returns mp3. Limits of the
  client: only text with Russian letters is read, the voice is one of the five names below, and no API key header is sent.

The bundled normaliser (`web/tts_ru_normalize.py`: numbers, dates, Latin words, code and URLs) and the voice names target **Russian**; the client refuses a text
without Russian letters ("nothing to speak"), so another language does not work by configuration alone. One request may hold up to 12 000 characters.
The rest of the interface is English.

**Licence of the voice model:** the Silero models are published under **CC BY-NC 4.0** (non-commercial use only; see the Silero models
repository). PilothouseAI itself is under the PolyForm Noncommercial License 1.0.0 (non-commercial use only, see "License"); the downloaded `v5_5_ru.pt` has its own licence: do not use the bundled voice in a
commercial product or service; point `[tts] url` at a speech service whose licence fits your use instead.

On the pages: menu "..." -> **Settings -> Voice** chooses the voice (aidar, eugene: male; baya, kseniya, xenia: female) and its speed
(0.8-1.5, made on the server), and the playback speed of the player (0.5-2.0, in the browser; a tap on the speed button of the player bar
steps through presets, a long press opens Settings -> Voice). Both are kept per browser. When the voice service does not answer, one message says so
(not one per sentence), and the player's play button retries.

### Voice input

The microphone button records in the browser and sends the recording to `/api/transcribe` (base64 in JSON; at most `transcribe_max_mb`;
only webm / ogg / mp4 / wav / mp3 / flac whose bytes match the format; the cloud path writes nothing to disk, the local TinyASR engine writes the
recording to a private temporary folder (`[stt] local_tmp`) and deletes it after recognition). The server sends it to
`[models] transcribe` through the gateway; when that fails it tries `transcribe_fallback` once and the page says that the fallback answered. With `[stt]` set, the local engine answers last
(first, when the gateway does not answer at all).
Settings -> Voice -> Speech recognition engine can switch to a small local engine (TinyASR) when the `[stt]` keys are set; see [docs/stt-engines.md](docs/stt-engines.md).
**Privacy:** the fallback sends the same recording to a second provider (with the defaults: a failed Groq call means the audio also goes to Google);
set `transcribe_fallback = "off"` to keep each recording with one provider. Only these two configured models are accepted in the `model` field (another `model` -> 400),
and a request body above 4 x ceil(`transcribe_max_mb` x 2^20 / 3) + 64 KB (the base64 recording plus its JSON) is refused with 413 before it is read.
The page never sends a recording twice by itself. A recording whose recognition **failed** is kept so that you can send it again: a resend
button (the circular arrow) and a delete button (the cross) appear next to the microphone, and the recording survives a page reload.
**Privacy:** the kept audio is stored in this browser only (IndexedDB database `ux_mic`, one recording per page) until a resend succeeds or you
press the cross; it is not sent anywhere else. Recordings that are silent, too short or cancelled are never stored.

A **long press** on the microphone opens a list: the recognition language (sent with the recording; "Default" = `transcribe_language`),
the speech engine (when more than one exists), the input device (kept per browser; a device that is gone falls back to the system default with a message)
and "Voice settings…". The optional
`transcribe_prompt` is passed to Whisper only for recordings in the default language. Recordings that are silent, too short or only
a stock phrase (Whisper invents "Thank you." on silence) give a clear message instead of text.

### File viewer

`/fs` is a read-only viewer for files that chat messages link to. It serves **nothing** until you list folders in `[fs] roots`
(default `[]` = every `/fs` request answers "Not allowed").

* **What a root exposes:** anyone who can log in to the site can read (and download) every non-secret file below the listed folders,
  and the viewer shows them the absolute paths (roots, listings). List only project folders you mean to share. **Never list your home
  folder**: a root that is or contains the home folder, `%APPDATA%` or `%LOCALAPPDATA%` (or a drive root) is refused at start with a
  log line naming `[fs] roots`; list folders inside it instead. Secret names are always refused, even inside a root (`.env`, `.env.*`, `*.key`, `*.pem`, `*.pfx`,
  `accounts.json`, `.credentials.json`, `.claude.json`, `bridge_token.key`, SSH keys, browser `Login Data` / `Cookies` / `Web Data`,
  `state.vscdb`, anything in `.git`, `.ssh`, `.gnupg`, `.aws`, `.azure`, `.kube`, `.docker`, `.config`, `.terraform.d`, `.m2` ...), and so are
  the app's own folders (install folder, data and bridge folders, the Claude profile and accounts folders, any `AppData` folder of the
  home, the Claude desktop app data, `config.toml`, the `.env` file, `[fs] private`). A name list cannot cover every secret store: keep
  roots narrow.
* **URLs:** `/fs/<root number>/<path below the root>` (the number is the position in `roots`, starting at 0). A Windows path or
  `file:///` link written in a message opens through `/fs/_open?p=...`, which redirects only when the real path lies inside a root.
* **Checks:** login (cookie) and same-origin; the real path (links, junctions and 8.3 short names resolved) must be inside a root
  (the 8.3 short-name case is tested only where the test volume has short names enabled; on volumes with short names off the test
  reports it as not applicable); `..`,
  UNC / `\\?\` paths, alternate data streams, device names and trailing dots are refused.
* **Known limit:** the path is checked and then opened when the answer is sent; a local process that can write inside a root could
  swap a folder for a link in between (it could read the target itself anyway); hard links are not detected.
* **What you see:** pictures, audio, video and PDF inline; `.md` files formatted (Formatted / Source / Raw, line numbers); other text
  files, **including `.html` and `.svg`, as plain text** (never rendered, so no script in a file can run on this site); anything else
  downloads. A folder shows as a listing (cut at 2000 entries), and a `.md` file above 1 MB is not formatted. Every answer carries `nosniff` and a sandbox Content-Security-Policy (PDF excepted: the browser's PDF viewer does not work
  under a sandbox policy).

### Optional packages

The OpenHands SDK (`requirements-openhands.txt`) is optional: only `SubAgentManager.create_subagent` uses it, the chat page's own subagents do not. Without it the server starts normally (`/api/features` reports `openhands: false`).

### Optional hooks

The chat agents can use extra tools from stdio MCP servers (`[mcp]`). Nothing else is required; leave them empty. 

## Security notes - read before exposing anything

* **Default is localhost only.** Both services bind to `127.0.0.1`. The bridge can run commands as you (it starts `claude` sessions and
  approves tool calls). Never bind it to `0.0.0.0`.
* **No login means loopback only.** With `auth_enabled = false` the web server, `run.py` and the installer refuse to start or write a
  config with a `[web] host` other than a loopback address (127.0.0.1, ::1, or `localhost` only when every address it resolves
  to, hosts file included, is loopback): without a login anyone who can reach the port gets the shell tool, file writes and the bridge. While the login is off the server also answers 403 to every request that
  comes from another computer or carries a proxy header (`X-Forwarded-For` / `Forwarded`), whatever `trusted_proxy` says, so a
  reverse proxy in front of a server without a login gets 403. Only direct requests from this computer are served.
* **Prompt injection.** Tool data sent to a model is wrapped as untrusted data (tags inside it are neutralised) and an advisory pattern
  check adds a warning; your own message and the model's answer are not filtered. The real controls are the tool approval gate,
  `[fs] roots` and the login, not text filters.
* **DNS rebinding (login off).** A web page on a foreign name can make your browser resolve that name to 127.0.0.1 and then call the
  server; its `Origin` and `Host` both carry the foreign name, so an origin check alone does not stop it. The only protection is the
  `Host` check: while the login is off, every request (GET included) whose `Host` is not `127.x.y.z`, `[::1]` or `localhost` (any port)
  gets 403. Open the page as `http://127.0.0.1:<port>` or `http://localhost:<port>`, not through another name. With the login on the
  `Host` header is not checked (a reverse proxy may forward any public name); the login token protects the API then.
* **Do not expose the web server to the internet.** Reach it through a VPN (for example WireGuard) or a reverse proxy with
  HTTPS. If it listens on anything but localhost, set `auth_enabled = true`, a long password stored as a hash
  (`python scripts/ph_setup.py set-password`, never a plain `WEB_SIMPLE_PASSWORD`), and enable **2FA**
  (TOTP or a passkey) in Settings -> Security. Browsers need HTTPS for push notifications and passkeys.
* **Reverse proxy on the same computer.** The proxy connects from 127.0.0.1, so every request it forwards looks local. Therefore:
  * `X-Forwarded-For` is ignored unless `[web] trusted_proxy = true`. With the flag off, all requests that carry the header share
    one login rate-limit counter (5 wrong passwords in 10 minutes, then 429 for everyone behind the proxy).
  * With `trusted_proxy = true` (set it only when such a proxy really appends the header), uvicorn reads the header only on
    connections from 127.0.0.1, ::1 or ::ffff:127.0.0.1 (other 127.x addresses are not trusted) and takes the right-most address
    in it that is not one of these three, i.e. the one the proxy saw; the rate limit counts per that address. A value the client
    puts at the start of the header does not change it. The proxy must **append** the peer address to `X-Forwarded-For` (e.g.
    nginx `$proxy_add_x_forwarded_for`), never pass a client-sent header through unchanged.
  * Caveat of `trusted_proxy = true`: any process on the same computer can connect to the port directly from 127.0.0.1 and send
    its own `X-Forwarded-For`, so it can pick a new per-client counter for every attempt. A global ceiling still applies: 50 wrong
    passwords in 10 minutes from all clients together, then 429 for everyone until the window passes.
  * The password-free `X-Local-Key` routes for your own local scripts (none is shipped) are off unless `[web] local_key_routes = true`, and even then a request
    with a proxy header is refused. Keep the login on.
  * Behind a reverse proxy the proxy must forward the original `Host` header; otherwise state-changing requests and the login are refused.
  * Supported starts are `run.py` and `python web/server.py`. A bare `uvicorn server:app` uses uvicorn's own proxy-header defaults
    instead of `trusted_proxy`; the 403 and shared-counter rules above still apply.
* **Bridge token and `.env`.** The bridge creates a random token file on first start (`<bridge dir>/state/bridge_token.key`); the
  token file and `.env` written by the installer / `ph_setup.py` are restricted to your user **on a best-effort basis** (`icacls` on
  Windows, mode 600 elsewhere). If that fails, a warning goes to `bridge.log` / the installer output and the file keeps the folder's
  default permissions: check them yourself. The bridge re-applies the restriction to the token file on every start, so run the web
  server and the bridge under the **same account**: otherwise the web server loses read access to the token after a bridge
  restart. Every bridge request except `/health` must carry the token in `X-Bridge-Token`; the web
  server reads the same file. Treat the file like a password; do not share the data directory.
* **Claude logins.** PilothouseAI starts the unmodified `claude` program. Every sign-in is done by Claude Code in Anthropic's own flow.
  The bridge reads only the end date and the account of a profile's login file; it never copies, stores, sends or uses the tokens.
* **API keys** of API accounts: entered on the page in a password field, sent once in the body of an authenticated POST (never in a
  URL), stored in `<bridge dir>/state/api_keys/<name>.key` restricted to your user (best effort, like the token file; a failure is
  shown on the page and logged), never returned to the page, never logged. Only console processes of that account get it (as
  `ANTHROPIC_API_KEY`); every other session has `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` / `CLAUDE_CODE_OAUTH_TOKEN` removed unless `[bridge] pass_env_api_key = true`.
  For an API account `ANTHROPIC_BASE_URL` / `ANTHROPIC_CUSTOM_HEADERS` inherited from the bridge's environment are removed as well (same
  switch), so the key is not sent to a proxy you did not set for it. Marking an API account as a subscription account again deletes its key file.
  If restricting the key file to your user fails (`icacls` error), the key is **still saved** with the folder's default permissions and the
  page says so: check the permissions of `<bridge dir>/state/api_keys` yourself.
  **A key passed in the environment is visible to the session itself**: its tools (a shell command, a script) can print or send it.
  Prefer the Console login of the account (`claude auth login --console`, the "Sign in" button) where possible, and keep a key file only
  for accounts whose sessions you trust. The bridge hands the full environment to a console host through a short-lived spec file in
  `<bridge dir>/state/hosts/`, written owner-only (best effort) and deleted by the host at once; any spec file left over is deleted when the bridge starts.
  Auto-continue after a usage limit never resumes a session that runs under an API account (it would spend credits); the manual button still can.
  Switching a session to a paid account and switching the common account both ask for confirmation. "Check key" is one paid
  1-token request and only runs when you press it.
* **Permission modes** for console sessions: `auto` (**the default**: the CLI's automatic mode, most tool calls, including commands and
  file edits, run without asking) or `manual` (every tool call waits for your button, with no time limit). `[console]
  permission_default` sets the default; it can be changed per session on the page. Use `manual` for sessions you do not trust.
  Approvals are denied when you press Stop or return the session to the app.
* **Diagrams.** A ` ```mermaid ` code block in an answer or in an opened `.md` file is drawn as a diagram (Code / Diagram toggle, Copy copies
  the source; a syntax error shows the code plus one "Diagram error" line). The library is served by this server (`/ui/mermaid.min.js`, no CDN),
  loaded only when such a block is shown, and runs with Mermaid's `securityLevel: "strict"`. A diagram cannot load pictures or other outside
  resources: a source that names one (an image node, `<img>`, `url(...)`, `@import`) is refused, and a diagram that tries shows a "Diagram error" line and its code.
* **Content-Security-Policy.** The two chat pages (`/` and `/claude/live`) send one: scripts and styles only from this server (plus the inline
  code the pages carry), and pictures, audio, fonts, connections and frames only from this server (pictures and audio also from `data:` and `blob:`, fonts also from `data:`).
  The page Content-Security-Policy is the protection that stops diagrams from contacting other hosts and must stay; the diagram source refusal and the SVG filter are an extra layer.
* **Cross-site requests.** A state-changing request (any method except GET / HEAD / OPTIONS) whose `Origin` is not this server, or that the browser marks `Sec-Fetch-Site: cross-site`, is refused with 403, so another web
  page cannot post to the local server. Requests without `Origin` (scripts, tools) pass and still need the login when it is on.
* **Reverse proxy and the Host header.** If you run the app behind a reverse proxy, the proxy must forward the original Host header (nginx: `proxy_set_header Host $host;`); otherwise state-changing requests and the login are refused with 403.
* **Default folder for new sessions.** It must be a local absolute path (a drive path such as `C:\work` or a POSIX path); network and device paths are refused.
* **Sessions creating sessions.** The `create_session` MCP tool only files a request: the new session starts when you press Create on the
  page (one request gives at most one session, even after a double click or a slow start). `create_session` requires `successor=true|false`
  (a request without it is refused): the new session inherits the caller's effort level only when `successor` is true. `[bridge] spawn_auto_allowed = true` (the
  default; `false` removes the switch) lets the page switch to Auto-approve (it starts as Manual), capped by the bridge at 5 automatic
  sessions per rolling hour; further requests wait for you. A new session always lands in the **creating session's group**: an explicit
  group name is honoured only when that group exists and has live (not archived) sessions, otherwise the creator's group is used. The
  `set_group` tool follows the same rule and **refuses** (with an error and no change) an unknown group name, or an existing group whose
  sessions are all archived, unless it is called with `create=true`. The `set_session_account` tool moves one session, or every live
  member of a group, to another Claude account profile (the calling session is skipped; at most 3 failures in a row, then it stops); the
  affected consoles restart (an idle one at once, a busy one after its current work). A paid / API account is always refused there: only
  you can move a session to one, by hand on the page. This guards against
  runaway session creation by a well-behaved agent; it is not a sandbox: a session that can run shell commands runs them as you.
* **Same Windows user (known limit).** A Claude session runs as the same Windows user as the bridge, so it can read the bridge token
  and could use it to approve its own request for a new session (or call any other bridge action). The real fix, running sessions
  under a separate low-rights Windows user, is planned and exists nowhere yet (see "Planned, exists nowhere yet" under "Not ported / later").
* **Chat agent tools.** Shell commands go through an allow-list; anything else needs a one-shot or "always" approval card. Secret-looking
  files and text are masked and refused. Fetching web pages refuses private addresses.
* **Attachments sent from the Claude page** may be up to 1 GB: the page sends them in 8 MB parts (start, PUT parts, finish; a part that
  arrives at a wrong offset is re-sent from the right place) and the server writes each part straight to `[bridge] uploads_dir`. The server
  enforces the size limit and keeps 5 GB of disk free (the unreceived bytes of every running upload are reserved); incomplete uploads idle for
  30 minutes are deleted. File names are reduced to `A-Z a-z 0-9 . _ -`. At most 64 uploads can be open at once. The older multipart route stays at 25 MB.
* **Images and attachments** are served only from the session's own folder, its git root and `[images] roots`, with magic-byte checks and a size cap.
* **File viewer** (`/fs`): off until `[fs] roots` lists folders; every logged-in user can then read every non-secret file below them (see "File viewer").
* **Trash.** Deleting a session moves it to a recoverable trash; folders in `protected_paths` (and your home and system folders) are never trashed.
  The delete window has a tick box that also moves the whole project folder of the session to the trash.
* **Routes without a login.** Besides the login steps themselves, three routes answer without a login and reveal nothing but that the server is
  up: `/api/status`, `/api/features` (two true / false values) and `/sw.js` (the service worker).
* **Uploads on the chat page have no size limit (known limit).** The chat page's `/api/upload` reads the whole file into memory and writes it
  to `_pics` in the web data folder; it accepts any file type (a thumbnail is made only when the file is a picture). The size limits described
  above apply to attachments sent from the Claude page only. Anyone who can log in can fill the disk: keep the login on and do not expose the page.
* **The chat works in your home folder** until you change **Project folder** in the chat page's Settings (an "always allowed" list of shell
  commands is kept there too). Set a project folder before you let the agents write files.
* Back up `<data_dir>` selectively: it contains chats, login secrets (`jwt_secret.key`, `auth_2fa.json`, `push_vapid.json`, `push_subs.json`, `token_revocation.json`), the API key files of API accounts (`<bridge dir>/state/api_keys/*.key`) and the bridge token.

## Development

All test scripts on disk are listed below (99: 57 in `bridge/`, 41 in `web/` and 1 in `scripts/`; 40 of the `web/` ones are Python, one is a node script). Each is a stand-alone script. Run one with
`python <file> <scratch folder>`, for example `python bridge\test_trash.py scratch`; use an empty folder, the test writes into it.
Of the 98 Python scripts, 43 require that folder, 52 accept it as an option (most use a default folder next to the test when you give
none, `scripts\test_ask_model.py` a temporary one), and 3 take no argument (`test_console_lock.py`, `test_plugins_cache.py`, `test_assets_dblext.py`). Tests of page scripts need `node` on PATH;
tests of the web server need the packages of `requirements.txt`. Run the node script as `node web\test_notify_sound.js`.
`python web\tts_ru_normalize.py` prints sample normalisations of the Russian text-to-speech normaliser.

`bridge/test_*` (57 files)

| Area | Scripts |
|---|---|
| Sessions, forks, history, search, checklist | `test_forkdetect.py` `test_msgmatch.py` `test_msgsource.py` `test_midturn_order.py` `test_model_sticky.py` `test_queue_enqueue.py` `test_read_incremental.py` `test_readcache.py` `test_readcache_faults.py` `test_readcache_restart.py` `test_readimg.py` `test_rewind_foreign.py` `test_search_only.py` `test_sesscache.py` `test_slashcmds.py` `test_subagent_summary.py` `test_subagent_view.py` `test_working.py` `test_stop_mark.py` `test_assets.py` `test_assets_dblext.py` `test_checklist.py` `test_my_context.py` `test_chdir.py` `test_trash.py` `test_takeover_fail.py` |
| Console hosts, starting and creating sessions, load | `test_console_lock.py` `test_host_launch_late.py` `test_spawn_auto.py` `test_spawn_double.py` `test_spawn_inherit.py` `test_spawn_late_host.py` `test_terminal.py` `test_wake_auto.py` `test_proclist_cache.py` `test_loadguard.py` `test_keepalive.py` `test_plugins_cache.py` `test_grouproot.py` `test_session_account.py` `test_noinstr.py` |
| Accounts, logins, usage limits | `test_account_note.py` `test_api_key_ui.py` `test_common_switch.py` `test_config_dir_default.py` `test_dup_login.py` `test_limit_auto.py` `test_limit_retry.py` `test_limits.py` `test_login_state.py` `test_move_all.py` `test_appdata.py` |
| Defaults, files, safety | `test_security_defaults.py` `test_spec_file.py` `test_atomicio.py` `test_metafile.py` `test_auto_defaults.py` |

`web/test_*` (41 files)

| Area | Scripts |
|---|---|
| Login, proxy, origin, file viewer, injection marks | `test_bind_guard.py` `test_proxy_trust.py` `test_host_header.py` `test_cross_site.py` `test_status_public.py` `test_fs_allow.py` `test_fs_view.py` `test_fs_viewer.py` `test_fs_close.py` `test_default_folder.py` `test_inj_guard.py` |
| Voice and sound | `test_transcribe.py` `test_stt_engines.py` `test_tts_engine.py` `test_mic_resend.py` `test_player_quote.py` `test_notify_sound.js` |
| Pages, rendering, panels | `test_alerts_toasts.py` `test_auto_popup.py` `test_checklist_ui.py` `test_dnd.py` `test_focus_peek.py` `test_js_syntax.py` `test_live_console.py` `test_md_render.py` `test_mermaid_blocks.py` `test_mermaid_clean.py` `test_panel.py` `test_perm_card.py` `test_render_md.py` `test_render_perf.py` `test_rewind_ui.py` `test_search_ui.py` |
| Chat data, groups, uploads, models, polling | `test_chat_assets.py` `test_chunk_upload.py` `test_groups.py` `test_models_config.py` `test_models_list.py` `test_seen_group.py` `test_thread_delta.py` `test_traffic_etag.py` |

`scripts/test_*` (1 file)

| Area | Scripts |
|---|---|
| The review helper `scripts/ask_model.py`, tested against a local stub gateway (no network, no key) | `test_ask_model.py` |

The code intentionally uses no build tooling: the pages are single HTML files plus a few scripts in `web/ui/`. The only vendored
third-party file is `web/ui/mermaid.min.js` (Mermaid, MIT licence, served locally; see `THIRD-PARTY-NOTICES.md`); it is loaded only when a
` ```mermaid ` block is shown.

## License

SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

PilothouseAI is released under the [PolyForm Noncommercial License 1.0.0](LICENSE) (<https://polyformproject.org/licenses/noncommercial/1.0.0>).
Copyright (c) 2026 Faig Bagirov (FaigBagirov).

In short (the licence text decides, not this summary): anyone may read, run, change and share the code and the application for
non-commercial purposes (personal use, study, research, hobby projects, charities, schools, public research and government bodies). Commercial
use is not allowed. Whoever passes a copy on must pass on the licence text (or its URL) and the `Required Notice:` line from `LICENSE`.
The source is public, but this is not an "open source" licence in the OSI sense, because it restricts commercial use.

The licence covers everything in this repository except the third-party files listed in `THIRD-PARTY-NOTICES.md`: the source code, the installed application, the documentation and the images.

The Russian voice model of the optional bundled text-to-speech server (Silero, downloaded on first start) is **not** covered by this
licence: it is published under CC BY-NC 4.0, non-commercial use only (see "Text to speech").
