# PilothouseAI user guide

This guide explains how to use the PilothouseAI web interface: the Claude sessions page, the free-model chat page, accounts, voice, phone use, Settings and the automatic behaviours.

Installation, the configuration reference, the security model and the licence stay in the [README](../README.md). This guide links to them:
[Install](../README.md#install), [Configuration](../README.md#configuration) (and [`config.example.toml`](../config.example.toml)),
[Security notes](../README.md#security-notes---read-before-exposing-anything), [License](../README.md#license).

## 1. What it is and who it is for

PilothouseAI is a web interface that runs on your own computer. It has two pages:

* **`/claude/live`, the Claude sessions page.** It lists local Claude Code sessions, shows the conversation live, lets you write to a session, and turns permission requests into buttons.
* **`/`, the chat page.** A chat with free and cheap models through one LiteLLM gateway, with agents, tools, subagents, images and voice.

It is for people who run several Claude Code sessions and want to steer them from a browser, also from a phone. A small Windows service, the **bridge**, sits between the page and the Claude Code programs. The Claude page and the bridge work on **Windows only**. On Linux and macOS only the chat page works; the Claude page loads there but shows "Bridge not reachable (retrying…)" ([Platform support](../README.md#platform-support)).

PilothouseAI is an independent project, not affiliated with Anthropic and not endorsed by Anthropic. Claude and Claude Code are trademarks of Anthropic, PBC. The interface starts the unmodified Claude Code; every sign-in is done by Claude Code itself, and PilothouseAI does not copy or pass on login tokens. Use each account within its provider's terms. Everything runs on your machine.

![The Claude sessions page on a PC](img/claude-page-desktop.png)


## 2. Quick start

Install first ([Install](../README.md#install)). You need Windows with Claude Code installed and signed in (run `claude` in a terminal once and sign in there); on Linux and macOS only the chat page works. Then:

1. **Start the services** with the shortcut the installer made, or `venv\Scripts\python run.py start` in the install folder (`venv/bin/python run.py start` on Linux and macOS). `run.py status` shows what runs.
2. **Open the page:** `http://127.0.0.1:<port>/claude/live` (Claude) or `http://127.0.0.1:<port>/` (chat). `<port>` is `[web] port`, 8085 by default; the installer prints the real one. While the login is off, open the page by exactly `127.0.0.1` or `localhost`. Any other name gets 403 (protection against DNS rebinding).
3. **Log in** if the login is on. Enter the password you typed in the installer, or the random one the installer printed once; a new one: `venv\Scripts\python scripts\ph_setup.py set-password --file .env`. Enter the code too if a second factor is set.
4. **Read the notice "Automatic behaviours are on".** The Claude page shows it on load. It lists what runs without asking you. Press **I understand** when you have read it. Chapter [10](#10-automatic-behaviours) explains each item.
5. **Pick or create a session.** Click a session in the left list, or press **＋ New session**, choose a **Project folder**, type a **First message** and press **Create**.
6. **Send a message.** Type in the box at the bottom. **Enter** sends, **Shift+Enter** adds a line. The first message starts the session's process.
7. **Answer permission cards.** In the default **auto** mode most tool calls run without a card. Switch **Permission mode** to **manual** to approve each one: a card with **Allow** and **Deny** then appears above the message box.
8. **Open Settings:** **⋯**, then **Settings…**. Check **Notifications** and **Voice**.

## 3. The Claude sessions page

### 3.1 Layout

* **Top bar:** back (←) and forward (→) through the sessions you opened (a long press on Back lists them), a button that shows or hides the session list, a **Chat** link, the read-aloud switch (only with a voice service), a session-panel button, the **⋯** menu, the focus-mode button, the account chip and the **$ API** badge. On a narrow window buttons that do not fit move to the top of **⋯**.
* **Session list (left):** **＋ New session**, a search box, the sessions in groups.
* **Header of the open session:** name, state chip, an **Images** button and the selectors **Session model**, **Effort level** and **Permission mode**. **▴** hides these rows.
* **Conversation** with the message box at the bottom.
* **Session panel (right):** tabs **Images**, **Files**, **Links**, **Subagents**, **Terminal**, **Checklist**.

![Session list on a PC](img/session-list-desktop.png)

### 3.2 The session list

A row shows the title, model, time of the last activity and marks:

| Mark | Meaning |
|---|---|
| `● on console` | The page drives this session through its own process. |
| `● in terminal` | An interactive `claude` in a console window holds it. Open it to take it over. |
| `● background session` | It runs under the Claude background daemon. |
| `● in app` | The Claude desktop app has a process for it. |
| `CLI` | It exists only as a history file of the command-line tool. |
| `$ API` | It bills API credits ([6.4](#64-api-accounts-paid)). |
| `older copy` | A newer copy exists ([3.4](#34-copies-made-in-a-terminal)). |
| `↳ started from …`, `↳ fork of …` | Created by another session, or forked. Click the words to open the parent. |

The round mark at the right shows one state, by priority: **solid orange** (waiting for your permission), **orange ring with "!"** (stopped by a usage limit, out of credits, ended login or past-due payment; it stays until the model answers again), **blue half-filled ring** (working), **grey dot** (new message you have not seen).

Group headers show a count. A collapsed group shows the marks of its sessions. **Mark all read** in a header clears the grey dots and the orange stop rings of that group.

Buttons above the list: **▾ Collapse all** (then **Expand all**), **archived** (show archived sessions), **hidden copies**, and, only while a session is stopped by a limit, **Retry after limit (N)** and **Auto-continue: On/Off** ([6.5](#65-usage-limits-and-continuing)).

### 3.3 Search

The box **Search sessions…** filters as you type. **×** or **Esc** clears it. The funnel button opens **Search options**, saved at once for this page:

| Option | What it does | Default |
|---|---|---|
| **Search in titles** | Match the words in titles. | On |
| **Search in session texts** | Full-text search of all sessions; a hit opens the session at that message. | On |
| **Only in this session** | Search inside the open session. A bar shows `N / M` with **↑** (older hit), **↓** (newer hit) and **✕**. | Off |

With all three off the box says "Nothing to search in".

### 3.4 Copies made in a terminal

If you run `claude --resume` in a terminal on a session that the page or the desktop app already holds, Claude Code writes a copy and the histories drift apart. The bridge finds such copies and hides the older ones. See them with **hidden copies** or **⋯ → Session options… → Older copies**. To avoid the problem, continue a session on the page, or use **Open in terminal…** ([4.11](#411-open-in-a-terminal-and-taking-over)).

### 3.5 The ⋯ menu

| Item (open session) | What it does |
|---|---|
| **Take over when idle** | For a session held by a terminal or background process: waits for its turn to end, stops that process, continues on the page. |
| **Take over now…** | Same at once; cuts the current step. Asks first. |
| **Rename…** | Your own title. Empty restores the original. |
| **Move to a group…** | Lists groups, **No group** and **New group…**. |
| **Session options…** | **Working folder**, **Account**, **Instructions (CLAUDE.md)** (each with **Change…**) and **Older copies**. |
| **Open in terminal…** | Shows the command to continue the session in a terminal. |
| **Archive** | Hides the session. Press it again on an archived session to bring it back. |
| **Delete session…** | Moves the history to a recoverable trash. Asks first. |

Below these: the **Limits** line (usage of the active account; tap for details), **Automatic behaviours…**, **Settings…**.

In **Session options…**:

* **Working folder → Change…** continues the same conversation in another folder (a list, or **Other folder…** for an absolute path). **Change when idle** waits for the end of the current work. Nothing is copied.
* **Account → Change…** picks an account for this session only ([6.3](#63-an-account-for-one-session)).
* **Instructions (CLAUDE.md) → Change…** turns instruction files off or on for this session, only when this page starts it. It takes effect with the next message.

**Delete session…** shows title, folder and last activity; a running session cannot be deleted. The tick box **also delete the project folder (it is moved to the trash too)** appears only when no other session uses the folder, it is not protected, and a git folder is clean. **Ticking it moves the whole project folder to the trash, not only the session.** Restore in **Settings → Trash**.

### 3.6 Creating a session

**＋ New session** opens a window with **Project folder** (a list, or **Other folder…**), **Use as the default folder for new sessions** (a local absolute path such as `C:\work`; network paths are refused), **Group** (**No group**, your groups, **New group…**), **Title (optional)**, **First message** (required) and **Without instructions: do not load CLAUDE.md and forbid reading it**. Press **Create**. The session starts on its own process and opens when its history exists.

## 4. Working with a session

### 4.1 Sending

**Enter** sends, **Shift+Enter** adds a line. Drag the handle on the top edge of the box to make it taller; double-click the handle to reset the height. **ArrowUp** and **ArrowDown** recall earlier messages. If a send fails the text stays in the box and the page says "not sent".

Type **/** at the start for the command menu. It lists what the session offers. These work in the page: `/model`, `/effort`, `/permissions manual` or `auto`, `/rename`, `/stop`, and `/new` and `/clear` (both open **New session** in the same folder). Commands the page cannot run are marked "not available in the web interface".

You may write while a turn runs. The session reads the message at its next step, and the page notes "sent while the session was working". A message that never reached the session is marked "not delivered".

### 4.2 Attachments

Press the paperclip. Several files are allowed, each up to **1 GB**; empty files and larger ones are refused. Large files go in 8 MB parts with a progress line, and a broken part is resent. The server keeps 5 GB of disk free, and at most 64 uploads can be open at once. Files go to `data\bridge\uploads` in the install folder (`uploads_dir` in `[bridge]` changes it). The message gets the stored paths, so the session reads the files by path. Pictures show as previews with a cross.

### 4.3 Voice input

Press the microphone button to record, press it again (or **Esc**) to stop and send it for recognition; the text lands in the box. **✕** cancels. A recording stops by itself after 5 minutes. The microphone needs a secure page: `https`, or `http://127.0.0.1` on the PC.

A **long press** on the button opens a list: the recognition language (Default, Auto-detect, English, Russian, German, French, Spanish, Italian, Portuguese, Ukrainian, Turkish, Azerbaijani, Chinese, Japanese), the microphone, **Speech engine** (when the server offers more than one engine, that is, when `[stt]` is set) and **Voice settings…**.

**Settings → Voice → Speech recognition engine** chooses the engine:

* **Default:** the cloud model of `[models] transcribe` first; if it fails, `transcribe_fallback` once. With `[stt]` set, TinyASR answers last, and first when the gateway does not answer at all.
* **TinyASR:** a small recogniser on your computer. It is listed only when the `[stt]` keys of `config.toml` are set, and is then also the last automatic step. It recognises Russian, English and Azerbaijani; "Auto-detect" is treated as Russian. While it works, the recording and a converted copy sit in a private temporary folder (`[stt] local_tmp`) and are deleted afterwards; the cloud path writes nothing to disk. A measured comparison is in [stt-engines.md](stt-engines.md).

Privacy: with the defaults a failed recording goes to a second cloud provider. Set `transcribe_fallback = "off"` in the `[models]` section of `config.toml` to stop that ([Voice input](../README.md#voice-input)).

If recognition **fails**, the recording is kept in this browser. A circular-arrow button (**Send the saved recording again**) and a cross (**Delete the saved recording**) appear beside the microphone. Silent or too-short recordings are never kept.

### 4.4 Read-aloud

Read-aloud is optional; without a voice service the speaker buttons and the player are hidden. Setup: [Text to speech](../README.md#text-to-speech). The bundled voice model is **Silero**, licensed **CC BY-NC 4.0** (non-commercial use only); its voices and text normaliser are made for Russian. Limits of the speech client: only text with Russian (Cyrillic) letters is read, the voice is one of the five names below, no API key header is sent, and one request takes at most 12 000 characters (a longer text is refused).

* The speaker button on an answer reads it by sentences. The player shows previous, pause, next and a speed button; drag it by its handle.
* The top-bar speaker (**Auto-play answers**) reads every new final answer. It is **off by default** and remembered per browser.
* **Settings → Voice** sets **Voice** (Aidar, Eugene, Baya, Kseniya, Xenia), **Voice speed** (0.8 to 1.5, made by the server) and **Playback speed** (0.5 to 2, made in the browser). **Play a sample** lets you listen. A tap on the player's speed button steps through presets; a long press opens **Settings → Voice** (not a small dialog).

If the voice service stops answering, the page shows one message; the play button retries.

### 4.5 Permission cards and modes

For each tool call a card shows "Allow the tool: …?" with the details and the buttons **Allow** and **Deny**. It waits without a time limit. A write or edit of a text file (`.md`, `.txt`) shows as formatted text; code stays monospace. When a session asks a question (AskUserQuestion), answer with **Deny** and a message.

The **Permission mode** selector sets how often cards appear:

| Mode | What happens |
|---|---|
| **manual** | Every tool call waits for your button. |
| **auto** | Claude Code's automatic mode decides; most calls, including commands and file edits, run without asking. The default. |

A running session switches at once, and the choice is kept for it. For the risk see [10](#10-automatic-behaviours). A waiting session shows a solid orange mark and can sound a notification ([9.2](#92-notifications)).

### 4.6 Model, effort, stopping

**Session model** and **Effort level** (low, medium, high, xhigh, max) apply to the running process at once; without a process they are used at the next start. The model list comes from `[claude] models` (empty means the aliases opus, sonnet, haiku). A warning "answered by …" appears when a different model answered.

The red **Stop** button in the bar under the header, or `/stop`, interrupts the running turn. **Stop process** closes the whole process after the turn; the next message starts it again.

### 4.7 The live view

While a turn runs you see the stream: text as it is written, thinking, tool calls and results. Thinking and tool steps fold into one **Working** row with a step count; click it to open. Text written mid-turn stays visible and is not read aloud. Click a tool step to see its full command and output. **Show earlier** loads older messages; **↓ new** returns to the newest.

Buttons under a message:

| Button | What it does |
|---|---|
| Speaker (**Listen**) | Reads it aloud (read-aloud on). |
| **Copy text** | Copies the message. |
| Quote | Puts the selected text (or all) into the message box. |
| Fork | A new session with the conversation up to this message. The original stays. |
| **↩** (**Roll the session back to this point**) | Rewind ([4.8](#48-rewind)). |
| **↻ Repeat** | On the last answer or an API error: sends the last message again. |

### 4.8 Rewind

**↩** on **your message** rewinds to just before it and puts its text in the box for editing; **↩** on **an answer** rewinds to just after it. A yellow bar says "Rewinding to … - edit the message and press Send to confirm". **Nothing changes until you press Send.** **Cancel (Esc)** restores your old draft.

The bar offers **Conversation only** (files stay as they are) or **Conversation + files**, which also restores files this session edited after that point and lists them ("restore", "delete", "recreate"). A file that someone else changed is marked and is touched only if you tick **overwrite them anyway**. Files changed by shell commands or other programs are not tracked. Sessions without file checkpoints cannot use this choice.

After **Send** the process restarts at that point ("Session is restarting…") and your text is sent. A green bar offers **Undo the file restore**. A busy session refuses a rewind. The old history is saved aside first.

### 4.9 Side panel, files and the viewer

| Tab | Shows |
|---|---|
| **Images** | Pictures the conversation mentions or the session read. The **Images** button in the header opens the same gallery. |
| **Files** | Files named in the conversation, marked "attachment", "attached" or "written by the session"; **Copy path**. |
| **Links** | `http(s)` links from the conversation. |
| **Subagents** | The session's subagents; open one to see all it did, read-only. |
| **Terminal** | A read-only list of commands the session ran. Nothing typed there runs. |
| **Checklist** | [4.10](#410-the-checklist-tab). |

The file viewer is **off until you list folders** in `[fs] roots` ([File viewer](../README.md#file-viewer)). A path, `file:///` link or Markdown link inside a root opens in a read-only viewer; otherwise it stays plain text. `.md` files have **Formatted**, **Source** and **Raw** views and a **Line numbers** switch. `.html` and `.svg` show as plain text and never run. Pictures are served only from the session's folder, its git root and `[images] roots`. On a phone or in an installed app a file link opens inside the page, over the conversation, and the Back gesture closes it; a PC browser opens it in a new tab.

A code block that starts with ` ```mermaid ` in an answer or an opened `.md` file is drawn as a diagram, with the toggle **Diagram** / **Code** and a **Copy** button. A syntax error shows the code and one "Diagram error" line. The library is served by your own server. A diagram cannot load pictures or other outside resources: such a source is refused with "pictures and other external resources are not allowed in diagrams", and you see the code.

### 4.10 The Checklist tab

Read-only. **Current tasks of the session** shows the last todo list the session wrote. **Plan from the file** shows the newest `STATUS*.md` from the session folder or its `.claude` folder (parent folders only inside `[fs] roots`). Sections get a state from marks or heading words (`words` in `[checklist]`): done, waiting for deploy, in progress, postponed, not started, blocked, needs the owner.

**Open only** hides finished items. **Line no.** shows each item's file line. The box **Search the plan (words, #number, line 14)** keeps items containing all your words; `#7` finds item 7, `line 14` jumps to that line. Choices are kept per browser.

### 4.11 Open in a terminal and taking over

**Open in terminal…** shows the title, folder, session id and the exact command (`claude --resume …`), with **Copy**, **Run on the PC** and **Close**. **Run on the PC** opens a terminal on the host PC's desktop, under the same Windows user as the bridge. It is disabled, with a reason, while another process (the page's own, the desktop app or a terminal) continues that session. `[bridge] terminal = "off"` keeps only the command to copy.

If you start `claude` by hand, the badge reads "open in a terminal (pid N)" and the page cannot write to the session until you use **Take over when idle** or **Take over now…**. If the page is not sure which terminal is the session, it asks "It is this one…"; say yes only when sure, because that process is stopped.

### 4.12 Tools between sessions

Sessions started through the bridge get an MCP server named `interface`. Its tools let a session list, read, message and rename sessions, set a group or model, move one to another account profile, ask for a new session and learn its own context size (`list_sessions`, `read_session`, `send_message`, `rename_session`, `set_group`, `set_session_model`, `set_session_account`, `create_session`, `my_context`). A request to create a session appears as a card ([10](#10-automatic-behaviours)). New profiles get the server; for older ones press **Install session tools** in **Settings → Accounts and limits**.

## 5. Groups and many sessions

* **Move:** **⋯ → Move to a group…** (also **New group…** and **No group**). The choice is stored on the server, the same on every device.
* **Rename and order:** the pencil (**Rename group**) renames; **▲** and **▼** (**Move group up**, **Move group down**) reorder. The order is one file for all devices; if another device changed it first, your move is applied to the fresh order.
* **Drag and drop:** drag a group header up or down, or a session onto another group. A bright line marks the drop place; **Esc** cancels. On touch screens press and hold about half a second, then drag. **Alt+ArrowUp** and **Alt+ArrowDown** on a header move a group by keyboard.
* **Collapse** by clicking a header; **Mark all read** clears a group's marks; **Archive** hides sessions until you tick **archived**.

**Lead and executors.** For bigger work, let one session plan and check, and create helper sessions for the pieces. Put them in one group; the page marks created sessions "started from …". A session whose title starts with the word executor, helper or analyst gets a finished-answer sound one octave higher than other sessions (hear both with **Listen** in [9.2](#92-notifications), where you can also set your own title pattern). Session creation by sessions is limited as described in [10](#10-automatic-behaviours).

## 6. Accounts and limits

An **account profile** is a separate Claude Code login with its own folder. All profiles share one history, so a session stays visible whichever account runs it. **Use each account within its provider's terms.**

Claude Code does every sign-in itself. The bridge reads only the end date and the account of a profile's login file and never copies, stores, sends or uses the tokens.

All account controls are in **⋯ → Settings… → Accounts and limits**.

### 6.1 The list

Each row shows the name, sign-in state, e-mail and plan, folder, and whether session tools are installed. The active account shows "● active".

| Button | What it does |
|---|---|
| **Use** | Makes it the common account for sessions without their own choice. Asks to confirm. Not for API accounts. |
| **Sign in** / **Sign in again** | Opens a PowerShell window on the PC that runs the profile's login command; the login happens in the browser, the page never sees your password. |
| **Check again** | Re-reads the sign-in state. |
| **Mark as API** / **Mark as subscription** | Changes the kind of profile. |
| **Forget** | Removes it from the list. Its folder and login stay on disk (an API key file is deleted). |
| **Install session tools** | Registers the `interface` MCP server in the profile. |

### 6.2 Adding an account and signing in

1. In the field **new account name** type a name (letters, digits, `-`, `_`). Tick **API credits (paid)** only for an API-key account. Press **Add account**.
2. The page shows a login command. Run it in PowerShell, or press **Sign in** on the row.
3. **Prepare the browser first.** The login opens in your default browser. If it is already signed in to another account, the profile gets that account's login. Use a private window or sign out first.
4. Finish in the browser. The row shows "Waiting for the sign-in on the PC…" and checks for up to 5 minutes; then press **Check again**.

If a sign-in lands on the e-mail of another named profile, the bridge undoes it with `claude auth logout` and says why (duplicate-login guard, [10](#10-automatic-behaviours)); switching to such a profile is refused. The guard never signs out the `default` profile (the desktop app's own login) and only warns when it does not know the profile's earlier e-mail. An expired login that still shows "signed in" is renewed with **Sign in again**; then send a message in a session of that account to test it.

### 6.3 An account for one session

**⋯ → Session options… → Account → Change…** lists **Follow the active account** and every profile. Only this session switches, when its turn ends; the next message starts under the new account. A paid account asks "This session will spend API credits". **Move ALL sessions to the active account** closes the running processes of other subscription accounts (idle at once, working at the end of their turn); they restart under the active account with their next message. API sessions keep theirs.

### 6.4 API accounts (paid)

An API account bills your API credits, only for sessions you switch to it. It cannot be the common account. Two ways to give it access:

* **Console login:** add the account with **API credits (paid)** ticked, press **Sign in** on its row, finish the Console login in the browser.
* **Pasted key:** in **API accounts (paid)** type a name, paste the key into the hidden field, press **Add API account**. The key is sent once to the bridge, stored in a file only your Windows user can read, never shown again, and given only to that account's processes.

On the row: **Check key** sends one minimal paid request after you confirm; **Replace key** (or **Set key**) and **Remove key** change the key (running processes keep the old one until restart); **Edit** beside "Key note" stores a free note of up to 120 characters (for example the workspace or project the key is for). Use only keys issued to you or to your organisation. Prefer the Console login; see [Security notes](../README.md#security-notes---read-before-exposing-anything).

### 6.5 Usage limits and continuing

The **Limits** menu line and the **Usage limits** block show, per account, the share of the 5-hour and weekly limits used and the reset time, for example `5 h: 41% · reset 15:30`. The numbers come from the processes the bridge runs, so an account shows "no data yet" until a session answers under it.

When a limit stops a session, its row gets the orange ring and two buttons appear:

* **Retry after limit (N)** opens a list of stopped sessions (those whose limit has not reset are unticked). The default message is `continue` (edit it, or set `[bridge] limit_retry_text`). **Send** sends it to every ticked session.
* **Auto-continue: On/Off** is the automatic version, also **Settings → Sessions → Continue after the usage limit** ([10](#10-automatic-behaviours)). It never resumes a session that runs on a paid API key.

## 7. The free-model chat page

Open `/`. The **Claude** button and menu item lead to the Claude page.

**Free tiers have their own terms, rate limits and data rules.** Do not send private files or secrets to them, and use each key within its provider's terms.

**Agents and models.** The chip **agent · model ▾** (**Choose agent and model**) opens selectors **agent**, **provider**, **model**, a filter, **free only (OpenRouter)** (on by default) and **Refresh list**. An effort selector appears for models that support it.

| Agent | Purpose |
|---|---|
| **Strategist** (default) | Plans and delegates to subagents. |
| **Coder** | Writes and fixes code. |
| **Reviewer** | Reviews code, read-only. |
| **Solo fast mode** | One model, no delegation. |

**Messages and tools.** While the model answers, **Send** becomes **Stop** and ends the generation on the server. The model can read, write and list files, run shell commands, grep, start subagents up to `[subagents] max_depth` levels deep (default 5), analyse a picture (`analyze_image`) and, once **Internet access** is on, search the web (`web_search`) and fetch pages (`web_fetch`). A risky call opens **Permission required** with **Deny**, **Allow once** and, for shell commands, **Always allow this exact command**. A short list of safe commands runs without asking; secret-looking files are refused. Web access is off until you switch **Internet access** on. Attachments on this page (`/api/upload`) have no size limit and any file type is accepted, so do not expose the page to people you do not trust. Tool data that looks like instructions gets a warning mark; your message and the answer are never blocked.

**Chat list.** **New chat**, **Search chats...**, **＋ Group**, **▾ Collapse all**, **archived**. The **⋯** on a row offers **No group**, **Move to: <group>**, **New group…**, **Archive** or **Unarchive**; **x** moves the chat to the trash after a question. Groups and chats can be dragged. **←** and **→** return to earlier chats.

**Under an answer:** speaker, **Copy answer**, quote, **↻ Repeat** (last answer) and a **⋯** menu with **Fork the chat from here** and **↩ Roll the chat back to this point** (deletes later messages). Attach pictures with the paperclip, by paste or by drag; **Images of this chat** in the **⋯** menu opens the gallery. The **Panel** has tabs **Images**, **Files**, **Links**, **Subagents** and **Terminal** (a read-only list of the model's commands). Voice input and read-aloud work as in [4.3](#43-voice-input) and [4.4](#44-read-aloud). **The chat page works in your home folder by default** (**Project folder** in **Settings → Chat and data**, `[web] default_workdir`): its file tools can reach everything there, so change the folder before you let an agent write. This page has no Checklist tab, no focus (full-screen) mode and no file-restoring rewind; focus mode exists only on the Claude page.

## 8. Phone use

To reach the site from a phone, read [Security notes](../README.md#security-notes---read-before-exposing-anything) first, then:

1. Turn the login on (`[web] auth_enabled = true` in `config.toml`, or the installer's default) and set a second factor in **Settings → Security**.
2. Put a VPN or an HTTPS reverse proxy in front of the site. Never expose the bridge, and never bind the web server to a public address without the login.
3. If the proxy runs on the same PC, set `[web] trusted_proxy = true` and make the proxy append the client address to `X-Forwarded-For` and forward the original `Host` header.
4. Open the `https` name on the phone and log in. Push notifications and passkeys need `https`.

![Session list on a phone](img/session-list-phone.png)

* **Layout:** the list and the side panel slide in over the conversation; buttons are bigger; the top bar stays one row. In **Settings** the categories show as a list first; tap one, and **←** returns.
* **Edge swipes:** swipe inward from the left edge to open the list, from the right edge to open the side panel, the other way to close. Start within about 24 pixels of the edge, mostly horizontal. If the phone's own back gesture takes the edge, start a finger-width further in.
* **Focus mode (Claude page):** the four-corner button in the top bar works on every device, not only on phones. It hides the bars and keeps the conversation and message box; on a phone the session header is hidden too. A **two-finger swipe down** shows the top bar as an overlay, and an arrow tab under it also shows the header with the model, effort and permission selectors. A two-finger swipe up, a tap outside or **Esc** hides it; the small round button at the top right leaves focus mode. The state is kept per device.
* **Saving data:** **Settings → Chat and data → Data saver (slower refresh)** polls the conversation every 12 s and the list every 45 s instead of 3 s and 10 s. It turns on by itself when the browser asks to save data or the link is slow. **Load images on tap** shows names instead of downloading pictures.
* **Notifications:** enable per device in **Settings → Notifications** ([9.2](#92-notifications)).
* **Installed app:** there is no web app manifest, so expect no "install app" button; a home-screen shortcut opens the same page.

## 9. Settings reference

**⋯ → Settings…** opens one window with categories on the left (a list first on a phone). **Search settings…** finds rows by name and explanation. **✕** or **Esc** closes it.

* Claude page categories: **Voice**, **Notifications**, **Chat and data**, **Sessions**, **Accounts and limits**, **Connectors and plugins**, **Security**, **Trash**.
* Chat page categories: **Voice**, **Notifications**, **Chat and data**, **Security**, **Trash**.

Most choices are saved in the browser, so each device keeps its own; rows marked "server" are kept by the bridge.

### 9.1 Voice (both pages)

| Setting | What it does | Default |
|---|---|---|
| **Speech recognition engine** | Which engine turns a recording into text. | **Default** (server's own order) |
| **Recognition language** | Language sent with a recording. | Default (server setting, normally auto-detect) |
| **Microphone** | Input device. | Default (system) |
| **Show the microphone button** | Shows or hides the button. | On |
| **Auto-play answers** | Reads every new answer (rows below appear only with a voice service). | Off |
| **Voice** | Speaker of the voice service. | Baya |
| **Voice speed** | Made by the server, 0.8 to 1.5. | 1.0 |
| **Playback speed** | Made in the browser, 0.5 to 2. | 1 |
| **Voice test** | **Play a sample** plays a short phrase (Russian). | n/a |

### 9.2 Notifications

Both pages; per browser and device.

| Setting | What it does | Default |
|---|---|---|
| **Enable on this device** / **Send test notification** / **Disable on this device** | Subscribes this device to push, tests it, unsubscribes it. | Not enabled |
| **Permission requests (tools waiting for your approval)** | Notify when a session waits for approval. | On |
| **Create-session requests** | Notify when a session asks to create another. | On |
| **A session finished its answer while I am not looking at it** | Notify at the end of a turn. | Off |
| **Errors that need action** | Notify on a limit or failed login. | On |
| **Play a sound when the page is open** | Sound for events on the open page. | On |
| **Distinct two-note sound for permission requests (needs the sound above)** | Separate sound for approvals. | On |
| **Listen: Lead / architect, Executor / helper** | Plays the two end-of-answer sounds. | n/a |

Notifications need `https` or `localhost`; if the browser blocks them, allow them in the site settings (lock icon by the address).

**Higher sound.** A title that starts with executor, helper or analyst (any case, after optional spaces, `_` or `-`) counts as a helper session. For your own convention, store a regular expression under the key `notify_child_pattern` in this browser's `localStorage`. It is matched case-insensitively at the start of the title; an invalid one is ignored.

### 9.3 Chat and data (Claude page)

| Setting | What it does | Default |
|---|---|---|
| **Data saver (slower refresh)** | Slower polls for mobile data. | Automatic: on when the browser asks to save data or the link is slow (`[web] data_saver = "auto"`) |
| **Load images on tap** | Thumbnails show the file name and load when tapped. | On for phones and with Data saver (`[web] images_on_tap = "phone"`) |

### 9.4 Sessions (Claude page)

| Setting | What it does | Default |
|---|---|---|
| **Continue after the usage limit** | Stopped sessions go on by themselves after the reset (server). | On (`[bridge] limit_auto_continue = true`) |
| **New sessions requested by sessions** | **Auto-approve**: created at once (at most 5 per hour, existing folders only). **Manual**: a card asks you. The row exists only when `spawn_auto_allowed` in `[bridge]` is true, which is the default (server). | Manual |
| **Default folder for new sessions** | Preselected in **New session**; the same on every device (server). A local absolute path; network paths are refused. | None |
| **Relay session (spare)** | A spare route through a desktop-app session instead of direct processes (server). | Off |

### 9.5 Accounts and limits, Connectors and plugins

**Accounts and limits** holds **Usage limits**, the account list, **Add account**, **API accounts (paid)** and **Move ALL sessions to the active account** ([6](#6-accounts-and-limits)).

**Connectors and plugins** work through the `claude` command on the active profile (scope "user"); changes apply to sessions that start afterwards.

> [!WARNING]
> A stdio connector or a plugin is code that runs as you in every later session of that profile, and anyone who is logged in to the page can add one. Add only what you trust, and keep the login on.

| Part | What it does |
|---|---|
| **Connectors (MCP servers) of the active account** | A status list; **Refresh (checks every server, can take a while)**. Connectors of your claude.ai account are read-only. |
| **Add a connector (scope: user)** | Name, transport (**stdio**, **http**, **sse**), command with arguments or URL, environment values and headers (stored, never shown again), then **Add connector**. |
| **Plugins of the active account** | **Enable**, **Disable**, **Update**, **Uninstall**. |
| **Marketplaces**, **Find a plugin** | **Add marketplace** (`owner/repo`, git URL or folder); search, then **Install**. |

### 9.6 Security and Trash

Three routes answer without a login and reveal nothing but that the server is up and which optional parts are on: `/api/status`, `/api/features` and `/sw.js`.

**Security** (the chat page has only **Log out** and a pointer here):

| Part | What it does |
|---|---|
| **Authenticator app (TOTP)** | **Enable authenticator** shows a QR code and asks for a code; one-time backup codes are shown once, save them. **Disable** and new backup codes ask for the password and a code. |
| **Passkeys** | **Add passkey** (needs `https` or localhost and the Python package `cryptography`); **Remove**. |
| **Remembered devices** | Devices that skip the code for 30 days; **Forget**, **Forget all devices**. |
| **Log out** | Signs this device out. |

**Trash** keeps deleted sessions (chats on the chat page). **Restore** puts files back where they were (fails if the old path is taken). **Delete permanently…** (**Delete forever** on the chat page) asks twice.

### 9.7 Chat page: Chat and data

| Setting | What it does | Default |
|---|---|---|
| **Internet access** | Lets the model search and read web pages. | Off (`[web] web_access_enabled`) |
| **Project folder** | Folder the chat works in. | Your home folder (`[web] default_workdir`) |
| **Always-allowed shell commands** | The exact commands you approved with **Always allow this exact command**. | Empty |

## 10. Automatic behaviours

Some things run **without asking you**. The Claude page shows **Automatic behaviours are on** at load and whenever the list changes; **⋯ → Automatic behaviours…** reopens it, and **How to turn off** adds the switch-off line to each item. If a part of the state cannot be read, the notice says so and never treats it as off. An item shows only while it is on.

| Behaviour | What it does | Risk | How to switch it off |
|---|---|---|---|
| **Auto permission mode** (default **on**) | Console sessions run in Claude Code auto mode: most tool calls, including commands and file edits, run without asking. | A session changes files or runs commands without your click. | `[console] permission_default = "manual"` in `config.toml` (sessions that already have a choice keep it), or switch one session to **manual** in its **Permission mode** selector. |
| **Sessions switched to auto on the page** | With a manual default, the notice counts sessions you set to auto. | As above, for those sessions. | Switch them to **manual**. |
| **Auto-continue after a usage limit** (default **on**) | A stopped session gets the retry message once the limit resets: once per stop, at most 3 times per session per day; never for sessions on a paid API key. It never sends anything before the reset and does not extend or bypass any limit. | A session works again unseen and uses your plan's limit. | **Settings → Sessions → Continue after the usage limit**, or the **Auto-continue** button above the list. Config: `[bridge] limit_auto_continue = false`. |
| **Auto-approve of new sessions** (default **off**; the switch exists when `spawn_auto_allowed` is true) | Sessions may create sessions without your **Create**: at most 5 per hour, existing folders only. | Runaway creation; each new session also runs in auto mode. | **Settings → Sessions → New sessions requested by sessions**: choose **Manual**. `[bridge] spawn_auto_allowed = false` removes the switch. |
| **Sessions moving sessions between accounts** | A session can move another session or a group to another profile with `set_session_account`; affected processes restart. Paid API accounts are always refused. | Sessions change which account is used. | Remove the `interface` MCP server from the sessions' Claude settings, or keep one profile. |
| **Duplicate-login guard** | A sign-in that lands on another profile's e-mail is signed out again, so that each profile is the account its name says; otherwise two profiles would silently be one account and the page would show the wrong owner and usage. It never signs out the `default` profile, and only warns when the profile's earlier e-mail is unknown. | A login is undone without asking. | No switch. Use one profile, or sign each in with its own e-mail. |
| **Account inherited by created sessions** | A session created by another session (`create_session`, fork) starts on its parent's account profile without a question. Creating such a child on a paid API profile always needs your **Create**; after that it works on that profile without a second question. | A child session can spend API credits. | Ask for account "active" when creating a session, or keep one account profile. |
| **Login watch** | A banner and a push (once per login) when the active account's login has ended or any login ends within 3 days. | A notice only. | Turn off **Permission requests** in **Settings → Notifications** (this push uses that switch, so it silences approval pushes too); the banner has no switch. |
| **Waiting sessions after Move ALL** | After **Move ALL sessions to the active account**, running sessions close by themselves when their work ends. | A process closes while idle; the next message restarts it. | Nothing to switch off; the list empties itself. |
| **Automatic take-over to the console** (default **off**) | With `[console] auto = "1"`, sessions held by the desktop app move to the page's console after a quiet time (`auto_idle_seconds` in `[console]`, default 60); the app's process is stopped. | The app's process is stopped by itself. | `[console] auto = ""`. |
| **Data saver on automatic** (default **auto**) | Data saver turns on by itself on a slow link or when the browser asks to save data. | Slower refresh. | The **Data saver** switch in **Settings → Chat and data**, or `[web] data_saver = "off"`. |
| **Model list from the docs page** (default **off**) | With `[claude] models_from_docs = true` and no `[claude] models`, the model list is read from the public Anthropic documentation page: one outgoing request about every 24 hours, with no data from you. | One outgoing request. | `[claude] models_from_docs = false` in `config.toml`, or name the models yourself in `[claude] models`. |
| **Local speech recognition fallback** | With `[stt]` set, a failed cloud recognition is retried by the local program. | None beyond CPU use. | Leave the `[stt]` keys empty. |

Edits of `config.toml` need a restart; a switch on the page acts at once. For the cautious setup set `permission_default = "manual"`, `limit_auto_continue = false` and `spawn_auto_allowed = false` (see "Defaults" in the [README](../README.md#defaults)).

## 11. Tips

* **Decide about auto mode and auto-continue on day one.** Use **manual** for sessions you do not trust.
* **Keep the login on** once anything but your own PC can reach the site, and add a second factor.
* **List only narrow folders in `[fs] roots`.** Every logged-in user can read the files below them.
* **Prefer one long session to many restarts.** The first message after a restart re-reads the whole history and costs more. An idle process closes after `idle_close_minutes` in `[console]` (default 120).
* **Use Rewind** to edit an earlier message without losing the rest; pick **Conversation + files** only when you want the files back.
* **On a phone** use Data saver, **Load images on tap**, focus mode and approval notifications.

## 12. Troubleshooting

| Symptom | Cause and what to do |
|---|---|
| The Claude page says "Bridge not reachable (retrying…)". | The bridge is off (`enabled = false` in `[bridge]`), not running, or the computer is not Windows (always so on Linux and macOS). The page also tells you to run `python run.py start bridge`. Run `venv\Scripts\python run.py status`, then `venv\Scripts\python run.py start bridge` in the install folder, and read `data\bridge\logs\bridge.log`. |
| The page gives 403 from another computer or behind a proxy. | While the login is off, only direct requests from the same computer are served. Turn the login on (`auth_enabled = true` in `[web]`) before using a VPN or proxy. |
| With the login off, another address name gives 403. | DNS-rebinding check. Open `http://127.0.0.1:<port>` or `http://localhost:<port>`. |
| The microphone does nothing, or "The microphone works only on a secure page". | Use `https`, or `http://127.0.0.1` on the PC, and allow the microphone for the site. |
| "Recognition failed". | Press the circular arrow beside the microphone to send the saved recording again. Check the gateway and `[models] transcribe`. |
| No speaker buttons or player. | Read-aloud is off; see [Text to speech](../README.md#text-to-speech). "The voice service is not answering" means the voice service is down. |
| "Notifications need https (or localhost)." | Use `https` or `localhost`; if blocked, allow notifications in the browser's site settings. |
| A diagram shows "Diagram error" and its code. | A syntax error, or the text names a picture or other outside resource (not allowed). Fix or remove that part. |
| A file path or link in a message stays plain text. | `[fs] roots` must list the folder that contains it. |
| A message is refused because a terminal holds the session. | **⋯ → Take over when idle** or **Take over now…**. |
| A red line: "This process runs under account …, not the active one". | Press **Stop process** (it restarts with the next message) or **Move ALL sessions to the active account**. |
| The session stopped with an orange ring. | Usage limit, out of credits, ended login or past-due payment; hover the ring to see which. If it is a limit, wait for the reset; **Retry after limit** sends your message again after the reset. |
| A new session is refused with a memory message. | Free commit memory is below `min_free_commit_mb` in `[console]` (default 2048). Close something and retry. |
| After a sign-in the profile is signed out again. | Duplicate-login guard: the browser was signed in to another account. Press **Sign in again** in a private window. |
| The Checklist tab is empty. | There is no `STATUS*.md` in the session folder or its `.claude` folder; parent folders count only inside `[fs] roots`. |

## 13. Glossary

| Term | Meaning |
|---|---|
| **Account profile** | A separate Claude Code login with its own folder; all profiles share one history. |
| **API account** | A paid profile that bills API credits, used only by sessions you switch to it. |
| **Bridge** | The local Windows service behind the Claude page; it starts and watches the session processes. |
| **Console host** | A small process that owns one session's `claude` program, so restarting the bridge does not end it. |
| **MCP** | Model Context Protocol, a way to give a model extra tools; `interface` is the server for session tools. |
| **Relay** | A spare message route through a desktop-app session. Off by default. |
| **TOTP** | A six-digit code from an authenticator app, used as a second factor. |

## 14. Review by free models

**Why.** A second model catches mistakes the author model does not see. Free models cost nothing per call, so a Claude session can send its work to one for checking before it hands the work to you, and the paid tokens go to decisions. Free tiers have their own terms, rate limits and data rules; see [7](#7-the-free-model-chat-page). They may log prompts or use them for training: read each provider's data rules. With a plain-http gateway on another computer the prompt also travels unencrypted.

**What it needs.** The gateway runs (`venv\Scripts\python run.py status`) and `web/config.yaml` lists at least one model with its provider key in `.env`.

**How a session calls a model.** `scripts/ask_model.py` sends one prompt to the gateway and prints the answer. It uses only the Python standard library and finds the gateway address and key from the same sources and in the same order of precedence as `run.py` (environment, then `config.toml` and `.env` of the install folder). The key goes only to that address, in the `Authorization` header. The script never uses a proxy and does not follow redirects; for a plain `http://` address to another computer it prints a warning on stderr. Run it from the install folder; the examples use the Python of the install steps: `venv\Scripts\python` on Windows, `venv/bin/python` on Linux and macOS.

```
venv\Scripts\python scripts\ask_model.py --list
venv\Scripts\python scripts\ask_model.py --model <model id> --file prompt.txt
venv\Scripts\python scripts\ask_model.py --model <model id> < prompt.txt
```

The second form works in PowerShell. The third (the prompt on standard input) works in bash and cmd, not in PowerShell.

The prompt comes from the file or from standard input, never from the command line, and must be UTF-8 (otherwise the script stops with exit code 2). Other options: `--system <text>`, `--timeout <seconds>` (default 120, per network operation, not for the whole call) and `--max-chars <n>` (refuses a longer prompt, default 400000). Exit codes: 0 ok, 2 wrong usage, prompt not UTF-8, or no key or address, 3 gateway not reachable or timed out, 4 the gateway answered with an error, with something that is not an answer, or the model returned no text. The key is never printed.

**A rule for your own `CLAUDE.md`.** Copy it and change the wording to taste, but keep the confidentiality line: the text goes to a cloud service.

```
## Review before delivery
- Before you deliver code, a script I will run, or a document, send it to at least one free model (better two different ones):
  venv\Scripts\python scripts\ask_model.py --model <model id> --file prompt.txt
- Start the prompt with a short briefing: goal, constraints, what is already verified, the exact question, the output format.
- Never send keys, passwords, personal data, internal addresses or host names, and nothing you are not allowed to share (an employer's or a client's code or documents).
- A model's answer is a draft. Verify each remark (run it, test it, read it) before you act on it.
- End the delivery with one line: `Review: <models>; remarks N, valid M, fixed K`.
- If every model failed, say so and name each error. Do not skip the review silently.
```

**An example prompt** (save it as `prompt.txt`, then paste the file to check below it):

```
Goal: review the script below before I run it. It renames photos by their date.
Constraints: Python 3.10, standard library only, must never overwrite a file.
Already checked: it runs on a folder of 3 test files.
Question: list real bugs and risks (data loss, wrong paths, crashes). Ignore style.
Format: a numbered list, one line per remark, each with the line it concerns.
First, quote the first line of this message back, so I know you received the text.
```

**Notes.**

* Use `--file` with a UTF-8 file, or standard input in bash and cmd. Long text breaks command-line limits. In Windows PowerShell 5.1 do not pipe the text (`Get-Content ... | python`): the pipe may change the encoding and Cyrillic arrives as question marks. Save the file as UTF-8 and use `--file`.
* Asking the model to quote the first line back proves it received the text. A model that got a garbled prompt does not complain, it invents.
* Small models invent problems. Count the valid remarks, not all of them, and check each one yourself.
* This is a habit. The program does not enforce it: nothing stops a session that ignores the rule. The **Reviewer** agent on the chat page ([7](#7-the-free-model-chat-page)) is the manual way for a person: paste the text and read the answer.

## 15. Not available in this version

PilothouseAI is a port of a larger private tool. About ten features of the original are not ported yet:

* cloud text-to-speech (only the local Silero server is supported);
* HTML reports shown rendered, with a "Run scripts" click (HTML is shown as plain text here);
* an "Open in VLC" button for media files;
* allowing a folder for the file viewer from the page (folders come only from `[fs] roots`);
* a terminal launcher that lists the sessions of all folders;
* browser-driven end-to-end tests (the published tests are unit tests and server tests);
* focus (full-screen) mode on the chat page;
* console hosts that start with a lowered token when the bridge runs with administrator rights;
* the `interface` tools to archive and unarchive sessions and to run an interactive command;
* a second local speech engine (faster-whisper) next to TinyASR.

A desktop runner (starting programs on the desktop at a session's request) will not be ported. Sessions under a separate restricted Windows user exist nowhere yet. The chat tool `game_control` works only with your own MCP server set in `[mcp] game_cmd`; none is shipped.
