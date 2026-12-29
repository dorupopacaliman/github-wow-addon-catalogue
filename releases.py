"""Write releases.json: the latest release of every repository in the catalogue.

The add-on manager compares its tag with the one github.com shows and then
downloads without asking GitHub's API, whose limit without an account is 60
requests an hour for a whole home network. This job has an account.
"""

import csv
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BATCH = 40
PARALLEL = 2
MAX_ASSETS = 60
STREAM_PAGE = 50
STREAM_PAGES = 20
# Read by the add-on manager next to addons.csv.
POINTERS_URL = "https://raw.githubusercontent.com/Topher121/AddonForge/main/catalog/forever.json"
BUILT_IN = (
    "Cidan/BetterBags",
    "Xruptor/BagSync",
    "d4kir92/ImproveAny",
    "syndenbock/MinimapButtonButton",
    "seblindfors/Immersion",
    "Xruptor/XanChat",
)
RELEASE = (
    "tagName isDraft isPrerelease publishedAt "
    "releaseAssets(first:100){totalCount nodes{name downloadUrl}}"
)


def pointer_repositories(document):
    return {addon["github"] for addon in document.get("addons", []) if addon.get("github")}


def wanted(rows, pointers, extra):
    """Repository names once each, and the tag prefixes that some rows follow."""
    names = {}
    for name in [
        *(row["full_name"] for row in rows),
        *sorted(pointers),
        *BUILT_IN,
        *(source["github"] for source in extra["sources"].values() if source.get("github")),
    ]:
        names.setdefault(name.lower(), name)
    streams = {}
    for row in rows:
        if prefix := row.get("release_tag_prefix"):
            streams.setdefault(row["full_name"].lower(), set()).add(prefix)
    # An add-on whose parts are released one by one, each under tags of its own.
    for suite in extra.get("suites", {}).values():
        names.setdefault(suite["github"].lower(), suite["github"])
        streams.setdefault(suite["github"].lower(), set()).update(
            part["tag"] for part in [suite["core"], *suite["modules"]]
        )
    return names, streams


def is_stable(release):
    return not release["isDraft"] and not release["isPrerelease"]


def release_entry(release):
    if not release or release["isDraft"]:
        return None
    assets = release["releaseAssets"]
    names = [
        asset["name"]
        for asset in assets["nodes"]
        if asset["name"].lower().endswith(".zip") or asset["name"] == "release.json"
    ]
    # An incomplete list could hide the right file, so leave it to the API.
    if not names or assets["totalCount"] > len(assets["nodes"]) or len(names) > MAX_ASSETS:
        return None
    entry = {"tag": release["tagName"], "assets": sorted(names)}
    # The day is enough for "last update". An older reader skips the field.
    if published := release.get("publishedAt"):
        entry["date"] = published[:10]
    return entry


def collect(nodes, streams):
    """`nodes` maps a lower-case repository name to its GraphQL answer."""
    repos, stream_entries = {}, {}
    for name, node in nodes.items():
        if not node:
            continue
        if entry := release_entry(node.get("latestRelease")):
            repos[name] = entry
        for prefix in streams.get(name, ()):
            for release in node.get("releases", {}).get("nodes", []):
                if release["tagName"].startswith(prefix) and is_stable(release):
                    if entry := release_entry(release):
                        stream_entries[f"{name}|{prefix}"] = entry
                    break
    return {"format": 1, "repos": repos, "streams": stream_entries}


def dump(index):
    """One release per line, so that a refresh is a small diff."""
    lines = []
    for section in ("repos", "streams"):
        entries = ",\n".join(
            f"{json.dumps(key)}:{json.dumps(value, separators=(',', ':'))}"
            for key, value in sorted(index[section].items())
        )
        lines.append(f'"{section}":{{\n{entries}\n}}')
    return '{"format":1,\n' + ",\n".join(lines) + "}\n"


