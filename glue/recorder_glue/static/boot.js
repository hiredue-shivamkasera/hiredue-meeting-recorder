// Runs before the page paints so a collapsed sidebar never flashes open; kept as a file because the Content-Security-Policy allows no inline script.
try { if (localStorage.getItem("sidebar") === "collapsed") document.documentElement.setAttribute("data-sidebar", "collapsed"); } catch (e) { /* storage blocked */ }
