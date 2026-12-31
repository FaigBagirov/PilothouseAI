# A self-hosted web interface for free LLMs and for every local Claude Code session, from your phone or PC

_English version of the article written for Habr (the Russian original is `docs/habr-article.md` in the repository). Author: FaigBagirov. Repository:
`https://github.com/FaigBagirov/PilothouseAI`._

**In short.** **PilothouseAI** is one FastAPI site that runs on your own computer and does two things: it gives you a chat with free
models through a single LiteLLM gateway, and it shows *all* local Claude Code sessions. You can read them, write to them, press "Allow"
on permission requests, create new sessions and even let sessions message each other. There is no cloud part of its own (notifications
go through the browsers' standard push services). Below: why it exists, how it is built, and which engineering problems turned out to
be interesting: console hosts that keep running when the bridge restarts, Web Push with nothing but the `cryptography` package, detecting
session "forks" by message uuid, text-to-speech with Russian text normalisation, a read cache in SQLite and data saving. Plus an honest
list of limitations.

**Not affiliated.** PilothouseAI is an independent project: it is not affiliated with Anthropic and not approved by it; Claude and Claude Code are
trademarks of Anthropic. The interface runs the unmodified Claude Code, and the sign-in is done by Claude Code itself in Anthropic's own flow; the interface
does not copy login tokens and passes them nowhere. Use each account within the terms of its provider.

![Claude sessions page on a PC](img/claude-page-desktop.png)

_The `/claude/live` page on a PC (test install, synthetic sessions)._

## Why it exists

Two tasks that merged into one over time.

**The first is free models.** There are many free and very cheap models: Groq, OpenRouter (`:free` variants), Gemini Flash, NVIDIA NIM.
Each provider has its own key, its own model list and its own limits. What is needed is one window where the model is picked from the
provider's live list. The standard answer is [LiteLLM](https://github.com/BerriAI/litellm) as a proxy with one OpenAI-compatible URL.
The project's own part is a thin layer: the server asks each provider (Groq, OpenRouter, Gemini, NVIDIA NIM, DeepSeek) for its live model list with your key and sends the chosen `provider/model` pair to
the gateway. The gateway calls only the models listed in `web/config.yaml` (four free ones by default), so every other model you pick needs an entry there. In the chat there are no fallback chains: exactly the model the person picked is called.

**The second is Claude Code.** The project grew out of a concrete use case: one person running many Claude Code sessions in parallel on
one computer (per project; some in the desktop app, some in a terminal; a personal subscription and a separate paid API key). It is hard to keep track of which one is waiting
for an answer, which one has finished, and which one stopped on a permission request while nobody is at the computer. The goal: open a
page on the phone, see every session, press "Allow" and get back to whatever you were doing.

The result is two sections of one site: `/` is the chat with free models and `/claude/live` is the Claude sessions. A principle followed
from the start is **parity**: whatever is convenient on one page (folding long command output, the read-aloud player, notifications, the
side panel, message times) should be on the other one too. The port is not complete: for example the full-screen mode exists only on the Claude page (see the limitations).

## What makes the interface convenient

What sets the Claude sessions page (`/claude/live`) apart in everyday work. Some of it is also on the free-model chat page.

**From the phone**

* **All sessions on one page**: from the desktop app and from the terminal, across all account profiles. You can read a session, write
  to it, or create a new one.
* **Allow / Deny buttons** on permission requests. A new request comes with a sound, a pop-up notice and (on the phone) a vibration, and with a push
  notification when the page is closed; the sound can be switched off in the notification settings.
* **Phone layout**: the top bar fits in one row, the rest is in a "..." menu; a full-screen (focus) mode with a single top menu (the button is on every device; on a phone the menu opens with a
  two-finger swipe down); the side panels open with a swipe from the screen edge.
* **Voice input**: a model behind the LiteLLM gateway transcribes the recording (by default the free tier of Groq Whisper); language, microphone and (when a local engine is set up) the speech engine are chosen with a long press on the button.
* **Pop-up notices** are see-through and can be swiped away; identical ones are merged.

**Control and safety**

* **"Who wrote this" labels**: "You (from this page)", "You (typed in the terminal / app)", "Subagent report", a mailbox message or a
  message from another session.
* **The whole work of a subagent**: the side panel shows a short summary and a full read-only view of what a subagent did.
* **Rollback of this session's own edits only**: you can go back to an earlier message and restore the files that *this* session changed;
  changes made by anyone else are only listed. Every restore keeps a backup and can be undone.
* **"Automatic behaviours are on" notice**: when the page opens, it lists everything that currently runs by itself: the default `auto`
  permission mode, auto-continue after the usage limit, auto-approval of new sessions (if it was switched on), single sessions switched
  to `auto`; for each item it says how to switch it off. It shows again
  whenever that list changes and is always available in the "..." menu.
* **Accounts and limits**: one common account switch for all sessions (with a confirmation) or a separate account for a single session;
  the menu has one Limits line, and Settings -> Accounts and limits shows how much of the 5-hour and weekly limit each account has used and when it resets (read from the console-mode messages).
* **Auto-continue after the usage limit**: a session stopped by the limit gets a short message by itself (set in the config, `continue`
  by default) once the limit resets (once per stop, at most 3 times in 24 hours; never for sessions on a paid API key). On by default;
  it is switched off in Settings -> Sessions or in `config.toml`. It never sends anything before the reset and does not extend or bypass any limit.
  There is also a "Retry after limit" button for all stopped sessions at once.
* **Sessions write to each other**: a message goes to an existing session, or to its mailbox (a queue the session reads on its next turn) if it is
  open in the desktop app. A request
  from a session to create a new session arrives as a Create / Decline card (details in the section on the `interface` MCP server).
* **Open a session in a terminal** on the PC (`claude --resume`) and change its working folder.

**Reading and navigation**

* **Session groups** with drag and drop of groups and sessions; the order is kept, and a collapsed group still shows the "waiting for
  permission", "hit the limit" and "working" marks.
* **Side panel** with the tabs Images / Files / Links / Subagents / Terminal: the conversation's pictures, files and links, the subagents,
  and the list of commands the session ran.
* **File viewer** for links in messages (only inside the folders allowed in the settings) and a separate view for `.md` files:
  formatted, source or raw, with line numbers.
* **Checklist tab**: the session's todo list and its `STATUS*.md` plan file with seven coloured states (done, waiting for deploy, in progress, postponed, not started,
  blocked, needs the owner), item numbers and search.
