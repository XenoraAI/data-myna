"""Where the address of a person's own AI server leads: this computer, their private network, or the internet."""
import ipaddress
import socket
from urllib.parse import urlsplit

from domain.errors import ConnectorError

PLACES = ("computer", "network", "internet")  # from near to far
_PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10")]


def _of_ip(ip) -> str:
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_loopback or ip.is_unspecified:
        return "computer"
    return "network" if any(ip in n for n in _PRIVATE if n.version == ip.version) else "internet"


def host(url: str) -> str:
    return (urlsplit(url).hostname or "").rstrip(".")


def place(url: str) -> str | None:
    """None: a name that nobody knows here. A name with several addresses counts as the farthest of them."""
    name = host(url)
    if name == "localhost" or name.endswith(".localhost"):
        return "computer"
    try:
        found = [ipaddress.ip_address(name.partition("%")[0])]
    except ValueError:
        try:
            found = [ipaddress.ip_address(a[4][0].partition("%")[0]) for a in socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)]
        except (OSError, UnicodeError):
            return None
    return max((_of_ip(ip) for ip in found), key=PLACES.index)


def check(url: str, agreed: str = "") -> str:
    """The place of an address that may be used, or an error. `agreed`: the place the person said yes to."""
    bad = ConnectorError("BAD_URL", "Enter the server's address, for example http://localhost:11434/v1")
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018  (raises when it is no number)
    except ValueError:
        raise bad from None
    if parts.scheme not in ("http", "https") or not parts.hostname or "\\" in url or any(c.isspace() for c in url):
        raise bad
    if "@" in parts.netloc:
        raise ConnectorError("BAD_URL", "Leave the user name and password out of the address.", "A key goes into the field below: it is stored encrypted.")
    name, plain, where = host(url), parts.scheme == "http", place(url)
    if where is None and plain:
        raise ConnectorError("BAD_URL", f"{name} was not found.", "Check the address and your network.")
    where = where or "internet"  # behind a proxy, names on the internet may be unknown here
    if where == "internet" and plain:
        raise ConnectorError("BAD_URL", f"{name} is on the internet, and http:// sends everything there unencrypted.", "Use an address that starts with https://")
    if PLACES.index(where) > PLACES.index(agreed or "computer"):
        what = "Your questions, the names in your data and result rows would go there"
        if where == "network":
            raise ConnectorError("ADDRESS_NETWORK", f"{name} is another computer in your private network.",
                                 f"{what}{', unencrypted, because the address starts with http://' if plain else ''}. If you agree, it counts as local, like a model on this computer.")
        raise ConnectorError("ADDRESS_INTERNET", f"{name} is on the internet.", f"{what}, encrypted. It does not count as a local model.")
    return where
