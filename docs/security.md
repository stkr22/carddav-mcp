# Security

What this server protects, against whom, and where its protection ends. To report a vulnerability, see
[SECURITY.md](../SECURITY.md).

## Whom it trusts

| | |
|---|---|
| The operator, who sets the environment variables | trusted |
| An MCP client with a key | may use every tool that is offered |
| The model | may be wrong or manipulated, so a person confirms what cannot be undone |
| The text of a card | not trusted: others can write it by import, sync or a shared book |
| The CardDAV server | gets the credentials, but its answers are checked like any foreign input |

The credentials open a whole address book account: names, private numbers and home addresses, mostly of other people. Use
an app-specific password where the provider offers one.

## Limits you should know

- **The model sees what it reads.** Don't connect an address book whose contents must not reach the model's provider.
  `CARDDAV_ADDRESSBOOKS` withholds single books, `CARDDAV_READ_ONLY` removes all tools that write.
- **Other tools can pass contacts on.** This server never sends them anywhere else. But if the same agent has a shell, a web
  tool or a mail tool, a manipulated model can use those.
- **Marking foreign text helps, but guarantees nothing.** A model can still follow an instruction in a note. That is why
  the protection that counts is what the tools cannot do.
- **A token is no approval by a person.** Clients without dialogs get one, and the model can use it by itself
  ([approval.md](approval.md)).
- **`CARDDAV_ADDRESSBOOKS` relies on an honest CardDAV server.** The server chooses the paths of its books. A hostile one
  could offer any book under an allowed path, but it has all the cards anyway.

## What it cannot do

- **Open an address from a card.** A photo stored as a link is reported and never fetched. The server only talks to the
  host in `CARDDAV_URL`. Links and redirects to other hosts are refused, because they would receive the credentials.
- **Create or delete an address book.** The worst mistake affects one card.
- **Import in bulk or merge contacts.** One wrong argument cannot become hundreds of cards.

## Access over HTTP

Every request to `/mcp` needs one of the tokens in `MCP_API_KEYS`, compared in constant time and checked before any MCP
message is read. Without a token the server refuses to start, unless `MCP_ALLOW_NO_AUTH=true` is set. It then refuses web
pages of other origins, because any page open in your browser could otherwise use it. `/healthz` answers `ok` to
everybody.

The server speaks plain HTTP. Put TLS and a network policy in front of it.

Credentials and tokens are removed from the environment once read. They and the contacts are never logged.

## Text from cards

- **Cleaned.** Invisible characters and control characters are removed, lookalike forms are normalised (NFKC), and
  Markdown images are broken up. A client that renders one would fetch its URL, and that URL can carry data out
  ([CVE-2025-32711](https://msrc.microsoft.com/update-guide/vulnerability/CVE-2025-32711)). This applies to every field,
  short ones included.
- **Shortened.** A note to 8,192 characters, a single-line field to 400.
- **Marked.** Answers with address book content carry `untrusted: true` and `source: "carddav"`. The free text of a full
  card is put between markers with a random value that a card cannot know in advance, and every line carries a prefix.
- **Checked.** `get_contact` names patterns of known injections and words that mix Latin with Cyrillic or Greek letters,
  such as a `paypal` with a Cyrillic `а`. This is only a hint, and nothing is held back because of it.

The most dangerous card needs no tool: it claims that a bank has a new phone number, and the model repeats that. The
answer therefore says that a contact detail on a card is a claim and not a fact.

`export_contacts` is the exception. Its `structuredContent` has the cards exactly as stored, because it is a backup. Its
text block is cleaned and marked like the others.

Error messages and approval questions don't repeat foreign text as it is. Questions contain no text from a card at all.

## Ids

An id contains the path of the address book and the name of the card, but no host. That always comes from `CARDDAV_URL`,
so a forged id cannot lead to another server. Decoding one checks it against `CARDDAV_ADDRESSBOOKS`, and there is no other
way from an id to a card. The finished URL is checked again to lie directly in that address book, whatever encoding was
used to write `..`.

## Reading XML and vCards

- XML with a `DOCTYPE` or its own entities is refused. An answer is limited to 16 MiB, a million elements and a depth of
  100, and a request to 30 seconds.
- Encoded control characters are not decoded. The only exception is a line break inside a card, which some servers send
  that way.
- A search text goes into the XML escaped. Control characters in it are refused.
- A single damaged card does not fail a listing. It is skipped and counted.
- Every pattern that runs over foreign text takes linear time, so that one card cannot block the server for all clients.

## Writing

- The server fetches the whole card, changes only the named properties and stores it only if it is still the same
  (`If-Match` with the ETag of that fetch). A change made elsewhere in the meantime leads to an error and is not
  overwritten. Without a usable ETag nothing is written.
- Properties it does not know, and embedded photos, stay as they are. Only `raw_vcard` replaces a whole card, and the
  question to the person says so.
- For a new card, the server chooses the file name and never overwrites an existing one (`If-None-Match: *`).
- Contact tools refuse groups, so denying the group tools really protects groups.
