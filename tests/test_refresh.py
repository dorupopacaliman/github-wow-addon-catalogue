# ruff: noqa: PT009, PT027
import asyncio
import io
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch
from zipfile import ZIP_DEFLATED, ZipFile

import aiohttp
from yarl import URL

import cataloguer
from cataloguer import (
    Project,
    ReleaseAsset,
    _analyse_remote_zip,
    _described,
    _excluded,
    _graphql_repositories,
    _make_get,
    _projects_from_graphql,
    _seconds_to_wait,
)
from cataloguer.__main__ import outdated_repositories

SOURCE = "https://github.com/o/r/releases/download/v1/A.zip"
FILES = "https://files.example/a?sig=x%2By"


def many_folders(count, padding):
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for number in range(count):
            archive.writestr(f"A{number}/A{number}.toc", "## Interface: 16001\n")
            archive.writestr(f"A{number}/data.bin", bytes(padding), compress_type=0)
    return output.getvalue()


class Response:
    def __init__(self, status, headers=(), url=SOURCE, body=None):
        self.status, self.headers, self.url = status, dict(headers), URL(url)
        self.body = body
        self.ok = status < 400

    def raise_for_status(self):
        raise OSError(self.status)

    async def json(self):
        return self.body


class Session:
    def __init__(self, *responses):
        self.responses, self.asked = list(responses), []

    @asynccontextmanager
    async def get(self, url, **kwargs):
        self.asked.append((url, kwargs))
        yield self.responses.pop(0)


class ReadingTest(unittest.IsolatedAsyncioTestCase):
    async def analyse(self, contents):
        asked = []

        @asynccontextmanager
        async def get(url, *, headers, expire_after):
            asked.append(url)
            start, end = map(int, headers["Range"].removeprefix("bytes=").split("-"))
            response = AsyncMock(status=206, url=FILES)
            response.read.return_value = contents[start : end + 1]
            yield response

        analysis = await _analyse_remote_zip(get, ReleaseAsset("A.zip", len(contents), SOURCE))
        return analysis, asked

    async def test_github_is_asked_once_for_a_file(self):
        for padding in (10, 100_000):
            with self.subTest(padding=padding):
                analysis, asked = await self.analyse(many_folders(25, padding))
                self.assertEqual(len(analysis.folders), 25)
                self.assertEqual(asked.count(SOURCE), 1)
                self.assertLessEqual(len(asked), 26 if padding > 10 else 2)

    async def test_a_damaged_file_is_not_one_without_an_addon(self):
        whole = many_folders(2, 10)
        for damaged in (b"", b"<html>busy</html>", whole.replace(b"PK\x01\x02", b"PK\0\0"),
                        whole.replace(b"PK\x03\x04", b"PK\0\0")):
            with self.subTest(size=len(damaged)), self.assertRaises(ValueError):
                await self.analyse(damaged)
        # The last name goes on after the end of the directory.
        at = whole.rindex(b"PK\x01\x02") + 28
        with self.assertRaises(ValueError):
            await self.analyse(whole[:at] + b"\xff\x0f" + whole[at + 2 :])
        output = io.BytesIO()
        with ZipFile(output, "w") as archive:
            archive.writestr("readme.txt", "no add-on")
        self.assertIsNone((await self.analyse(output.getvalue()))[0])

    async def test_a_directory_that_does_not_fit_in_the_end_of_the_file(self):
        analysis, asked = await self.analyse(many_folders(1500, 1))
        self.assertEqual(len(analysis.folders), 1500)
        self.assertEqual(asked.count(SOURCE), 1)


