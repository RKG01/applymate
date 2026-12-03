import httpx
import pytest
import ipaddress

from applymate.config import Settings
from applymate.services import fetch, ssrf
from applymate.services.ssrf import SSRFError, check_url


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://10.1.2.3/",
        "http://100.64.0.1/",
        "http://192.0.2.1/",
        "http://[::1]/",
        "http://[fe80::1]/",
        "http://[ff02::1]/",
    ],
)
def test_ssrf_blocks_non_public_addresses(url):
    with pytest.raises(SSRFError):
        check_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://example.com:8080/",
        "https://user:password@example.com/",
        "https://example.com:not-a-port/",
    ],
)
def test_ssrf_rejects_bad_scheme_port_and_credentials(url):
    with pytest.raises(SSRFError):
        check_url(url)


def test_redirect_to_private_ip_is_blocked_before_request(monkeypatch):
    def resolve(host, port):
        try:
            return [ipaddress.ip_address(host)]
        except ValueError:
            return [ipaddress.ip_address("93.184.216.34")]

    monkeypatch.setattr(ssrf, "_addresses", resolve)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            302,
            headers={"Location": "http://127.0.0.1/internal"},
            request=request,
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = fetch.fetch_one(client, "https://public.example/start", Settings(_env_file=None))
    client.close()

    assert result.status == "blocked"
    assert len(requests) == 1


def test_redirect_does_not_forward_set_cookie(monkeypatch):
    def resolve(host, port):
        try:
            return [ipaddress.ip_address(host)]
        except ValueError:
            return [ipaddress.ip_address("93.184.216.34")]

    monkeypatch.setattr(ssrf, "_addresses", resolve)
    seen_cookies = []
    seen_authorizations = []

    def handler(request):
        seen_cookies.append(request.headers.get("cookie"))
        seen_authorizations.append(request.headers.get("authorization"))
        if request.url.path == "/start":
            return httpx.Response(
                302,
                headers={"Location": "/careers", "Set-Cookie": "session=secret"},
                request=request,
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<html><body><p>" + ("This is a placement opportunity. " * 8) + "</p></body></html>",
            request=request,
        )

    client = httpx.Client(
        transport=httpx.MockTransport(handler),
        auth=("user", "password"),
        cookies={"client": "secret"},
        headers={"Authorization": "Bearer secret"},
    )
    result = fetch.fetch_one(client, "https://public.example/start", Settings(_env_file=None))
    client.close()

    assert result.status == "ok"
    assert seen_cookies == [None, None]
    assert seen_authorizations == [None, None]
