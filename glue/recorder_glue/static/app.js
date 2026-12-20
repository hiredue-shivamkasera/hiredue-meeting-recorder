// Small enhancements on top of server-rendered pages. Every control here also works as a plain link or form without this file; this adds dialogs, copy, tabs, seeking, live action status and instant search.
(function () {
  "use strict";
  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };

  function toast(text) {
    var t = $("#toast");
    if (!t) return;
    t.textContent = text;
    t.classList.add("show");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(function () { t.classList.remove("show"); }, 2200);
  }

  // Controls that used inline handlers before the Content-Security-Policy: sidebar collapse, the schedule form's switch, auto-submitting pickers, select-on-click fields.
  document.addEventListener("click", function (e) {
    var collapse = e.target.closest("[data-collapse-sidebar]");
    if (collapse) {
      var r = document.documentElement, c = r.getAttribute("data-sidebar") === "collapsed";
      if (c) r.removeAttribute("data-sidebar"); else r.setAttribute("data-sidebar", "collapsed");
      try { localStorage.setItem("sidebar", c ? "open" : "collapsed"); } catch (err) { /* storage blocked */ }
    }
    var field = e.target.closest("[data-select-all]");
    if (field) field.select();
  });
  document.addEventListener("change", function (e) {
    if (e.target.matches("[data-switch-input]")) e.target.parentElement.dataset.state = e.target.checked ? "checked" : "unchecked";
    if (e.target.matches("[data-autosubmit]")) e.target.form.submit();
  });

  // Dialogs: links point at #id so they open through :target without JavaScript; here they open as real modals with focus trapping and Escape.
  function openDialog(id) {
    var d = document.getElementById(id);
    if (!d || d.tagName !== "DIALOG" || d.open) return;
    d.showModal();
    var first = d.querySelector("input:not([type=hidden]), select, textarea");
    if (first) first.focus();
  }
  document.addEventListener("click", function (e) {
    var opener = e.target.closest("[data-dialog]");
    if (opener) {
      e.preventDefault();
      openDialog(opener.getAttribute("href").slice(1));
      return;
    }
    var closer = e.target.closest("[data-close]");
    if (closer && closer.closest("dialog")) {
      e.preventDefault();
      closer.closest("dialog").close();
      return;
    }
    if (e.target.tagName === "DIALOG") e.target.close();  // a click on the backdrop lands on the dialog element itself
    $$("details.menu[open]").forEach(function (m) { if (!m.contains(e.target)) m.removeAttribute("open"); });
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") $$("details.menu[open]").forEach(function (m) { m.removeAttribute("open"); m.querySelector("summary").focus(); });
  });
  $$("dialog").forEach(function (d) {
    d.addEventListener("close", function () { if (location.hash === "#" + d.id) history.replaceState(null, "", location.pathname + location.search); });
  });
  if (location.hash.length > 1) openDialog(location.hash.slice(1));

  // Copy buttons: data-copy-from names a <script type="application/json"> holding the plain text; data-copy-text carries it inline.
  function copied(btn, ok) {
    var label = btn.querySelector("[data-copy-label]");
    if (!label) return;
    var was = label.dataset.was || label.textContent;
    label.dataset.was = was;
    label.textContent = ok ? "Copied" : "Copy failed";
    setTimeout(function () { label.textContent = was; }, 1800);
  }
  // The Clipboard API needs a secure context and permission; the old execCommand route still works in most browsers when it is refused.
  function copyText(text) {
    function legacy() {
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
      area.remove();
      return ok ? Promise.resolve() : Promise.reject(new Error("copy refused"));
    }
    try {
      if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text).catch(legacy);
    } catch (err) { /* fall through */ }
    return legacy();
  }
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-copy-from], [data-copy-text]");
    if (!btn) return;
    var text = btn.dataset.copyText;
    if (text === undefined) text = JSON.parse(document.getElementById(btn.dataset.copyFrom).textContent);
    copyText(text).then(function () { copied(btn, true); }, function () { copied(btn, false); toast("The browser refused to copy. Select the text and copy it by hand."); });
  });

  // Tabs. Without JavaScript both panels show, one under the other.
  $$("[data-tabs]").forEach(function (list) {
    var tabs = $$("[role=tab]", list);
    function select(tab, focus) {
      tabs.forEach(function (t) {
        var on = t === tab;
        t.setAttribute("aria-selected", on ? "true" : "false");
        t.tabIndex = on ? 0 : -1;
        document.getElementById(t.getAttribute("aria-controls")).hidden = !on;
      });
      if (focus) tab.focus();
      try { sessionStorage.setItem("tab", tab.id); } catch (err) { /* private mode */ }
    }
    tabs.forEach(function (t, i) {
      t.addEventListener("click", function () { select(t); });
      t.addEventListener("keydown", function (e) {
        if (e.key === "ArrowRight" || e.key === "ArrowLeft") select(tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length], true);
      });
    });
    var saved = null;
    try { saved = document.getElementById(sessionStorage.getItem("tab")); } catch (err) { /* private mode */ }
    select(tabs.indexOf(saved) >= 0 ? saved : tabs[0]);
  });

  // Player: timestamps seek, the line being spoken is highlighted, and a stream that fails to load shows the empty state.
  var video = $("[data-player]");
  if (video) {
    video.addEventListener("error", function () { video.hidden = true; $("[data-player-error]").classList.remove("hidden"); });
    var lines = $$("[data-transcript-list] [data-t]");
    var times = lines.map(function (l) { return Number(l.dataset.t); });
    var list = $("[data-transcript-list]");
    var current = null;
    var userScrolledAt = 0;
    if (list) list.addEventListener("wheel", function () { userScrolledAt = Date.now(); }, { passive: true });
    document.addEventListener("click", function (e) {
      var b = e.target.closest("[data-seek]");
      if (!b) return;
      video.currentTime = Number(b.dataset.seek);
      video.play();
      video.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
    video.addEventListener("timeupdate", function () {
      var t = video.currentTime, i = -1;
      for (var k = 0; k < times.length && times[k] <= t; k++) i = k;
      var next = i >= 0 ? lines[i] : null;
      if (next === current) return;
      if (current) current.classList.remove("current");
      current = next;
      if (!current) return;
      current.classList.add("current");
      // Follow the line only when the transcript is on screen and the person has not scrolled it in the last few seconds.
      if (list && !list.closest("[hidden]") && Date.now() - userScrolledAt > 4000) {
        var top = current.offsetTop - list.offsetTop;
        if (top < list.scrollTop || top > list.scrollTop + list.clientHeight - 48) list.scrollTo({ top: top - 48, behavior: "smooth" });
      }
    });
  }

  // Watch page actions: start them with fetch, then poll the recording's JSON and swap in the server-rendered action bar when a status changes.
  var bar = $("[data-actions]");
  function signature(actions) {
    return Object.keys(actions).sort().map(function (k) { return k + ":" + ((actions[k] || {}).status || "") + ";"; }).join("");
  }
  function refreshBar() {
    return fetch(location.pathname, { headers: { Accept: "text/html" }, credentials: "same-origin" }).then(function (r) { return r.text(); }).then(function (html) {
      var fresh = new DOMParser().parseFromString(html, "text/html").querySelector("[data-actions]");
      if (!fresh) return;
      bar.replaceWith(fresh);
      bar = fresh;
      if (bar.dataset.busy) { pollUntil = Date.now() + 10 * 60 * 1000; poll(); }
    });
  }
  // Polls stop while the tab is hidden and give up after 10 minutes; a YouTube upload can take longer, and a forgotten tab should not poll all day.
  var pollUntil = Date.now() + 10 * 60 * 1000;
  function poll() {
    clearTimeout(poll.timer);
    if (document.hidden) return;
    if (Date.now() > pollUntil) {
      var note = bar.querySelector("[aria-live=polite]");
      if (note) note.textContent = "Still working. Reload the page to see the latest status.";
      return;
    }
    poll.timer = setTimeout(function () {
      fetch(bar.dataset.src, { headers: { Accept: "application/json" }, credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) {
        if (!d) return poll();
        if (signature(d.actions) !== bar.dataset.sig) return refreshBar();
        poll();
      }, poll);
    }, 4000);
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden && bar && bar.dataset.busy) poll(); });
  if (bar) {
    if (bar.dataset.busy) poll();
    document.addEventListener("submit", function (e) {
      var form = e.target.closest("[data-action-form]");
      if (!form) return;
      e.preventDefault();
      var btn = form.querySelector("button");
      btn.disabled = true;
      fetch(form.action, { method: "POST", headers: { Accept: "application/json" }, credentials: "same-origin" }).then(function (r) {
        if (r.ok) return refreshBar();
        return r.json().then(function (d) { toast(d.detail || "That did not start."); btn.disabled = false; });
      }, function () { toast("Network error. Try again."); btn.disabled = false; });
    });
  }

  // Access panel: add someone without leaving the dialog, and show a refusal (for example a non-HireDue address) next to the field.
  $$("[data-access-add]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var input = form.querySelector("input[name=email]");
      var msg = form.querySelector("[data-access-error]");
      if (!msg) {
        msg = document.createElement("p");
        msg.className = "text-xs text-red-700";
        msg.setAttribute("data-access-error", "");
        msg.setAttribute("role", "alert");
        input.parentNode.after(msg);
      }
      msg.textContent = "";
      fetch(form.action, { method: "POST", headers: { Accept: "application/json", "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify({ email: input.value }) }).then(function (r) {
        if (r.ok) { location.assign(location.pathname + "?ok=" + encodeURIComponent(input.value.trim().toLowerCase() + " can now watch this recording.") + "#access"); return; }
        return r.json().then(function (d) { msg.textContent = d.detail || "Could not add that person."; input.focus(); });
      }, function () { msg.textContent = "Network error. Try again."; });
    });
  });

  // Meetings and Directories: filter the cards on the page as the person types; the form still submits to the server for a full search.
  $$("[data-filter]").forEach(function (input) {
    var scope = $(input.dataset.filter);
    if (!scope) return;
    var empty = scope.nextElementSibling && scope.nextElementSibling.matches("[data-filter-empty]") ? scope.nextElementSibling : null;  // the message sits after the list, outside it
    input.addEventListener("input", function () {
      var q = input.value.trim().toLowerCase(), shown = 0;
      $$("[data-row]", scope).forEach(function (row) {
        var hit = !row.hasAttribute("data-removed") && (!q || row.dataset.search.indexOf(q) >= 0);
        row.hidden = !hit;
        if (hit && row.offsetParent !== null) shown++;
      });
      if (empty) empty.classList.toggle("hidden", shown > 0 || !q);
    });
  });

  // Calendar: open the week scrolled to the morning or the first meeting, and keep the now-line on the clock.
  var weekScroll = $("[data-week-scroll]");
  if (weekScroll) {
    var nowLine = $("[data-now-line]");
    var firstBlock = $(".ev-abs", weekScroll);
    var target = nowLine ? nowLine.offsetTop - 160 : firstBlock ? Math.min.apply(null, $$(".ev-abs", weekScroll).map(function (b) { return b.offsetTop; })) - 24 : 0;
    weekScroll.scrollTop = Math.max(0, target);
    if (nowLine) setInterval(function () {
      var ist = new Date(Date.now() + (330 + new Date().getTimezoneOffset()) * 60000);
      nowLine.style.top = Math.round(((ist.getHours() - Number(nowLine.dataset.first)) * 60 + ist.getMinutes()) * Number(nowLine.dataset.hour) / 60) + "px";
    }, 60000);
  }

  // Thumbnails that fail to load (not made yet, or the link expired) fall back to the placeholder drawn underneath them.
  function dropThumb(img) { if (img && img.parentNode) img.parentNode.removeChild(img); }
  document.addEventListener("error", function (e) { if (e.target.matches && e.target.matches("img[data-thumb]")) dropThumb(e.target); }, true);
  $$("img[data-thumb]").forEach(function (img) { if (img.complete && img.naturalWidth === 0) dropThumb(img); });

  // Grid or list: one set of cards restyled by CSS. The choice is remembered in the browser and written to the URL so a shared link opens the same way.
  var root = document.documentElement;
  function currentView() {
    var lib = $("[data-lib]");
    return (lib && lib.dataset.view) || root.getAttribute("data-lib-view") || "grid";
  }
  function paintToggles() {
    var v = currentView();
    $$("[data-view-toggle] [data-view]").forEach(function (a) { a.setAttribute("aria-pressed", a.dataset.view === v ? "true" : "false"); });
  }
  function setView(v) {
    if (v === "list") root.setAttribute("data-lib-view", "list"); else root.removeAttribute("data-lib-view");
    $$("[data-lib]").forEach(function (l) { l.removeAttribute("data-view"); });
    try { localStorage.setItem("lib-view", v); } catch (err) { /* storage blocked */ }
    var u = new URL(location.href);
    u.searchParams.set("view", v);
    history.replaceState(null, "", u.pathname + u.search + u.hash);
    paintToggles();
  }
  if ($("[data-view-toggle]")) {
    var explicit = new URL(location.href).searchParams.get("view");
    if (explicit === "grid" || explicit === "list") { try { localStorage.setItem("lib-view", explicit); } catch (err) { /* storage blocked */ } }
    paintToggles();
    document.addEventListener("click", function (e) {
      var a = e.target.closest("[data-view-toggle] [data-view]");
      if (!a) return;
      e.preventDefault();
      setView(a.dataset.view);
    });
  }

  // Page tabs (Meetings: Recorded and Upcoming) switch in place; the links still work as plain links.
  $$("[data-page-tabs]").forEach(function (list) {
    var tabs = $$("[role=tab]", list);
    function select(tab, focus) {
      tabs.forEach(function (t) {
        var on = t === tab;
        t.setAttribute("aria-selected", on ? "true" : "false");
        t.tabIndex = on ? 0 : -1;
        document.getElementById(t.getAttribute("aria-controls")).hidden = !on;
      });
      if (focus) tab.focus();
      var u = new URL(location.href);
      if (tab.dataset.tab === "upcoming") u.searchParams.set("tab", "upcoming"); else u.searchParams.delete("tab");
      history.replaceState(null, "", u.pathname + u.search);
    }
    tabs.forEach(function (t, i) {
      t.tabIndex = t.getAttribute("aria-selected") === "true" ? 0 : -1;
      t.addEventListener("click", function (e) { e.preventDefault(); select(t); });
      t.addEventListener("keydown", function (e) {
        if (e.key === "ArrowRight" || e.key === "ArrowLeft") { e.preventDefault(); select(tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length], true); }
      });
    });
  });

  // Folder picker: a recording can be in several folders. Each tick saves on its own; list pages update the card's folder chips in place, the watch page reloads its breadcrumbs when the picker closes.
  var picker = $("[data-folder-picker]");
  if (picker) {
    var pickerOpener = null, pickerItem = null, pickerChanged = false;
    var pickerBase = picker.dataset.base || "";
    var fpError = $("[data-fp-error]", picker);
    function pressedIds() { return $$("[data-fp-form]", picker).filter(function (f) { return f.querySelector("button").getAttribute("aria-pressed") === "true"; }).map(function (f) { return f.dataset.folder; }); }
    function showPressed(ids) {
      $$("[data-fp-form]", picker).forEach(function (f) { f.querySelector("button").setAttribute("aria-pressed", ids.indexOf(f.dataset.folder) >= 0 ? "true" : "false"); });
    }
    function redrawChips(bot) {
      var card = $('.rec[data-bot="' + bot + '"]');
      if (!card) return;
      var chips = $("[data-chips]", card);
      if (!chips) return;
      chips.textContent = "";
      $$("[data-fp-form]", picker).forEach(function (f) {
        if (f.querySelector("button").getAttribute("aria-pressed") !== "true") return;
        var a = document.createElement("a");
        a.className = "chip chip-link";
        a.href = pickerBase + "/directories/" + f.dataset.folder;
        a.title = f.dataset.path;
        var svg = f.querySelectorAll(".fp-row svg")[1];
        if (svg) { var c = svg.cloneNode(true); c.setAttribute("class", "h-3 w-3"); a.appendChild(c); }
        a.appendChild(document.createTextNode(f.dataset.name));
        chips.appendChild(a);
      });
    }
    document.addEventListener("click", function (e) {
      var item = e.target.closest("[data-folders-for]");
      if (!item) return;
      e.preventDefault();
      pickerOpener = item;
      picker.dataset.bot = item.dataset.foldersFor;
      showPressed((item.dataset.folderIds || "").split(",").filter(Boolean));
      var name = $("[data-fp-name]", picker);
      if (name) name.textContent = item.dataset.title || "";
      if (fpError) fpError.classList.add("hidden");
      var menu = item.closest("details");
      pickerItem = item;
      if (menu) { menu.removeAttribute("open"); pickerOpener = menu.querySelector("summary") || item; }  // the menu item is hidden once the menu shuts, so focus goes back to the menu's button
      openDialog("folder-picker");
    });
    if (picker.hasAttribute("data-reload-on-change")) { var nameEl = $("[data-fp-name]", picker), h1 = $("h1"); if (nameEl && h1) nameEl.textContent = h1.textContent; }
    document.addEventListener("submit", function (e) {
      var form = e.target.closest("[data-fp-form]");
      if (!form || !picker.contains(form)) return;
      e.preventDefault();
      var bot = picker.dataset.bot, fid = form.dataset.folder, btn = form.querySelector("button");
      var on = btn.getAttribute("aria-pressed") === "true";
      var url = pickerBase + "/data/recordings/" + encodeURIComponent(bot) + "/folders" + (on ? "/" + fid : "");
      btn.disabled = true;
      if (fpError) fpError.classList.add("hidden");
      fetch(url, { method: on ? "DELETE" : "POST", headers: { Accept: "application/json", "Content-Type": "application/json" }, credentials: "same-origin", body: on ? undefined : JSON.stringify({ folder_id: Number(fid) }) }).then(function (r) {
        btn.disabled = false;
        if (!r.ok) return r.json().catch(function () { return {}; }).then(function (d) { if (fpError) { fpError.textContent = d.detail || "That did not save. Try again."; fpError.classList.remove("hidden"); } });
        btn.setAttribute("aria-pressed", on ? "false" : "true");
        pickerChanged = true;
        var ids = pressedIds();
        if (pickerItem) pickerItem.dataset.folderIds = ids.join(",");
        redrawChips(bot);
        var lib = $("[data-lib][data-current-folder]");
        var card = $('.rec[data-bot="' + bot + '"]');
        if (lib && card && lib.dataset.currentFolder === fid) { card.hidden = on; if (on) card.setAttribute("data-removed", ""); else card.removeAttribute("data-removed"); }
        toast((on ? "Removed from " : "Added to ") + form.dataset.name);
      }, function () { btn.disabled = false; if (fpError) { fpError.textContent = "Network error. Try again."; fpError.classList.remove("hidden"); } });
    });
    picker.addEventListener("close", function () { if (pickerOpener && document.contains(pickerOpener) && !pickerOpener.closest("[hidden]")) pickerOpener.focus(); pickerOpener = null; if (pickerChanged && picker.hasAttribute("data-reload-on-change")) location.reload(); pickerChanged = false; });
  }

  // New folder from inside a folder starts as its subfolder.
  document.addEventListener("click", function (e) {
    var opener = e.target.closest("[data-dialog][data-parent]");
    var sel = $("[data-new-parent]");
    if (opener && sel) sel.value = opener.dataset.parent;
  });

  // Phone folder picker on Directories: jump on change.
  var jump = $("[data-folder-jump-select]");
  if (jump) {
    var go = $("[data-folder-jump-go]");
    if (go) go.hidden = true;
    jump.addEventListener("change", function () { location.assign((picker && picker.dataset.base || "") + "/directories" + (jump.value ? "/" + jump.value : "")); });
  }

  // Directories tree: folders open and close, remembered in the browser; the way down to the open folder always shows. Arrow keys move through the visible folders.
  var tree = $("[data-tree]");
  if (tree) {
    var closed = [];
    try { closed = JSON.parse(localStorage.getItem("tree-closed") || "[]"); } catch (err) { closed = []; }
    if (!Array.isArray(closed)) closed = [];
    function setOpen(li, open) {
      var t = li.querySelector(":scope > .tree-row > button.tree-toggle");
      if (!t) return;
      t.setAttribute("aria-expanded", open ? "true" : "false");
      if (open) li.removeAttribute("data-collapsed"); else li.setAttribute("data-collapsed", "");
    }
    function remember() {
      closed = $$(".tree-item[data-collapsed]", tree).map(function (li) { return li.dataset.folder; });
      try { localStorage.setItem("tree-closed", JSON.stringify(closed)); } catch (err) { /* storage blocked */ }
    }
    $$(".tree-item", tree).forEach(function (li) { if (closed.indexOf(li.dataset.folder) >= 0 && !li.hasAttribute("data-on-path")) setOpen(li, false); });
    tree.addEventListener("click", function (e) {
      var t = e.target.closest("button.tree-toggle");
      if (!t) return;
      var li = t.closest(".tree-item");
      setOpen(li, t.getAttribute("aria-expanded") !== "true");
      remember();
    });
    tree.addEventListener("keydown", function (e) {
      var link = e.target.closest("[data-tree-link]");
      if (!link) return;
      var visible = $$("[data-tree-link]", tree).filter(function (a) { return a.offsetParent !== null; });
      var i = visible.indexOf(link), li = link.closest(".tree-item");
      var toggle = li.querySelector(":scope > .tree-row > button.tree-toggle");
      if (e.key === "ArrowDown" && i < visible.length - 1) { e.preventDefault(); visible[i + 1].focus(); }
      else if (e.key === "ArrowUp" && i > 0) { e.preventDefault(); visible[i - 1].focus(); }
      else if (e.key === "ArrowRight" && toggle) { e.preventDefault(); if (toggle.getAttribute("aria-expanded") !== "true") { setOpen(li, true); remember(); } else { var child = li.querySelector(".tree-group [data-tree-link]"); if (child) child.focus(); } }
      else if (e.key === "ArrowLeft") {
        e.preventDefault();
        if (toggle && toggle.getAttribute("aria-expanded") === "true") { setOpen(li, false); remember(); }
        else { var parent = li.parentElement.closest(".tree-item"); if (parent) parent.querySelector("[data-tree-link]").focus(); }
      }
    });
  }

  // Filmstrip under the player: the frame being played is outlined and kept in view, unless the person scrolled the strip in the last few seconds.
  var strip = $("[data-strip]");
  if (strip && video) {
    var frames = $$("[data-frame]", strip);
    var interval = Number(strip.dataset.interval) || 1;
    var stripTouchedAt = 0, lit = null;
    ["wheel", "pointerdown", "touchstart"].forEach(function (ev) { strip.addEventListener(ev, function () { stripTouchedAt = Date.now(); }, { passive: true }); });
    strip.addEventListener("keydown", function (e) {
      var f = e.target.closest("[data-frame]");
      if (!f || (e.key !== "ArrowRight" && e.key !== "ArrowLeft")) return;
      var i = frames.indexOf(f) + (e.key === "ArrowRight" ? 1 : -1);
      if (frames[i]) { e.preventDefault(); frames[i].focus(); }
    });
    video.addEventListener("timeupdate", function () {
      var f = frames[Math.min(frames.length - 1, Math.floor(video.currentTime / interval))] || null;
      if (f === lit) return;
      if (lit) { lit.classList.remove("current"); lit.removeAttribute("aria-current"); }
      lit = f;
      if (!f) return;
      f.classList.add("current");
      f.setAttribute("aria-current", "true");
      if (Date.now() - stripTouchedAt > 4000) {
        var left = f.offsetLeft - strip.clientWidth / 2 + f.offsetWidth / 2;
        strip.scrollTo({ left: Math.max(0, left), behavior: "smooth" });
      }
    });
  }

  // Calendar: New meeting. The button opens the dialog for today; a click or drag on an empty slot of the week fills in that day, time and length; a click on a day of the month fills in the day.
  var nm = $("[data-new-meeting-form]");
  if (nm) {
    // fresh=1 only skips the events cache on the load after New meeting; keep it out of the address bar so a reload or a shared link uses the cache.
    if (/[?&]fresh=1/.test(location.search)) {
      var cu = new URL(location.href);
      cu.searchParams.delete("fresh");
      history.replaceState(null, "", cu.pathname + cu.search + cu.hash);
    }
    var nmError = $("[data-form-error]", nm);
    var lengthSel = nm.minutes;
    var ghost = null;
    function pad(n) { return (n < 10 ? "0" : "") + n; }
    function openNew(date, minutesFromMidnight, length) {
      nm.date.value = date;
      if (minutesFromMidnight != null) nm.time.value = pad(Math.floor(minutesFromMidnight / 60) % 24) + ":" + pad(minutesFromMidnight % 60);
      if (length) {
        // A dragged length that is not on the list gets its own option, so 10:00–12:15 stays 135 min instead of falling to the nearest preset.
        $$("option[data-dragged]", lengthSel).forEach(function (o) { o.remove(); });
        if (!$('option[value="' + length + '"]', lengthSel)) {
          var opt = document.createElement("option");
          opt.value = String(length);
          opt.textContent = length + " min";
          opt.setAttribute("data-dragged", "");
          var after = $$("option", lengthSel).filter(function (o) { return Number(o.value) > length; })[0];
          lengthSel.insertBefore(opt, after || null);
        }
        lengthSel.value = String(length);
      }
      if (nmError) nmError.classList.add("hidden");
      openDialog("new-meeting");
      nm.title.focus();
    }
    $("#new-meeting").addEventListener("close", function () { if (ghost) { ghost.remove(); ghost = null; } });
    var body = $("[data-week-body]");
    if (body) {
      var first = Number(body.dataset.first), hour = Number(body.dataset.hour);
      var drag = null;
      function slotAt(col, clientY) {
        var box = col.getBoundingClientRect();
        var y = Math.min(Math.max(0, clientY - box.top), box.height - 1);  // a drag past the bottom stops at the grid's last quarter hour
        return first * 60 + Math.floor((y / hour) * 4) * 15;
      }
      function paintGhost() {
        var a = Math.min(drag.start, drag.end), b = Math.max(drag.start, drag.end) + 15;
        ghost.style.top = ((a - first * 60) * hour / 60) + "px";
        ghost.style.height = Math.max(14, (b - a) * hour / 60 - 2) + "px";
        ghost.textContent = pad(Math.floor(a / 60)) + ":" + pad(a % 60) + " – " + pad(Math.floor(b / 60) % 24) + ":" + pad(b % 60);
      }
      body.addEventListener("pointerdown", function (e) {
        var col = e.target.closest("[data-slot-day]");
        if (!col || e.button !== 0 || e.target.closest(".ev, a")) return;
        e.preventDefault();
        if (ghost) ghost.remove();
        var m = slotAt(col, e.clientY);
        drag = { col: col, start: m, end: m };
        ghost = document.createElement("div");
        ghost.className = "slot-ghost";
        col.appendChild(ghost);
        paintGhost();
        col.setPointerCapture(e.pointerId);
      });
      body.addEventListener("pointermove", function (e) {
        if (!drag) return;
        drag.end = slotAt(drag.col, e.clientY);
        paintGhost();
      });
      body.addEventListener("pointercancel", function () {
        drag = null;
        if (ghost) { ghost.remove(); ghost = null; }
      });
      body.addEventListener("pointerup", function () {
        if (!drag) return;
        var a = Math.min(drag.start, drag.end), b = Math.max(drag.start, drag.end) + 15;
        var length = b - a > 15 ? b - a : 30;
        var d = drag.col.dataset.slotDay;
        drag = null;
        if (length === 30 && ghost) { ghost.style.height = (30 * hour / 60 - 2) + "px"; ghost.textContent = pad(Math.floor(a / 60)) + ":" + pad(a % 60) + " – " + pad(Math.floor((a + 30) / 60) % 24) + ":" + pad((a + 30) % 60); }
        openNew(d, a, length);
      });
    }
    document.addEventListener("click", function (e) {
      var cell = e.target.closest("[data-slot-date]");
      if (!cell || e.target.closest("a, .ev")) return;
      openNew(cell.dataset.slotDate, 10 * 60, 30);
    });
    nm.addEventListener("submit", function (e) {
      e.preventDefault();
      var btn = $("[data-submit]", nm);
      var fd = new FormData(nm);
      fd.set("record", nm.record.checked ? "on" : "off");
      fd.set("start", nm.date.value + "T" + nm.time.value);
      fd.set("duration", nm.minutes.value);
      fd.set("guests", nm.attendees.value);
      btn.disabled = true;
      function fail(text) { btn.disabled = false; if (nmError) { nmError.textContent = text || "The meeting was not created. Try again."; nmError.classList.remove("hidden"); } }
      function done(text) {
        location.assign(nm.dataset.back + "&d=" + encodeURIComponent(nm.date.value) + "&ok=" + encodeURIComponent(text || "Invite sent for " + nm.title.value + ". It shows here once Google Calendar syncs, usually within a minute."));
      }
      fetch("/schedule", { method: "POST", body: fd, headers: { Accept: "application/json" }, credentials: "same-origin" }).then(function (r) {
        if ((r.headers.get("content-type") || "").indexOf("application/json") >= 0) {
          return r.json().then(function (d) { if (r.ok) done(); else fail(typeof d.detail === "string" ? d.detail : null); });
        }
        // An older server answers with a redirect carrying ?ok= or ?err=; fetch followed it, so read the message off the final URL.
        var u = new URL(r.url);
        if (u.searchParams.get("err")) fail(u.searchParams.get("err")); else if (r.ok) done(u.searchParams.get("ok")); else fail(null);
      }, function () { fail("Network error. Nothing was sent; try again."); });
    });
  }
})();