* **Search** over titles and texts with options; a hit opens the session with a "k / N" bar and up / down buttons across the matches.
* **A "/" command menu** in the input field and **quoting selected text** in a reply.
* **A time on every message**; text written in the middle of a turn is shown as a separate message, and the "Working" block is folded.
* **Read-aloud**: a sentence-by-sentence player (back / pause / forward), playback speed 0.5-2x and, separately, voice speed 0.8-1.5;
  the player can be dragged to a convenient spot.

**Saving data and tokens**

* **Data saver**: the page only receives new messages, a repeated poll with no changes gets an empty 304 answer, polls are rarer in a
  hidden tab, and on the phone images load on tap. Measurements with their conditions are in the "Saving traffic" section.
* **A message instead of a new subagent**: instead of starting a subagent with its own context, a session writes to an existing one;
  the reply shows an estimate of the recipient's context in tokens (from the `usage` field of the last model answer in the session
  history).

## Architecture

```mermaid
flowchart LR
  P["Phone / PC"] -->|"HTTPS"| W["web/server.py<br/>FastAPI, password + 2FA"]
  W -->|"OpenAI API"| L["LiteLLM"] --> M["Providers"]
  W -->|"X-Bridge-Token"| B["bridge_service.py<br/>127.0.0.1 only"]
  B --> H1["console_host.py<br/>owns claude #1"]
  B --> H2["console_host.py<br/>owns claude #N"]
  H1 -.->|"MCP interface"| B
  W -->|"Web Push"| P
```

Three layers:

1. **Web server** (`server.py`): FastAPI, password, 2FA, chat, agents, push, file viewer. The pages are plain HTML files with small JS
   modules and no build step: open the file, edit it, reload the tab.
