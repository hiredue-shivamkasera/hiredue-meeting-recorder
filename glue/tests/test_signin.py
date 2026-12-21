"""Sign-in through admin.hiredue.com: the Cognito token check, the session cookie, deny by default, and Google group grants."""
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from recorder_glue import app as app_mod
from recorder_glue import signin
from recorder_glue.groups import GroupDirectory
from tests.test_app import SESSION_SECRET, as_user, make_client

ISS = "https://cognito-idp.ap-south-1.amazonaws.com/ap-south-1_LRq66WSxj"
CLIENT_ID = "admin-web-client"
OWN = {"Origin": "https://meetings.hiredue.com"}
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwks_for(key, kid="k1"):
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {"keys": [{**jwk, "kid": kid, "alg": "RS256", "use": "sig"}]}


def token(key=KEY, kid="k1", **over):
    now = int(time.time())
    claims = {"iss": ISS, "aud": CLIENT_ID, "token_use": "id", "exp": now + 3600, "iat": now, "email": "Asha.Rao@HireDue.com", "cognito:groups": ["hiredue.team@hiredue.com", "Founders@hiredue.com"], "hiredue_access": "meetings crm"}
    claims.update(over)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


def verifier(fetches=None):
    def fetch(url):
        if fetches is not None:
            fetches.append(url)
        return jwks_for(KEY)

    return signin.TokenVerifier("ap-south-1", "ap-south-1_LRq66WSxj", CLIENT_ID, "hiredue.com", fetch_jwks=fetch)


@pytest.fixture
def client(tmp_path):
    c, worker = make_client(tmp_path)
    app_mod.app.state.verifier = verifier()
    worker.jobs.seed("bot_1", meta={"title": "Board prep", "date": "2026-12-01"}, event={"people": [{"email": "a@hiredue.com", "name": "A"}]})
    worker.jobs.mark("bot_1", "done")
    return c, worker


def test_a_good_admin_token_becomes_a_person_with_lowercased_email_and_groups():
    fetches = []
    p = verifier(fetches).verify(token())
    assert p.email == "asha.rao@hiredue.com" and p.groups == {"hiredue.team@hiredue.com", "founders@hiredue.com"}
    assert fetches == [ISS + "/.well-known/jwks.json"]


@pytest.mark.parametrize("bad, status", [
    (dict(aud="some-other-app"), 401),
    (dict(iss="https://cognito-idp.ap-south-1.amazonaws.com/ap-south-1_other"), 401),
    (dict(exp=int(time.time()) - 3600, iat=int(time.time()) - 7200), 401),
    (dict(token_use="access"), 401),
    (dict(email="friend@gmail.com"), 403),
    (dict(hiredue_access="crm payments"), 403),
    (dict(hiredue_access=None), 403),
])
def test_tokens_the_recorder_must_refuse(bad, status):
    # Each of these is a way a real but wrong token could reach the page: another app's token, another pool, an old one, an access token, an outside account, an admin without the meetings section.
    with pytest.raises(signin.SignInRefused) as e:
        verifier().verify(token(**bad))
    assert e.value.status == status and e.value.reason


def test_a_token_signed_by_another_key_is_refused_after_one_refetch():
    fetches = []
    v = verifier(fetches)
    with pytest.raises(signin.SignInRefused):
        v.verify(token(key=OTHER_KEY, kid="k9"))
    with pytest.raises(signin.SignInRefused):
        v.verify(token(key=OTHER_KEY, kid="k8"))
    assert len(fetches) == 1  # unknown key ids may not make the glue fetch Cognito's keys on every request
    with pytest.raises(signin.SignInRefused):
        v.verify(token(key=OTHER_KEY))  # known kid, wrong signature


def test_star_access_is_enough_and_whole_admin_access_counts():
    assert verifier().verify(token(hiredue_access="*")).email == "asha.rao@hiredue.com"


def test_without_a_client_id_every_sign_in_is_refused():
    v = signin.TokenVerifier("ap-south-1", "ap-south-1_LRq66WSxj", "", "hiredue.com", fetch_jwks=lambda url: jwks_for(KEY))
    with pytest.raises(signin.SignInRefused) as e:
        v.verify(token())
    assert e.value.status == 503


