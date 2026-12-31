"""Startup guard: never serve the app without a login on an address other computers can reach.

With auth off every caller gets the shell tool, file writes and bridge actions. That is acceptable only when the
server listens on the loopback interface (127.0.0.0/8, ::1, "localhost"). Any other bind host (0.0.0.0, ::, a LAN
address, a hostname) with auth off is refused. Used by web/server.py, run.py and the installers (via run.py).
Standard library only, so the launcher can import it without the web dependencies.
"""
import ipaddress
import socket


def is_loopback_host(host):
    """True only for addresses that are reachable from this computer alone."""
    h = str(host or "").strip().strip("[]").lower()
    if h == "localhost":
        return _resolves_to_loopback_only(h)
    try:
        ip = ipaddress.ip_address(h)
        mapped = getattr(ip, "ipv4_mapped", None)          # ::ffff:127.0.0.1 (a dual-stack socket) counts as 127.0.0.1
        return (mapped or ip).is_loopback
    except ValueError:
        return False                      # empty, a hostname or garbage: cannot prove it is loopback -> not trusted


def _resolves_to_loopback_only(name):
    """A name is trusted only if every address it resolves to is loopback (a hosts-file entry could point it elsewhere)."""
    try:
        addrs = {info[4][0] for info in socket.getaddrinfo(name, None)}
    except OSError:
        return False
    return bool(addrs) and all(is_loopback_host(a) for a in addrs)


def bind_refusal(host, auth_enabled):
    """None when the combination is safe, else an error message explaining how to fix it."""
    if auth_enabled or is_loopback_host(host):
        return None
    return ("Refusing to start: login is off ([web] auth_enabled = false / WEB_SIMPLE_AUTH_ENABLED=0) but the server would listen on %r, "
            "which other computers can reach. Without a login anyone on that network gets the shell tool, file writes and the bridge. "
            "Either set [web] host = \"127.0.0.1\", or turn the login on: set a password with "
            "`python scripts/ph_setup.py set-password` and [web] auth_enabled = true." % (str(host),))


def host_header_is_local(value):
    """True only for a Host header that names this computer literally: a loopback IP (127.0.0.0/8, [::1]) or "localhost", with an optional
    numeric port. Used when login is off, against DNS rebinding: a page on evil.example whose name is re-pointed to 127.0.0.1 reaches the
    server with Origin AND Host evil.example, so an Origin == Host check alone passes it. The name is not resolved here: a browser sends
    Host "localhost" only for a page it loaded from localhost itself."""
    h = str(value or "").strip().lower()
    if not h or len(h) > 300:
        return False
    if h.startswith("["):                                  # [v6]:port
        end = h.find("]")
        if end < 0:
            return False
        name, rest = h[1:end], h[end + 1:]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return False
    else:
        name, sep, port = h.partition(":")
        if sep and not port.isdigit():
            return False
    if name == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        return False
    return ip.is_loopback


def origin_is_own(origin, host):
    """True when an Origin header names the same host:port as the Host header (scheme ignored: a reverse proxy may change it).
    Shared by the bridge routes and the app-level cross-site check of web/server.py. The value "null" (sandboxed or file pages) is foreign."""
    return str(origin or "").split("://", 1)[-1] == str(host or "")
