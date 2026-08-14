import unittest
from unittest.mock import patch

import app


PNG = b"\x89PNG\r\n\x1a\ncontent\x00\x00\x00\x00IEND\xaeB\x60\x82"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


class _Socket:
    def __init__(self, address="8.8.8.8"):
        self.address = address

    def getpeername(self):
        return self.address, 443

    def settimeout(self, timeout):
        self.timeout = timeout


class _Response:
    def __init__(self, content, address="8.8.8.8"):
        self.content = content
        self.headers = {"Content-Length": str(len(content)), "Content-Type": "image/svg+xml"}
        self.is_redirect = False
        self.is_permanent_redirect = False
        self.raw = type("Raw", (), {"_connection": type("Connection", (), {"sock": _Socket(address)})()})()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size):
        yield self.content


class _Session:
    def __init__(self, response):
        self.response = response
        self.trust_env = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, *args, **kwargs):
        if kwargs.get("allow_redirects") is not False:
            raise AssertionError("redirects must be handled explicitly")
        if self.trust_env:
            raise AssertionError("environment proxies must be disabled")
        return self.response


class ThumbnailProxyTests(unittest.TestCase):
    def _request(self, response):
        with (
            patch.object(app, "is_public_http_url", return_value=True),
            patch.object(app.requests, "Session", return_value=_Session(response)),
        ):
            return app.app.test_client().get("/api/proxy-thumb?url=https://example.com/image")

    def test_signature_checked_png_uses_detected_type_and_nosniff(self):
        response = self._request(_Response(PNG))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content_type, "image/png")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_svg_is_rejected_even_with_image_content_type(self):
        self.assertEqual(self._request(_Response(SVG)).status_code, 404)

    def test_private_connected_peer_is_rejected(self):
        self.assertEqual(self._request(_Response(PNG, "127.0.0.1")).status_code, 404)

    def test_deadline_expiry_is_rejected(self):
        with (
            patch.object(app, "is_public_http_url", return_value=True),
            patch.object(app.requests, "Session", return_value=_Session(_Response(PNG))),
            patch.object(app.time, "monotonic", side_effect=[0, 0, 11]),
        ):
            response = app.app.test_client().get("/api/proxy-thumb?url=https://example.com/image")

        self.assertEqual(response.status_code, 404)


class RasterSignatureTests(unittest.TestCase):
    def test_supported_raster_signatures(self):
        jpeg = b"\xff\xd8\xffcontent\xff\xd9"
        gif = b"GIF89acontent\x3b"
        webp_payload = b"WEBPVP8 content"
        webp = b"RIFF" + len(webp_payload).to_bytes(4, "little") + webp_payload

        self.assertEqual(app._detect_raster_content_type(PNG), "image/png")
        self.assertEqual(app._detect_raster_content_type(jpeg), "image/jpeg")
        self.assertEqual(app._detect_raster_content_type(gif), "image/gif")
        self.assertEqual(app._detect_raster_content_type(webp), "image/webp")
        self.assertIsNone(app._detect_raster_content_type(SVG))


if __name__ == "__main__":
    unittest.main()
