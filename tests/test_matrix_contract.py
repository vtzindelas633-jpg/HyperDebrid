import unittest

import httpx

from hyper.matrix import MatrixClient


class MatrixContractTest(unittest.IsolatedAsyncioTestCase):
    key = "a" * 40
    file = {"index": 0, "size": 8}

    def client(self, handler):
        client = MatrixClient("test", "test", transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.close)
        return client

    async def test_upload_maps_one_based_indices(self):
        def handler(request):
            self.assertEqual(request.url.path, "/torrent/upload")
            return httpx.Response(
                200, json={"hash": self.key, "file_stats": [{"id": 1, "length": 8}]}
            )

        client = self.client(handler)
        await client.upload(self.key, b"fixture", [self.file])

    async def test_upload_rejects_wrong_layout(self):
        client = self.client(
            lambda request: httpx.Response(
                200, json={"hash": self.key, "file_stats": [{"id": 1, "length": 9}]}
            )
        )
        with self.assertRaises(ValueError):
            await client.upload(self.key, b"fixture", [self.file])

    async def test_range(self):
        def handler(request):
            self.assertEqual(request.url.path, "/stream/media")
            self.assertEqual(request.url.params["index"], "1")
            self.assertEqual(request.headers["range"], "bytes=2-4")
            return httpx.Response(
                206,
                headers={"content-range": "bytes 2-4/8"},
                stream=httpx.ByteStream(b"abc"),
            )

        client = self.client(handler)
        parts = []
        await client.read_range(self.key, self.file, 2, 4, parts.append)
        self.assertEqual(b"".join(parts), b"abc")

    async def test_range_rejects_redirect(self):
        client = self.client(
            lambda request: httpx.Response(
                302, headers={"location": "http://example.invalid/"}
            )
        )
        with self.assertRaises(ValueError):
            await client.read_range(self.key, self.file, 0, 1, lambda data: None)

    async def test_range_rejects_truncated_body(self):
        client = self.client(
            lambda request: httpx.Response(
                206,
                headers={"content-range": "bytes 0-2/8"},
                stream=httpx.ByteStream(b"ab"),
            )
        )
        with self.assertRaises(ValueError):
            await client.read_range(self.key, self.file, 0, 2, lambda data: None)
