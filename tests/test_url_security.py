import asyncio

import httpx
import pytest

from backend.services.egress_proxy import EgressProxy
from backend.utils.url_security import UnsafeURLError, is_public_ip, normalize_url, same_site, validate_target_url
import ipaddress


@pytest.mark.parametrize("url", [
    "http://localhost/", "http://127.0.0.1/", "http://[::1]/", "http://10.1.2.3/", "http://192.168.0.10/",
    "http://172.16.5.4/", "http://169.254.169.254/latest/meta-data/", "http://100.64.0.1/",
    "http://metadata.google.internal/", "http://foo.internal/", "http://printer.local/", "http://0.0.0.0/",
    "http://[::ffff:127.0.0.1]/", "http://[fd00:ec2::254]/",
])
def test_blocks_internal_targets(url):
    with pytest.raises(UnsafeURLError):
        validate_target_url(url)


@pytest.mark.parametrize("url", [
    "ftp://example.com/", "file:///etc/passwd", "javascript:alert(1)", "gopher://example.com/",
    "http://user:pass@example.com/", "http://example.com:22/", "http://exa mple.com/", "",
])
def test_rejects_bad_urls(url):
    with pytest.raises(UnsafeURLError):
        validate_target_url(url, resolve=False)


def test_public_ip_classification():
    assert is_public_ip(ipaddress.ip_address("8.8.8.8"))
    assert not is_public_ip(ipaddress.ip_address("169.254.169.254"))
    assert not is_public_ip(ipaddress.ip_address("::ffff:10.0.0.1"))


def test_normalize_and_same_site():
    assert normalize_url("HTTPS://Example.COM:443/a#frag") == "https://example.com/a"
    assert normalize_url("http://example.com") == "http://example.com/"
    assert same_site("https://www.example.com/a", "https://example.com/b")
    assert not same_site("https://example.com/", "https://evil.com/")


def test_egress_proxy_blocks_loopback_and_private():
    async def run():
        proxy = EgressProxy()
        await proxy.start()
        try:
            async with httpx.AsyncClient(proxy=proxy.url, timeout=10) as client:
                for target in ("http://127.0.0.1:80/", "http://10.0.0.1/", "http://169.254.169.254/"):
                    resp = await client.get(target)
                    assert resp.status_code == 403, target
                with pytest.raises(httpx.ProxyError):
                    await client.get("https://127.0.0.1/")  # CONNECT refused with 403
        finally:
            await proxy.stop()
        assert len(proxy.blocked) >= 4

    asyncio.run(run())
