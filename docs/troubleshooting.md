# Troubleshooting

Start with `list_address_books`, which always asks the server, and then `get_server_info`, which tries out what the server
supports.

## The server does not start

It prints the reason and exits. Common ones:

- No `MCP_API_KEYS` over HTTP. Set it, or `MCP_ALLOW_NO_AUTH=true` if that is meant.
- A name in `CARDDAV_ALLOW_TOOLS` or `CARDDAV_DENY_TOOLS` that matches no tool. The message lists the real names.
- `CARDDAV_URL` with a query string or fragment, or with `http://` to a host that is not loopback.
- `CARDDAV_TOKEN` together with a username or password.

## No address books, or HTTP 404 or 405

`CARDDAV_URL` is probably not a CardDAV endpoint, but for example the address of the web interface. Baikal needs
`/dav.php` at the end, Nextcloud `/remote.php/dav`. See [Finding the URL](configuration.md#finding-the-url).

If books are missing, `list_address_books` says how many `CARDDAV_ADDRESSBOOKS` withholds, and which of its entries match
nothing. A display name does not work there.

## HTTP 401 from the CardDAV server

Most hosted services want an app-specific password. If you set `CARDDAV_TOKEN`, try username and password: hardly any
CardDAV server accepts a bearer token. After a refused login the server waits ten seconds before it tries again, so that
the account is not locked.

## 401 or 403 from this server

- **401:** the client sends none of the tokens in `MCP_API_KEYS`.
- **403:** the server runs without tokens, and the request comes from a web page of another origin. Set `MCP_API_KEYS`.

## A certificate is refused

For your own certificate authority, set [`SSL_CERT_FILE`](configuration.md#a-private-certificate-authority).

## A tool is missing

`CARDDAV_READ_ONLY`, `CARDDAV_ALLOW_TOOLS` or `CARDDAV_DENY_TOOLS` removed it. For the client, such a tool does not exist.

## A search is slow, or finds too little

`matched_with` in the answer says who did the filtering. `client-filter` means that every card was fetched, either because
the server cannot filter, or because CardDAV cannot express the condition, as with dates and phone numbers.

`query` needs every word to match, by default in name, nickname, email, phone and organisation. For other properties, use
`fields` or `where`.

## A listing shows less than the card holds

That is intended: a listing asks only for the most important properties. `get_contact` returns the whole card.

## A card cannot be read

Listings count such cards in a note and go on. `export_contacts` still returns them, because it does not parse them. It is
also the way to see what is wrong with one.

## A birthday has no year, or the year 1604

`BDAY:--0415` means 15 April, year unknown. That is what a phone writes when nobody entered a year, and the answer then
has no `year`. vCard 3.0 cannot express this, so there it is written with the year 1604, as other clients do. This server
reads 1604 as "no year" as well.

## A group or a member is missing

- The group may be in an address book that `CARDDAV_ADDRESSBOOKS` withholds.
- A group can only contain cards of its own address book. `get_group` counts the others as `unresolved`.
- If two cards share a UID, only the first counts as the member. The answer says so.

## A photo is refused

- It is stored as a link. This server never opens a link from a card, but `get_contact` shows the address.
- It is larger than 512 KiB. `get_contact` shows its size.
- It is no JPEG, PNG, GIF or WebP.

`export_contacts` returns the stored card with an embedded photo. A card above 8 MiB cannot be read at all.

## An approval is asked for again

The question or token expired, was already used, or the server was restarted. With several replicas, the client may have
reached another one. See [Restarts and replicas](approval.md#restarts-and-replicas).
