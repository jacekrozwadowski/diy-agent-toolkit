# Tutorial: from installation to your own automation

In about 20 minutes you will build a small "exchange rates" project:

1. install and configure the toolkit,
2. chat with an agent about files in a folder,
3. write your own tool (exchange rate from the National Bank of Poland API) and test it,
4. add an analyst agent,
5. build a flow that can run on a schedule,
6. expose it in Claude Desktop or VS Code as an MCP tool.

The finished result is in [examples/kursy-walut](../examples/kursy-walut/). Polish version: [samouczek.md](samouczek.md).

The toolkit's messages are in Polish, and so are the names in the example (`kurs_walut` = exchange rate, `waluta` = currency). Commands are shown for PowerShell on Windows; on macOS and Linux they are the same except for activating the virtual environment.

## 0. What you need

- Python 3.11 or newer (`python --version`; on Windows also `py -3.13 --version`). Nothing else: no compiler, Node.js or Docker.
- An API key for a provider (OpenAI, Anthropic or Mistral AI) **or** a local model in Ollama or LM Studio.

## 1. Install

```powershell
mkdir kursy; cd kursy
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install "diy_agent_toolkit-1.1.0-py3-none-any.whl[mcp,pdf]"
diy --version
```

Download the `.whl` file from the repository's Releases page on GitHub (once on PyPI, `pip install "diy-agent-toolkit[mcp,pdf]"` will do). The extras are optional: `[mcp]` is needed in step 6, `[pdf]` lets models that cannot read PDFs get their text.

## 2. Configure

```powershell
diy init
```

The wizard asks for the provider, model and API key, then for a proxy (if you are on a corporate network), and finally sends a test request to the model. The key goes to `~/.diy/.env`, the profile to `~/.diy/config.toml`.

