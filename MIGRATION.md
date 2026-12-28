# Translating carddav-mcp from TypeScript to Python

Temporary: the last step deletes this file. Everything around the code is done: dev container, CI, image, docs, dependency
file. What is missing is `src/carddav_mcp/` and the tests.

## The goal

The same server in Python. Every tool, parameter, default, limit, check, note and error message keeps its behaviour. Most
of the odd-looking code fixes a real bug, and the comment next to it says which. Read the comment before simplifying, and
carry the reason over. This is a translation and not a redesign: write idiomatic Python, but if you want to change
behaviour, write it down for the user instead.

## References

- **`.legacy/`** (not in git): version 0.3.0, installed and built. Its 684 unit tests and its Radicale suite pass in the
  dev container. If it is missing, run the `legacy-reference` command
  from `.devcontainer/devcontainer.json`. Never edit its `src/` and `test/`. The most telling tests are
  `test/{findings,review,second-review,hardening,edges}.test.ts`: they pin bugs found in reviews.
- **`.legacy/node_modules/mcp-approval`, `mcp-tool-allowlist`, `mcp-internal-hosts`**: small libraries with no Python
  version. Their behaviour is part of this server, so translate what is used. Only their compiled code is there, but
  without the comments removed.
- **[stkr22/caldav-mcp](https://github.com/stkr22/caldav-mcp)**: the sibling in Python, and the model for layout and style
  (`config`, `catalogue`, `toolfilter`, `httpauth`, `sanitize`, `results`, `errors`, `tools/`). It uses `fastmcp`.
- **[stkr22/travel-time-mcp](https://github.com/stkr22/travel-time-mcp)**, `server.py`: how to use the official `mcp` SDK
  (`MCPServer`, `streamable_http_app`, bearer auth, `/healthz`). Use this SDK, not `fastmcp`.
  Both can be read through the GitHub MCP server, and copies are in `.legacy/siblings/` unless `.legacy/` was rebuilt.
- `docs/`: already describes the finished Python server. If code and docs disagree, `.legacy/` decides.

## Fixed points

1. **Tools**: 18 names, parameters, descriptions, annotations, output schemas, and the order in `tools/list`.
2. **Environment**: all variables in `docs/configuration.md`, with their strict or tolerant reading.
3. **HTTP** (default): `0.0.0.0:8000`, `/mcp`, `/healthz`. What `.legacy/docker/mcp-http/entrypoint.sh` and
   `test/entrypoint.test.ts` do with `MCP_API_KEYS` and `MCP_ALLOW_NO_AUTH` moves into the server.
4. **stdio**: `carddav-mcp --stdio`. Nothing but the protocol goes to stdout. The tokens are not needed.
5. **Ids** are stored by clients and must stay byte-identical (`src/entity-id.ts`).
6. The image runs as user 1001 with a read-only file system.
7. The only intended change is in `SERVER_INFO`: the website is `https://github.com/stkr22/carddav-mcp`, and the icons,
   which belonged to the original project, are gone.

## What does not translate one to one

Items marked ✓ were checked against the versions pinned here (`mcp` 2.4.1, `httpx2` 2.18.4, `pydantic` 2.14.4).

**vCard**
- ✓ `vobject` is not an option: writing a card back sorts its properties and changes the spelling of their names. That
  breaks "never rebuilds". Suggested instead: a small model of our own that keeps every content line as stored and only
  writes the lines that were changed. It replaces `ical.js`, so the traps described at the top of `src/vcard.ts` fall
  away, but its lenient reading has to be matched: `BDAY:not-a-date`, comma-separated values in 3.0 and 4.0, escaping,
  folding by octets, `VERSION` not in first place. `test/vcard.test.ts` and `test/property.test.ts` are the measure.

**XML**
- ✓ Python's parser turns a raw CRLF inside `address-data` into LF, and `&#13;` into a real CR. `.legacy` keeps the first
  and handles the second per node (`decodeXmlText`, `decodeAddressData`). `export_contacts` promises the card as stored,
  and in other nodes a character reference must not smuggle in control characters.
- A DOCTYPE is refused, no entity is resolved, and the size is limited before parsing.

**URLs**
- ✓ `new URL()` resolves `%2E%2E` and backslashes; `httpx2.URL` leaves them alone and sends them to the server as they
  are. The check that a card stays inside its address book (`resourceUrl` in `src/books.ts`) depends on this. It must hold
  for the URL that is sent *and* for how a server may read it. Same for loopback detection (`[::ffff:127.0.0.1]`,
  `127.1`).

**HTTP client**
- `trust_env=False`: otherwise proxies and `~/.netrc` from the environment apply, which they don't today.
- Redirects are never followed, except as described for `/.well-known/carddav`.
- The `httpx2` timeout is per phase. The 30 seconds of today are for the whole request, so wrap it in `asyncio.timeout`.
- Size limits count decompressed bytes while streaming.

**Arguments and answers**
- ✓ pydantic turns `"5"` into 5 and `"yes"` into true; zod refuses them. Use strict types.
- "Not given" and `null` differ: `null` removes a field. `None` as a default loses that.
- The SDK puts `Error executing tool <name>: ` in front of a raised `ToolError`. Return an error result instead, so that
  the texts stay the same.
- JSON stays compact and unescaped (`ensure_ascii=False`, no spaces), and the size limit counts UTF-8 bytes.

**Text**
- `$` also matches before a final newline (use `\Z` or `fullmatch`), and `\d`, `\w`, `int()` accept digits of other
  scripts. `str.splitlines()` and `str.strip()` know more separators than JavaScript, so split on the exact characters.
- `localeCompare` sorts `Ä` next to `A`; comparing Python strings puts it after `Z`. Pages depend on a stable order.
- `re` backtracks as well: port `test/linear-time.test.ts`.

**One process for all clients.** Today every MCP session has a process of its own. Now they share the 401 cooldown, the
remembered address books and the confirmation tokens. Check each for what one session may do to another, and never block
the event loop.

**The approval dialog** (`docs/approval.md`)
- For protocol 2026-07-28, return an `InputRequiredResult`. The SDK encrypts its state, but doesn't make it single-use or
  tie it to the exact operation: `mcp-approval` does both, so both must be ported.
- ✓ For older clients `ctx.elicit()` needs a session. A stateless HTTP app has no way back to the client, so keep HTTP
  stateful, as today (15 minutes idle).
- Look at `ctx.client_capabilities` first. A client that cannot show a dialog, or `ELICITATION=false`, gets the token.

## Suggested order

1. Text cleaning, redaction, errors, config, tool filter: pure functions, with their tests.
2. vCard, dates, filters, groups.
3. XML, HTTP client, discovery, address books, ids.
4. Results, output schemas, then the tools: first those that read.
5. Approval, then the tools that write.
6. HTTP and stdio entry points, authentication.
7. The two integration suites in Python.

Port the tests of a module together with it. Keep a list of the 684 test cases in `.legacy/test` with the Python test for
each, or the reason there is none. Commit after every step.

## How to know that it is right

- **The old integration suite, against the new server.** It talks to `dist/index.js` over stdio, so in a *copy* of
  `.legacy` replace that file with a few lines that start `/workspaces/.venv/bin/carddav-mcp --stdio` with inherited stdio (the
  harness passes on hardly any environment, so use the full path), and run
  `npx vitest run --config vitest.integration.config.ts test/integration/tools.integration.test.ts`. The Baikal suite there
  needs Docker and cannot run in the dev container.
- **Both servers side by side**: the same calls against the same Radicale and Baikal, comparing `tools/list`,
  `structuredContent` and the stored `.vcf`. Do this for odd cards too, such as those in the review tests.
- An independent review of the finished code against `.legacy/src`, file by file, looking for lost checks.

Finished when all of this passes, along with `ruff`, `ty`, the unit tests and both integration suites, and the image starts
with `--read-only`. Then:

- Remove `MIGRATION.md`, the note in `README.md`, the line in `AGENTS.md`, `/.legacy/` in `.gitignore`, and the node
  feature (with its lock entry) and `legacy-reference` in `.devcontainer/`.
- Add the file layout to `AGENTS.md`, and check `docs/` once more against the code.
- Use `feat:` for the pull request title, so that release-please makes it 0.4.0.
