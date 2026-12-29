# AGENTS.md

MCP server for one CardDAV account: contacts, groups and photos, 18 tools. Python 3.15, uv, the official `mcp` SDK.

## Structure

- `src/carddav_mcp/` – the server
  - `app.py` (command, HTTP, stdio), `httpauth.py` (API keys), `server.py` (one MCP server for all sessions)
  - `tools/` – one module per kind of tool; `common.py` has the `@tool` decorator and `Call`, `__init__.py` the order
  - `arguments.py`, `output_schema.py` (what a tool declares), `results.py` (what it answers, size limits, errors),
    `approval.py` (dialog and token)
  - `contentline.py` (a card as its stored lines), `vcard.py` (meaning of the properties), `shape.py` (card → answer),
    `write.py` (arguments → card), `dates.py`, `groups.py`, `filter.py`
  - `davxml.py`, `client.py` (every request), `discovery.py`, `books.py` (the registry), `entity_id.py`, `entries.py`
    (listing and searching), `urls.py`
  - `sanitize.py`, `redact.py`, `text.py`, `config.py`, `catalogue.py`, `toolfilter.py`, `errors.py`
- `tests/unit/` – no network; `tests/integration/` – real Radicale and Baikal (docs/development.md)
- `docs/` – `configuration.md`, `tools.md` (the tool contract), `approval.md`, `security.md` (the threat model)

## Rules

- Tool names, parameters, environment variables, port 8000, `/mcp` and `/healthz` are used by deployments. Changing one is
  a breaking change.
- A write fetches the whole card itself, changes only the named properties and sends `If-Match` with that ETag. Never
  build one on a card from a listing: those are incomplete.
- Everything read from a card or the CardDAV server is untrusted. It is cleaned before it leaves, and never appears in an
  approval question or an error message as is.
- The server never fetches a URL that somebody else chose, and has no way to create or delete an address book.
- An id is only decoded through the address book registry, which enforces `CARDDAV_ADDRESSBOOKS`.
- Nothing is silent: cut answers, skipped cards and withheld books are said in the answer.
- A pattern that runs over foreign text must take linear time.
- Never log credentials, tokens or contacts.
- A tool change needs a test through a real MCP client and an update of `docs/tools.md`.
- The uv version is pinned in `pyproject.toml` (twice), `Containerfile` and `.devcontainer/devcontainer.json`; move them together.

## Commands

```bash
uv add 'pydantic~=2.14'
uv run ruff check --fix . && uv run ruff format . && uv run ty check    # after every task
uv run pytest
```

## Guidelines

- Document the *why*, not the *what*, and check whether documentation needs updating.
- All changes must be tested. If you're not testing your changes, you're not done.
- **Never commit to main**: work on a branch and open a pull request.
- Conventional commits, message below 300 characters, explaining the *why*. release-please derives the version from them.
