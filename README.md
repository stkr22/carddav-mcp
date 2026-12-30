# carddav-mcp

An [MCP](https://modelcontextprotocol.io) server that gives an LLM agent safe access to a
[CardDAV](https://datatracker.ietf.org/doc/html/rfc6352) address book (Nextcloud, Radicale, Baikal, SOGo, Fastmail,
mailbox.org, iCloud, ...) over Streamable HTTP or stdio.

## What it does differently

- **A listing stays cheap.** `list_contacts` asks the server for a dozen named properties instead of whole cards, which
  is the difference between kilobytes and megabytes once photos are involved.
- **Writing reads first and never rebuilds.** A CardDAV `PUT` replaces the whole card, so changes are applied to the card
  as stored. A photo or an `X-` property that this server doesn't know survives. Every write carries the card's ETag, so
  a change made elsewhere in the meantime is reported and not overwritten.
- **Both kinds of groups.** It reads `KIND:group` (vCard 4) and Apple's `X-ADDRESSBOOKSERVER-KIND`, and writes the one the
  address book already uses. A group of the other kind would be invisible in the client you look at.
- **A birthday keeps the year it has, and no more.** `BDAY:--0415` is 15 April, year unknown. It is neither dropped nor
  given an invented year.
- **Contacts are treated as somebody else's writing.** Text from cards is cleaned, marked and checked for known injection
  shapes. A card claiming that a bank's number has changed is reported as a claim.
- **A person is asked before anything irreversible**, in a dialog the model cannot answer. Clients without dialogs get a
  two-call token instead ([docs/approval.md](docs/approval.md)).

## Tools

| | |
|---|---|
| Address books | `list_address_books`, `get_server_info` |
| Contacts, reading | `list_contacts`, `get_contact`, `search_contacts`, `upcoming_dates`, `get_contact_photo`, `export_contacts`, `list_changes` |
| Contacts, writing | `create_contact`, `update_contact` 👤, `delete_contact` 👤, `move_contact` 👤 |
| Groups | `list_groups`, `get_group`, `create_group`, `update_group` 👤, `delete_group` 👤 |

👤 asks a person first. Parameters and answers: [docs/tools.md](docs/tools.md).

18 tools are a lot of context. `CARDDAV_ALLOW_TOOLS=essential` offers six, and `CARDDAV_READ_ONLY=true` only those that
read.

## Run it

```bash
cp .env.example .env     # fill in CARDDAV_URL, CARDDAV_USERNAME, CARDDAV_PASSWORD, MCP_API_KEYS
docker run --rm -p 8000:8000 --env-file .env ghcr.io/stkr22/carddav-mcp
claude mcp add --transport http carddav http://localhost:8000/mcp --header "Authorization: Bearer <token>"
```

The image is built for `linux/amd64` and `linux/arm64`, runs as user 1001 and needs no writable file system.
`GET /healthz` answers `ok` without a token.

For a client that starts the server itself:

```bash
claude mcp add carddav -e CARDDAV_URL=https://dav.example.net -e CARDDAV_USERNAME=you -e CARDDAV_PASSWORD=app-password \
  -- uvx --from git+https://github.com/stkr22/carddav-mcp carddav-mcp --stdio
```

All settings, and the URLs of common providers: [docs/configuration.md](docs/configuration.md).

## Not offered, on purpose

- **Creating or deleting an address book.** One mistake would remove every contact in it.
- **Bulk import and merging duplicates.** One wrong argument would become hundreds of cards, and which of two records is
  current is a judgement about people.
- **Fetching a photo stored as a link.** The address was chosen by whoever wrote the card.
- **Calendars.** That is [caldav-mcp](https://github.com/stkr22/caldav-mcp).

## Documentation

[Configuration](docs/configuration.md) · [Tools](docs/tools.md) · [Asking a person](docs/approval.md) ·
[Security](docs/security.md) · [Troubleshooting](docs/troubleshooting.md) · [Development](docs/development.md)

## License

[GPL-3.0](LICENSE). A Python rewrite of a project by Willi Thiel; the parts that come from it are under the
[MIT license](LICENSE-MIT).

Version 0.5.0 and earlier were released under the MIT license and stay available under it.
