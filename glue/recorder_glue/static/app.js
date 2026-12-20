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

  // Library: one Move dialog for every row; the row's menu item fills in which recording and its current folder. Without JavaScript the item opens the recording, whose page has its own Folder control.
  document.addEventListener("click", function (e) {
    var item = e.target.closest("[data-move-action]");
    var dialog = document.getElementById("move-dialog");
    if (!item || !dialog) return;
    e.preventDefault();
    var form = $("[data-move-form]", dialog);
    form.action = item.dataset.moveAction;
    form.folder_id.value = item.dataset.moveFolder;
    $("[data-move-name]", dialog).textContent = item.dataset.moveTitle;
    var menu = item.closest("details");
    if (menu) menu.removeAttribute("open");
    openDialog("move-dialog");
  });

  // Library: filter the rows on the page as the person types; the form still submits to the server for a full search.
  $$("[data-filter]").forEach(function (input) {
    var scope = $(input.dataset.filter);
    if (!scope) return;
    var empty = $("[data-filter-empty]", scope);
    input.addEventListener("input", function () {
      var q = input.value.trim().toLowerCase(), shown = 0;
      $$("[data-row]", scope).forEach(function (row) {
        var hit = !q || row.dataset.search.indexOf(q) >= 0;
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
})();
