# WoW addon catalogue

The list of World of Warcraft addons on GitHub that
[Forever Launcher](https://github.com/dorupopacaliman/ps5-forever) uses to find,
install and update addons. It is a fork of
[layday/github-wow-addon-catalogue](https://github.com/layday/github-wow-addon-catalogue).

GitHub Actions keeps it up to date. Only `extra.json` is edited by hand.

| File | What it has | Refreshed |
| --- | --- | --- |
| `addons.csv` | Every addon: name, repository, WoW versions, folders | Daily |
| `releases.json` | The latest release of every repository: tag, day, ZIP names | Every 4 hours |
| `extra.json` | Download sources and module lists that cannot be found automatically | By hand |

## How it works

- **One row per addon.** A repository that releases several addons has a row for
  each of them. `release_tag_prefix`, `asset_name_pattern` and `folders` say
  which release, which ZIP file and which folders belong to it.
- **`addons.csv`** has what a search on GitHub finds, plus every row with a newer
  release in `releases.json`. Only the TOC files inside a ZIP are read. One that
  cannot be read keeps its old row and is tried again on a later day.
- **`releases.json`** lets the launcher check for updates without GitHub's API,
  which allows 60 requests an hour without an account.

## `extra.json`

- `sources` gives an addon of AddonForge's list a download. The key is its id
  there, the value is one of `catalogue` (a row id in `addons.csv`), `github`
  (`owner/name`) or `wowi` (a WoWInterface id). Only link what the author
  publishes, never a re-upload.
- `suites` describes an addon whose modules are released one by one, so that the
  launcher shows it as one addon.

## Running it

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

```sh
uv run python -m unittest discover -s tests
RELEASE_JSON_ADDONS_GITHUB_TOKEN=... uv run python -m cataloguer collect --merge
GITHUB_TOKEN=... python3 releases.py
```

`collect --merge --full` searches everything again instead of only what changed.

## License

[GPL-3.0](LICENSE)
