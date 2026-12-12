"""Example policy: data sent outside goes only to allowed hosts.

For tools that make network requests (fetching a page, calling an API,
posting a message...). A URL whose host is not allowed is refused, so an
agent cannot send data to an arbitrary server through these tools.

Two URL parsers can disagree on the host of an odd URL (a backslash, a
space, a control character, credentials): this policy refuses such URLs
instead of guessing how the server will read them. It accepts only http and
https URLs made of printable ASCII characters, without credentials, whose
host is listed (or a subdomain of a listed host, if allowed).

Configuration:

    [policy]
    path = "outbound_data.py"

    [policy.settings]
    network_tools = ["fetch"]                    # tools that reach the network
    url_arguments = ["url"]                      # arguments holding a URL
    allowed_hosts = ["docs.python.org", "api.github.com"]
    allow_subdomains = false
"""

import re
from urllib.parse import urlsplit

from sinmonto import rule

from sinmonto_mcp import ALLOW, DENY, allow, calls, deny

#: printable ASCII, without the characters parsers treat differently
SAFE_URL = re.compile(r"[!#-;=?-\[\]_a-z~]+", re.IGNORECASE)


def host_allowed(host, allowed, subdomains):
    host = host.lower().rstrip(".")
    for name in allowed:
        name = name.lower().rstrip(".")
        if host == name or (subdomains and host.endswith("." + name)):
            return True
    return False


def url_problem(url, allowed, subdomains):
    """Why the URL is refused, or None."""
    if not isinstance(url, str):
        return "a URL argument is not a string"
    if not SAFE_URL.fullmatch(url):
        return "the URL holds characters that parsers read differently"
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return "only http(s) URLs with a host are allowed"
    if "@" in parts.netloc:
        return "credentials in URLs are not allowed"
    if not host_allowed(parts.hostname, allowed, subdomains):
        return f"host {parts.hostname} is not in allowed_hosts"
    return None


def register(engine, settings):
    tools = settings.get("network_tools", ["fetch"])
    url_arguments = tuple(settings.get("url_arguments", ["url"]))
    allowed = tuple(settings.get("allowed_hosts", []))
    subdomains = bool(settings.get("allow_subdomains", False))

    @rule(name="outbound_hosts", priority=100, on=calls(tools), emits=(ALLOW, DENY),
          writes=(), derives=False, engine=engine)
    def outbound_hosts(ctx, fact):
        arguments = fact.payload["arguments"]
        urls = [arguments[k] for k in url_arguments if k in arguments]
        if not urls:
            return deny("outbound_hosts", "no URL argument")
        for url in urls:
            problem = url_problem(url, allowed, subdomains)
            if problem is not None:
                return deny("outbound_hosts", problem)
        return allow("outbound_hosts", "every host is allowed")
