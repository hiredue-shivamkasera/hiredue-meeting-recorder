// Runs before the page paints so a collapsed sidebar never flashes open; kept as a file because the Content-Security-Policy allows no inline script.
try { if (localStorage.getItem("sidebar") === "collapsed") document.documentElement.setAttribute("data-sidebar", "collapsed"); } catch (e) { /* storage blocked */ }
// Grid or list for recording cards, remembered per browser; applied before paint so the page does not jump.
try { if (localStorage.getItem("lib-view") === "list") document.documentElement.setAttribute("data-lib-view", "list"); } catch (e) { /* storage blocked */ }
// Inside the admin panel's frame (admin.hiredue.com/meeting-recorder): the admin sidebar replaces ours, so CSS hides our sidebar, header, tab bar and footer before first paint.
var EMBEDDED = false;
try { EMBEDDED = window.self !== window.top; } catch (e) { EMBEDDED = true; /* a cross-origin parent can refuse even the comparison */ }
if (EMBEDDED) document.documentElement.setAttribute("data-embed", "");
// Opened on its own: every page lives inside admin.hiredue.com, where people sign in. The server already redirects browsers that send Sec-Fetch-Dest; this covers the ones that do not. The sign-in page handles itself (auth.js).
var ADMIN_URL = document.documentElement.getAttribute("data-admin-url");
if (!EMBEDDED && ADMIN_URL && location.pathname.indexOf("/auth/") !== 0) location.replace(ADMIN_URL + "/meeting-recorder" + location.pathname + location.search + location.hash);
// Theme before first paint: a stored Light or Dark wins, otherwise the system setting. The dark class swaps every colour token in app.css; data-theme-pref picks the sidebar toggle's icon.
(function () {
  var pref = "system";
  // In the admin panel the page follows the system setting, as the admin panel does, so the two halves of the screen always match.
  try { var t = localStorage.getItem("theme"); if (!EMBEDDED && (t === "light" || t === "dark")) pref = t; } catch (e) { /* storage blocked */ }
  var r = document.documentElement;
  r.setAttribute("data-theme-pref", pref);
  if (pref === "dark" || (pref === "system" && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches)) r.classList.add("dark");
})();