class WaitingTest(unittest.IsolatedAsyncioTestCase):
    async def fetch(self, client, plain, url):
        now, slept = [100.0], []

        async def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds

        with (
            patch.object(asyncio, "sleep", sleep),
            patch.object(cataloguer.time, "monotonic", lambda: now[0]),
        ):
            async with _make_get(client, plain)(url, expire_after=0) as response:
                return response, slept

    async def test_waits_as_long_as_the_server_asks(self):
        client = Session(Response(429, {"Retry-After": "7"}), Response(429), Response(206))
        response, slept = await self.fetch(client, Session(), SOURCE)
        self.assertEqual((response.status, slept), (206, [7, 10]))

    async def test_the_host_that_is_busy_is_left_alone(self):
        client = Session(Response(429, {"Retry-After": "9"}, url=FILES), Response(206))
        response, slept = await self.fetch(client, Session(), SOURCE)
        self.assertEqual((response.status, slept), (206, [9]))

    async def test_an_expired_address_is_not_asked_again(self):
        plain = Session(Response(403, url=FILES))
        with self.assertRaises(OSError):
            await self.fetch(Session(), plain, FILES)
        self.assertEqual(len(plain.asked), 1)

    async def test_gives_up_after_a_while(self):
        client = Session(*(Response(429) for _ in range(6)))
        with self.assertRaises(OSError):
            await self.fetch(client, Session(), SOURCE)

    async def test_the_token_stays_with_github(self):
        client, plain = Session(), Session(Response(206))
        await self.fetch(client, plain, FILES)
        self.assertEqual((client.asked, plain.asked), ([], [(FILES, {})]))

    async def test_a_limit_or_lost_connection_does_not_split_the_question(self):
        limited = {"errors": [{"type": "RATE_LIMITED"}]}
        answers = [
            Response(
                200, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "160"}, body=limited
            ),
            aiohttp.ServerDisconnectedError(),
            Response(200, body={"data": {"r0": None, "r1": None}}),
        ]
        asked, slept = [], []

        @asynccontextmanager
        async def post(url, *, json):
            asked.append(json)
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            yield answer

        async def sleep(seconds):
            slept.append(seconds)

        client = AsyncMock()
        client.post = post
        with (
            patch.object(asyncio, "sleep", sleep),
            patch.object(cataloguer.time, "time", lambda: 100),
        ):
            self.assertEqual(await _graphql_repositories(client, ["a/b", "c/d"]), [])
        self.assertEqual((len(asked), slept), (3, [61, 10]))

    async def test_a_limit_that_does_not_end_stops_the_run(self):
        asked = []

        @asynccontextmanager
        async def post(url, *, json):
            asked.append(json)
            yield Response(429)

        client = AsyncMock()
        client.post = post
        with patch.object(asyncio, "sleep", AsyncMock()), self.assertRaises(RuntimeError):
            await _graphql_repositories(client, ["o/a", "o/b", "o/c"])
        self.assertEqual(len(asked), 5)

    async def test_one_repository_without_an_answer_does_not_stop_the_others(self):
        nothing = {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}

        @asynccontextmanager
        async def post(url, *, json):
            asked = [name for key, name in json["variables"].items() if key.startswith("name")]
            if "bad" in asked:
                raise TimeoutError
            yield Response(200, body={"data": {
                name: {"nameWithOwner": "o/" + name, "releases": dict(nothing)} for name in asked
            }})

        client = AsyncMock()
        client.post = post
        with patch.object(asyncio, "sleep", AsyncMock()):
            rows = await _graphql_repositories(client, ["o/a", "o/bad", "o/c"])
            self.assertEqual([row["nameWithOwner"] for row in rows], ["o/a", "o/c"])
            with self.assertRaises(RuntimeError):
                await _graphql_repositories(client, ["o/bad"] * 30)

    def test_signed_addresses_do_not_reach_the_log(self):
        error = aiohttp.ClientResponseError(
            AsyncMock(real_url=URL(FILES)), (), status=429, message="sig"
        )
        self.assertEqual(_described(error), "HTTP 429")
        self.assertNotIn("sig", _described(aiohttp.InvalidURL(FILES)))

    def test_no_wait_is_endless(self):
        self.assertEqual(_seconds_to_wait("99999", 0), 120)
        self.assertEqual(_seconds_to_wait("Wed, 21 Oct 2026 07:28:00 GMT", 1), 10)