Local model? Start Ollama or LM Studio and pick it in the wizard; no key and no graphics card are needed. Instructions for Ollama in Docker on a plain CPU are in the [README](../README.en.md#a-local-model-in-docker-ollama-on-cpu).

Check that everything works:

```powershell
diy doctor
```

Every line marked `✗` has a hint (`→`) below it saying what to fix.

## 3. First chat

Create a note and open the chat in the project folder:

```powershell
"Currencies to watch: EUR, USD, CHF. Report every morning." | Out-File notes.txt -Encoding utf8
diy
```

Type: `Read @notes.txt and save the list of currencies to currencies.md`.

- `@notes.txt` attaches the file to the message (suggestions appear after typing `@`).
- Before `currencies.md` is written you see a diff and a question: **t** (yes), **n** (no), **z** (always in this session); `y` and `a` work too.
- **Esc** stops the answer, `/help` lists commands, `/exit` (or Ctrl+D) quits.

The conversation is saved; `diy -c` returns to the last one in this folder.

The agent only sees the project folder and cannot read `.env` files. It does not run shell commands by default.

## 4. Your own tool

The agent does not know today's exchange rates, so give it a tool:

```powershell
diy new tool kurs_walut
```

This creates `.diy/tools/kurs_walut.py` (a tool with an example) and `.diy/tools/test_kurs_walut.py` (tests). Replace `kurs_walut.py` with:

```python
from typing import Annotated, Any

from diy_agent_toolkit import http_client, tool

NBP_URL = "https://api.nbp.pl/api/exchangerates/rates/a/{code}/?format=json"


def odczytaj_kurs(dane: dict[str, Any]) -> dict[str, Any]:
    rate = dane["rates"][0]
    return {"waluta": dane["code"], "kurs": rate["mid"], "data": rate["effectiveDate"]}


@tool
def kurs_walut(
    waluta: Annotated[str, "Three-letter currency code, e.g. EUR, USD, CHF"],
) -> dict[str, Any]:
    """Returns the current average exchange rate in PLN (NBP table A) and its date."""
    code = waluta.strip().lower()
    if len(code) != 3 or not code.isalpha():
        raise ValueError(f"A currency code has three letters, e.g. EUR (got {waluta!r}).")
    with http_client() as client:
        response = client.get(NBP_URL.format(code=code))
        response.raise_for_status()
        return odczytaj_kurs(response.json())
```

Things to note:

- The model picks a tool by its **function name, docstring and parameter descriptions** (`Annotated[str, "..."]`). Make them specific.
- `http_client()` is an HTTP client with your proxy and certificate settings, so the tool also works at the office.
- Mark tools that change things (send mail, delete data) with `@tool(risky=True)`: in the chat every call waits for your approval.

Now the tests. Replace `test_kurs_walut.py` with:

```python
from kurs_walut import odczytaj_kurs


def test_odczytaj_kurs() -> None:
    dane = {"code": "EUR", "rates": [{"effectiveDate": "2026-12-09", "mid": 4.2311}]}
    assert odczytaj_kurs(dane) == {"waluta": "EUR", "kurs": 4.2311, "data": "2026-12-09"}
```

and run:

```powershell
diy tools test kurs_walut                  # tests, no model and no network
diy tools test kurs_walut --arg waluta=EUR # a real call
```

Once the tool works, the agent sees it right away: `diy run "How much is 250 EUR in PLN?"`. The step list shows `→ kurs_walut(waluta='EUR')`.

Prefer to let a model write the code? `diy new tool kurs_walut --opis "Fetches the average exchange rate from the NBP API for a code such as EUR"`. The toolkit only saves the tool once its tests pass. Review the code anyway.

## 5. Project memory and your own agent

Rules that should apply in every conversation go into `AGENTS.md` in the project folder:

```markdown
Amounts are in PLN with two decimal places. Exchange rates come from NBP (table A).
```

An agent is a TOML file with a description, instructions and a list of tools:

```powershell
diy new agent analityk
```

In `.diy/agents/analityk.toml` keep:

```toml
description = "Answers questions about exchange rates and converts amounts to PLN"
prompt = """
You are a currency analyst. Take rates only from the kurs_walut tool, never from memory.
Always give the rate with its date.
"""
tools = ["kurs_walut"]
read_only = true
```

```powershell
diy run analityk "Which is more expensive: 100 CHF or 110 USD?"
diy chat --agent analityk                 # or chat with this agent
diy tools list                            # everything the toolkit sees
```

## 6. A flow: automation without a chat

A flow is a YAML file with steps. `tool` steps run without a model (fast and free), `agent` steps give the model a task.

```powershell
diy new flow kursy
```

Replace `.diy/flows/kursy.yaml` with:

```yaml
name: kursy
description: NBP exchange rates and a short comment
inputs:
  waluty: {type: array, default: [EUR, USD, CHF]}
steps:
  - id: kurs
    tool: kurs_walut
    for_each: ${{ inputs.waluty }}     # one call per currency
    with: {waluta: "${{ item }}"}
    retry: 2                           # network error? try again
  - id: komentarz
    agent: default
    read_only: true
    prompt: >
      Here are the NBP rates: ${{ steps.kurs.output }}.
      Write a two-sentence summary in English with the date of the rates.
output: ${{ steps.komentarz.output }}
```

```powershell
diy flow validate kursy                   # check without running
diy run kursy                             # default currencies
diy run kursy --input waluty=EUR,GBP      # other currencies
diy run kursy --json                      # result as JSON (for scripts)
diy flow runs                             # run history with step timings
```

A flow never asks questions in the terminal. When an agent step wants to do something that needs approval in the chat (e.g. write a file), grant it in the file: `approve: [write_file]`. Without it the run stops with exit code 4 and a hint.

Running every morning:

```powershell
diy flow schedule kursy --at 8:00 --days pn,wt,sr,cz,pt
```

The command does not install anything: it prints a ready `schtasks` command for the Windows Task Scheduler (run it in `cmd`) or a line for `crontab -e` (macOS, Linux). Day names are Polish (`pn`..`nd`); English `mon`..`sun` work too. Keep API keys in `~/.diy/.env`, because the scheduler does not see variables from your session.

## 7. MCP server: your tools in Claude Desktop and VS Code

The project's flows and tools can become tools in other programs:

```powershell
diy tools trust                                 # the folder is trusted (already done by diy new)
diy mcp list                                    # what the client will see
diy mcp config claude-desktop                   # or: vscode, cursor, claude-code
```

Paste the printed snippet into the client's configuration file (the command tells you where it is) and restart the client. Claude Desktop shows the tools `kurs_walut` and `kursy`. The client asks for approval before each call, and every call is logged in `diy flow runs`.

For an HTTPS server with a token (several clients at once) see the [README](../README.en.md#mcp-server-over-https-with-a-token).

## What next

- **Skills**: `diy new skill weekly-report` creates a `SKILL.md` with instructions the agent reads when they fit the task.
- **Third-party MCP servers** as agent tools: the `[mcp_servers]` section in `config.toml`.
- **Shell commands and folders outside the project**: the `[shell]` and `[access]` sections, the `--shell` and `--add-dir` options.
- **PDFs**: `@contract.pdf` in the chat; with the `[pdf]` extra also for local models.
- Full reference of commands and settings: [README](../README.en.md).
