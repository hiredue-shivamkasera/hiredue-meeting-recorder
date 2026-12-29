"""Every page we serve must run under the Content-Security-Policy in app.py without a violation. Only Cloudflare's injected beacon (static.cloudflareinsights.com) is meant to be blocked; it is added at the edge and never appears in these pages."""
from html.parser import HTMLParser
from urllib.parse import urlsplit

from recorder_glue import app as app_mod

from test_app import as_user, seeded

OWN = "meetings.hiredue.com"
# Hosts the CSP allows per kind of fetch, mirroring app.CSP.
ALLOWED = {"script": {OWN}, "style": {OWN}, "img": {OWN}, "media": {OWN}, "form": {OWN}, "preconnect": set()}


class Violations(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found: list[str] = []

    def _check(self, kind: str, url: str | None) -> None:
        if not url or url.startswith(("#", "/", "?")) and not url.startswith("//"):
            return
        if url.startswith("data:") and kind == "img":
            return
        if url.lower().startswith("javascript:"):
            self.found.append(f"javascript: URL in {kind}")
            return
        host = urlsplit(url).hostname
        if host not in ALLOWED[kind]:
            self.found.append(f"{kind} from {host}: {url[:80]}")

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        for name, value in attrs:
            if name.startswith("on"):
                self.found.append(f"inline handler {name} on <{tag}>")
            if name in ("href", "src", "action") and (value or "").lower().startswith("javascript:"):
                self.found.append(f"javascript: URL on <{tag}>")
        if tag == "script":
            if a.get("src"):
                self._check("script", a["src"])
            elif a.get("type") != "application/json":
                self.found.append("inline <script> with code")
        elif tag == "link":
            rel = (a.get("rel") or "").lower()
            if "stylesheet" in rel:
                self._check("style", a.get("href"))
            elif "icon" in rel:
                self._check("img", a.get("href"))
            elif "preconnect" in rel:
                self._check("preconnect", a.get("href"))
        elif tag == "img":
            self._check("img", a.get("src"))
        elif tag in ("video", "audio", "source"):
            self._check("media", a.get("src"))
        elif tag == "form":
            self._check("form", a.get("action"))
        elif tag in ("iframe", "object", "embed", "frame"):
            self.found.append(f"<{tag}> is not allowed")


def violations(html: str) -> list[str]:
    p = Violations()
    p.feed(html)
    return p.found


def test_the_checker_catches_what_the_csp_blocks():
    # Proves the guard below can fail: each of these would be blocked in the browser.
    assert violations('<script>alert(1)</script><button onclick="x()"></button><img src="https://i.ytimg.com/a.jpg"><a href="javascript:x()">')


def test_every_page_runs_under_the_csp(tmp_path, monkeypatch):
    client, worker = seeded(tmp_path)

    class Attendee:
        def calendar_events(self, cal, updated_after=None):
            return iter(())

        def active_bots(self):
            return []

        def recording(self, bot_id):
            return {"url": None}

    worker.attendee = Attendee()
    monkeypatch.setattr(app_mod, "_health", lambda request: {"ready": True, "verdict": "READY", "warnings": [], "checked_at": "now", "checks": {}})
    me = as_user("a@hiredue.com")
    pages = ["/meetings", "/meetings?tab=upcoming", "/directories", "/calendar?d=2026-12-18", "/calendar?view=month&d=2026-12-01", "/r/bot_1"]
    for path in pages:
        r = client.get(path, headers={**me, "Accept": "text/html"})
        assert r.status_code == 200, path
        assert r.headers["content-security-policy"] == app_mod.csp_for(app_mod.app.state.settings)  # v7: CSP plus the recordings bucket in connect-src and media-src
        assert violations(r.text) == [], path
    status = client.get("/status", headers={**me, "Accept": "text/html"})
    assert violations(status.text) == []
