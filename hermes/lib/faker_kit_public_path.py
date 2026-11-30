from __future__ import annotations

from typing import NamedTuple
from urllib.parse import urlsplit

from faker_kit_machine import PUBLIC_ROUTE_PATH

ACCESS_HOST_SUFFIX = ".cloudflareaccess.com"
ACCESS_PATH = "/cdn-cgi/access/"
ROUTE_GLOB = "/p/*/webhooks/*"
LOCATION_CHARS = 120
REPAIR = ("the owner's Pal app runs `faker-kit host update`, which restores the tunnel rule "
          "with the owner credential that add-project does not hold")


class Redirected(int):
    location: str

    def __new__(cls, status: int, location: str) -> Redirected:
        self = super().__new__(cls, status)
        self.location = location
        return self


class PublicPath(NamedTuple):
    cause: str
    why: str


def target(location: str, public_host: str) -> tuple[str, str]:
    parts = urlsplit(location)
    return (parts.hostname or public_host).lower(), (parts.path or "/")[:LOCATION_CHARS]


def diagnose(answer: int | str, public_url: str) -> PublicPath:
    public_host = (urlsplit(public_url).hostname or "").lower()
    if isinstance(answer, str):
        return PublicPath("no_answer", f"the public address {public_host} did not answer ({answer}): the owner checks that the tunnel service runs and the DNS record exists; "
                                       f"{REPAIR}, which also restarts the tunnel service")
    if isinstance(answer, Redirected) or 300 <= answer < 400:
        host, path = target(getattr(answer, "location", ""), public_host)
        if host.endswith(ACCESS_HOST_SUFFIX) or path.startswith(ACCESS_PATH):
            return PublicPath("access", f"Cloudflare Access is in front of {public_host} (it redirects to {host}{path}): "
                                        f"add a bypass for {ROUTE_GLOB} in the Zero Trust dashboard (owner step)")
        if host != public_host:
            return PublicPath("other_host", f"the redirect goes to {host}{path}, not to Cloudflare Access: the owner checks what is configured in front of {public_host}")
        return PublicPath("same_host_redirect", f"{public_host} redirects the route to {path} on its own host, not to Cloudflare Access; "
                                                f"if the tunnel config lacks the rule {PUBLIC_ROUTE_PATH} or is stale, {REPAIR}")
    if answer == 404:
        return PublicPath("no_tunnel_rule", f"the tunnel has no rule for this path on {public_host}: {REPAIR}")
    return PublicPath(f"answered_{answer}", f"{public_host} answered {answer} while the local listener answered: {REPAIR}")