2. **Bridge** (`bridge_service.py`): a separate process on the Python standard library. It listens only on `127.0.0.1` and runs only on
   Windows (the web server and the free-model chat also run on Linux / macOS). It reads the session records and their `.jsonl` history,
   starts Claude in console mode and serves all of that to the web server over HTTP with a token.
3. **Console hosts** (`console_host.py`): small processes, each owning exactly one `claude` process.

Why keep the bridge apart from the web server? The bridge is where the privileges live: it starts processes and passes the person's decision to the
process. By default it listens only on 127.0.0.1 and must never be exposed: it runs commands as the user. The bridge has two clients: the web server and the `interface`
MCP server inside the sessions (MCP, the Model Context Protocol, is a way to plug external tools into a model). Every request (except
`/health`) carries a random token from a file readable only by the current user. The web server keeps keep-alive connections to the
bridge, and a request that broke *after* it was sent is **not resent automatically**: the page honestly says "may have been delivered,
not sent again". Better that than the same message in a session twice.

More detail, with a diagram of one message's path through an approval: [architecture.md](architecture.md) in the repository.

## Console mode: stream-json and permission approvals over the web

Claude Code can work without an interactive terminal: started with `--input-format stream-json --output-format stream-json`, it takes
JSON lines with user messages on stdin and emits a stream of events: text, thinking blocks, tool calls and their results. The bridge
starts a session exactly like that and builds a live page from the stream.

The interesting part is permission requests. When a tool needs permission, the process sends a control request of the form
`control_request / can_use_tool` and **waits for the answer**. The bridge turns it into a card with Allow / Deny buttons on the page and
answers the process:

```json
{"behavior": "allow", "updatedInput": {"...": "what was approved"}}
// or
{"behavior": "deny", "message": "Denied by the user in the bridge page"}
```

Two decisions turned out to matter here:

* **The card has no timeout.** A permission request waits as long as it takes: the person may be on the subway. Any timeout turns
  "wait, let me look" into "the agent decided for me". Pressing Stop or "hand the session back to the desktop app" declines every
  pending request.
* **Permission mode per session: `auto` or `manual`.** The default is `auto`, Claude Code's own auto mode: most tool calls run without
  asking, and the CLI itself decides. In `manual`, every tool call waits for a button. The mode is switched on the fly with a command
  to the process, without a restart; the default is set in `config.toml` (`[console] permission_default`).

So that a card is not missed, it has a signal: a sound, a pop-up notice and a vibration on the phone (and a switch to turn the sound off).

A side effect of this design is **background tasks**. The stream contains records about started shells and subagents and about their
completion (`<task-notification>`), so the page has a background-task panel, and the session list shows "the session finished its turn,
but something is still running".

![Session list on a phone](img/session-list-phone.png)

_The session list on a phone (test install, synthetic sessions)._

## Console hosts: sessions survive a bridge restart

If `claude` runs as a child process of the bridge, every bridge restart (for example after a code update) kills every working session,
sometimes in the middle of a build.

The fix is to move process ownership into a separate "host":

* The bridge starts the host **outside the bridge's job object**: the `CREATE_BREAKAWAY_FROM_JOB` flag (and, if the environment forbids
  it, a fallback through WMI). So the bridge dying, restarting or being killed touches neither the host, nor `claude`, nor the commands
  it started (builds, background shells).
* The host puts `claude` into **its own job object** with `KILL_ON_JOB_CLOSE`: claude and all its descendants end exactly when the host
  ends, and not before.
* The host keeps reading claude's stdout/stderr, numbers every line (`n`) and appends it to an **event log** `*.events.jsonl` (rotated
  by size: the current and one previous segment are kept). Lines the bridge wrote to stdin are logged too.
* The host listens on a port on `127.0.0.1` with its own random token. A new bridge finds the hosts through a registry (host pid, claude
  pid, port), connects with an `attach` command carrying `from: n` and **replays the log**, restoring its state: which turn is running,
  which permission requests are pending, what is in the stream.

A log record looks like `{"n": 120, "t": ..., "s": "o", "l": "..."}`, where `s` is the source (`o` is claude's stdout, `e` stderr, `i` a
line written to stdin, `x` the process ended). If the disk is full, a log write error does not bring the host down: it keeps serving a
ring buffer from memory, and its status reports `log_ok=false`. The less a host can do, the fewer reasons it has to crash, which is why
it is written on the standard library.

