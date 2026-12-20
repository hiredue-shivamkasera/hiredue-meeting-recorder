// Runs before the page paints so a collapsed sidebar never flashes open; kept as a file because the Content-Security-Policy allows no inline script.
try { if (localStorage.getItem("sidebar") === "collapsed") document.documentElement.setAttribute("data-sidebar", "collapsed"); } catch (e) { /* storage blocked */ }
// Grid or list for recording cards, remembered per browser; applied before paint so the page does not jump.
try { if (localStorage.getItem("lib-view") === "list") document.documentElement.setAttribute("data-lib-view", "list"); } catch (e) { /* storage blocked */ }
// Theme before first paint: a stored Light or Dark wins, otherwise the system setting. The dark class swaps every colour token in app.css; data-theme-pref picks the sidebar toggle's icon.
(function () {
  var pref = "system";
  try { var t = localStorage.getItem("theme"); if (t === "light" || t === "dark") pref = t; } catch (e) { /* storage blocked */ }
  var r = document.documentElement;
  r.setAttribute("data-theme-pref", pref);
  if (pref === "dark" || (pref === "system" && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches)) r.classList.add("dark");
})();
