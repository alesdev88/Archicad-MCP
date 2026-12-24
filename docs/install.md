# Install

The short version is in the [README](../README.md#install). This page has the
other routes, the Tapir installer in full, and the settings.

## Requirements

- **Archicad 26 to 30**, running, with a project open. The server talks to the
  live app over its JSON API. Most live testing is on Archicad 29. A few features
  need a certain version, such as MEP elements (28 or later); the tool says so
  when the open Archicad cannot do it.
- **Nothing else for the Claude Desktop extension.** The `.mcpb` carries its own
  Python and every dependency. The manual installs below need
  **[uv](https://docs.astral.sh/uv/)**, which fetches a suitable Python (3.12+).
- **[Tapir](https://github.com/ENZYME-APD/tapir-archicad-automation)**, optional
  but recommended, and installed for you (see [Tapir](#tapir)). Element creation,
  editing, issues, IFC checks, highlighting and publishing need it. Without it,
  the tools that need it say which file to install and the rest degrade instead
  of failing.

## Claude Desktop extension

Download the bundle for your platform from the
[latest release](https://github.com/alesdev88/Archicad-MCP/releases/latest)
and install it in one of these ways:

- Double-click the `.mcpb`, and Claude Desktop shows its install dialog.
- In Claude Desktop, open **Settings > Desktop app**, choose **Manage** next to
  Extensions, and drag the file onto the page.
- On the same page, choose **Advanced settings**, then **Install Extension…**,
  and pick the file.

Older versions of Claude Desktop have the page at **Settings > Extensions**.
Mode, office rules folder and the property-read ceiling then appear as fields in
the extension's settings. An empty field falls back to the default under
[Configuration](#configuration).

The bundle holds a complete CPython 3.12 and every dependency, so it starts on a
machine with no Python, no uv and no internet access. That is why it is 52 MB on
Windows and 62 MB on macOS.

To update, ask Claude to **update the extension**. Claude Desktop updates only
the extensions from its own directory, so a bundle installed from a file stays
on its version until a newer file is installed. The `update_extension` tool
compares the versions, and once you confirm it downloads the bundle for your
platform, checks its sha256 and opens it, so Desktop shows its usual install
dialog. Nothing is installed until you accept there. Afterwards, check that the
office rules folder is still set. To do it by hand, install the newest bundle
over the installed one in any of the ways above.

On macOS the bundle is opened in the Claude Desktop the extension runs in, and
the result names it as `opened_in`. That matters with two installs, a personal
and a work one: they share one file handler, so a double-clicked bundle goes to
whichever is the default. When the app cannot be told, the file goes to the
default handler as before.

`update_extension` and `install_tapir` download from GitHub and check its
certificate against the operating system's certificate store. On a network that
inspects traffic, the office's certificate has to be installed there (on macOS
in the System keychain), as it is for a browser, or named in `SSL_CERT_FILE`.
Up to 1.1.0 they trusted only the list shipped with the extension, and failed on
such a network with `CERTIFICATE_VERIFY_FAILED`.

Bundles up to 0.13.0 declared themselves a Python extension, so on a machine
without Python the install dialog marked Python red although the bundle never
used it. From 0.13.1 the bundle is declared a self-contained binary
and Claude Desktop asks for nothing. A Python installed only to get past that
dialog can be removed.

There is no Intel macOS bundle: `cryptography`, which the server depends on
through FastMCP, no longer publishes macOS x86_64 wheels, so that bundle could
only be built on an Intel Mac. Intel Macs use the manual install below.

On a Team or Enterprise plan an owner can upload the bundle under
**Organization settings > Connectors > Desktop > Add custom extension** and then
add it to the team, which makes it a one-click install for everyone. Once an
owner turns on that page's **Allowlist**, members can no longer install bundles
from a file, so this route is then the only one. If Extensions is missing from
Settings, the organization has turned extensions off.

## Manual install

The manual routes install the server from PyPI, where it is published as
`archicad-mcp-server` (the plain name was taken), so
`uv tool upgrade archicad-mcp-server` moves you to the next release. To pin a
release, install `archicad-mcp-server==<version>` instead.

### macOS

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh     # uv, if you do not have it
uv tool install archicad-mcp-server
which archicad-mcp                                    # ~/.local/bin/archicad-mcp
```

Then add the server to Claude Desktop's config file,
`~/Library/Application Support/Claude/claude_desktop_config.json`. Claude
Desktop opens it for you, and creates it if it is missing: in Settings, choose
**Edit config** (under **Developer**). Add the `archicad` entry inside
`mcpServers`, keeping any other servers there:

```json
{
  "mcpServers": {
    "archicad": {
      "command": "/Users/YOU/.local/bin/archicad-mcp",
      "args": ["--mode", "full"],
      "env": { "ARCHICAD_MCP_RULES_DIR": "/Users/YOU/office-rules" }
    }
  }
}
```

Use the absolute path: Claude Desktop does not inherit your shell's `PATH`, so a
bare `"archicad-mcp"` usually fails to start. Then choose **Reload servers** if
Claude Desktop offers it, or quit Claude Desktop completely and reopen it. The
server then appears in Settings under **Local MCP servers**, separate from
extensions. If it is missing, Claude skipped the entry or the server failed to
start: see [Check it works](#check-it-works).

### Windows

```powershell
winget install --id=astral-sh.uv -e                  # uv, if you do not have it
uv tool install archicad-mcp-server
where.exe archicad-mcp                                # %USERPROFILE%\.local\bin\archicad-mcp.exe
```

Then add the server to `%APPDATA%\Claude\claude_desktop_config.json`, opened
from Claude Desktop's Settings with **Edit config** as on macOS:

```json
{
  "mcpServers": {
    "archicad": {
      "command": "C:\\Users\\YOU\\.local\\bin\\archicad-mcp.exe",
      "args": ["--mode", "full"],
      "env": { "ARCHICAD_MCP_RULES_DIR": "C:\\Users\\YOU\\office-rules" }
    }
  }
}
```

Backslashes are doubled in JSON, and the `.exe` matters. Then reload the
servers or restart Claude Desktop, as on macOS.

### Claude Code

Claude Code inherits your shell's `PATH`, so the bare command works:

```bash
uv tool install archicad-mcp-server
claude mcp add archicad -- archicad-mcp --mode full
```

`claude -p` and other unattended runs declare forms but cannot answer them, so
every form that is shown comes back cancelled. Confirmation forms are off by
default, so confirm-gated writes commit on `confirm=true` as before. The project
picker and the save offer still show: on Archicad 29 every call that reads
element property values stops at the save offer (element data, most rules,
`run_script`, a `modify_elements` dry run), and a call without `port` while
several projects are open fails with "No project was chosen". With
`--confirm-forms` on as well, every confirm-gated write is refused too. Add
`--no-forms` for those:
`claude mcp add archicad -- archicad-mcp --mode full --no-forms`.

### ChatGPT desktop app and Codex

The Codex app is now part of OpenAI's ChatGPT desktop app (macOS and Windows).
The app, the Codex CLI and the Codex IDE extension run local servers directly,
so nothing leaves the machine, and they share one list of servers in
`~/.codex/config.toml` (`%USERPROFILE%\.codex\config.toml` on Windows). Add the
server with any one of them, after `uv tool install archicad-mcp-server` as
above.

**In the app:** open **Settings > Plugins > MCP servers** and choose **Add
server**. Choose **STDIO**, name it `archicad`, and fill in:

| Field | Value |
|---|---|
| Command to launch | the full path from `which archicad-mcp` (`where.exe` on Windows) |
| Arguments | `--mode`, `full` |
| Environment variables | `ARCHICAD_MCP_RULES_DIR` = your rules folder, if you have one |

Save, and restart the app if it asks. Use the full path, as for Claude Desktop:
an app started from the Dock or Start menu does not get your shell's `PATH`.

**With the Codex CLI:**

```bash
codex mcp add archicad --env ARCHICAD_MCP_RULES_DIR=/Users/YOU/office-rules -- ~/.local/bin/archicad-mcp --mode full
```

Leave out `--env ...` when you have no rules folder. `codex mcp list` shows what
is set up.

**Or edit `config.toml`** directly:

```toml
[mcp_servers.archicad]
command = "/Users/YOU/.local/bin/archicad-mcp"
args = ["--mode", "full"]

[mcp_servers.archicad.env]
ARCHICAD_MCP_RULES_DIR = "/Users/YOU/office-rules"
```

On Windows the command is `C:\\Users\\YOU\\.local\\bin\\archicad-mcp.exe`, with
the backslashes doubled as in JSON.

### ChatGPT on the web

ChatGPT on the web reaches only remote MCP servers, and this server has to run
on the machine that runs Archicad. The desktop app above avoids all of this.
For the web: serve over HTTP on that machine, tunnel it to a public HTTPS URL,
and add the URL as a custom MCP server.

> [!CAUTION]
> Whoever reaches that URL drives your open Archicad model: every property is
> readable, and in `full` mode elements can be edited, deleted and published.
> ChatGPT's custom MCP servers authenticate with OAuth or not at all, so this
> server adds no token of its own. Put access control in front of the tunnel
> (Cloudflare Access, ngrok's OAuth or IP restrictions), prefer `--mode
> verdicts`, and stop the server when you are done.

```bash
archicad-mcp --mode verdicts --transport http --http-port 8000   # binds to localhost only
cloudflared tunnel --url http://localhost:8000                   # or: ngrok http 8000
```

The MCP endpoint is the tunnel's public URL plus `/mcp`. In ChatGPT on the web,
open [Plugins](https://chatgpt.com/plugins), select **+**, then **Add custom MCP
server**. Name it `Archicad`, enter `https://<your-tunnel>/mcp` as the
**Server URL**, set authentication to **No authentication**, accept the risk
warning (**I understand and want to continue**) and select **Create as a
plugin**. Install the plugin, then in a chat type `@` and pick it. Developer
mode no longer has to be turned on first. A workspace admin can stop members
adding custom MCP servers.

OpenAI's [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
is an alternative to a public URL for organizations on the OpenAI Platform: its
`tunnel-client` connects out to OpenAI and passes requests to the local server,
and you choose **Tunnel** instead of a server URL in the form above.

## Tapir

Tapir is a C++ add-on that runs inside Archicad, so it has to sit in Archicad's
Add-Ons folder. The server installs it:

```bash
archicad-mcp install-tapir --dry-run
```

That lists every Archicad on the computer and the Tapir each one has, downloads
the pinned Tapir release for each, checks every file's sha256 against the value
committed in this repository, and says what it would do. Without `--dry-run` it
shows the same plan and asks before writing anything. Restart Archicad
afterwards. From the Claude Desktop extension, which puts no command on your
PATH, ask Claude to run the `install_tapir` tool instead: a dry run first, then
`confirm=true` to write.

| Flag | What it does |
|---|---|
| `--archicad 30` | Only this Archicad version (repeatable). |
| `--dry-run` | Download and check, write nothing. |
| `--replace` | Replace an existing Tapir (see below). |
| `--yes` | Answer the prompts, for scripts. Never implies `--replace`. |
| `--from-file PATH` | A release file you downloaded yourself (with one `--archicad`); still checked. |
| `--latest` | The newest Tapir release instead of the pinned one, checked against GitHub's sha256. |
| `--add-ons-folder PATH` | An Add-Ons folder it does not find on its own (with one `--archicad`). |

**An existing Tapir is never touched by default.** It is listed with its path,
its date and whether it is identical to the pinned release, and skipped. With
`--replace` (or `replace_existing=true`) it is moved, never deleted, to
`~/Library/Application Support/archicad-mcp/tapir-backups/AC<version>-<date>/`
(`%LOCALAPPDATA%\archicad-mcp\tapir-backups\` on Windows), with a `backup.json`
saying where each piece came from. A custom Tapir build loses its own commands
when it is replaced. A Tapir that Archicad loads from another folder through
Add-On Manager is left alone; remove it there first.

Tapir goes into `Add-Ons/Tapir/`, where Tapir's own installer puts it, so
Tapir's **Check for Updates** keeps working.

**When the Add-Ons folder needs administrator rights:** on macOS the system
password dialog appears. On Windows, where Archicad lives under Program Files,
the result gives the exact command to run from a terminal opened as
administrator, plus the steps to hand to IT. Before moving an old Tapir aside,
the installer checks that it can create entries in every folder it touches, so a
folder that lets the old copy out but refuses the new one changes nothing. The
.apx is copied in rather than moved, so it takes the folder's permissions.

An install from an administrator terminal with 0.12.0 could leave an .apx that
Archicad cannot open: Add-On Manager says you don't have permission to open the
file, and `list_instances` says Tapir is there but not loaded. Reset its
permissions from PowerShell run as administrator, then restart Archicad:

```powershell
icacls "C:\Program Files\Graphisoft\Archicad 29\Add-Ons\Tapir" /reset /T /C
```

**By hand:** download `TapirAddOn_AC<version>_Mac.zip` or
`TapirAddOn_AC<version>_Win.apx` for your Archicad version from the
[Tapir 3.1.0 release](https://github.com/ENZYME-APD/tapir-archicad-automation/releases/tag/3.1.0),
unzip it (macOS) or copy it (Windows) into `Add-Ons/Tapir/` inside the Archicad
folder, and restart Archicad.

The bundled command definitions come from Tapir 3.1.0. A newer add-on than the
definitions is fine; a tool that needs a newer Tapir than the one installed
refuses before sending anything and names both versions.

## Check it works

With Archicad open, ask the client to **list Archicad instances**. `list_instances`
reports the port, version, open project and whether Tapir answered, and a
`tapir_hint` naming the file to install when Tapir is missing or too old. If no
Archicad is found, see [Known issues: connection](known-issues.md#connection).

If the client shows no tools at all, the server never started. Read the log; the
server writes what it found to stderr on startup, which Claude Desktop keeps:

```bash
tail -20 ~/Library/Logs/Claude/mcp-server-archicad.log   # %APPDATA%\Claude\logs on Windows
```

```
archicad-mcp: mode=full, 12 rules loaded
archicad-mcp: Archicad 29 (build 5101) on port 19723, project 'Sample', Tapir 1.8.0
```

No line at all means the server did not start. Otherwise the line says whether
Archicad is running (tools connect on demand once it is) and, when Tapir is
missing, which tools degrade and the install command.

## Configuration

| Flag | Env var | Default | What it does |
|---|---|---|---|
| `--mode` | `ARCHICAD_MCP_MODE` | `full` | `full` or `verdicts` (below) |
| `--rules-dir` | `ARCHICAD_MCP_RULES_DIR` | bundled examples | Folder of YAML rule files |
| `--port` | n/a | auto-detect `19723`-`19743` | Pin when several Archicads run at once |
| `--transport` | `ARCHICAD_MCP_TRANSPORT` | `stdio` | `stdio` for Claude Desktop, Claude Code, the ChatGPT desktop app and Codex; `http` (Streamable HTTP at `/mcp`) for ChatGPT on the web and other remote clients |
| `--host` | n/a | `127.0.0.1` | Bind address, `--transport http` only |
| `--http-port` | n/a | `8000` | Listen port, `--transport http` only. Not the Archicad port |
| `--enable-scripts` | `ARCHICAD_MCP_SCRIPTS` | off | Expose `run_script` and `apply_changeset` ([Scripting](scripting.md)) |
| `--no-forms` | `ARCHICAD_MCP_FORMS` | on | Ask you in forms (project picker, save before a property read on Archicad 29). Off with `--no-forms` or `ARCHICAD_MCP_FORMS=false` (also `0`, `no`, `off`); the extension's **Ask in forms** setting sets it |
| `--confirm-forms` | `ARCHICAD_MCP_CONFIRM_FORMS` | off | Also ask in a form before a confirm-gated tool commits. On with `--confirm-forms` or `ARCHICAD_MCP_CONFIRM_FORMS=true` (also `1`, `yes`); the extension's **Confirm changes in forms** setting sets it. Needs forms on and a client that shows them |
| n/a | `ARCHICAD_MCP_MAX_PROPERTY_ELEMENTS` | `5000` | Refuse property reads spanning more elements than this |

| `--mode` | Tools exposed |
|---|---|
| `full` (default) | Everything: QA, the element tools and the API gateway. |
| `verdicts` | The 9 QA tools only: rule ids, counts and failing GUIDs, with no project name from `list_instances`. Element counts still reach the model, layer names too with `include_layer_story=true`. |

### The rules folder

The server loads rules from one folder. The bundled examples load only when none
is set.

| Install | Where to set it |
|---|---|
| Claude Desktop extension | The extension's settings: **Settings > Desktop app > Manage** next to Extensions (older versions: **Settings > Extensions**) > Archicad > **Office rules folder** |
| Manual install + Claude Desktop | `"env": { "ARCHICAD_MCP_RULES_DIR": "/absolute/path" }` in `claude_desktop_config.json`, as above |
| Claude Code | `claude mcp add archicad -e ARCHICAD_MCP_RULES_DIR=/absolute/path -- archicad-mcp --mode full` |
| ChatGPT desktop app, Codex | **Environment variables** in the app's server form, `--env` for `codex mcp add`, or `[mcp_servers.archicad.env]` in `config.toml`, as above |
| Any shell | `archicad-mcp --rules-dir /absolute/path`, or export `ARCHICAD_MCP_RULES_DIR`. The flag wins. |

Use an absolute path; a relative one resolves against wherever the client
started the server. The startup line in the log says where the rules came from
and how many loaded, and `list_rules` returns the same plus any file that failed
to parse:

```
archicad-mcp: mode=full, 1 rule loaded from /Users/YOU/office-rules
archicad-mcp: mode=full, 3 bundled example rules loaded (no rules directory set)
```

A low count from the right folder usually means the file still holds the
commented-out templates it ships with. See [Writing rules](rules.md).