For the case where the bridge itself dies there is an optional watchdog, a separate small script. Once a minute it checks `/health`, and
only after three failures in a row does it restart **the bridge alone**. It leaves the hosts alone: before ending a hung bridge it reads
the process's command line, and it never ends a host or a `claude` from the registry.

## Fast bridge restart: a read cache in SQLite

To build the session list and find forks, the bridge reads every session's history. Reading everything again after a restart is
expensive, so the bridge keeps what it derived from the files in one SQLite file: session and message ids, times, byte offsets with SHA-1
hashes of the neighbouring bytes, and short list fields (title up to 80 characters, working folder, model, first prompt up to 400
characters). **Message texts do not go into the cache.** After a restart only the bytes appended since last time are read. A file that
changed in any way other than growing at the end (a different size, time, file id, or different bytes before the stored offset) is
re-read in full. A damaged database is deleted and rebuilt; after three failed rebuilds the cache is switched off until the next start
and the bridge reads the files directly. Deleting the cache file is always safe.

Measurement: the full session list after a restart went from **7.1 s to 4.2 s** (median of three runs; a synthetic profile of 200
sessions with 429 MB of history; a 4-core desktop PC of 2014, bridge limited to 2 cores, Python 3.12.2; the files were already in the OS file cache,
so this is not a cold-disk time).

Besides the cache, simpler things do their part: caches keyed on a file's `(mtime, size)`, incremental reading of growing `.jsonl`
files, *stale-while-revalidate* for heavy OS queries (the process list via PowerShell/WMI is refreshed in the background and the page
gets the last known value), a bounded number of worker threads, and an accept loop that restarts after an error.

## The `interface` MCP server: sessions write to each other

With many sessions, they need to talk: one asks another to check a result, a third needs to know what the second one did. For that the
bridge ships a small stdio MCP server, `interface` (also on the standard library), with nine tools:

* `list_sessions`, `read_session`: find a session and read its latest messages;
* `send_message`: write to another session. The `wake` parameter (`auto` | `now` | `later`) decides whether to wake the recipient. A
  message to a session open in the desktop app goes into its **mailbox**, and the session sees it on its next turn. The reply includes
  an estimate of the recipient's context in tokens: waking a large session costs money;
* `my_context`: an estimate of the session's own context;
* `set_group`, `rename_session`: keeping things in order;
* `set_session_model`, `set_session_account`: change the model of a session, or move a session or a group to another account profile (a paid API account is always refused);
* `create_session`: a request to create a session. This tool **does nothing by itself**: a Create / Decline card appears on the page,
  and the session is created only after the button is pressed. One request gives at most one session, even after a double click or a
  slow start: the bridge waits up to 90 seconds for a late start. The page has a switch for auto-approving such requests; in a new
  install it is set to Manual. With Auto-approve on, the bridge approves at most 5 sessions per rolling hour, and the rest wait for a person.

Instead of starting a new subagent with its own context every time, a session sends a short message to one that already exists. The
bridge guards against loops: a message carries the sender's id, and the sending rate per session is limited (at most 20 messages per 10
minutes), so an endless "ping-pong" between two agents runs into the limit.

The caller's id is found automatically: Claude Code passes every stdio MCP server an environment variable with the session id, and the
bridge maps it to the local id. For desktop-app sessions the MCP server is registered in the user profile with one command.

On the page every message is labelled: "You (from this page)", "You (typed in the terminal / app)", "Subagent report", a mailbox message
or a message from another session, so the feed shows at a glance who wrote what.

## Forks and copies of sessions: detection by uuid

When a session is resumed in a terminal (`claude --resume`, `claude -c`) or Claude Code compacts the context, a **new file** appears in
the history folder whose beginning is a copy of the old one, with the same message `uuid`s. In the interface this looks like duplicates:
two identical sessions with the same title, and it is easy to continue working in the wrong one.

What is needed is an algorithm that finds such pairs cheaply, without parsing gigabytes of JSON:

