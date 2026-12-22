# Adding a feed

```sh
uv sync --locked --extra dev --extra cloud
uv run rawvault new-feed synthetic_archive --pattern paginated_api
```

The scaffold creates `config/feeds/synthetic_archive.yaml` and
`src/rawvault/feeds/synthetic_archive.py`. Use a feed ID matching
`^[a-z][a-z0-9_]{1,48}$`. Feed declarations default to disabled in the
template. Add a miniature fixture in `tests/fixtures/<feed_id>/` and a test
in `tests/feeds/test_<feed_id>.py` with entirely synthetic records.

| Pattern | Adapter behavior |
| --- | --- |
| `direct_file` | Yield a known file or parse bounded metadata to discover the current file. |
| `directory_index` | Call `ctx.get_text()` with robots enforcement and select approved links. |
| `multi_step_download` | Discover stable IDs first, then request a short-lived ticket in `resolve()`. |
| `paginated_api` | Traverse the documented cursor or page sequence and reject loops. |

Export `ADAPTER` with `discover(ctx)`, `resolve(ctx, target)`, and
`post_check(ctx, target, path)`. Use stable logical resource IDs as conditional
state keys. Keep authentication in declared environment variables and use
`ctx` for every network request. Read only the provided staging path during
post-checks. A publisher-defined compact sentinel can set
`PostCheckResult.expect_size_drop` after a structural check. The core keeps
its actual size and excludes it from the normal size baseline.

Declare exact approved HTTPS hosts, including any verified redirect
destination. Keep robots enabled for HTML discovery. Put the public API or
bulk-download permission in `api_authorized` where the pattern requires it.
Set a minimum and maximum probe interval, byte ceilings, provenance keys,
license and PII caveats. `change_warn_hours` controls informational lag.
Use a periodic full-fetch backstop only for compact payloads with signals
that can miss silent edits. Global settings also cap payload bytes.

```sh
uv run ruff check
uv run ruff format --check
uv run mypy src tests
uv run rawvault validate-feeds
uv run pytest -q -m 'not live'
uv run rawvault check-connections --feed synthetic_archive --format json
```

Enable the feed in YAML after checking publisher policy, size, access, and
retention. The poller builds its matrix from `due-feeds`. A feed
with `license_review_required: true` needs operator review before scheduled
ingestion. Keep synthetic fixture and source changes in the commit.
