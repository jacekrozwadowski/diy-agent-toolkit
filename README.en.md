# DIY Agent Toolkit

> Version 1.0. Runs on Windows, macOS and Linux with Python 3.11–3.14. **[Wersja polska](README.md)**

DIY Agent Toolkit is a Python toolkit for quickly building **your own LLM-agent-based tools** on your own computer. It is built on [LangChain](https://docs.langchain.com/), [LangGraph](https://www.langchain.com/langgraph) and [deepagents](https://pypi.org/project/deepagents/), and you work with it in the terminal, Claude Code style.

The command line interface and its messages are in Polish; this document explains them in English.

## Main features

- **Claude Code style CLI**: an interactive terminal chat (Textual) with streamed answers, visible agent steps, approval of risky operations with a diff preview, and `/help`, `/model`, `/resume` and other commands.
- **Your own tools**: a Python function with the `@tool` decorator in `.diy/tools/`, a skill (a folder with `SKILL.md`) or an external MCP server. `diy new` creates skeletons, and the builder agent can write a tool from a plain-language description.
- **Plugins**: `diy plugins add` installs Claude Code-layout plugins (skills, agents, MCP servers) with Python tools and flows, from a repository, an archive or a directory (`--link` for live work).
- **Your own agents**: an agent definition (prompt, model, tools, subagents, permissions) in a TOML file, no code needed.
- **Automations in flow files**: a YAML flow (or Python with `@flow`) combining fixed steps with agent steps, run without the TUI, also from cron or the Windows Task Scheduler, with a log of every run.
- **MCP server**: `diy mcp` exposes flows and tools as MCP tools for Claude Desktop, VS Code, Cursor and other clients.
- **Installs from a wheel**: a pure `py3-none-any` wheel; Python 3.11+ is all you need, no compiler, Node.js, Docker or other programs.
- **Models**: OpenAI and servers compatible with its API (LM Studio, vLLM, Ollama), so it works with the cloud and with local models, plus Anthropic (Claude) and Mistral AI.

## Quick start

```bash
pip install diy_agent_toolkit-1.3.0-py3-none-any.whl   # file from GitHub Releases
diy init                           # provider, model, API key, connection test
diy doctor                         # check the installation
cd my-project && diy               # chat with an agent in this folder
```

Your first tool, agent, flow and MCP server step by step: **[tutorial](docs/tutorial.md)** (about 20 minutes). The finished tutorial project is in [examples/kursy-walut](examples/kursy-walut/).

## How to use

### 1. Installation

Download `diy_agent_toolkit-1.3.0-py3-none-any.whl` from the repository's **Releases** page on GitHub and install it (preferably in a virtual environment):

```bash
pip install diy_agent_toolkit-1.3.0-py3-none-any.whl
# optional extras: MCP, Mistral AI provider, PDF reading, or everything at once:
pip install "diy_agent_toolkit-1.3.0-py3-none-any.whl[mcp,mistral,pdf]"
pip install "diy_agent_toolkit-1.3.0-py3-none-any.whl[all]"
```

An extra for an already installed toolkit: `pip install "diy-agent-toolkit[pdf]"` (pip only adds the missing packages from PyPI).

`pipx install <file.whl>` and `uv tool install <file.whl>` work too. Once published on PyPI, `pip install diy-agent-toolkit` will be enough.

Installing without internet (e.g. on an isolated network): on a computer with internet download all wheels for the target system and Python, move the folder and install from it:

```bash
pip download -d wheels --only-binary=:all: --platform win_amd64 --python-version 3.13 "diy_agent_toolkit-1.3.0-py3-none-any.whl[all]"
pip install --no-index --find-links wheels "diy_agent_toolkit-1.3.0-py3-none-any.whl[all]"
```

### 2. Configuration

```bash
diy init
```

The wizard asks for the provider (OpenAI, Anthropic, Mistral AI, Ollama, LM Studio or another OpenAI-compatible server), the model and the API key, and finally tests the connection. Without questions:

```bash
diy init -y --provider openai --api-key sk-...        # the key goes to ~/.diy/.env
diy init -y --provider anthropic --api-key sk-ant-... # Claude, claude-sonnet-5-5 by default
diy init -y --provider mistral --api-key ...          # needs the [mistral] extra
diy init -y --provider ollama --model qwen3           # Ollama at http://localhost:11434/v1
diy init -y --provider lmstudio --model model-name    # LM Studio at http://localhost:1234/v1
diy init -y --provider compatible --profile vllm --base-url http://server:8000/v1 --model m
```

Profiles live in `~/.diy/config.toml` (change the folder with the `DIY_HOME` variable), and a project can override them in `<project>/.diy/config.toml`:

```toml
default_profile = "openai"

[profiles.openai]
provider = "openai"
model = "gpt-6.2-sol"
api_key_env = "OPENAI_API_KEY"

[profiles.claude]
provider = "anthropic"
model = "claude-sonnet-5-5"
api_key_env = "ANTHROPIC_API_KEY"

[profiles.mistral]
provider = "mistral"                 # pip install "diy-agent-toolkit[mistral]"
model = "mistral-medium-latest"
api_key_env = "MISTRAL_API_KEY"

[profiles.ollama]
provider = "openai-compatible"
base_url = "http://localhost:11434/v1"
model = "qwen3"
# optional: temperature, timeout (s), max_retries,
# pdf = "auto" | "model" | "text"   (how the model reads PDFs, see below)
# stream_usage = false              (server without stream_options, see local model)
# verify_ssl = false                (no HTTPS certificate verification, see network and proxy)
```

Providers (`provider`): `openai`, `openai-compatible` (requires `base_url`), `anthropic` and `mistral`. For Anthropic and Mistral `base_url` is optional (e.g. a company gateway in front of the API). When a profile has no `api_key_env`, the key is read from `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` or `MISTRAL_API_KEY`. Proxy settings from `[network]` and the `verify_ssl` field apply to all providers. During a chat, `/model claude` switches to another profile, also of another provider.

Keys are never stored in `config.toml`. A profile only names the variable (`api_key_env`); its value comes from an environment variable or from a `.env` file in the project folder or in `~/.diy/` (variables set in the system take precedence):

```bash
# .env in the project folder
OPENAI_API_KEY=sk-...
```

The `openai`, `anthropic`, `mistral`, `ollama` and `lmstudio` profiles are built in, so they work even without a configuration file.

#### Keys in the system keyring (`[keyring]` extra)

Instead of a `.env` file, API keys and the proxy user name and password can live in the system keyring: Windows Credential Manager, macOS Keychain or Secret Service on Linux (GNOME Keyring, KWallet). Install the extra `pip install "diy-agent-toolkit[keyring]"` (pure Python, nothing to compile). `diy init` then asks where to store the key (`--store keyring|env` skips the question; with `--yes` and no `--store` it stays in `.env`, as in 1.0).

Lookup order: environment variable, `.env` in the project folder, `~/.diy/.env`, keyring. Keys are entries of the `diy-agent-toolkit` service, and `~/.diy/keyring.json` only keeps their names (no values). Managing keys:

```bash
diy keys                                      # list: where each key comes from and who uses it (no values)
diy keys set OPENAI_API_KEY                   # store (typed without echo); --store env for the file
diy keys move ANTHROPIC_API_KEY --to keyring  # from ~/.diy/.env to the keyring (and --to env back)
diy keys delete MISTRAL_API_KEY               # remove from the keyring and from ~/.diy/.env
```

Cron and Task Scheduler jobs often cannot reach the keyring (e.g. a Windows task set to "run whether the user is logged on or not", Linux without a D-Bus session). Keep keys for such jobs in `~/.diy/.env` (`diy keys move NAME --to env`); the missing-key message and `diy doctor` tell you when a key is in the keyring but could not be read. `DIY_KEYRING=0` turns keyring lookup off.

#### Interface language

The interface (help, messages, chat, `diy doctor`, `diy new` templates) is in English or Polish. By default the toolkit follows the system language: a Polish system gives the Polish interface, any other the English one. To change it permanently, add to `~/.diy/config.toml`:

```toml
[ui]
lang = "en"   # or "pl", "auto" (system language)
```

or set `DIY_LANG` for a single run (it takes precedence), e.g. `DIY_LANG=en diy doctor`, in PowerShell `$env:DIY_LANG="en"`. The agent answers in the language you write the task in.

#### Checking the installation: `diy doctor`

When something does not work, start with `diy doctor`. It checks the Python version, dependencies and extras (`[mcp]`, `[mistral]`, `[pdf]`, `[keyring]`), configuration files, the keyring, the profile's API key (showing only its start and end and where it comes from: a variable, a `.env` file or the keyring), proxy and certificates, the `~/.diy` folder and the project's own tools, and finally sends a short test request to the model. For every problem it says what to do.

```bash
diy doctor                 # default profile, with a connection test
diy doctor -p claude       # a chosen profile (may be repeated)
diy doctor --all           # all profiles from the configuration
diy doctor --offline       # no network: no model test, no MCP servers
diy doctor --json          # output for scripts; exit code 1 when there are errors
```

#### Cost and token usage: `/cost` and `diy cost`

Every model call (chat, `diy run`, flows, the MCP server, subagents, `diy new --description`) stores input, output and cache tokens in `~/.diy/threads.sqlite`, separately for each profile and model. You set the prices yourself in `config.toml` (USD per 1M tokens; the toolkit has no built-in price table because prices change). The quoted name must match the profile's `model` field exactly (`/model` shows it). `cache_read` and `cache_write` are optional; without them cache tokens are charged at the `input` price:

```toml
[prices."gpt-4.1"]
input = 2.0
output = 8.0
cache_read = 0.5

[prices."claude-sonnet-4-5"]
input = 3.0
output = 15.0
cache_read = 0.3
cache_write = 3.75
```

```bash
diy cost                   # since the last reset, every profile and model
diy cost --all             # the whole history
diy cost -p openai --json  # one profile, output for scripts
diy cost reset             # start from zero (all profiles); history is kept
diy cost reset -p openai   # one profile only
```

In the chat `/cost` shows the same plus the usage of the current conversation, `/cost reset [profile]` resets the counters and `/cost all` shows the whole history. When the server does not report usage (some local servers), the result is "no data" rather than zero.

### Working behind a corporate proxy

`diy init` asks whether you connect through a proxy, or takes options:

```bash
diy init --proxy http://proxy.company.com:8080 --no-proxy ".company.com,intranet" \
         --proxy-user john --system-certs
```

The settings go to the `[network]` section of `~/.diy/config.toml`:

```toml
[network]
proxy = "http://proxy.company.com:8080"
no_proxy = ".company.com,intranet"  # localhost and 127.0.0.1 never use the proxy
system_certs = true                 # company CA from the system store (Windows, macOS, Linux)
# ca_bundle = "C:/certs/company.pem" # or a PEM file with the CA certificate
```

##### A server with a self-signed certificate (`verify_ssl = false`)

When a company model server (e.g. LiteLLM) has a self-signed certificate or one issued by a CA the system does not know, first try `system_certs = true` or `ca_bundle` with a PEM file of that certificate (or the company CA). If that does not work, turn certificate verification off only in the profile of that server:

```toml
[profiles.litellm]
provider = "openai-compatible"
base_url = "https://litellm.company.com/v1"
model = "gpt-4o"
api_key_env = "LITELLM_API_KEY"
verify_ssl = false                  # DANGEROUS: the server certificate is not checked
```

It works with every provider (`openai`, `openai-compatible`, `anthropic`, `mistral`) and together with the proxy from the `[network]` section. Other profiles still verify certificates, and so do tools (`http_client()`), MCP servers and flows. Without verification anyone on the way to the server (on the network or the proxy) can intercept the API key and the conversation, so `diy` warns at startup (`diy run`, flows and the MCP server on stderr, the chat on its start screen and after `/model`) and `diy doctor` shows a warning for the profile. `verify_ssl = false` may only be set in `~/.diy/config.toml`; a project file (`.diy/config.toml`) can only turn verification back on.

The proxy user name and password are only kept in `~/.diy/.env` or in the keyring (`DIY_PROXY_USER`, `DIY_PROXY_PASSWORD`; see the [`[keyring]` extra](#keys-in-the-system-keyring-keyring-extra)), never in `config.toml`, and never appear in messages. Without a `[network]` section the standard `HTTPS_PROXY`, `HTTP_PROXY` and `NO_PROXY` variables work (also from a `.env` file). Basic authentication is supported; proxies requiring NTLM or Kerberos without a password are not.

#### A local model in Docker (Ollama on CPU)

A local model does not need a graphics card: a small model (1.5–3 billion parameters) runs on an ordinary CPU, slower than the cloud but good enough for trying things out and for simple tasks. Data never leaves the computer and no API key is needed. The simplest way is Ollama from its official Docker image:

```bash
docker run -d --name ollama -p 11434:11434 -v ollama:/root/.ollama \
       -e OLLAMA_CONTEXT_LENGTH=16384 ollama/ollama
docker exec ollama ollama pull qwen2.5:1.5b     # about 1 GB, once
```

`OLLAMA_CONTEXT_LENGTH` matters: without a graphics card Ollama gives the model a 4096-token window by default, while the agent's tool descriptions alone take about 5–6 thousand. With a window that is too small, Ollama silently cuts the start of the conversation and the model "forgets" its tools. The `ollama` volume keeps downloaded models when the container is removed. Then:

```bash
diy init -y --provider ollama --model qwen2.5:1.5b   # ollama profile, connection test
diy doctor -p ollama                                 # or just a check
diy chat -p ollama -m qwen2.5:1.5b                   # without changing the profile
```

The built-in `ollama` profile points to `http://localhost:11434/v1` and uses no key. Connections to `localhost` and `127.0.0.1` always bypass the corporate proxy. On a slow CPU the first answer takes longer (loading the model, processing the tool descriptions), so give the profile a longer timeout:

```toml
[profiles.ollama]
model = "qwen2.5:1.5b"
timeout = 600          # seconds; default 120
temperature = 0        # less random tool calls
```

| Model | Download | Notes on CPU |
| --- | --- | --- |
| `qwen2.5:1.5b` | about 1 GB | Fastest; simple tasks and single tools |
| `qwen2.5:3b`, `llama3.2:3b` | about 2 GB | More reliable tool calls, about twice as slow |
| `qwen3` (default in the `ollama` profile) | about 5 GB | Slow without a GPU; for a computer with a graphics card |

Stop and start again: `docker stop ollama`, `docker start ollama`. When the server is not running or the model is not downloaded, `diy` says so plainly and shows the command that fixes it. The token counter and `diy cost` also work with Ollama (the cost stays empty, because a local model has no price in `[prices]`). A server that rejects the `stream_options` field works with `stream_usage = false` in the profile. Small models sometimes send broken tool arguments; the agent then sends the error back to the model and asks for a fix (at most 3 times per task).

### 3. Chatting with an agent

```bash
cd my-project
diy
```

Opens an interactive chat in the current folder (workspace). The agent only sees this folder, and writing, changing or deleting files requires your approval.

- The answer appears live, with Markdown and syntax highlighting. Agent steps (tool calls and short results) are shown in the conversation, the agent's task list in the right panel.
- When a file is written or changed, a window with the diff appears: **t** (yes), **n** (no), **z** (always for this tool until the end of the session); `y` and `a` work too.
- **Enter** sends, **Shift+Enter**, **Ctrl+J** or `\` at the end of a line adds a new line, **↑/↓** scroll the input history, **Esc** or **Ctrl+C** stops the answer, **Ctrl+D** quits.
- `@path` attaches a file to the message, e.g. `Fix the typos in @docs/plan.md`. Typing `@` shows file suggestions (↑/↓, Tab or Enter inserts). `@folder/` attaches the list of files, and a path with spaces goes in quotes: `@"my notes.md"`. Text files from the workspace are attached (up to 100 KB per file, 300 KB in total), never `.env`. Images (png, jpg, gif, webp) and PDFs are not pasted: the agent gets their path and reads them with the `read_file` tool (the model must support images), and a PDF with a model that cannot read PDFs with `read_pdf` (see below). Also works in `--plain` and in `diy run`.
- Commands: `/help`, `/model [profile or model]`, `/tools`, `/agents`, `/cost [reset|all]`, `/new`, `/resume [number or id]`, `/copy [all|kod]`, `/clear`, `/exit`.
- Copying: select text with the mouse and press Ctrl+C; Ctrl+O (or `/copy`) copies the last answer, `/copy all` the whole conversation, `/copy kod` the last code block. On Windows text goes to the system clipboard without extra programs. Selecting through the terminal itself: Shift + mouse drag.
- Conversations are saved in `~/.diy/threads.sqlite`, separately for each folder.

```bash
diy -c                       # resume the last conversation in this folder
diy chat --resume 3f2a       # resume a conversation by id (a prefix is enough)
diy chat -p ollama -m qwen3  # another profile or model
diy chat --read-only         # the agent only reads files
diy chat --plain             # line mode: old terminals, SSH, redirected input
diy threads                  # list conversations (--all: from all folders, --delete ID)
```

#### Reading PDFs without the model's help (the `[pdf]` extra)

OpenAI and Anthropic models read PDFs themselves. Local models (`openai-compatible`) and Mistral usually do not, so the toolkit has a `read_pdf` tool that reads the PDF on your computer and gives the model Markdown:

```bash
pip install "diy-agent-toolkit[pdf]"      # pypdfium2 + pdfplumber, ready wheels, about 20 MB
```

- page text in reading order, tables with borders as Markdown tables (merged header cells are joined, e.g. `Price net`, `Price gross`),
- a table that continues on the next page without a repeated header gets the header from the previous page (with a note "continued from page N" in Polish),
- page ranges: the agent can ask for `pages="1-3"`, `"2,5"` or `"10-"`; a long result (over 40,000 characters) is cut at a page boundary with a note on which pages to read next,
- a page without a text layer (a scan) gives a message instead of content; there is no OCR.

The profile's `pdf` field sets how PDFs are read: `auto` (default: `model` for `openai` and `anthropic`, `text` for the rest), `model` (the file goes to the model through `read_file`) or `text` (the agent uses `read_pdf`, and `@file.pdf` points to `read_pdf`). When the extra is installed, `read_pdf` is always available, also for strong models (useful for long documents and tables of numbers).

When the input is not a terminal (e.g. `echo "question" | diy`), the chat switches to line mode and refuses write requests, because there is nobody to ask. For work without a human use `diy run`.

### 4. Your own tools, skills and agents

Your first tool in a few minutes:

```bash
diy new tool kurs_walut       # .diy/tools/kurs_walut.py with an example and test_kurs_walut.py
diy tools test kurs_walut     # runs the tool's tests, no model and no API key
diy tools test kurs_walut --arg tekst="Ala ma kota"   # a call with arguments
diy                           # the agent sees the new tool right away
```

A tool is an ordinary Python function with the `@tool` decorator. The model chooses it by name, description (docstring) and parameter descriptions:

```python
from typing import Annotated
from diy_agent_toolkit import tool


@tool
def exchange_rate(currency: Annotated[str, "Currency code, e.g. EUR"]) -> float:
    """Returns the average exchange rate in PLN."""
    ...


@tool(risky=True)  # in the chat every call waits for your approval
def send_mail(to: str, body: str) -> str:
    """Sends an e-mail."""
    ...
```

For HTTP requests in tools use `http_client()`: an httpx client with the proxy and certificate settings from `[network]`, so the tool also works on a corporate network:

```python
from diy_agent_toolkit import http_client, tool


@tool
def exchange_rate(currency: Annotated[str, "Currency code, e.g. EUR"]) -> float:
    """Returns the average exchange rate in PLN (NBP API)."""
    with http_client() as client:
        r = client.get(f"https://api.nbp.pl/api/exchangerates/rates/a/{currency}/?format=json")
        r.raise_for_status()
        return r.json()["rates"][0]["mid"]
```

The **builder agent** writes a tool or a skill from a plain-language description:

```bash
diy new tool kurs_walut --description "Fetches the average exchange rate from the NBP API for a code such as EUR"
diy new skill meeting-notes --description "Turns meeting notes into a list of decisions and tasks"
```

For a tool the model writes the code and tests, and the toolkit runs the tests in a separate process (90 s limit, no API keys in the environment). When something fails, the errors go back to the model, which fixes the files (up to 4 attempts). Only a tool whose tests pass is saved; before running the code it asks for approval (`--yes` skips the question, e.g. in scripts). For a skill it checks the SKILL.md header. Choose the model with `-p profile`. Review model-written code before use.

The plain `from langchain_core.tools import tool` works too. Every `*.py` file in the tools folder is loaded, except files starting with `_` (helper modules the tools can import) and `test_`.

Where the files are (the project takes precedence over the user):

| Kind | In the project | For all projects (`-g`) |
| --- | --- | --- |
| Tools | `.diy/tools/*.py` | `~/.diy/tools/` |
| Skills | `.diy/skills/<name>/SKILL.md` | `~/.diy/skills/` |
| Agents | `.diy/agents/<name>.toml` | `~/.diy/agents/` |
| MCP servers | `.diy/config.toml` | `~/.diy/config.toml` |

```bash
diy new skill weekly-report       # SKILL.md with instructions the agent reads when they fit the task
diy new agent analyst             # TOML file: description, prompt, tools, skills, subagents, model
diy run analyst "Summarize the CSV files in data/"
diy chat --agent analyst          # or: diy -a analyst
diy tools list                    # everything the toolkit sees, with warnings about errors
```

An agent file (all fields optional):

```toml
description = "Analyzes sales data"
prompt = "Answer with a table. Give amounts in PLN."
tools = ["kurs_walut", "fetch__*"]   # no field = all tools, [] = none
skills = ["weekly-report"]           # no field = all skills; with the field the agent reads only these
subagents = ["researcher"]           # other agents this agent delegates subtasks to
profile = "ollama"                   # or model = "..."
read_only = true
approve = ["kurs_walut"]             # extra tools that need approval in the chat
```

**Subagents** are ordinary agents from their own files, so they can have subagents of their own (e.g. `analyst → researcher → reader`). Each level has its own tools, skills, model, `read_only` and `approve` from its file, but never wider permissions than the agent that calls it: the caller's `read_only` and approvals also apply to its subagents. In the chat approval is needed on every level, and subagent steps are shown indented. `/agents` and `diy tools list` show the subagent tree. A cycle (`a → b → a`) or too deep nesting is a configuration error that names the path; `diy doctor` reports it. Limits are set in `config.toml`:

```toml
[agents]
max_depth = 3       # subagent levels below the main agent (default 3)
max_steps = 100     # step limit of one subagent in one task (default 100)
```

Each level has its own context, so deep trees use more tokens.

**Skills from the Agent Skills standard.** A skill is a directory with a `SKILL.md` file that follows the [agentskills.io](https://agentskills.io/specification) specification, the same one used by Claude Code and deepagents. The header has `name` (lowercase letters, digits and hyphens, up to 64 characters, no `--` and no hyphen at the start or end, the same as the directory name) and `description` (up to 1024 characters), plus the optional `license`, `compatibility` (up to 500 characters), `metadata` (a text → text mapping) and `allowed-tools`. `allowed-tools` narrows the agent's tools while it works with the skill (below). A skill that breaks the standard (e.g. has `_` in its name or fields outside the specification) keeps working, but `diy tools list` marks it with `!` and `diy doctor` shows a warning. `diy skills check` gives the details and suggests a valid name.

`diy skills add` installs ready-made skills from a GitHub repository, a `.zip` archive (a file or a URL) or a directory, e.g. from [anthropics/skills](https://github.com/anthropics/skills) (Apache 2.0 license):

```bash
diy skills add https://github.com/anthropics/skills --skill pdf --skill xlsx   # chosen skills from a repository
diy skills add https://github.com/anthropics/skills/tree/main/skills/docx -g   # one skill into ~/.diy/skills/
diy skills add my-skills.zip --all            # all skills from an archive
diy skills add ../other-project/.diy/skills/report --force   # from a directory, overwrites the existing one
diy skills check                              # project and user skills against the standard
```

The toolkit downloads a GitHub repository as a zip archive over HTTPS (with the proxy and certificates from `[network]`), without the git program; `--ref` picks a branch or tag, `--path` a subdirectory. Other git repositories (a URL ending in `.git`) need the git program. Before installing, the toolkit shows each skill: whether it follows the standard, its license, the number of files and its scripts, and asks for confirmation (`--yes` skips the question). Skills with errors (e.g. no header) are skipped, and `--strict` also skips those that break the standard. By default skills go to the project's `.diy/skills/`, with `-g` to `~/.diy/skills/`; next to `SKILL.md` the toolkit writes `.diy-source.json` (source and install date). A skill is instructions the agent follows, and the agent runs its scripts with your approval (below), so install skills only from sources you trust. After installing, the toolkit checks whether the scripts are missing anything.

**Skill scripts.** When a skill has scripts (e.g. `scripts/fill_form.py` in the `pdf` skill), the agent runs them with the `run_skill_script` tool: without a shell, in the working directory, without API keys, tokens and passwords in the environment, and with a time limit. `.py` files run on the toolkit's Python, `.sh`, `.js`, `.ps1` and others through a program from PATH (`bash`, `node`, `powershell`). In chat every run waits for approval: y / n / a, where a means all scripts of this skill for the rest of the session. Without a human (`diy run`) only skills from `[skills] allow` run, and in a flow `approve: [run_skill_script]` gives the approval:

```toml
[skills]                                    # only in ~/.diy/config.toml
scripts = true                              # false turns off the run_skill_script tool
allow = ["pdf", "report-*"]                 # scripts of these skills run without asking (also in diy run)
timeout = 300                               # seconds per script
```

A project file can only turn scripts off (`[skills] scripts = false`). Scripts run with your account's rights, without a sandbox, like shell commands.

**Script dependencies.** Scripts often need packages the toolkit does not have (e.g. `pypdf`, `openpyxl`). The toolkit reads the skill's `requirements.txt` and the imports in its `.py` files (without running the code); `diy skills add` and `diy doctor` show what is missing. `diy skills deps` installs it:

```bash
diy skills deps --check                     # what the scripts of all skills are missing
diy skills deps pdf                         # install for the pdf skill (asks for confirmation)
diy skills deps pdf --package pypdf -y      # a specific package, when the import name differs
```

Packages go to `~/.diy/skill-deps/<skill>` (Windows: `C:\Users\<login>\.diy\skill-deps\<skill>`) through `pip install --target`, from prebuilt wheels only and through the proxy and certificates from `[network]`. That directory is added to `PYTHONPATH` only for that skill's scripts and for shell commands of an agent that has the skill (skills often give ready Python snippets instead of scripts), so the toolkit's environment stays untouched. The agent does not install packages itself: when something is missing, it gives you the command `diy skills deps <skill> --package <package>`. To remove a skill's dependencies, delete its directory. After a Python upgrade `diy doctor` reminds you to install them again.

**`allowed-tools` narrows the tools.** When the agent reads the `SKILL.md` of a skill with `allowed-tools`, until your next message it can use only the tools from that list, the file reading tools, `write_todos` and `run_skill_script`. Any other call gets a refusal listing the allowed tools, and in chat the toolkit does not ask you to approve it. `Bash` in the list means the full shell (`shell`), so a command can e.g. write a file; every command still waits for approval. Claude Code names are translated: `Read` → `read_file`, `Write` → `write_file`, `Edit` → `edit_file`, `Bash(...)` → `shell`, `Glob`, `Grep`, `Task` → `task`. A skill without the field narrows nothing.

**Skill isolation:** an agent with a `skills` field can only read the files of its own skills. This covers every file tool (`ls`, `read_file`, `glob`, `grep`, `read_pdf`), project skills in `.diy/skills/` inside the workspace, user skills from `~/.diy/skills/` (also when `[access]` exposes `~/.diy`) and the skills of other agents and subagents. Paths are checked after resolving `..` and symlinks, and case-insensitively on Windows. This is not isolation when the agent has the shell (`[shell]`): a command can read any file your account can. Your own tools from `.diy/tools/` also run with your permissions.

**MCP servers** (need `pip install "diy-agent-toolkit[mcp]"`) are connected in `config.toml`; their tools are named `<server>__<tool>`:

```toml
[mcp_servers.fetch]
command = "uvx"
args = ["mcp-server-fetch"]
approve = false                     # by default every MCP tool call waits for approval

[mcp_servers.docs]
url = "https://example.com/mcp"     # HTTP server; transport = "sse" for older servers
headers = { Authorization = "Bearer ${DOCS_TOKEN}" }   # ${...} from .env, the secret stays out of TOML
```

HTTP servers use the proxy settings from `[network]`. Messages from local servers go to `~/.diy/logs/mcp.log`.

#### Plugins (`diy plugins`)

A plugin is a bundle of skills, agents, MCP servers, tools and flows in one directory, in the Claude Code plugin layout. The toolkit reads the standard parts and two directories of its own (`tools/`, `flows/`), which Claude Code does not know and simply skips, so the same plugin works in both:

```
jira-tests/
  .claude-plugin/plugin.json   # name (= directory name), version, description, author, license
  skills/<skill>/SKILL.md      # skills (Agent Skills standard)
  agents/<agent>.md            # Claude Code agent: YAML header (name, description, tools) + prompt
  agents/<agent>.toml          # or an agent in the toolkit format
  .mcp.json                    # {"mcpServers": {...}}
  tools/*.py                   # DIY: @tool tools, as in .diy/tools/
  flows/*.yaml                 # DIY: flows, as in .diy/flows/
  requirements.txt             # DIY: packages needed by the tools in tools/
```

```bash
diy plugins add https://github.com/owner/diy-tools --plugin jira-tests   # from a repository (GitHub: zip, no git)
diy plugins add D:\VSProjects\diy-tools\plugins\jira-tests --link -g     # live work: no copying
diy plugins add plugin.zip                     # from an archive; -g = ~/.diy/plugins/, without -g = the project's .diy/plugins/
diy plugins list                               # installed and linked plugins
diy plugins deps jira-tests                    # dependencies of the tools from requirements.txt
diy plugins update jira-tests                  # download again from the source (--ref another branch)
diy plugins remove jira-tests                  # remove the copy or unlink the linked directory
```

A repository with many plugins lists them in `.claude-plugin/marketplace.json` (`plugins: [{"name": "jira-tests", "source": "./plugins/jira-tests"}]`); choose with `--plugin` (repeatable) or `--all`. Before installing, the toolkit shows the plugin's skills, agents, tool files, flows and MCP server commands and asks for confirmation (`--yes` skips the question). `--link` only stores the path in `plugins/links.json`, so changes in the plugin directory show up the next time you run `diy`.

How the toolkit reads plugin components:

- **Tools in `tools/`**: every module-level `@tool` object; `_*.py`, `test_*.py` and `conftest.py` are skipped. Each plugin has its own Python package, so import shared code relatively: `from ._client import connect` (file `tools/_client.py`). An import without a dot (`import _client`) works too, but the module lands in the shared namespace and two plugins with the same module name get mixed up (`diy tools list` and `diy doctor` warn). The `tools/` directory is at the end of `sys.path`, so a plugin file cannot shadow a PyPI package.
- **Dependencies**: `diy plugins deps <plugin>` installs the packages from `requirements.txt` (and missing imports) into `~/.diy/plugin-deps/<plugin>`, prebuilt wheels only, through the `[network]` proxy. The directory is appended to `sys.path` when the plugin's tools load (the toolkit's packages win) and added to `PYTHONPATH` of the plugin's MCP servers. `diy plugins add` and `diy doctor` show what is missing.
- **`.md` agents**: Claude Code tool names (`Read`, `Grep`, `Bash(...)`) are skipped because the toolkit agent has its own file tools; `mcp__server__tool` becomes `server__tool`. The `model` field is skipped (the agent uses the profile). Toolkit extensions in the header: `skills`, `subagents`, `approve`, `read_only`, `profile`.
- **MCP servers in `.mcp.json`**: `${CLAUDE_PLUGIN_ROOT}` (plugin directory), `${CLAUDE_PLUGIN_DATA}` (`~/.diy/plugin-data/<plugin>`), `${CLAUDE_PROJECT_DIR}`, `${DIY_PYTHON}` (the Python the toolkit runs in) and `${VAR:-default}` work. `${user_config.api_token}` in plugin `jira-tests` reads the `JIRA_TESTS_API_TOKEN` variable from `.env`. A server with the same name in `config.toml` wins.
- **Skipped with a warning**: commands (`commands/`), hooks, LSP servers, `bin/`, output styles, `userConfig`. Skills get the usual skill isolation: an agent with a `skills` field cannot read other plugins' skills.

Order (later wins): user plugins, `~/.diy/`, project plugins, the project's `.diy/`. Name conflicts involving a plugin are shown by `diy tools list`. Code of project plugins (tools, MCP servers, flows) runs only in a trusted directory, like `.diy/tools/`; plugin skills and agents always work. An error in a plugin (e.g. bad JSON or an exception in a tool) does not stop the toolkit: it becomes a warning.

**Security:** tools and MCP servers are code running with your permissions. Tools and MCP servers from a project's `.diy/` folder are only loaded once you mark the folder as trusted: the chat asks on first start, and `diy run` skips them with a warning. `diy tools trust` (or `diy new` in that folder) grants trust. The agent cannot change skill files.

### 5. Tasks and automations without a chat

```bash
diy run "Summarize the .md files in this folder and save the result to summary.md"
diy run -p ollama "List the files"          # another profile
diy run -m gpt-6-luna "..."                 # another model from the same profile
diy run --json "..."                        # result, tool calls and token usage as JSON
diy run --read-only "..."                   # the agent only reads files
diy run -C path/to/project "..."            # another workspace
echo "task" | diy run -                     # task from standard input
```

The agent only sees the workspace (paths with `..` are blocked) and cannot read or change `.env` files. Shell commands and folders outside the workspace are enabled separately (see [Security](#7-security-shell-commands-folders-and-the-log)). `AGENTS.md` in the workspace is loaded as project memory. Progress (tool calls) goes to stderr, the result to stdout. Exit codes: 0 success, 1 unexpected error, 2 configuration or argument error, 3 model provider error, 130 interrupted. `--debug` shows the full traceback.

#### Flows

A flow is a YAML file with parameters and steps. Steps are tool calls without a model (`tool`), tasks for an agent (`agent`) or Python functions (`python`). A step's result is available to later steps as `${{ steps.<id>.output }}` (Polish `${{ kroki.<id>.wynik }}` works too), and parameters as `${{ inputs.<name> }}`.

```yaml
# .diy/flows/kursy.yaml
name: kursy
description: Exchange rates and a short comment
inputs:
  waluty: {type: array, default: [EUR, USD]}
  zapisz: {type: boolean, default: false}
approve: [write_file]              # approvals for unattended runs
steps:
  - id: kurs
    tool: kurs_walut               # a tool from .diy/tools/ or an MCP server
    for_each: ${{ inputs.waluty }} # loop; the element is item, its number is index
    with: {waluta: "${{ item }}"}
    retry: 2                       # retry up to 2 times (with a pause)
  - id: komentarz
    agent: default
    read_only: true
    prompt: "Briefly comment on the rates: ${{ steps.kurs.output }}"
  - id: zapis
    python: skrypty/zapis.py:zapisz        # Python function, path relative to the flow file
    when: ${{ inputs.zapisz }}             # condition
    with: {tekst: "${{ steps.komentarz.output }}"}
    on_error: continue                     # or a step (or list of steps) run on error
output: ${{ steps.komentarz.output }}
```

```bash
diy new flow daily-report                         # skeleton with an example (.diy/flows/)
diy new flow report --python                      # a flow in Python (function with @flow)
diy new flow report --description "Every morning summarize new files from data/ into report.md"  # written by an agent
diy run kursy.yaml --input zapisz=tak             # run a file with parameters
diy run kursy --input-file data.json              # a flow from .diy/flows by name, parameters from JSON
diy flow validate kursy                           # check without running
diy flow show kursy --json                        # parameters as a JSON schema
diy flow list                                     # flows in .diy/flows and ~/.diy/flows
diy flow runs                                     # run history; diy flow runs <id> = details
diy flow schedule kursy --at 7:30 --days mon,tue,wed,thu,fri   # crontab or schtasks entry
diy flow schedule kursy --every 15m --system all                # both variants at once
```

A flow runs without a human: it never asks in the terminal. A tool or agent operation that waits for approval in the chat (e.g. writing a file) needs approval in the file (`approve: [write_file]`, for the whole flow or per step; `*` patterns work). Without it the run stops before that operation with exit code 4 and a hint on what to add. Shell commands are the exception: without `approve: [shell]` the agent can only run commands from the allow list; others are refused but the run continues. Flow exit codes: 0 success, 1 step error, 2 error in the file, parameters or configuration, 3 model provider error, 4 missing approval, 130 interrupted.

Every run has a log in `~/.diy/runs/<date>-<flow>/run.json`: parameters, input, output, time and number of attempts of each step, the agent's tool calls and the final result. The log is written after every step, so after a crash you can see where the run stopped.

A flow in Python, when you need ordinary logic (loops, conditions, your own functions). The toolkit runs the function as a LangGraph graph, and every `ctx` call is a step in the log:

```python
from typing import Annotated
from diy_agent_toolkit import flow


@flow(approve=["write_file"])
def report(folder: Annotated[str, "Folder with files"] = "data", *, ctx) -> str:
    """Summary of the files in a folder."""
    files = ctx.tool("list_files", folder=folder)
    if not files:
        return "No files."
    return ctx.agent(f"Summarize the files {files} and save report.md", retry=1)
```

Flows from a project's `.diy/flows/` are visible (by name, in `diy flow list`) when the folder is trusted, because they can run Python code. A file given by path always runs. For cron and the Task Scheduler keep API keys in `~/.diy/.env` (the keyring is often out of their reach).

### 6. MCP server

Needs the extra: `pip install "diy-agent-toolkit[mcp]"`. The server exposes flows (`.diy/flows/`, `~/.diy/flows/`) and your own tools (`.diy/tools/`, `~/.diy/tools/`) as MCP tools. Flow parameters become the argument schema, and a `@tool` has a schema from the function signature.

```bash
diy mcp list -C D:\projects\accounting        # what the server will expose (and what is hidden)
diy mcp config claude-desktop -C D:\projects\accounting   # client configuration snippet
diy mcp config vscode -C ...                  # also: cursor, claude-code
diy mcp -C D:\projects\accounting             # server on stdio (this is how the client starts it)
```

Paste the printed snippet into the client's configuration (the command tells you which file) and restart the client. The client starts the server in its own folder, so the configuration always has `-C <project folder>`. The project must be trusted (`diy tools trust`), otherwise its tools and flows are skipped. External servers from `[mcp_servers]` are not passed on. After changing flows or tools, restart the server in the client.

How a call works:

- Every call is independent: input, output and a run log in `~/.diy/runs/` (also for a single tool). `diy flow runs` shows the history.
- The MCP client (e.g. Claude Desktop) asks for approval of the call, so the server does not ask about the tool itself.
- When a flow needs an approval during the run that is not in the file (`approve`), or asks the user (`ctx.ask("Question?", choices=[...])` in a Python flow), the server asks the human through the client (MCP elicitation). A client without this feature gets an error with code 4 and a hint, as in `diy run`.
- Flow step progress goes to the client as progress notifications.

Hiding: `mcp: false` in a flow file, `@flow(mcp=False)`, `@tool(mcp=False)` or in `config.toml`:

```toml
[mcp_server]
hide = ["test_*", "delete"]      # name patterns to hide
# only = ["report*"]             # or: show only these
```

#### MCP server over HTTPS with a token

When the client cannot start a process, or you want one server for several clients, run it as an HTTP service (streamable HTTP transport):

```bash
diy mcp --http -C D:\projects\accounting  # https://127.0.0.1:8765/mcp
diy mcp token                             # the token (header Authorization: Bearer <token>)
diy mcp config vscode --http              # snippet for VS Code (asks for the token)
diy mcp config cursor --http              # snippet for Cursor (with the token in the file)
```

The server only runs over HTTPS and rejects requests without the token (401). By default it listens on `127.0.0.1`, i.e. this computer only. The token is created on first start and stored in `~/.diy/.env` (`DIY_MCP_TOKEN`); `diy mcp token --new` makes a new one. Claude Desktop connects to local servers only over stdio, so for it use the plain `diy mcp config claude-desktop`.

Certificate: on the first `diy mcp --http` the toolkit creates a local CA (`ca.pem`) in `~/.diy/mcp/` and a server certificate signed by it (`server.pem`, `server-key.pem`) for `localhost`, `127.0.0.1` and the computer name. No OpenSSL or other programs are needed. The CA private key is never saved, so once the certificate is created nobody can use the CA to sign a certificate for another site; trusting the CA does not open the door to impersonation. The client must trust `ca.pem`, because the certificate is not from a public authority. `diy mcp cert` shows the details and commands:

```bash
diy mcp cert                                   # paths, SHA-256 fingerprint, how to trust it
certutil -user -addstore Root %USERPROFILE%\.diy\mcp\ca.pem   # Windows, current user (the system asks to confirm)
# Node.js clients (VS Code, Cursor): variable NODE_EXTRA_CA_CERTS=<path to ca.pem>
diy mcp cert --new --host my-computer.company.local   # new certificate with an extra name
```

When it does not work:

- VS Code loads certificates from the Windows store when a window starts. After importing a new CA (also after `diy mcp cert --new`) run `Developer: Reload Window`.
- `fetch failed: AggregateError` in the client log means the server is not running or the address is wrong. The default address is `https://127.0.0.1:8765/mcp`.
- curl on Windows: add `--noproxy "*"` (behind a corporate proxy) and `--ssl-no-revoke` (the local CA has no revocation list). Without the token the answer is 401.

Some clients reject certificates not from public authorities even after the CA is added. Then use your own certificate, e.g. one issued by the company CA that company computers already trust:

```bash
diy mcp --http --cert C:\certs\server.pem --key C:\certs\server.key
```

or permanently in `~/.diy/config.toml` (network settings only in the user file, not the project file):

```toml
[mcp_server]
host = "127.0.0.1"        # "0.0.0.0" = reachable from the network (then only the token protects it)
port = 8765
cert = "C:/certs/server.pem"
key = "C:/certs/server.key"
# hosts = ["my-computer.company.local"]          # extra names in the toolkit's certificate
# allowed_hosts = ["my-computer.company.local"]  # Host headers accepted besides localhost
```

### 7. Security: shell commands, folders and the log

By default the agent runs no commands and only sees the workspace. More permissions are granted in the user file `~/.diy/config.toml` or with `diy chat` and `diy run` options. A project's `.diy/config.toml` can only turn them off (`[shell] enabled = false`), so a foreign repository cannot grant itself access to your computer.

```toml
[shell]
enabled = true                              # the shell tool: commands in the workspace
allow = ["git status", "git diff*", "pytest*", "python -m pytest*"]   # no question, * = any text
timeout = 120                               # seconds per command

[access]
read = ["D:/data"]                          # the agent sees it as /zewn/data/ (read only)
write = ["D:/results"]                      # /zewn/results/ (read and write; in the chat writes need approval)

[log]
tools = true                                # log of tool calls (on by default)
```

```bash
diy chat --shell                            # shell for this conversation only (allow list from config.toml)
diy run --add-dir D:/data "Summarize the files in /zewn/data"
diy run --add-dir-write D:/results --shell "Run the tests and save a report in /zewn/results"
```

- **In the chat** every command outside the `allow` list waits for approval (t / n / z = always the same command in this session). Commands that chain several commands or redirect output (`&&`, `|`, `;`, `>`, `` ` ``, `$(...)`) always ask, even if they start with an allowed one: `git status && del x` does not pass as `git status*`.
- **In `diy run` and in flows** nobody approves, so only commands from the list run; the agent gets a refusal for others. In a flow `approve: [shell]` approves all commands.
- Commands run in the system shell (Windows: `cmd.exe`, macOS and Linux: `sh`) with the workspace as the current folder, **without a sandbox**: they have your account's rights. They do not see API keys, tokens or proxy passwords from environment variables.
- The agent sees folders outside the workspace under `/zewn/<name>/` (the name is the last part of the path). `.env` files are blocked there too.
- **Log**: every tool call (chat, `diy run`, flows, MCP server, `diy tools test`), also rejected ones, is a JSON line in `~/.diy/logs/tools-YYYY-MM.jsonl`: time, source, tool, arguments (long ones shortened, values such as `api_key`, `token`, `password` masked), result and duration.

```bash
diy tools log                               # last 20 entries
diy tools log -n 100 --tool shell           # shell commands only
diy tools log --status rejected --json      # rejected ones, as JSON
```

## Development

Python 3.11 or newer is required.

```bash
python -m venv .venv            # or on Windows: py -3.13 -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"

pytest --cov          # tests (no network and no API key: a fake model)
pytest -m local       # tests with a real Ollama (see the local model in Docker)
ruff check .          # lint
ruff format .         # formatting
mypy                  # types
python -m build       # wheel and sdist in dist/
```

On every PR, CI (GitHub Actions) runs lint and tests (Linux: Python 3.11 and 3.14, Windows: 3.11, macOS: 3.14) and builds the wheel. Installing the wheel in a clean environment on all three systems runs on pushes to `main`, on demand and on release. A `v*` tag (e.g. `v1.0.0`) builds the wheel and sdist and creates a GitHub release with them.

**Releasing a new version.** Change `__version__` in `src/diy_agent_toolkit/__init__.py`, add the changes to [CHANGELOG.md](CHANGELOG.md), merge to `main`, then create and push a tag: `git tag v1.0.0` and `git push origin v1.0.0`.

**Renaming the command.** The working name `diy` is in two places: the key in `[project.scripts]` in `pyproject.toml` and the `COMMAND_NAME` constant in `src/diy_agent_toolkit/__init__.py` (a test checks that they match). In CI the name also appears in the wheel installation step in `.github/workflows/ci.yml`.

## Documentation

- [docs/tutorial.md](docs/tutorial.md): tutorial from installation to your own tool, agent, flow and MCP server ([po polsku: docs/samouczek.md](docs/samouczek.md)).
- [examples/kursy-walut](examples/kursy-walut/): the finished tutorial project.
- [docs/plan.md](docs/plan.md) and [docs/wymagania.md](docs/wymagania.md) (in Polish): goals, architecture, stages, functional (F-xx) and non-functional (N-xx) requirements.

- [CHANGELOG.md](CHANGELOG.md): changes in each version.

## License

[MIT](LICENSE).
