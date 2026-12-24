"""The servers that hold only task sandboxes, as the edge knows them, for the Logs and Google Cloud pages.

The release stack names them in MH_ADDED_SERVERS when it moves the edge, and the setting is not there without one. A
log line's own entry names the server it came from. Google Cloud's name for one is mh-server-2. People read "Server 2".
"""

import re

from meta_harness import environment, fallback

NAME = re.compile(r"mh-server-([1-9][0-9]*)")


def said(name: str) -> str:
    """The server's name for people. Empty for the main server, and for anything else that is no added server."""
    found = NAME.fullmatch(name)
    return f"Server {found[1]}" if found else ""


def there() -> list[dict[str, str]]:
    """Each server the release stack named, with Google Cloud's name for it and the one people read. None of them when
    one is not a server's name, which the edge logs at startup: the setting only adds links to a page."""
    raw = environment.MH_ADDED_SERVERS()
    names = [name for name in raw.split(",") if name]
    if not all(said(name) for name in names):
        rule = "a list of servers such as mh-server-1,mh-server-2"
        return fallback.defaulted(
            environment.MH_ADDED_SERVERS.name, raw, [], rule, fix="Run the deploy again, which sets it"
        )
    return [{"name": name, "said": said(name)} for name in names]
