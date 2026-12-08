"""Example policy: data sent outside goes only to allowed hosts.

For tools that make network requests (fetching a page, calling an API,
posting a message...). A URL whose host is not allowed is refused, so an
agent cannot send data to an arbitrary server through these tools.

Configuration:

    [policy]
    path = "outbound_data.py"

    [policy.settings]
    network_tools = ["fetch"]                    # tools that reach the network
    url_arguments = ["url"]                      # arguments holding a URL
    allowed_hosts = ["docs.python.org", "api.github.com"]
    allow_subdomains = false
"""

from urllib.parse import urlsplit

from sinmonto import Field, rule

from sinmonto_mcp import allow, deny


def host_allowed(host, allowed, subdomains):
    host = host.lower().rstrip(".")
    for name in allowed:
        name = name.lower().rstrip(".")
        if host == name or (subdomains and host.endswith("." + name)):
            return True
    return False


def register(engine, settings):
    tools = tuple(settings.get("network_tools", ["fetch"]))
    url_arguments = tuple(settings.get("url_arguments", ["url"]))
    allowed = tuple(settings.get("allowed_hosts", []))
    subdomains = bool(settings.get("allow_subdomains", False))

    @rule(name="outbound_hosts", priority=100, condition=Field("tool").in_(tools),
          engine=engine)
    def outbound_hosts(ctx, fact):
        arguments = fact.payload["arguments"]
        urls = [str(arguments[k]) for k in url_arguments if arguments.get(k) is not None]
        if not urls:
            return deny("outbound_hosts", "no URL argument")
        for url in urls:
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                return deny("outbound_hosts", "only http(s) URLs with a host are allowed")
            if parts.username or parts.password:
                return deny("outbound_hosts", "credentials in URLs are not allowed")
            if not host_allowed(parts.hostname, allowed, subdomains):
                return deny("outbound_hosts", f"host {parts.hostname} is not in allowed_hosts")
        return allow("outbound_hosts", "all hosts are allowed")
