import pytest
from starlette.requests import Request

from haatly.web.adapters.render import here, safe_next


def request(method: str, path: str, query: str = "", referer: str | None = None) -> Request:
    headers = [(b"host", b"shop.example")]
    if referer is not None:
        headers.append((b"referer", referer.encode()))
    scope = {
        "type": "http",
        "method": method,
        "scheme": "https",
        "server": ("shop.example", 443),
        "path": path,
        "query_string": query.encode(),
        "headers": headers,
    }
    return Request(scope)


@pytest.mark.parametrize(
    "target",
    ["//evil.example", "/\\evil.example", "/\\/evil.example", "https://evil.example", "", None],
)
def test_safe_next_refuses_targets_off_the_site(target: str | None) -> None:
    assert safe_next(target) == "/"


@pytest.mark.parametrize("target", ["/", "/bag", "/p/42?size=M", "/s/chanderi-weaves"])
def test_safe_next_keeps_paths_on_the_site(target: str) -> None:
    assert safe_next(target) == target


def test_here_is_the_page_for_a_get() -> None:
    assert here(request("GET", "/search", "q=silk")) == "/search?q=silk"


def test_here_after_a_form_post_is_the_page_the_form_was_on() -> None:
    posted = request("POST", "/bag/add", referer="https://shop.example/p/42?size=M")
    assert here(posted) == "/p/42?size=M"


def test_here_after_a_form_post_never_points_at_the_post_route_or_another_site() -> None:
    assert here(request("POST", "/s/victim-shop/join")) == "/"
    assert here(request("POST", "/bag/add", referer="https://evil.example/p/1")) == "/"
    assert here(request("POST", "/bag/add", referer="https://shop.example/\\evil.example")) == "/"
