# Configuration

Everything is an environment variable. Only `CARDDAV_URL`, one pair of credentials and, over HTTP, `MCP_API_KEYS` are
required.

## The account

| Variable | Default | |
|---|---|---|
| `CARDDAV_URL` | required | Root of the CardDAV server. The URL of a single address book works too and limits the server to it. A query string or fragment is refused. |
| `CARDDAV_USERNAME`, `CARDDAV_PASSWORD` | required¹ | Most hosted services want an app-specific password. |
| `CARDDAV_TOKEN` | | Bearer token instead of username and password, for the rare server that wants one. |

¹ Unless `CARDDAV_TOKEN` is set. Setting both is refused, because the wrong guess would log in as somebody else.

Credentials are removed from the environment once read, before anything that can fail. Without them the server still
starts and lists its tools, and every call answers with setup instructions.

### Finding the URL

| Server | URL |
|---|---|
| Nextcloud | `https://cloud.example.net/remote.php/dav` |
| Baikal | `https://example.net/dav.php` |
| Radicale | `https://example.net:5232` |
| Fastmail | `https://carddav.fastmail.com` |
| mailbox.org | `https://dav.mailbox.org` |
| iCloud | `https://contacts.icloud.com` |

Google Contacts is not supported: it requires OAuth. To check a new account, call `list_address_books` first, because it
always asks the server. `get_server_info` then shows what the server supports, by trying it.

## Who may call this server

| Variable | Default | |
|---|---|---|
| `MCP_API_KEYS` | required over HTTP | One or more tokens, separated by commas. Clients send `Authorization: Bearer <token>` or `X-API-Key: <token>`. |
| `MCP_ALLOW_NO_AUTH` | `false` | `true` starts without tokens. |

Without tokens, a browser is only let in from pages of this machine, because any page the user opens could otherwise call
the server.

MCP is served at `/mcp` on port 8000, and `/healthz` stays open for probes. With `--stdio` the server talks to the client
that started it, and neither variable applies.

## What the agent can reach

| Variable | Default | |
|---|---|---|
| `CARDDAV_ADDRESSBOOKS` | every book | Address books this server may touch, separated by commas: a URL, a path or the last path segment. |
| `CARDDAV_READ_ONLY` | `false` | `true` offers only the tools that read. |
| `CARDDAV_ALLOW_TOOLS` | all tools | See below. |
| `CARDDAV_DENY_TOOLS` | | Same form, subtracted from the allowed ones. |
| `CARDDAV_MAX_CONTACTS` | `100` | Contacts a listing returns without a `limit`, 1 to 500. |

For `CARDDAV_ADDRESSBOOKS`:

- A **display name is not accepted**. Whoever shares a book chooses it, it need not be unique, and it can change.
- `list_address_books` says how many books are withheld.
- An entry that matches two books is refused, and so is the variable set to nothing: whoever wrote it meant to restrict
  something.

### Choosing the tools that load

```sh
CARDDAV_ALLOW_TOOLS=essential                            # a curated six
CARDDAV_ALLOW_TOOLS=list_contacts,get_contact,create_contact
CARDDAV_ALLOW_TOOLS=list_*                               # one * at the end
CARDDAV_DENY_TOOLS=delete_contact
```

`essential` is `list_address_books`, `list_contacts`, `get_contact`, `search_contacts`, `create_contact` and
`update_contact`. A tool that is filtered out does not exist for the client. A name that matches no tool stops the server
at startup and prints the real names, because nobody looks for a missing tool in an environment variable.

## Behaviour

| Variable | Default | |
|---|---|---|
| `ELICITATION` | `true` | `false` replaces the approval dialog with the two-call token ([approval.md](approval.md)). Without prefix on purpose: it applies to every MCP server in the same environment. |
| `TZ` | system | Decides what "today" is for `upcoming_dates`. |

### A private certificate authority

For a server with a certificate from your own authority, set `SSL_CERT_FILE` to a PEM file with that authority. It then
replaces the ones of the system. This keeps the check that `CARDDAV_INSECURE_TLS` removes.

## Lowering protection

| Variable | Default | |
|---|---|---|
| `CARDDAV_INSECURE_TLS` | `false` | `true` accepts any certificate from the configured host, including one with the wrong name. Whoever sits on the path can then read the credentials. |
| `CARDDAV_ALLOW_PLAINTEXT` | `false` | `true` allows `http://` to a host that is not loopback. Credentials and contacts then cross the network unencrypted. |

## How switches are read

A switch that **lifts** a protection needs exactly `true`: `CARDDAV_INSECURE_TLS`, `CARDDAV_ALLOW_PLAINTEXT`,
`MCP_ALLOW_NO_AUTH`. A typo leaves the protection in place. A switch that **adds** one is read tolerantly
(`1`, `yes`, `TRUE`): `CARDDAV_READ_ONLY`. `ELICITATION` is on by default, so anything but `true` or `false` stops the
server.
