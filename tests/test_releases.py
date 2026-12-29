import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))
import releases


def release(tag, *names, draft=False, prerelease=False, total=None):
    nodes = [{"name": name, "downloadUrl": ""} for name in names]
    return {
        "tagName": tag,
        "isDraft": draft,
        "isPrerelease": prerelease,
        "releaseAssets": {"totalCount": total or len(nodes), "nodes": nodes},
    }


class ReleasesTest(unittest.TestCase):
    def test_keeps_zip_files_and_release_json_of_complete_releases(self):
        entry = releases.release_entry(release("v1", "b.zip", "a.zip", "release.json", "a.txt"))
        self.assertEqual(entry, {"tag": "v1", "assets": ["a.zip", "b.zip", "release.json"]})
        published = release("v1", "a.zip") | {"publishedAt": "2026-12-21T19:58:00Z"}
        self.assertEqual(releases.release_entry(published)["date"], "2026-12-21")
        self.assertIn("publishedAt", releases.RELEASE)
        self.assertIsNone(releases.release_entry(release("v1", "a.zip", total=101)))
        self.assertIsNone(releases.release_entry(release("v1", "a.txt")))
        self.assertIsNone(releases.release_entry(None))

    def test_streams_use_their_newest_stable_release(self):
        node = {
            "latestRelease": release("other/1", "o.zip"),
            "releases": {
                "nodes": [
                    release("x/3", "x3.zip", prerelease=True),
                    release("other/1", "o.zip"),
                    release("x/2", "x2.zip"),
                    release("x/1", "x1.zip"),
                ]
            },
        }
        index = releases.collect({"a/b": node, "gone/gone": None}, {"a/b": {"x/", "y/"}})
        self.assertEqual(index["streams"], {"a/b|x/": {"tag": "x/2", "assets": ["x2.zip"]}})
        self.assertEqual(index["repos"]["a/b"]["tag"], "other/1")
        self.assertEqual(json.loads(releases.dump(index)), index)

    def test_unanswered_repositories_keep_their_entry_and_deleted_ones_do_not(self):
        old = {"tag": "v1", "assets": ["a.zip"]}
        index = {"format": 1, "repos": {}, "streams": {}}
        previous = {"repos": {"a/silent": old, "a/deleted": old}, "streams": {"a/silent|x/": old}}
        releases.keep_unanswered(index, previous, {"a/deleted": None})
        self.assertEqual(index["repos"], {"a/silent": old})
        self.assertEqual(index["streams"], {"a/silent|x/": old})

    def test_old_streams_are_looked_for_on_later_pages(self):
        pages = [[release("x/9", "x.zip")], [release("y/1", "y.zip")], [release("z/1", "z.zip")]]
        asked = []

        def ask(_token, text):
            number = len(asked)
            asked.append(text)
            info = {"hasNextPage": number < 2, "endCursor": f"c{number}"}
            return {"r": {"releases": {"pageInfo": info, "nodes": pages[number]}}}

        found = releases.stream_releases("", "a/b", {"x/", "y/"}, ask)
        self.assertEqual([r["tagName"] for r in found], ["x/9", "y/1"])
        self.assertIn('after:"c0"', asked[1])

    def test_every_source_is_collected_once(self):
        rows = [{"full_name": "A/B", "release_tag_prefix": "x/"}, {"full_name": "a/b"}]
        extra = {"sources": {"one": {"github": "C/D"}, "two": {"wowi": 1}}}
        names, streams = releases.wanted(rows, {"a/B", "E/F"}, extra)
        self.assertEqual(names["a/b"], "A/B")
        self.assertTrue({"c/d", "e/f"} <= set(names))
        self.assertEqual(streams, {"a/b": {"x/"}})

    def test_every_part_of_a_suite_has_a_stream(self):
        suite = {"github": "A/B", "core": {"folder": "X", "tag": "Core-v"},
                 "modules": [{"folder": "X_Y", "tag": "Y-v", "name": "Y"}]}
        names, streams = releases.wanted([], set(), {"sources": {}, "suites": {"1": suite}})
        self.assertEqual(names["a/b"], "A/B")
        self.assertEqual(streams, {"a/b": {"Core-v", "Y-v"}})

    def test_suites_are_complete(self):
        import csv

        root = pathlib.Path(__file__).parents[1]
        with open(root / "addons.csv", encoding="utf-8", newline="") as file:
            rows = {row["id"]: row for row in csv.DictReader(file)}
        for key, suite in json.loads((root / "extra.json").read_text())["suites"].items():
            self.assertIn("forever", rows[key]["flavors"].split(","))
            parts = [suite["core"], *suite["modules"]]
            folders = [part["folder"] for part in parts]
            self.assertEqual(len(set(folders)), len(parts))
            self.assertEqual(len({part["tag"] for part in parts}), len(parts))
            for part in suite["modules"]:
                self.assertTrue(part["name"])
                self.assertTrue(set(part.get("needs", [])) <= set(folders))

    def test_extra_sources_name_rows_that_exist(self):
        import csv

        root = pathlib.Path(__file__).parents[1]
        with open(root / "addons.csv", encoding="utf-8", newline="") as file:
            rows = {row["id"]: row for row in csv.DictReader(file)}
        extra = json.loads((root / "extra.json").read_text())
        for name, source in extra["sources"].items():
            self.assertEqual(len(source), 1, name)
            if row := source.get("catalogue"):
                self.assertIn("forever", rows[row]["flavors"].split(","), name)


if __name__ == "__main__":
    unittest.main()