def test_session_cookie_is_signed_and_expires():
    p = signin.Person("a@hiredue.com", frozenset({"g@hiredue.com"}), int(time.time()))
    value = signin.session_value("s1", p)
    assert signin.read_session("s1", value) == signin.Person(p.email, p.groups, p.issued_at, p.until)
    assert signin.read_session("s2", value) is None
    payload, sig = value.split(".")
    assert signin.read_session("s1", payload[:-2] + "xx." + sig) is None
    assert signin.read_session("s1", value, now=time.time() + signin.SESSION_TTL_S + 1) is None
    assert signin.read_session("", value) is None  # no secret configured: nobody is signed in


def test_session_route_sets_both_cookies_with_the_right_flags(client):
    c, _ = client
    r = c.post("/auth/session", json={"token": token()}, headers=OWN)
    assert r.status_code == 204
    cookies = r.headers.get_list("set-cookie")
    session = next(x for x in cookies if x.startswith("__Host-mr_session="))
    companion = next(x for x in cookies if x.startswith("__Host-mr_who="))
    max_age = int(session.split("Max-Age=")[1].split(";")[0])
    assert 3600 + 600 - 5 <= max_age <= 3600 + 600  # the token had an hour left: the session ends ten minutes after it, not after eight hours
    for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"):
        assert flag.lower() in session.lower(), flag
    assert "domain=" not in session.lower() and "domain=" not in companion.lower()  # __Host- cookies are refused by browsers if they name a Domain
    assert "httponly" not in companion.lower() and "secure" in companion.lower()
    value = session.split(";")[0].split("=", 1)[1]
    assert signin.read_session(SESSION_SECRET, value).email == "asha.rao@hiredue.com"


def test_session_route_refuses_other_origins_and_says_why(client):
    # Another site must not be able to plant its own session in the recorder, even with a valid token.
    c, _ = client
    assert c.post("/auth/session", json={"token": token()}, headers={"Origin": "https://admin.hiredue.com"}).status_code == 403
    assert c.post("/auth/session", json={"token": token()}).status_code == 403
    r = c.post("/auth/session", json={"token": token(email="x@gmail.com")}, headers=OWN)
    assert r.status_code == 403 and "hiredue.com" in r.json()["reason"]
    assert c.post("/auth/session", json={}, headers=OWN).status_code == 401


def test_a_session_ends_soon_after_the_admin_token_and_never_after_eight_hours():
    # Someone who loses admin access keeps a recorder session only until their last token runs out, plus ten minutes.
    now = int(time.time())
    short = verifier().verify(token(exp=now + 300))
    assert short.until == now + 300 + signin.PAST_TOKEN_S
    long = verifier().verify(token(exp=now + 48 * 3600))
    assert abs(long.until - (now + signin.SESSION_TTL_S)) <= 2
    value = signin.session_value("s1", short)
    assert signin.read_session("s1", value, now=now + 899) is not None
    assert signin.read_session("s1", value, now=now + 901) is None


def test_logout_clears_both_cookies_from_the_admin_page(client):
    c, _ = client
    r = c.post("/auth/logout", headers={"Origin": "https://admin.hiredue.com"})
    assert r.status_code == 204
    cleared = r.headers.get_list("set-cookie")
    assert all("secure" in x.lower() and "path=/" in x.lower() and "max-age=0" in x.lower() for x in cleared)  # a __Host- cookie is only cleared by a Set-Cookie that is itself Secure with Path=/
    assert {x.split("=")[0] for x in cleared} == {"__Host-mr_session", "__Host-mr_who"}
    assert c.post("/auth/logout", headers={"Origin": "https://meetings.hiredue.com"}).status_code == 204


