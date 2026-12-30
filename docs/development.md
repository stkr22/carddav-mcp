# Development

Open the repository in the dev container. It has uv, the git hooks, Claude Code and two CardDAV servers for the
integration suite. Without it, use a uv that satisfies `required-version` in `pyproject.toml`.

```bash
uv sync --group dev
uv tool run prek install                    # git hooks
cp .env.example .env
uv run --env-file .env carddav-mcp          # http://localhost:8000/mcp
```

## Checks

```bash
uv run ruff check --fix . && uv run ruff format . && uv run ty check
uv run pytest tests/unit                    # no network
uv run pytest tests/integration             # Radicale and Baikal
```

## Integration tests

The unit tests check that the server speaks CardDAV the way its author understood it. Only a real server can disagree,
and they disagree a lot: XML prefixes, the form of hrefs, error preconditions, line endings inside a card.

- **Radicale** covers every tool once, in one story: the contact that is created is the one that is then changed, moved
  and deleted. Where it matters, the stored `.vcf` is read back over plain HTTP, because asking `get_contact` only proves
  that the server agrees with itself.
- **Both** then run the same tests where servers differ. Baikal is sabre/dav, like many hosted services: `/dav.php` in
  every path, lowercase XML prefixes, `&#13;` for the line endings of a card, vCard 3.0 and 4.0, its own collation rules.

In the dev container both are running. Elsewhere:

```bash
docker compose -f tests/integration/compose.yml up -d --wait
uv run pytest tests/integration
docker compose -f tests/integration/compose.yml down -v
```

If a server doesn't answer, its tests are skipped. With `CARDDAV_REQUIRE_INTEGRATION=1`, as in CI, they fail. The suite
deletes contacts, so it refuses any host but loopback and the two services.

## Releases

release-please opens a release PR from the conventional commits on `main`. Merging it creates the GitHub release, which
publishes `ghcr.io/stkr22/carddav-mcp`. The repository needs the secrets `APP_ID` and `APP_PRIVATE_KEY`.

The release PR runs only the lockfile check and the container build (`scope` in `.github/workflows/ci.yml`), because
the code on `main` already passed the full CI. This relies on the ruleset for `main`: changes only through a PR that is
up to date, with `ci-ok` as the required check.