def ask(token, text):
    request = urllib.request.Request(
        "https://api.github.com/graphql",
        json.dumps({"query": text}).encode(),
        {"Authorization": f"Bearer {token}", "User-Agent": "wow-addon-catalogue"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        answer = json.load(response)
    # Deleted repositories are reported as errors next to the good data.
    fatal = [e for e in answer.get("errors", []) if e.get("type") != "NOT_FOUND"]
    if fatal or not answer.get("data"):
        raise RuntimeError(str(fatal or answer)[:500])
    return answer["data"]


def repository(name):
    owner, repo = name.split("/")
    return f"repository(owner:{json.dumps(owner)},name:{json.dumps(repo)})"


def query(token, names):
    fields = [
        f"r{number}:{repository(name)}{{latestRelease{{{RELEASE}}}}}"
        for number, (_, name) in enumerate(names)
    ]
    data = ask(token, "{" + " ".join(fields) + "}")
    return {key: data.get(f"r{number}") for number, (key, _) in enumerate(names)}


def stream_releases(token, name, prefixes, ask=ask):
    """The newest releases of one repository, as many as it takes to see each
    of its streams. Some release daily, others were last released long ago."""
    found, missing, after = [], set(prefixes), "null"
    for _ in range(STREAM_PAGES):
        order = "orderBy:{field:CREATED_AT,direction:DESC}"
        data = ask(
            token,
            f"{{r:{repository(name)}{{releases(first:{STREAM_PAGE},after:{after},{order})"
            f"{{pageInfo{{hasNextPage endCursor}} nodes{{{RELEASE}}}}}}}}}",
        )
        if not data.get("r"):
            break
        releases = data["r"]["releases"]
        found += releases["nodes"]
        missing -= {
            prefix
            for prefix in missing
            for release in releases["nodes"]
            if is_stable(release) and release["tagName"].startswith(prefix)
        }
        if not missing or not releases["pageInfo"]["hasNextPage"]:
            break
        after = json.dumps(releases["pageInfo"]["endCursor"])
    return found


def query_or_split(token, names):
    try:
        for wait in (60, 120, 0):
            try:
                return query(token, names)
            except urllib.error.HTTPError as error:
                # Too fast, not too much: smaller questions would make it worse.
                if error.code not in (403, 429) or not wait:
                    raise
                time.sleep(wait)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403, 429):
            raise SystemExit(f"GitHub refuses: {error}") from error
        if len(names) > 1:
            return split(token, names)
        print(f"skipped {names[0][1]}: {error}", file=sys.stderr)
        return {}
    except (OSError, RuntimeError, ValueError) as error:
        if len(names) == 1:
            print(f"skipped {names[0][1]}: {error}", file=sys.stderr)
            return {}
        return split(token, names)


def split(token, names):
    middle = len(names) // 2
    return query_or_split(token, names[:middle]) | query_or_split(token, names[middle:])


def keep_unanswered(index, previous, nodes):
    """A repository that did not answer this time keeps what was known."""
    for section in ("repos", "streams"):
        for key, entry in previous.get(section, {}).items():
            if key.split("|")[0] not in nodes:
                index[section].setdefault(key, entry)


def main():
    token = os.environ["GITHUB_TOKEN"]
    with open("addons.csv", encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    with open("extra.json", encoding="utf-8") as file:
        extra = json.load(file)
    with urllib.request.urlopen(POINTERS_URL, timeout=60) as response:
        pointers = pointer_repositories(json.load(response))
    names, streams = wanted(rows, pointers, extra)
    pending = sorted(names.items())
    batches = [pending[start : start + BATCH] for start in range(0, len(pending), BATCH)]
    nodes = {}
    with ThreadPoolExecutor(PARALLEL) as pool:
        for answer in pool.map(lambda batch: query_or_split(token, batch), batches):
            nodes |= answer
    for key, prefixes in streams.items():
        if nodes.get(key):
            nodes[key]["releases"] = {"nodes": stream_releases(token, names[key], prefixes)}
    index = collect(nodes, streams)
    if os.path.exists("releases.json"):
        with open("releases.json", encoding="utf-8") as file:
            previous = json.load(file)
        previous["repos"] = {k: v for k, v in previous["repos"].items() if k in names}
        keep_unanswered(index, previous, nodes)
    if len(index["repos"]) < len(names) // 2:
        sys.exit(f"only {len(index['repos'])} of {len(names)} repositories answered")
    with open("releases.json", "w", encoding="utf-8") as file:
        file.write(dump(index))
    print(f"{len(index['repos'])} releases, {len(index['streams'])} streams, {len(names)} repositories")


if __name__ == "__main__":
    main()