1. **Candidates**: only sessions of the same project folder whose time intervals can overlap. Other files are not read at all.
2. **Head test**: the first N message uuids of file B are searched for as raw bytes in file A (via `mmap`, no JSON parsing).
3. Only confirmed pairs are parsed (incrementally, only appended bytes) and classified: `tail` is what the parent has after the fork
   point that the child does not; `own` is what the child has after the shared head:

   * `tail <= tolerance` and `own >= 1` -> **older**: the old one is hidden, the new one continues;
   * `own <= tolerance` -> **copy**: the child is a pure copy and is hidden;
   * otherwise -> **fork**: both went on; nothing is hidden, the child gets a "fork of ..." badge and the parent a list of forks.

A separate **restart** rule: a tiny session whose first prompt matches the start of the prompt of a session started within 30 minutes
after it ended is the previous failed attempt.

The main lesson of this module is that **automatic hiding is dangerous**: a session that is a "copy" by the rules may be the very one
the person is working in. So the hiding rule has a *veto*: a session with its own title or group, a live process, a pending approval,
unread messages or activity within the last day is never hidden (the answer keeps a `superseded_vetoed` field with the reason).

## Rewind to a message: only your own files

You can edit an old message and continue from it, optionally restoring the files that **this session** changed after that point
(Claude Code's file checkpoints). Files changed by anyone else are only listed and never touched; every restore keeps a backup and can
be undone. An edit the user *declined* does not count as the session's own: otherwise a rewind could overwrite someone else's later
change to the same file.

## Web Push with nothing but `cryptography`

Phone notifications are needed: "a session is waiting for permission", "turn finished". Ready-made Web Push libraries pull in many
dependencies, but the protocol is not that scary once taken apart:

* **RFC 8291**: payload encryption (`aes128gcm`): ECDH on the P-256 curve between the server's (one-time) key and the browser's
  subscription key `p256dh`, then HKDF-SHA256 with the `auth` secret, then AES-GCM.
* **RFC 8292 (VAPID)**: a JWT signed with ES256 by the application key; the public key is given to the browser on subscription.
* **RFC 8030**: the actual `POST` to the subscription endpoint with the headers `Content-Encoding: aes128gcm`, `TTL`,
  `Authorization: vapid ...`.

All of this is `ec`, `HKDF`, `AESGCM` and `decode_dss_signature` (an ES256 signature as `r || s` from DER) from the `cryptography`
package. Around it: the VAPID key pair is created once and kept in a file, the subscriptions in another; the `emit()` entry point
drops repeated events by key and sends only to subscriptions whose settings allow that event type.

Two security decisions:

* **SSRF protection.** The subscription endpoint comes from the client, so the server will `POST` to it. The allowed hosts are limited to
  the browsers' push services (Google, Mozilla, Apple, Microsoft); anything else is rejected.
* **What shows on the lock screen.** Previews are shortened, and every push carries the session's `tag`, so the phone keeps one
  notification per session rather than a long list.

Browsers only offer Web Push over HTTPS, so on the phone the site is opened through a reverse proxy with a certificate or through a VPN
with an HTTPS name. The notifications page explains this itself when opened over plain http.

## Saving traffic

An open Claude page polls the server, and on mobile data that is noticeable. What was done:

* **ETag / 304**: the session list and the session feed carry an ETag; if nothing changed, the server answers with an empty 304. The
  validator is tied to the session, to the login token and to the server process, so it never matches another session or another login.
* **Feed delta**: the page asks only for what changed since its version. If something it already has has disappeared (a rewind, a
  fork), the server sends the whole feed.
* **Fewer polls** in "Data saver" mode, for an idle session and in a hidden tab; **images on tap** on the phone; **gzip** for answers of
  1 KB and more.

Measurement (the real web server with login on, 76 synthetic sessions, a scripted client repeating the page's requests over one virtual
hour, loopback; before and after these changes): working session **93.4 -> 6.8 MB/h** (1.8 MB/h with Data saver), idle session 99.2 ->
4.1 MB/h, hidden tab 7.4 -> 0.89 MB/h.

## Read-aloud: Russian normalisation, cache, chunks

Reading aloud uses a separate service that takes `POST` with `{"input", "voice", "speed"}` and returns mp3; the repository includes a server based on Silero
(CPU or CUDA), which the installer sets up on request. The speech client has limits: it sends no API key header, it reads only text with Russian (Cyrillic) letters,
the voice must be one of five names (Aidar, Eugene, Baya, Kseniya, Xenia), and one request takes at most 12 000 characters. The main work is not in the synthesiser but in preparing the text: a synthesiser
reads things like "v2.14.0" or a Russian abbreviation for "12 billion" any old way.

The normaliser (`tts_ru_normalize.py`) turns the text into something that can be read aloud:

* numbers and dates as words (`-3` -> "minus three", in Russian);
* versions, times, URLs and paths (code in triple backticks is not read at all);
* **Latin-script words**: a pronunciation dictionary for common technical terms (model names, `LiteLLM`, `FastAPI`) and rule-based
  transliteration for the rest, plus hand-set stress for important words.

Engineering details:

* The Silero service **drops the connection on input longer than about 2800 characters**, and the normaliser makes the text longer. So
  the text is cut into chunks of 600 characters (at most 20 chunks; a longer text is refused rather than silently cut), and the mp3
  parts are joined.
* **Cache**: keyed on sha256 of "voice + speed + normalised text", with a limit: files older than 7 days are deleted, then the oldest
  ones above 500 MB (at most once an hour).
* **Sentence player**: back / pause / forward, preloading, playback speed 0.5-2x in the browser (`preservesPitch`, no new synthesis) and,
  separately, voice speed 0.8-1.5 on the server; the player can be dragged.
* If read-aloud is not configured, the interface hides every read-aloud button (and the model is not offered the speech tool).

**Voice licence:** the Silero models are published under **CC BY-NC 4.0**, non-commercial use only. For commercial use, point the
interface at your own speech service with a suitable licence.

Voice input: the recording goes to a transcription model through the gateway (by default the free tiers of Groq Whisper, and on failure,
once, a Gemini fallback model; the fallback can be switched off so that the recording does not go to a second provider). Language and
microphone are chosen with a long press on the button; Settings -> Voice also lets you pick the engine (see below). If the optional local engine
TinyASR is set up (`[stt]`), it answers last when the whole cloud path failed, and first when the gateway does not answer. The cloud path writes nothing to
disk; TinyASR writes the recording to a private temporary folder (`[stt] local_tmp`) and deletes it after recognition.

## Login and protection

The interface is opened from a phone, so protection is taken seriously:

* **Password -> JWT** (12 hours, sliding renewal: an active page gets a fresh token in the `X-Refreshed-Token` header). Only a salted
  PBKDF2 hash of the password is stored. The signing secret comes from the environment; if it is not there, a random one is created on
  first start and saved to a file.
* **Login attempt limits**: 5 wrong passwords per 10 minutes per client, and an overall ceiling of 50 per 10 minutes for all clients
  together; **token revocation**.
* **TOTP** per RFC 6238, on the standard library; the QR code is drawn right on the page (`qr.js`, no external services); backup codes;
  remembered devices. **Passkeys (WebAuthn)**: signature checking via `cryptography`.
* **No login means loopback only.** With login off, the server, the launcher and the installer refuse to run on any address other than
  127.0.0.1 / ::1, and the server answers 403 to requests whose `Host` header is not a local address. That closes DNS rebinding (a
  foreign web page reaching a local port through the browser).
* **The file viewer** for links in messages is off until folders are listed in the settings (`[fs] roots`); the home folder and the
  application data folders are refused as roots; secret names (`.env`, keys, account files) are not served even inside an open folder;
  HTML and SVG are shown as text and never run.

A separate story is the tools of the free-model agents. They read and write files and run commands, so: an **allow-list of safe
commands**, and everything else gets a card with a one-time approval or "always allow this exact command"; secret-looking files and
strings are masked. Data from tools (pages, files, command output, subagent answers) is wrapped in `<untrusted>...</untrusted>`, tags
inside the data are neutralised, and if the text looks like instructions to the model, a warning goes first. The person's message and the
model's answer are neither filtered nor blocked: the real protection is the approval buttons, the closed folders and the login, not text
filters. The tools also include `analyze_image` and, once **Internet access** is switched on in the settings (it is off by default), `web_search` and `web_fetch`.
Uploads on the chat page have no size limit, which is one more reason to keep the login on.

## What was added since

* **One Settings window** ("..." menu -> Settings) with categories (Voice, Notifications, Chat and data, Sessions, Accounts and limits, Connectors and plugins, Security, Trash); the menu itself is short. The chat page has its own Settings window with five categories: Voice, Notifications, Chat and data, Security, Trash.
* **Attachments up to 1 GB** per file, sent in 8 MB parts with resume at a wrong offset and a free-disk reserve on the server.
* **Mermaid diagrams**: a ` ```mermaid ` block in an answer or a `.md` file is drawn with a library that ships with the repository and is served by your own server (no CDN); a diagram cannot load outside resources.
* **Choice of the speech-recognition engine**: the cloud model by default, or an optional small local engine (TinyASR). A measured comparison with its conditions is in [stt-engines.md](stt-engines.md).
* **Duplicate-login guard**: a sign-in that lands on the e-mail of another profile is undone at once (never for the `default` profile) and the page says why.
* **CSP and cross-site protection**: the chat pages send a Content-Security-Policy, and any request other than GET / HEAD / OPTIONS whose `Origin` is another site (or that the browser marks as cross-site) is refused with 403.
* **Two more `interface` tools**: `set_session_model` and `set_session_account` (nine tools in all).

## How it runs

Windows is the main platform: console hosts use job objects, and autostart goes through Task Scheduler. The free-model chat, login and
Web Push also work on Linux / macOS; the bridge does not start there. Everything is gathered in one `config.toml` and one launcher,
`run.py` (start / stop / status / supervise); `supervise` brings a crashed service back up every 30 seconds. The launcher stops **only
what it started itself** (pid files) and deliberately does not kill the bridge's process tree: otherwise it would kill the very console
hosts all this was built for. A subtle point: on Windows, the python from a `venv` is a small launcher that starts the real interpreter
as a *child* process; stopping by pid without knowing that leaves the service alive.

User guide (in English): [GUIDE.md](GUIDE.md).

**Install.** `install.cmd` (double-click) or `install.ps1` on Windows, `install.sh` on Linux/macOS. The installer checks for Python 3.10+
(if Python is not found it stops with a clear message; the path can be passed with the `-Python` parameter), creates an environment
inside the install folder, installs the dependencies, looks for Claude Code (if it is missing, it warns; the free-model chat works
without it), asks for provider keys (input is hidden, keys go only into `.env`) and a login password (a salted PBKDF2 hash goes into
`.env`, not the password), generates the bridge token and the LiteLLM gateway key, and writes `config.toml` with **login on**. A
scheduled task and shortcuts are created only if you answer "yes". Read-aloud is optional: the Silero server goes into a separate
environment (PyTorch for CPU or CUDA, depending on whether an NVIDIA graphics card is present). Running it again updates the code and
leaves the config, keys and data alone; there is a non-interactive mode, and `uninstall.ps1` / `uninstall.sh` removes what the installer
set up (and only that).

The install was tested in an empty folder on separate ports with a separate test Claude profile: install, login, a list of synthetic
sessions in the browser on a PC-sized and a phone-sized screen, uninstall. That test found a bug the unit tests did not catch: with a
profile folder set in the settings, the `claude` processes of the default account still used the real Windows user profile. The bug was
fixed before publication.

**Defaults** are meant for everyday work with many sessions, while access protection stays on:

* the installer turns the login on (the template `config.example.toml` of a manual install has it off, and without a login the server runs only on a loopback address);
* the file viewer serves nothing until folders are listed in `[fs] roots`;
* sessions run in `auto` mode (`[console] permission_default = "auto"`);
* auto-continue after the usage limit is on (`[bridge] limit_auto_continue = true`): once per stop, at most 3 times in 24 hours,
  never for sessions on a paid API key;
* the switch for auto-approving new sessions is available (`[bridge] spawn_auto_allowed = true`) but is set to Manual in a new
  install; when on, at most 5 sessions per hour;
* automatic reading of answers aloud is off.

Everything that runs by itself is listed by the page in the "Automatic behaviours are on" notice. The cautious setup is three lines in
`config.toml`: `permission_default = "manual"`, `limit_auto_continue = false`, `spawn_auto_allowed = false`.

## Honest limitations

* **This is not a sandbox.** A session that can run commands runs them as the user. In `auto` mode (the default) Claude Code itself
  decides about most tool calls, with no button; if that does not suit you, use `manual`.
* **Same Windows user.** A Claude session runs under the same Windows account as the bridge, so it can read the bridge token and use it
  to approve its own request for a new session (or trigger any other bridge action). The real fix, running sessions under a separate
  low-privilege user, is postponed.
* **The bridge is Windows-only.** macOS/Linux would need a "process owner" abstraction on top of `setsid`/cgroups.
* **Read-aloud is Russian only** (normaliser and voices): the client reads only text with Russian letters, accepts five voice names and sends no API key. The Silero voice is for non-commercial use only.
* **Free models are not private.** Free tiers have their own terms, rate limits and data rules; do not send private files or secrets to them.
* **Not ported yet.** PilothouseAI is a port of a larger private tool, and about ten features of the original are not ported: cloud text-to-speech;
  HTML reports shown rendered, with a "Run scripts" button; an "Open in VLC" button for media files; allowing a folder for the file viewer from
  the page; a terminal launcher that lists the sessions of all folders; browser-driven end-to-end UI tests; the full-screen mode of the chat page;
  console hosts started with a lowered token when the bridge runs with administrator rights; the `interface` tools to archive and unarchive sessions and to
  run an interactive command; a second local speech engine (faster-whisper).
* **Will not be ported:** starting programs on the desktop at a session's request (the desktop runner).
* **Planned, exists nowhere yet:** sessions under a separate restricted Windows user. Cloud read-aloud would also need a speech client that sends an API key and accepts other languages.
* Install details: if another program already runs on the default port, `run.py status` will show the service as "answers"; change the
  port. The pages have no favicon (one 404 error in the browser console, harmless).

## Lessons

**Do not hide what is in use.** Auto-hiding "duplicates" is fine right up to the first mistake. A veto based on signs of use matters more
than the classifier's accuracy.

**A long-lived local service needs a memory budget and a plan for when it is exceeded.** A leak in a neighbouring service can eat the
computer's memory, and then the bridge simply hangs; from the outside this looks like "the interface does not respond". So before
starting a new console process the bridge checks the free commit memory (commit charge: how much memory Windows can still give to
processes) and, if there is not enough, refuses with a clear message instead of hanging; an idle console process is closed on a timer
(a busy one never); there is a log of the reason for every closure and a `/health` watchdog.

**Do not write to the system drive.** Temporary folders, the trash, caches and test browser profiles grow unnoticed. The trash of deleted
sessions (the bridge's own folder, not the Windows Recycle Bin) lives next to the bridge data by default, and moving between volumes is
done as "copy -> check size and sha256 -> delete".

**Agents must not touch what is not theirs.** An agent given UI tests may "clean up after itself" and close windows it never opened.
Agent tasks need an explicit item: *do not end processes you did not start; do not touch other windows*; the launcher stops only the
processes from its own pid files.

**False errors are worse than real ones.** A "Bridge not reachable" message during a bridge restart that takes a couple of seconds looks
like a failure. Errors are told apart (connection refused / timeout / other), and background polling gets a retry and a calm status line
rather than a red toast.

**Test on real data, but not on real sessions.** Test instances run on separate ports with their own data folders and a separate test
Claude profile; otherwise any experiment with rewind or deletion hits real sessions.

## What next

* Sessions under a separate low-privilege Windows user (closes the bridge-token limitation).
* Porting the features listed above, first of all the HTML reports (with scripts only in an isolated frame) and a browser-driven end-to-end UI test.
* A bridge for macOS/Linux.

If you do not need the whole system, the parts can be taken one by one: Web Push on `cryptography` (one file), the Russian text
normaliser for TTS (one file), the uuid fork detector (standard library), the console host (one file, standard library).

_The code was written with the help of Claude Code. Repository: `https://github.com/FaigBagirov/PilothouseAI`. Code licence: PolyForm Noncommercial 1.0.0 (a ready-made non-commercial software licence: <https://polyformproject.org/licenses/noncommercial/1.0.0>); commercial use
is not permitted. Silero voice model: CC BY-NC 4.0. Copyright Faig Bagirov._