class OutdatedTest(unittest.TestCase):
    def test_repositories_with_a_newer_release_than_their_row(self):
        def row(name, date, prefix="", *, flavors="mainline", pattern=""):
            return {
                "full_name": name, "last_updated": date + "T10:00:00+00:00",
                "last_seen": date, "flavors": flavors, "release_tag_prefix": prefix,
                "asset_name_pattern": pattern,
            }

        rows = [
            row("O/Old", "2026-11-16"), row("o/current", "2026-12-21"),
            row("o/unknown", "2026-01-01"), row("o/first", "2026-12-20", flavors="bcc,forever"),
            row("o/renamed", "2026-12-21", pattern="Guide-*.zip"),
            row("o/same", "2026-12-21", pattern="My-*.zip"),
            row("o/parts", "2026-12-01", "a/"), row("o/parts", "2026-12-01", "b/"),
            row("o/undated", "2026-01-01"), row("o/quiet", "2026-12-01", "a/"),
        ]
        newest = {"tag": "x", "assets": ["My-2.zip"], "date": "2026-12-21"}
        releases = {
            "repos": {"o/first": newest, "o/renamed": newest, "o/same": newest,
                      "o/old": newest, "o/current": newest, "o/quiet": newest,
                      "o/undated": {"tag": "x", "assets": []}},
            "streams": {"o/parts|b/": newest, "o/quiet|a/": newest | {"date": "2026-12-01"}},
        }
        self.assertEqual(
            outdated_repositories(rows, releases), ["o/first", "O/Old", "o/parts", "o/renamed"]
        )

    def test_only_the_repository_itself_is_excluded(self):
        self.assertTrue(_excluded("WowUp/WowUp") and _excluded("hippuli/anything"))
        self.assertFalse(_excluded("WowUp/WowUp.Addon"))


class UnreadableTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_row_without_a_selector_is_not_doubled(self):
        old = Project.from_csv_row({
            "id": "78", "name": "Feed", "full_name": "o/feed", "url": "", "description": "",
            "last_updated": "2026-12-24T00:00:00+00:00", "flavors": "mainline", "curse_id": "",
            "wago_id": "", "wowi_id": "", "has_release_json": "True",
            "last_seen": "2026-12-27T00:00:00+00:00",
        })
        contents = many_folders(1, 10)
        node = {
            "databaseId": 78, "name": "Feed", "nameWithOwner": "o/feed", "url": "",
            "description": "", "releases": {"nodes": [{
                "tagName": "v2", "publishedAt": "2026-12-28T00:00:00Z",
                "isPrerelease": False, "isDraft": False, "releaseAssets": {"nodes": [
                    {"name": name, "size": len(contents), "downloadUrl": SOURCE + name}
                    for name in ("Feed-v2.zip", "Feed-v2-nolib.zip")]},
            }]},
        }
        failing = set()

        @asynccontextmanager
        async def get(url, *, headers, expire_after):
            if any(name in str(url) for name in failing):
                raise TimeoutError
            start, end = map(int, headers["Range"].removeprefix("bytes=").split("-"))
            response = AsyncMock(status=206, url=url)
            response.read.return_value = contents[start : end + 1]
            yield response

        failing.add("nolib")
        rows = await _projects_from_graphql(AsyncMock(), get, [node], existing=[old])
        self.assertEqual(rows, {old})
        failing.clear()
        (row,) = await _projects_from_graphql(AsyncMock(), get, [node], existing=[old])
        self.assertEqual((row.id, row.folders), ("78", ("A0",)))

    async def test_an_unreadable_module_keeps_the_row_of_the_one_before(self):
        """Its parts are released one by one, so every release is another file."""
        old = Project.from_csv_row({
            "id": "77", "name": "Suite", "full_name": "o/suite", "url": "", "description": "",
            "last_updated": "2026-12-24T00:00:00+00:00", "flavors": "forever", "curse_id": "",
            "wago_id": "", "wowi_id": "", "has_release_json": "False",
            "last_seen": "2026-12-27T00:00:00+00:00", "release_tag_prefix": "",
            "asset_name_pattern": "Suite_Quests-1.0.2.zip", "folders": "Suite_Quests",
        })
        node = {
            "databaseId": 77, "name": "Suite", "nameWithOwner": "o/suite", "url": "",
            "description": "", "releases": {"nodes": [{
                "tagName": "Core-v1.0.1", "publishedAt": "2026-12-28T00:00:00Z",
                "isPrerelease": False, "isDraft": False, "releaseAssets": {"nodes": [
                    {"name": "Suite-1.0.1.zip", "size": 100, "downloadUrl": SOURCE}]},
            }]},
        }

        @asynccontextmanager
        async def get(url, **kwargs):
            raise TimeoutError
            yield

        rows = await _projects_from_graphql(AsyncMock(), get, [node], existing=[old])
        self.assertEqual(rows, {old})


if __name__ == "__main__":
    unittest.main()
