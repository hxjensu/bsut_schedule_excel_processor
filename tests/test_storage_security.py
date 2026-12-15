import io
import unittest
from unittest.mock import patch

from src.infrastructure import storage


class Response:
    def __init__(self, data):
        self.data = io.BytesIO(data)
        self.closed = False
        self.released = False

    def read(self, size):
        return self.data.read(size)

    def close(self):
        self.closed = True

    def release_conn(self):
        self.released = True


class Client:
    def __init__(self, data):
        self.response = Response(data)

    def get_object(self, *_args):
        return self.response


class StorageSecurityTests(unittest.TestCase):
    @patch.object(storage, "MAX_DOWNLOAD_BYTES", 8)
    @patch.object(storage, "DOWNLOAD_CHUNK_BYTES", 3)
    def test_limit_and_connection_cleanup(self):
        for data in (b"12345678", b"123456789"):
            with self.subTest(size=len(data)):
                client = Client(data)
                service = storage.MinioStorage(client, "test")
                if len(data) == 8:
                    self.assertEqual(service.download_file("test"), data)
                else:
                    with self.assertRaises(storage.DownloadSizeExceeded):
                        service.download_file("test")
                    self.assertEqual(client.response.data.tell(), 9)
                self.assertTrue(client.response.closed)
                self.assertTrue(client.response.released)


if __name__ == "__main__":
    unittest.main()
