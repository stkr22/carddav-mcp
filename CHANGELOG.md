# Changelog

From the next release on, release-please writes the entries from the commit messages.

## [0.5.1](https://github.com/stkr22/carddav-mcp/compare/v0.5.0...v0.5.1) (2026-12-30)


### Documentation

* the license is GPL-3.0 from this release on ([#19](https://github.com/stkr22/carddav-mcp/issues/19)) ([a2e6fed](https://github.com/stkr22/carddav-mcp/commit/a2e6fedae481a8a2523974c8baa85d6cb625e558))

## [0.5.0](https://github.com/stkr22/carddav-mcp/compare/v0.4.1...v0.5.0) (2026-12-29)


### Features

* read the settings with pydantic-settings ([#13](https://github.com/stkr22/carddav-mcp/issues/13)) ([d832937](https://github.com/stkr22/carddav-mcp/commit/d832937ca8585d2639c6710b9d70f9afdeabe490))

## [0.4.1](https://github.com/stkr22/carddav-mcp/compare/v0.4.0...v0.4.1) (2026-12-29)


### Bug Fixes

* read loosely written dates and properties with attributes ([#8](https://github.com/stkr22/carddav-mcp/issues/8)) ([16b0bc6](https://github.com/stkr22/carddav-mcp/commit/16b0bc613d6d82f38f26084ac79e25ad06f38a4c))


### Documentation

* rewrite the pages that still described the fork ([#9](https://github.com/stkr22/carddav-mcp/issues/9)) ([62a78d2](https://github.com/stkr22/carddav-mcp/commit/62a78d2751cde6b02814bef0b2587c1fe67e0175))

## [0.4.0](https://github.com/stkr22/carddav-mcp/compare/v0.3.0...v0.4.0) (2026-12-28)


### Features

* rewrite the server in Python ([#6](https://github.com/stkr22/carddav-mcp/issues/6)) ([5ec81b1](https://github.com/stkr22/carddav-mcp/commit/5ec81b1059bb9ffae0dffd46c2804d8b2f26b1c3))

## [0.3.0] - 2026-12-22

### Fixed

- Discovery gave up when the configured root answered 403, 404 or 405, instead
  of trying `/.well-known/carddav`. A network failure, on the other hand, was
  taken for "not here" and could leave the server without address books until it
  was restarted.
- Changing a vCard 4.0 card that already had a `REV` was reported as an error
  although it had been written.
- Group members whose UID is stored as `urn:uuid:…` (vCard 4.0) or contains a
  colon (Apple's `…:ABPerson`) were not resolved, not removed, or written as a
  broken reference.
- Changing one part of a name escaped the commas of the others and dropped the
  parameters of `N`; the same parameters were dropped from `ORG`.
- Changing `addresses` lost types, labels and the preferred flag, also of an
  address passed back unchanged.
- An email, phone or URL passed back as `get_contact` showed it was not always
  recognised: it lost its label, and a URL its stored credentials.
- A bare carriage return in a group's note, or in `raw_vcard`, was stored as is,
  where other readers take it for a new line of the card.
- `move_contact` left the contact in both books when the server sent no usable
  ETag. All write tools now refuse such a card, and a read-only book, before
  asking.
- `list_changes` could not go past 500 entries, said both to keep and not to
  keep the token, returned a token with `&` still escaped, and did not say when
  the server had cut its answer short.
- The first `list_changes` of a book listed cards deleted long ago (Radicale).
- `create_contact` and `update_contact` on a vCard 4.0 card answered with an
  incomplete or missing birthday or anniversary; the stored card was right.
- `get_contact` refused a card with a photo past 1 MiB, and cut a note at 2000
  characters while naming itself as the way to read the rest.
- `export_contacts` could not export a book past 16 MiB, nor get past one card
  too large for an answer.
- A phone number typed with spaces (`089 123456`) did not find `+49 89 123456`,
  and `+49 (0)89 …` was not found by its international form.
- `equals` on `N`, `ORG` or `ADR` did not match a single component.
- A search falls back to listing when the server answers `supported-filter`.

### Changed

- **`types` and `preferred` are left out where the card states none**, and
  listings leave out `revised` and `photo`.
- `list_changes` takes an `offset`; `addresses` accept `types` and `preferred`.
- `export_contacts` of a book fetches only the cards of the page.
- `create_group` without members no longer reads the whole address book twice.
- A birthday without a year on a vCard 3.0 card carries `X-APPLE-OMIT-YEAR`, so
  clients do not show 1604.
- `update_contact` says when a name changed and the displayed name did not.
- Shorter tool schemas, which every session pays for.
- Updated all dependencies and GitHub Actions.
- The Radicale integration suite runs in the dev container (`CARDDAV_TEST_URL`).

## [0.2.0] - 2026-12-22

### Fixed

- `update_group` deleted members that are not cards (`mailto:`) on any change,
  without counting them.
- `move_contact` out of a read-only book left the contact in both books.
- Changing `organization` or `department` dropped further `ORG` units.
- Replacing `emails`, `phones`, `urls` or `instant_messaging` lost labels,
  several types and the preferred flag.
- A listing trimmed to fit the size ceiling reported the untrimmed `count` and
  named an `offset` that skipped entries.
- `search_contacts` was not sorted by name, so pages could overlap.
- Groups showed `member_count: 0` in `list_contacts`.
- The placeholder birth year 1604 was reported as a year.
- A date search could match across the year and month (`1204` found April 2012).

### Changed

- **Results are compact JSON.**
- **Listings leave out `etag`, `uid`, `version` and `partial`**, and
  `address_book` when only one book was listed. `get_contact` has them.
- Phone numbers are matched by digits, whatever the spacing or prefix.
- `list_groups` and `export_contacts` take an `offset`, so a book of more than
  500 cards can be exported in full.
- `emails`, `phones`, `urls` and `instant_messaging` accept `types` and
  `preferred`.
- `get_server_info` no longer reads the whole first address book to probe it.
- Several address books are queried in parallel, and an export by id uses
  `addressbook-multiget`.
- `list_contacts` no longer claims to report whether a photo is present.

### Security

- Updated `cross-spawn`, `ws`, `vite` and `supergateway` (4.5.0) for published
  advisories.
- Moved the `node:26-alpine` base image to its current build and
  upgraded its `busybox` (CVE-2026-124747).
- The image is scanned before it is pushed.

### Added

- **`search_contacts` takes a `where` filter.** Conditions are
  `{field, op, value}` with `op` one of `contains`, `equals`, `starts_with`,
  `ends_with`, `exists` or `missing`, grouped as `all` (every one), `any` (at
  least one) and `none` (no one). Any property the server names can be used —
  `BDAY`, `ANNIVERSARY`, `URL`, `IMPP`, `TITLE`, `NOTE`, `ROLE` … — where the
  old `fields` list stopped at ten. `query` and `where` can be combined.
  What the wire format can say is sent to the server (`allof` or `anyof`
  filters, `is-not-defined`, `match-type`); a negation or a date comparison
  is not, and `matched_with` reports `server-prefilter` or `client-filter`
  for those. Whatever comes back is always checked again here.
- **A date is compared as digits.** `{field: "BDAY", op: "contains",
value: "0415"}` finds 15 April whether the card says `19900415`, `1990-04-15`,
  `--0415` or `--04-15`. Dates are never sent to the server as text, because
  the stored spelling differs between clients.

- **`list_contacts` and `search_contacts` show the birthday and the
  anniversary.** They were only visible through `get_contact`, so finding a
  birthday meant fetching every card. Both are small, so they are always
  there.
- **`include` on `list_contacts` and `search_contacts`** adds `urls`,
  `addresses`, `impp` or `all` per contact, and retrieves only those from the
  server. Left out, a listing stays as narrow as before.
- **`offset` on both**, so the next page is a call instead of a larger
  `limit`, and **`total`** in the answer: how many matched before `limit` and
  `offset`. Search results are now sorted by name, as listings were, so a
  page boundary means something.

- **`upcoming_dates`, a new read tool.** Birthdays and anniversaries inside a
  window — `from` (default today) plus `days` (default 7, counting `from`) or
  `to` — sorted by date, with the age or the years when the card states a
  year. CardDAV has no date filter and a birthday is stored in four
  spellings, so the server is only asked for cards that have the date and the
  calendar arithmetic runs here: month and year ends, and 29 February, which
  is observed on 28 February in a year without one (`shifted_from` says so).
  The year 1604, which clients use for "no year", is not reported as a birth
  year. Today is read in the process's `TZ`, which the answer names. The tool
  is **not** part of the `essential` preset, and with `CARDDAV_ALLOW_TOOLS`
  set it is registered only when named.

- **The Streamable HTTP image requires a bearer token.** `MCP_API_KEYS` takes
  one or more comma-separated tokens; `/mcp` answers 401 without
  `Authorization: Bearer <token>`, and `/healthz` stays open for the probes.
  The container refuses to start without the variable unless
  `MCP_ALLOW_NO_AUTH=true`, so it cannot run open by accident. This is a
  breaking change for a deployment of this image that relied on the network
  policy alone: set `MCP_API_KEYS`, or the opt-out, before upgrading.

### Changed

- **`query` is split into words and every word must match**, in any of the
  searched fields, so "Laura Meier" finds a card stored as "Meier Laura".
  Every card a phrase matched still matches. `query` is now optional when
  `where` is given.
- `matched_with` can also be `server-prefilter`.
- The HTTP image's gateway moves to supergateway 4.3.0 with zod overridden to
  4.x, which clears the high-severity advisories in the pinned 4.2.1 tree
  (MCP SDK request limits and message routing, zod memory exhaustion) that
  failed the container scan. Development dependencies are brought up to date.
- The truncation note names the `offset` of the next page.
- Require Node.js 24 or newer. CI tests the latest 24 and 26 LTS releases; Node 22 is no longer supported.

- **CI and publishing follow the fork.** Removed the `publish` job that pushed
  to the original project's registry and failed on
  every push to `main`, the npm and MCP-registry release, and the
  `dependency-review` job, which needs the dependency graph that a fork does not
  have; `npm audit`, the container scan and Dependabot cover the tree. A
  release tag now creates a GitHub release from this changelog and builds the
  image under its own version (`X.Y.Z`, `X.Y`, `latest`); a push to `main`
  builds only `main` and `sha-<commit>`, so a version tag is no longer
  overwritten by later commits. Dependabot also watches `docker/mcp-http`. The
  docs workflow, which published to the upstream project's domain, is removed;
  `docs/` stays, because the tool reference is checked against the catalogue by
  a test.

### Fixed

- **A match on a property the listing does not fetch is no longer dropped.**
  `search_contacts` accepted `NOTE` and `ROLE` but re-checked results against a
  card that did not carry them, so the local pass discarded every server match
  on them. The search now retrieves the properties it searches on.

## 0.1.4 and older

Released by the original project this one started from; see `LICENSE` and the git history.

[0.3.0]: https://github.com/stkr22/carddav-mcp/releases/tag/v0.3.0
[0.2.0]: https://github.com/stkr22/carddav-mcp/releases/tag/v0.2.0
