# INSTALL_FOR_AGENTS.md — Zero-Friction SpineOS v2 Setup

If a human asked you to install or connect **SpineOS v2**, follow these exact steps. Keep your replies to the user brief and plain English unless they ask for technical output.

---

## Step 1: Check Prerequisites & Install

1. Confirm Python 3.11+ and `uv` (or `pip`) are available:
   ```bash
   python3 --version
   which uv || pip --version
   ```
2. From the `spineOS` repository root, create a virtual environment and install SpineOS v2:
   ```bash
   uv venv .venv
   uv pip install --python .venv/bin/python -e ".[dev]"
   ```
   *(If `uv` is not installed: `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"`.)*
3. Verify the installation:
   ```bash
   .venv/bin/spineos --help
   ```

---

## Step 2: Initialize a Workspace Group

Ask the user for:
- A short workspace/group name (e.g. `acme`, `research`, `personal`)
- Their email or actor name (e.g. `alice@acme.com`)
- Optional domain rulepack: `starter` (default), `fintech-sarb`, or `science-google`

Then run:
```bash
.venv/bin/spineos --data-dir .spine_data group init <group_id> \
  --owner <owner_email_or_actor> \
  --rulepack starter \
  --url http://127.0.0.1:8420
```

Save the returned `owner_token` (`spn_...`) and `agent_token` (`spn_...`) safely outside Git (for example in `~/.config/spineos/v2/profiles.json` via `spineos profile set`). Never print secrets into tracked repository files.

---

## Step 3: Start the Server

Choose the topology the user wants:
- **Solo on this machine:**
  ```bash
  .venv/bin/spineos --data-dir .spine_data serve --host 127.0.0.1 --port 8420
  ```
- **Reachable from other devices on home/office Wi-Fi:**
  ```bash
  .venv/bin/spineos --data-dir .spine_data serve --host 0.0.0.0 --port 8420
  ```

Verify health:
```bash
curl -fsS http://127.0.0.1:8420/healthz
```

---

## Step 4: Connect AI Clients (MCP or Zero-Context Chat)

### Option A — Remote Streamable HTTP MCP (Claude Code, Antigravity, Cursor, Codex)
- **Claude Code (one command):**
  ```bash
  claude mcp add --transport http --scope user spineos http://127.0.0.1:8420/mcp \
    --header "Authorization: Bearer <SPN_OR_SPU_TOKEN>"
  ```
- **Generic `mcp_config.json` (Antigravity / Cursor / Codex):**
  ```json
  {
    "mcpServers": {
      "spineos": {
        "type": "http",
        "url": "http://127.0.0.1:8420/mcp",
        "headers": {
          "Authorization": "Bearer <SPN_OR_SPU_TOKEN>",
          "X-Spine-Delegated-Actor": "agent:assistant"
        }
      }
    }
  }
  ```

### Option B — Zero-Install Browser Sign-In (Any New Chat or Non-Technical User)
Tell the user to open any new chat and paste:
> Connect to SpineOS at `http://<server-host>:8420` and help me get started.

The server's root boot card (`GET /`) automatically walks the chat through 1-click browser sign-in (`/login`), workspace discovery, Playbooks, and project status.

---

## Step 5: Open the Human Web Dashboard

Give the user the built-in Web Dashboard URL so they can browse workspaces, read Playbooks, and approve gates or proposals visually:
- `http://<server-host>:8420/app`
