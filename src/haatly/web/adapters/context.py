import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import Depends, Request

from haatly.identity.public import SESSION_COOKIE
from haatly.platform.public import Settings
from haatly.web.adapters.internal import Internal
from haatly.web.adapters.render import PIN_COOKIE


class SignInRequiredError(Exception):
    def __init__(self, next_path: str) -> None:
        super().__init__(next_path)
        self.next_path = next_path


@dataclass
class Visit:
    request: Request
    api: Internal
    settings: Settings
    me: dict[str, Any] | None = None
    store: dict[str, Any] | None = None
    bag: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def checkout(self) -> bool:
        return bool(self.settings.feature_checkout)

    @property
    def pin(self) -> str | None:
        found = self.request.cookies.get(PIN_COOKIE, "")
        return found if len(found) == 6 and found.isdigit() else None

    @property
    def signed_in(self) -> bool:
        return self.me is not None

    @property
    def is_admin(self) -> bool:
        return bool(self.me and self.me.get("is_admin"))

    def require(self) -> dict[str, Any]:
        if self.me is None:
            path = self.request.url.path
            if self.request.url.query:
                path += "?" + self.request.url.query
            raise SignInRequiredError(path)
        return self.me

    def report_link(self) -> str:
        request_id = getattr(self.request.state, "request_id", "")
        body = f"Page: {self.request.url.path}\nRequest: {request_id}\n\nWhat went wrong:\n"
        subject = quote("Problem on Haatly")
        return f"mailto:{self.settings.support_email}?subject={subject}&body={quote(body)}"

    def page(self, **values: Any) -> dict[str, Any]:
        return {
            "visit": self,
            "me": self.me,
            "set_cookies": self.api.set_cookies,
            "form_key": secrets.token_hex(16),
            **values,
        }


async def visit_of(request: Request) -> AsyncIterator[Visit]:
    settings: Settings = request.app.state.settings
    api = Internal(request, settings.public_origin)
    visit = Visit(request, api, settings)
    try:
        if request.cookies.get(SESSION_COOKIE):
            visit.me = await api.maybe("/me")
        if visit.me is not None and visit.checkout:
            groups = await api.maybe("/me/cart") or []
            visit.bag = sum(line["quantity"] for group in groups for line in group["lines"])
        yield visit
    finally:
        await api.close()


VisitDep = Annotated[Visit, Depends(visit_of)]