def test_logout_from_any_other_site_is_refused(client):
    # Without this any page on the internet could sign people out of the recorder over and over.
    c, _ = client
    assert c.post("/auth/logout", headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/auth/logout", headers={"Origin": "https://crm.hiredue.com"}).status_code == 403
    assert c.post("/auth/logout").status_code == 403


@pytest.mark.parametrize("raw, expect", [
    ("/r/bot_x?t=5", "/r/bot_x?t=5"), ("/meetings", "/meetings"), (None, "/meetings"), ("", "/meetings"),
    ("//evil.example/x", "/meetings"), ("/\\evil.example", "/meetings"), ("https://evil.example", "/meetings"),
    ("/auth/embed?next=/x", "/meetings"), ("/auth", "/meetings"), ("/auth?x=1", "/meetings"), ("meetings", "/meetings"),
    ("/\t/evil.com", "/meetings"), ("/\n/evil.com", "/meetings"), ("/\r/evil.com", "/meetings"), ("/ /evil.com", "/meetings"), ("/\x00/evil.com", "/meetings"),
    ("/x\\y", "/meetings"), ("/\u2028/evil.com", "/meetings"), ("/r/bot_1?q=a%20b", "/r/bot_1?q=a%20b"),
])
def test_next_must_stay_on_this_site_and_off_the_sign_in_page(raw, expect):
    assert signin.safe_next(raw) == expect


def test_embed_page_carries_a_checked_next_and_may_be_framed_by_the_admin_panel(client):
    c, _ = client
    r = c.get("/auth/embed?next=//evil.example")
    assert r.status_code == 200 and 'data-next="/meetings"' in r.text and "/assets/auth.js" in r.text
    assert "frame-ancestors https://admin.hiredue.com" in r.headers["content-security-policy"]
    assert 'data-next="/r/bot_1"' in c.get("/auth/embed?next=/r/bot_1").text
    assert r.headers["cache-control"] == "public, max-age=600"


# One page and one data route from each part of the site: none may answer without a session.
PAGES = ["/", "/meetings", "/calendar", "/directories", "/directories/unfiled", "/status", "/vocabulary", "/r/bot_1", "/recordings"]
DATA = [("get", "/data/library"), ("get", "/data/cards?folder=all"), ("get", "/data/recordings/bot_1"), ("get", "/data/folders"), ("get", "/data/groups"), ("get", "/r/bot_1/thumb.jpg"), ("get", "/r/bot_1/download"), ("get", "/r/bot_1/stream"), ("get", "/jobs"), ("post", "/sync"), ("post", "/reprocess/bot_1"), ("post", "/data/recordings/bot_1/access"), ("post", "/record-now"), ("post", "/data/uploads"), ("get", "/status/canary/1/screenshot")]


@pytest.mark.parametrize("path", PAGES)
def test_a_page_without_a_session_runs_the_sign_in_handshake(client, path):
    c, _ = client
    r = c.get(path, headers={"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "iframe", "Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("https://meetings.hiredue.com/auth/embed?next=")
    assert "__Host-mr_who=" in r.headers.get("set-cookie", "") and "secure" in r.headers.get("set-cookie", "").lower()  # a stale companion would let the sign-in page skip the exchange and loop


@pytest.mark.parametrize("method, path", DATA)
def test_data_without_a_session_is_401(client, method, path):
    c, _ = client
    r = getattr(c, method)(path, headers={"Sec-Fetch-Mode": "cors"}, follow_redirects=False)
    assert r.status_code == 401, (path, r.status_code)


def test_a_form_post_without_a_session_returns_to_the_page_it_came_from(client):
    c, _ = client
    r = c.post("/data/recordings/bot_1/access", data={"email": "x@hiredue.com"}, headers={"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "same-origin", "Referer": "https://meetings.hiredue.com/r/bot_1"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "https://meetings.hiredue.com/auth/embed?next=%2Fr%2Fbot_1"


def test_public_routes_answer_without_a_session(client):
    c, _ = client
    assert c.get("/health").status_code == 200
    assert c.get("/speculation-rules.json").status_code == 200
    assert c.get("/assets/boot.js").status_code == 200
    assert c.post("/attendee/webhook", json={"idempotency_key": "x", "trigger": "nothing"}).status_code == 400  # reached the handler, which checks the signature


@pytest.mark.parametrize("path", ["/meetings", "/r/bot_1?t=30", "/directories/unfiled"])
def test_a_page_opened_on_its_own_goes_to_the_admin_panel_session_or_not(client, path):
    c, _ = client
    for headers in ({}, as_user("a@hiredue.com")):
        r = c.get(path, headers={**headers, "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate"}, follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"] == "https://admin.hiredue.com/meeting-recorder" + path


def test_downloads_and_data_opened_in_a_tab_are_not_sent_to_the_admin_panel(client):
    c, _ = client
    for path in ("/r/bot_1/download", "/data/library", "/r/bot_1/thumb.jpg"):
        r = c.get(path, headers={**as_user("a@hiredue.com"), "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate"}, follow_redirects=False)
        assert "admin.hiredue.com" not in r.headers.get("location", ""), path


def test_cloudflare_access_headers_grant_nothing(client):
    # Cloudflare Access no longer guards these routes, so anyone on the internet can send these headers.
    c, _ = client
    forged = {"Cf-Access-Authenticated-User-Email": "shivam.kasera@hiredue.com", "Cf-Access-Jwt-Assertion": token(), "Cookie": "CF_Authorization=" + token()}
    assert c.get("/data/library", headers=forged).status_code == 401
    assert c.get("/data/recordings/bot_1", headers=forged).status_code == 401


def test_a_signed_in_person_sees_pages_framed(client):
    c, _ = client
    r = c.get("/r/bot_1", headers={**as_user("a@hiredue.com"), "Sec-Fetch-Dest": "iframe", "Sec-Fetch-Mode": "navigate"})
    assert r.status_code == 200 and "Board prep" in r.text and 'data-admin-url="https://admin.hiredue.com"' in r.text


def test_a_recording_shared_with_a_group_opens_for_its_members_only(client):
    c, worker = client
    member = as_user("m@hiredue.com", groups=["hiredue.team@hiredue.com"])
    outsider = as_user("o@hiredue.com", groups=["sales@hiredue.com"])
    assert c.get("/data/recordings/bot_1", headers=member).status_code == 404
    r = c.post("/data/recordings/bot_1/access", json={"group": "HireDue.Team@hiredue.com"}, headers=as_user("a@hiredue.com"))
    assert r.status_code == 200 and {"email": "hiredue.team@hiredue.com", "source": "group"}.items() <= next(v for v in r.json()["viewers"] if v["source"] == "group").items()
    assert c.get("/data/recordings/bot_1", headers=member).status_code == 200
    assert c.get("/data/recordings/bot_1", headers=outsider).status_code == 404
    assert [i["bot_id"] for i in c.get("/data/library", headers=member).json()["items"]] == ["bot_1"]
    assert c.get("/data/library", headers=outsider).json()["items"] == []
    c.request("DELETE", "/data/recordings/bot_1/access", json={"group": "hiredue.team@hiredue.com"}, headers=as_user("a@hiredue.com"))
    assert c.get("/data/recordings/bot_1", headers=member).status_code == 404


def test_only_people_who_manage_a_recording_can_share_it_with_a_group(client):
    c, worker = client
    worker.jobs.add_viewer("bot_1", "viewer@hiredue.com", "a@hiredue.com")
    assert c.post("/data/recordings/bot_1/access", json={"group": "hiredue.team@hiredue.com"}, headers=as_user("viewer@hiredue.com")).status_code == 403
    assert c.post("/data/recordings/bot_1/access", json={"group": "team@gmail.com"}, headers=as_user("a@hiredue.com")).status_code == 400


def test_groups_list_is_live_and_cached_and_says_when_it_failed(client):
    c, _ = client
    calls = []
    clock = [0.0]

    listed = [{"email": "founders@hiredue.com", "name": "Founders"}, {"email": "hiredue.team@hiredue.com", "name": "Central team"}]

    def fetch():
        calls.append(1)
        return listed

    app_mod.app.state.groups = GroupDirectory(fetch, clock=lambda: clock[0], spawn=lambda fn: fn())
    me = as_user("a@hiredue.com")
    assert c.get("/data/groups", headers=me).json() == listed and len(calls) == 1
    c.get("/data/groups", headers=me)
    assert len(calls) == 1  # served from the cache
    clock[0] = 601
    c.get("/data/groups", headers=me)
    assert len(calls) == 2  # older than ten minutes: asked Google again (in the background in production; inline here)

    def broken():
        raise RuntimeError("no key")

    app_mod.app.state.groups = GroupDirectory(broken, spawn=lambda fn: fn())
    r = c.get("/data/groups", headers=me)
    assert r.status_code == 503 and "could not be loaded" in r.json()["detail"]


def test_watch_page_names_shared_groups_and_offers_the_group_picker(client):
    c, worker = client
    app_mod.app.state.groups = GroupDirectory(lambda: [{"email": "hiredue.team@hiredue.com", "name": "Central team"}])
    worker.jobs.add_viewer("bot_1", "group:hiredue.team@hiredue.com", "a@hiredue.com")
    html = c.get("/r/bot_1", headers=as_user("a@hiredue.com")).text
    assert "Share with a group" in html and "data-access-group" in html and 'data-shared="hiredue.team@hiredue.com ' in html
    assert ">Central team<" in html and ">Group" in html and 'name="group" value="hiredue.team@hiredue.com"' in html


def test_a_slow_group_list_never_holds_up_a_page():
    # A hung Directory call once a cache is warm must not slow the watch page; only the first load may wait, and only briefly.
    import threading

    release = threading.Event()
    calls = []
    clock = [0.0]

    def fetch():
        calls.append(1)
        if len(calls) > 1:
            release.wait(5)
        return [{"email": f"g{len(calls)}@hiredue.com", "name": "G"}]

    d = GroupDirectory(fetch, clock=lambda: clock[0], first_wait_s=2)
    assert d.list() == [{"email": "g1@hiredue.com", "name": "G"}]
    clock[0] = 601
    t0 = time.monotonic()
    assert d.list() == [{"email": "g1@hiredue.com", "name": "G"}]  # stale list served at once while the refresh hangs
    assert d.list() == [{"email": "g1@hiredue.com", "name": "G"}] and len(calls) == 2  # one refresh at a time
    assert time.monotonic() - t0 < 0.5
    release.set()


def test_the_first_group_load_gives_up_after_a_short_wait():
    import threading

    release = threading.Event()
    d = GroupDirectory(lambda: release.wait(5) and [], first_wait_s=0.1)
    t0 = time.monotonic()
    assert d.list() is None and time.monotonic() - t0 < 1
    release.set()


def test_someone_in_a_group_the_invite_went_to_has_every_invitee_right(client):
    c, worker = client
    worker.jobs.seed("bot_g", meta={"title": "Eng sync", "date": "2026-12-02"}, event={"people": [{"email": "a@hiredue.com"}, {"email": "Engineering@hiredue.com"}]})
    worker.jobs.mark("bot_g", "done")
    engineer = as_user("e@hiredue.com", groups=["engineering@hiredue.com"])
    assert c.get("/data/recordings/bot_g", headers=engineer).status_code == 200
    assert "bot_g" in [i["bot_id"] for i in c.get("/data/library", headers=engineer).json()["items"]]
    assert c.get("/data/recordings/bot_g", headers=as_user("s@hiredue.com", groups=["sales@hiredue.com"])).status_code == 404
    # Same rights as someone named on the invite: share, open to everyone, download.
    assert c.post("/data/recordings/bot_g/access", json={"email": "x@hiredue.com"}, headers=engineer).status_code == 200
    assert c.post("/data/recordings/bot_g/access/everyone", json={"on": True}, headers=engineer).status_code == 200
    assert c.get("/data/recordings/bot_g", headers=engineer).json()["access"]["can_manage"] is True
    added = as_user("x@hiredue.com")
    assert c.get("/data/recordings/bot_g", headers=added).json()["access"]["can_manage"] is False  # added by name: watches only


def test_founders_can_change_access_on_every_recording(client):
    # Founders are not on most invites; they must still be able to share or close any recording.
    c, worker = client
    worker.jobs.seed("bot_f", meta={"title": "Hiring sync", "date": "2026-12-03"}, event={"people": [{"email": "someone@hiredue.com"}]})
    worker.jobs.mark("bot_f", "done")
    founder = as_user("shivam.kasera@hiredue.com")
    assert c.post("/data/recordings/bot_f/access", json={"email": "x@hiredue.com"}, headers=founder).status_code == 200
    assert c.post("/data/recordings/bot_f/access", json={"group": "hiredue.team@hiredue.com"}, headers=founder).status_code == 200
    assert c.post("/data/recordings/bot_f/access/everyone", json={"on": True}, headers=founder).status_code == 200
    assert c.request("DELETE", "/data/recordings/bot_f/access", json={"email": "x@hiredue.com"}, headers=founder).status_code == 200
    assert c.get("/data/recordings/bot_f", headers=founder).json()["access"]["can_manage"] is True
