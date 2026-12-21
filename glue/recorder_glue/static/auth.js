// The sign-in handshake on /auth/embed: the admin panel (admin.hiredue.com) has already signed the person in with Google, so this page asks it for that ID token, swaps it for this site's session cookie and moves on. Opened outside the panel, it sends the person to the same page inside the panel instead.
(function () {
  "use strict";
  var root = document.documentElement;
  var adminUrl = root.getAttribute("data-admin-url") || "";
  var origins = (root.getAttribute("data-embed-origins") || "").split(" ").filter(Boolean);
  var next = root.getAttribute("data-next") || "/meetings";
  var message = document.getElementById("auth-message");
  // Usually this page is gone within a few milliseconds; the text only appears if signing in actually takes a while, so it does not flash on every page.
  var box = document.getElementById("auth-box");
  function reveal() { if (box) box.classList.remove("invisible"); }
  setTimeout(reveal, 600);
  // A session with more than this left is reused without a token exchange; closer to its end (the admin token's expiry plus ten minutes) the token is exchanged again, so lost access and Google group changes arrive within the hour.
  var MIN_LEFT_S = 10 * 60;

  var framed;
  try { framed = window.self !== window.top; } catch (e) { framed = true; /* a cross-origin parent can refuse even the comparison */ }
  if (!framed) { location.replace(adminUrl + "/meeting-recorder" + next); return; }

  function b64json(text) {
    var s = text.replace(/-/g, "+").replace(/_/g, "/");
    while (s.length % 4) s += "=";
    return JSON.parse(atob(s));
  }
  // Read without checking the signature: it only decides whether to skip the exchange, and the server checks every token it is sent.
  function tokenEmail(token) { try { return String(b64json(token.split(".")[1]).email || "").toLowerCase(); } catch (e) { return ""; } }
  function currentSession() {
    var m = document.cookie.match(/(?:^|;\s*)__Host-mr_who=([^;]*)/);
    if (!m) return null;
    try { return b64json(decodeURIComponent(m[1])); } catch (e) { return null; }
  }

  function fail(reason, replyOrigin) {
    reveal();
    document.getElementById("auth-title").textContent = "Could not sign you in";
    message.textContent = reason;
    try { window.parent.postMessage({ type: "meeting-recorder:auth-failed", reason: reason }, replyOrigin); } catch (e) { /* parent gone */ }
  }

  var handled = false;
  window.addEventListener("message", function (e) {
    if (handled || e.source !== window.parent || origins.indexOf(e.origin) === -1) return;
    var data = e.data || {};
    if (data.type !== "meeting-recorder:token" || typeof data.token !== "string" || !data.token) return;
    handled = true;
    var who = currentSession();
    if (who && who.e && who.e === tokenEmail(data.token) && Number(who.x) - Date.now() / 1000 > MIN_LEFT_S) { location.replace(next); return; }
    message.textContent = "Checking your admin sign-in.";
    fetch("/auth/session", { method: "POST", headers: { "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify({ token: data.token }) }).then(function (r) {
      if (r.status === 204) { location.replace(next); return; }
      return r.json().catch(function () { return {}; }).then(function (d) { fail(d.reason || "The meeting recorder refused the sign-in (HTTP " + r.status + ").", e.origin); });
    }, function () { fail("Could not reach the meeting recorder. Check the connection and reload.", e.origin); });
  });

  // postMessage drops a message whose target origin is not the parent's, so asking every allowed origin reaches exactly the one that framed us.
  origins.forEach(function (o) { try { window.parent.postMessage({ type: "meeting-recorder:auth-needed" }, o); } catch (e) { /* not that parent */ } });
  setTimeout(function () { if (!handled) message.textContent = "admin.hiredue.com has not answered. Reload the page; if this keeps happening, sign out of the admin panel and back in."; }, 10000);
})();
