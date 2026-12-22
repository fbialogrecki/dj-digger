from http.client import HTTPResponse
from io import BytesIO
from unittest.mock import Mock, patch

import pytest

from dj_digger.stores import search

BC = "https://f4.bcbits.com/img/a123_2.jpg"
BP = "https://geo-media.beatport.com/image_size/1400x1400/ab-cd.jpg"
JPEG = b"\xff\xd8\xffimage"


@pytest.fixture
def https():
    with patch.object(search, "HTTPSConnection") as factory:
        yield factory


def reply(https, body=JPEG, mime="image/jpeg", headers="", status=200):
    stream = BytesIO(f"HTTP/1.1 {status} Test\r\nContent-Type: {mime}\r\n"
                     f"{headers}\r\n\r\n".encode() + body)
    stream.read1 = Mock(wraps=stream.read1)
    sock = Mock()
    sock.makefile.return_value = stream
    response = HTTPResponse(sock)
    response.begin()
    https.return_value.getresponse.return_value = response
    return stream


def test_invalid_url_never_connects(https):
    urls = [
        None, "", BC.replace("https", "http"), BC.replace("f4", "user@f4"),
        BC.replace(".com", ".com.evil"), BC.replace(".com", ".com:443"),
        BC.replace("/img/", "/other/"), BP.replace("image_size", "image_sizes"),
        BC + "?key=x", BC + "#x", BC + "\n", BC + "\\x", BC + "/../x", BC + "/./x",
        BC + "//x", BC + "/%252e%252e/x", BC + "%2f", BC + "Ｋ", BC + "\u200f", BC * 50,
    ]
    assert [url for url in urls if search.artwork_url(url) or search.artwork_bytes(url) != b""] == []
    https.assert_not_called()


@pytest.mark.parametrize("url,mime,body", [
    (BC, "image/jpeg", JPEG),
    (BP, "image/png", b"\x89PNG\r\n\x1a\nimage"),
    (BP, "image/webp", b"RIFF1234WEBPVP8Limage"),
])
def test_anonymous_single_request(https, url, mime, body):
    stream = reply(https, body, mime, f"Content-Length: {len(body)}")
    assert search.artwork_bytes(url) == body
    target = search.urlsplit(url)
    https.assert_called_once_with(target.netloc, timeout=4)
    request = https.return_value.request
    request.assert_called_once()
    assert request.call_args.args == ("GET", target.path)
    headers = request.call_args.kwargs["headers"]
    assert set(headers) == {"User-Agent", "Accept", "Accept-Encoding"}
    assert headers["Accept-Encoding"] == "identity"
    https.return_value.close.assert_called_once()
    assert stream.closed


@pytest.mark.parametrize("options", [
    dict(status=302, headers=f"Location: {BP}"), dict(status=403), dict(status=206),
    dict(mime="image/svg+xml"), dict(mime="text/html"),
    dict(headers="Content-Encoding: gzip"), dict(headers="Transfer-Encoding: gzip"),
    dict(headers="Content-Length: 1048577"), dict(headers="Content-Length: -1"),
])
def test_refusal_closes_before_body(https, options):
    stream = reply(https, **options)
    assert search.artwork_bytes(BC) == b""
    stream.read1.assert_not_called()
    assert stream.closed
    https.return_value.request.assert_called_once()
    https.return_value.close.assert_called_once()


@pytest.mark.parametrize("body,headers", [
    (b"<svg/>", ""), (b"<html>", ""), (JPEG, "Content-Length: 100"),
    (b"10\r\nshort", "Transfer-Encoding: chunked"),
])
def test_invalid_or_truncated_body(https, body, headers):
    stream = reply(https, body, headers=headers)
    assert search.artwork_bytes(BC) == b""
    assert stream.closed


def test_stream_stops_at_limit_plus_one(https):
    stream = reply(https, JPEG + bytes(2 * search._MAX_COVER))
    assert search.artwork_bytes(BC) == b""
    assert sum(call.args[0] for call in stream.read1.call_args_list) == search._MAX_COVER + 1
    assert stream.closed


def test_timeout_no_retry_or_logging(https, caplog):
    https.return_value.request.side_effect = TimeoutError(BC)
    assert search.artwork_bytes(BC) == b""
    https.return_value.request.assert_called_once()
    https.return_value.close.assert_called_once()
    assert BC not in caplog.text


def test_deadline_stops_further_reads(https):
    stream = reply(https)
    with patch.object(search, "monotonic", side_effect=[0, 1, 7]):
        assert search.artwork_bytes(BC) == b""
    stream.read1.assert_called_once()
    assert stream.closed
