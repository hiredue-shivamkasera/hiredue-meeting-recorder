// Runs before the page paints so a collapsed sidebar never flashes open; kept as a file because the Content-Security-Policy allows no inline script.
try { if (localStorage.getItem("sidebar") === "collapsed") document.documentElement.setAttribute("data-sidebar", "collapsed"); } catch (e) { /* storage blocked */ }
// Grid or list for recording cards, remembered per browser; applied before paint so the page does not jump.
try { if (localStorage.getItem("lib-view") === "list") document.documentElement.setAttribute("data-lib-view", "list"); } catch (e) { /* storage blocked */ }
