# WoW addon catalogue

The list of World of Warcraft addons on GitHub that
[Forever Launcher](https://github.com/dorupopacaliman/ps5-forever) uses to find,
install and update addons. It is a fork of
[layday/github-wow-addon-catalogue](https://github.com/layday/github-wow-addon-catalogue).

GitHub Actions keeps it up to date. Only `extra.json` is edited by hand.

| File | What it has | Refreshed |
| --- | --- | --- |
| `addons.csv` | Every addon: name, repository, WoW versions and, where known, folders | Daily |
| `releases.json` | The latest release of each repository that has a usable one: tag, day, ZIP names | Every 4 hours |
| `extra.json` | Download sources and module lists that cannot be found automatically | By hand |
| `catalogue-state.json` | When `addons.csv` was last refreshed | Daily |

## How it works

- **One row per addon.** A repository that releases several addons has a row for
  each of them. Where needed, `release_tag_prefix`, `asset_name_pattern` and `folders` say
  which release, which ZIP file and which folders belong to it.
- **`addons.csv`** is refreshed with what a search on GitHub finds, plus up to 400
  repositories a run whose row is older than their release in `releases.json`,
  those for WoW Forever first. Only the TOC files inside a ZIP are read. If that
  fails, the old row stays until the repository comes up again.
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

Needs Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

```sh
uv run python -m unittest discover -s tests
RELEASE_JSON_ADDONS_GITHUB_TOKEN=... uv run python -m cataloguer collect --merge
GITHUB_TOKEN=... python3 releases.py
```

`collect --merge --full` runs all searches instead of only looking for recent changes.

## License

[GPL-3.0](LICENSE)
