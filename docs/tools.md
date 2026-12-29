# Tool reference

All 18 tools: 11 read, 7 write. `CARDDAV_READ_ONLY`, `CARDDAV_ALLOW_TOOLS` and `CARDDAV_DENY_TOOLS` reduce them, and
`CARDDAV_ALLOW_TOOLS=essential` offers the 6 marked **essential**
([choosing the tools that load](configuration.md#choosing-the-tools-that-load)).

👤 marks a tool that asks a person first. A client without dialogs gets a `confirm_token` instead
([Asking a person](approval.md)).

## What all answers have in common

- The same JSON is sent as `structuredContent` and as a text block. Every tool declares its `outputSchema`.
- Answers with address book content carry `untrusted: true` and `source: "carddav"`. `get_server_info`, `list_changes`
  and the delete tools have no such content, and no marker.
- `notes` says what a caller has to know, for example that cards were skipped or that there is another page.
- An answer has at most 400,000 bytes. If it would be larger, entries are left out, and a note says how many.
- `types` and `preferred` of a value appear only if the card has them.

## Read tools

### `list_address_books`

**List the address books** — read-only, **essential**

Every address book this server may use, with the `id` for the other tools. Always asks the CardDAV server. `withheld` is
the number of books that `CARDDAV_ADDRESSBOOKS` hides.

Takes no parameters.

### `get_server_info`

**What the connected CardDAV server can do** — read-only

What the server says about itself, and whether searching and `list_changes` really work, which is found out by trying. Run
this first when something behaves unexpectedly.

Takes no parameters.

### `list_contacts`

**List contacts** — read-only, **essential**

Short entries, sorted by name: name, organisation, title, email addresses, phone numbers, categories, birthday and
anniversary. Only these are fetched, so it stays cheap in a large address book. `total` is the number of all contacts.
`address_book` is only named when more than one book was listed.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `address_books` | string[] | no | Address books to look in. All of them by default. |
| `limit` | integer | no | Entries to return. Default `CARDDAV_MAX_CONTACTS`, at most 500. |
| `offset` | integer | no | Entries to skip. A note in the answer names the value for the next page. |
| `include` | (`"urls"` \| `"addresses"` \| `"impp"` \| `"all"`)[] | no | Further properties for each contact. `impp` is messaging. |
| `include_groups` | boolean | no | Also list group cards. Off by default, and a note says how many there are. `list_groups` reads them properly. |

### `get_contact`

**Read one contact in full** — read-only, **essential**

The whole card, including addresses, note and photo details. `other_properties` names what this server does not read. The
free text comes in a separate block that is marked as foreign, and `security` names suspicious patterns in it.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | string | yes | The id of the contact. |

### `search_contacts`

**Find contacts** — read-only, **essential**

Needs `query`, `where` or both.

**`query`** is for words. Every word must occur in one of the `fields`, so "laura meier" also finds "Meier Laura". Upper and
lower case don't matter.

**`where`** is for exact conditions `{field, op, value}` in up to three groups: **all** must match, at least one of **any**,
and **none** must not. `op` is `contains`, `equals`, `starts_with`, `ends_with`, `exists` or `missing`. The last two take no
`value`.

```json
{ "where": { "all": [{ "field": "TITLE", "op": "contains", "value": "lead" }],
             "none": [{ "field": "URL", "op": "exists" }] } }
```

- **Dates** are compared as digits, however the card writes them: `{"field": "BDAY", "op": "contains", "value": "0415"}`
  finds every 15 April. A match starts at the year, the month or the day, so `1204` does not find April 2012. For birthdays
  in the near future, use `upcoming_dates`.
- **Phone numbers** as well: `01701234567` finds `+49 170 123-4567`.

The CardDAV server filters as far as it can, and every result is checked again here. `matched_with` says who did the work:

- `server-filter`: the server did all of it.
- `server-prefilter`: the server narrowed it down, and the rest was done here.
- `client-filter`: every card was fetched and compared here. This is slow in a large address book.

Results are sorted by name. `total` is the number of all matches.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `query` | string | no | Words to look for. Up to 8 words. |
| `fields` | string[] | no | vCard properties that `query` looks in. Default `FN`, `NICKNAME`, `EMAIL`, `TEL` and `ORG`. |
| `where` | object | no | `{all?, any?, none?}`, each a list of conditions, up to 20 conditions in total. |
| `address_books` | string[] | no | Address books to look in. All of them by default. |
| `limit` | integer | no | Entries to return. Default `CARDDAV_MAX_CONTACTS`, at most 500. |
| `offset` | integer | no | Entries to skip. A note in the answer names the value for the next page. |
| `include` | (`"urls"` \| `"addresses"` \| `"impp"` \| `"all"`)[] | no | Further properties for each contact. `impp` is messaging. |

`fields` and `field` accept `UID`, `FN`, `N`, `NICKNAME`, `EMAIL`, `TEL`, `ORG`, `TITLE`, `ROLE`, `ADR`, `NOTE`,
`CATEGORIES`, `BDAY`, `ANNIVERSARY`, `URL`, `IMPP`, `REV`, `VERSION`, `KIND`, `MEMBER`, `X-ADDRESSBOOKSERVER-KIND` and
`X-ADDRESSBOOKSERVER-MEMBER`.

### `upcoming_dates`

**Upcoming birthdays and anniversaries** — read-only

Birthdays and anniversaries in a range of days, sorted by date, with the age if the card has a year. "Today" depends on the
time zone (`TZ`), which the answer names.

A year of 1604 or 0 means "no year". In a year without 29 February, such a birthday is reported on the 28th, with
`shifted_from: "02-29"`.

Only cards that have the date at all are fetched from the server; the rest is computed here.

A date without leading zeros (`1990-4-5`) is read as the day it means. A card whose date is no day of the calendar (`1990-15-04`, or words) is left out, and a note says how many there were.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `from` | string | no | First day: `"today"` (the default) or `YYYY-MM-DD`. |
| `days` | integer | no | Length of the range, including `from`. Default 7, at most 366. |
| `to` | string | no | Last day, `YYYY-MM-DD`. Instead of `days`. |
| `kinds` | (`"birthday"` \| `"anniversary"`)[] | no | Both by default. |
| `address_books` | string[] | no | Address books to look in. All of them by default. |
| `limit` | integer | no | Entries to return. Default `CARDDAV_MAX_CONTACTS`, at most 500. |
| `offset` | integer | no | Entries to skip. A note in the answer names the value for the next page. |

### `get_contact_photo`

**Fetch a contact’s photo** — read-only

The photo as an image, if it is embedded in the card, is a JPEG, PNG, GIF or WebP and has at most 512 KiB. The type is
determined from the bytes. A photo stored as a link is never fetched.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | string | yes | The id of the contact. |

### `export_contacts`

**Export contacts as vCard text** — read-only

The cards exactly as stored, for a backup or for properties that `get_contact` does not show. Needs either `ids` or
`address_book`.

Here the two forms of the answer differ. `structuredContent` has the exact cards. The text block is meant for reading: it is
cleaned and marked as foreign, and names suspicious patterns.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `ids` | string[] | no | Up to 100 contacts. |
| `address_book` | string | no | Export every card of this address book, page by page. |
| `limit` | integer | no | Entries to return. Default `CARDDAV_MAX_CONTACTS`, at most 500. |
| `offset` | integer | no | Entries to skip. A note in the answer names the value for the next page. |

### `list_changes`

**What changed in an address book** — read-only

Which cards were created, changed or deleted since a `sync_token` (RFC 6578). `list_address_books` returns the current token
of each book. Not every server supports this, and `get_server_info` says whether yours does.

If there are several pages, read all of them with the same arguments, and then continue with the `sync_token` of the first.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `address_book` | string | yes | The `id` from `list_address_books`. A full URL or the last path segment works too. |
| `sync_token` | string | no | The token of an earlier answer. Without it, every card is listed as changed. |
| `limit` | integer | no | Entries to return. Default `CARDDAV_MAX_CONTACTS`, at most 500. |
| `offset` | integer | no | Entries to skip. A note in the answer names the value for the next page. |

### `list_groups`

**List contact groups** — read-only

The groups with their number of members, both vCard 4 (`KIND:group`) and Apple's (`X-ADDRESSBOOKSERVER-KIND`). `model` says
which kind it is.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `address_books` | string[] | no | Address books to look in. All of them by default. |
| `limit` | integer | no | Entries to return. Default `CARDDAV_MAX_CONTACTS`, at most 500. |
| `offset` | integer | no | Entries to skip. A note in the answer names the value for the next page. |

### `get_group`

**Read one group, with its members** — read-only

The group and its members with name and id. `unresolved` counts members that are not in the same address book, for example
because the contact was deleted. They are listed with the reference from the card.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | string | yes | The id of the group. |

## Write tools

The contact tools refuse groups and the group tools refuse contacts, before anybody is asked. A card that was changed
elsewhere in the meantime is not overwritten or deleted, and the call ends with an error.

### Types

- **Value:** `{value, type?, types?, preferred?}`, for example `{"value": "ada@example.net", "type": "work"}`.
- **Address:** `{street?, locality?, region?, postal_code?, country?, po_box?, extended?, type?, types?, preferred?}`.
  `locality` is the city.
- **Date:** `{month, day, year?}`. Leave out a year you don't know.

### `create_contact`

**Add a contact** — write, **essential**

Adds a card. The server chooses its UID and file name. The vCard version is one the address book accepts, preferably 3.0,
which most clients understand completely.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `address_book` | string | yes | The `id` from `list_address_books`. A full URL or the last path segment works too. |
| `formatted_name` | string \| null | no | The name that clients display (`FN`). A new contact gets it from the name parts if it is left out. A card needs one, so `null` is of no use here. |
| `given_name` | string \| null | no | First name. |
| `family_name` | string \| null | no | Last name. |
| `additional_names` | string \| null | no | Middle names. |
| `name_prefix` | string \| null | no | Dr, Prof. |
| `name_suffix` | string \| null | no | Jr, PhD. |
| `nickname` | string \| null | no | Nickname. |
| `organization` | string \| null | no | Company or organisation. |
| `department` | string \| null | no | Department in the organisation. |
| `title` | string \| null | no | Job title. |
| `role` | string \| null | no | Role or function. |
| `emails` | Value[] \| null | no | Email addresses, up to 50. |
| `phones` | Value[] \| null | no | Phone numbers, up to 50. |
| `urls` | Value[] \| null | no | Web addresses, up to 50. |
| `instant_messaging` | Value[] \| null | no | Messaging addresses, up to 50. |
| `addresses` | Address[] \| null | no | Postal addresses, up to 20. |
| `birthday` | Date \| null | no | Birthday. |
| `anniversary` | Date \| null | no | Wedding or other anniversary. |
| `note` | string \| null | no | Free text, up to 8,192 characters. May have several lines. |
| `categories` | string[] \| null | no | Tags, up to 50. |
| `raw_vcard` | string | no | A complete vCard, stored as it is. Instead of the fields above, for properties they do not cover. |

### `update_contact` 👤

**Change a contact** — write, destructive, **essential**

Changes only the fields that are given. `null` removes one, and everything else on the card stays as it is.

A list replaces the stored list, so pass all entries that are to remain. An entry whose `value` is already on the card
keeps its types and label, unless `type`, `types` or `preferred` change them.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | string | yes | The id of the contact. |
| `formatted_name` | string \| null | no | The name that clients display (`FN`). A new contact gets it from the name parts if it is left out. A card needs one, so `null` is of no use here. |
| `given_name` | string \| null | no | First name. |
| `family_name` | string \| null | no | Last name. |
| `additional_names` | string \| null | no | Middle names. |
| `name_prefix` | string \| null | no | Dr, Prof. |
| `name_suffix` | string \| null | no | Jr, PhD. |
| `nickname` | string \| null | no | Nickname. |
| `organization` | string \| null | no | Company or organisation. |
| `department` | string \| null | no | Department in the organisation. |
| `title` | string \| null | no | Job title. |
| `role` | string \| null | no | Role or function. |
| `emails` | Value[] \| null | no | Email addresses, up to 50. |
| `phones` | Value[] \| null | no | Phone numbers, up to 50. |
| `urls` | Value[] \| null | no | Web addresses, up to 50. |
| `instant_messaging` | Value[] \| null | no | Messaging addresses, up to 50. |
| `addresses` | Address[] \| null | no | Postal addresses, up to 20. |
| `birthday` | Date \| null | no | Birthday. |
| `anniversary` | Date \| null | no | Wedding or other anniversary. |
| `note` | string \| null | no | Free text, up to 8,192 characters. May have several lines. |
| `categories` | string[] \| null | no | Tags, up to 50. |
| `raw_vcard` | string | no | A complete vCard that replaces the card. What is not in it is lost, but the stored UID is kept. |
| `confirm_token` | string | no | Only for clients without dialogs: the token from the refusal of the same call. |

### `delete_contact` 👤

**Delete a contact** — write, destructive

Deletes a card. This cannot be undone.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | string | yes | The id of the contact. |
| `confirm_token` | string | no | Only for clients without dialogs: the token from the refusal of the same call. |

### `move_contact` 👤

**Move a contact to another address book** — write, destructive

Copies the card and then deletes the original. If that fails, the contact exists twice, and a note says so. The contact gets
a new id, and groups in the old address book no longer find it.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | string | yes | The id of the contact. |
| `destination` | string | yes | The address book to move it to. |
| `confirm_token` | string | no | Only for clients without dialogs: the token from the refusal of the same call. |

### `create_group`

**Create a contact group** — write

Creates a group of the kind the address book already uses, because clients often show only one of them. In a book without
groups, the vCard version decides.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `address_book` | string | yes | The `id` from `list_address_books`. A full URL or the last path segment works too. |
| `name` | string | yes | Name of the group. |
| `note` | string | no | Free text. |
| `members` | string[] | no | Ids of the contacts in it, up to 500. They must be in the same address book. |

### `update_group` 👤

**Rename a group or change who is in it** — write, destructive

Changes the name, the note or the members. The contacts themselves stay as they are.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | string | yes | The id of the group. |
| `name` | string | no | New name. |
| `note` | string \| null | no | New note. `null` removes it. |
| `add_members` | string[] | no | Ids of contacts to add. |
| `remove_members` | string[] | no | Ids of contacts to remove from the group. |
| `set_members` | string[] | no | Ids of exactly the contacts that are to be in the group. Not together with the two above. |
| `confirm_token` | string | no | Only for clients without dialogs: the token from the refusal of the same call. |

### `delete_group` 👤

**Delete a contact group** — write, destructive

Deletes the group card. The contacts in it stay. This cannot be undone.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | string | yes | The id of the group. |
| `confirm_token` | string | no | Only for clients without dialogs: the token from the refusal of the same call. |
