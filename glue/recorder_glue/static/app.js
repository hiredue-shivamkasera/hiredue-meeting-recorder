// Small enhancements on top of server-rendered pages. Every control here also works as a plain link or form without this file; this adds dialogs, copy, tabs, seeking, live action status and instant search.
(function () {
  "use strict";
  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };

  // A 401 from this site means the session ran out (8 hours) or was signed out from the admin panel: go through the sign-in page, which gets a fresh token from the panel and comes back here. Other sites' answers (S3) are left to their callers.
  var nativeFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    return nativeFetch(input, init).then(function (r) {
      if (r.status === 401 && r.url.indexOf(location.origin + "/") === 0) location.replace("/auth/embed?next=" + encodeURIComponent(location.pathname + location.search));
      return r;
    });
  };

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
  // Theme: System (follows the OS), Light or Dark, cycled by the sidebar button and remembered per browser. boot.js applies it before first paint; this keeps a System page in step when the OS switches, and other tabs in step with a change here.
  var darkQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  var embedded = document.documentElement.hasAttribute("data-embed");
  function themePref() { if (embedded) return "system"; try { var t = localStorage.getItem("theme"); return t === "light" || t === "dark" ? t : "system"; } catch (err) { return "system"; } }
  var theme = themePref();
  function applyTheme(pref) {
    theme = pref;
    var r = document.documentElement;
    r.setAttribute("data-theme-pref", pref);
    r.classList.toggle("dark", pref === "dark" || (pref === "system" && !!darkQuery && darkQuery.matches));
    var next = { system: "Light", light: "Dark", dark: "System" }[pref];
    $$("[data-theme-toggle]").forEach(function (b) { b.title = "Theme: " + pref.charAt(0).toUpperCase() + pref.slice(1) + ". Click for " + next + "."; b.setAttribute("aria-label", b.title); });
  }
  applyTheme(theme);
  if (darkQuery && darkQuery.addEventListener) darkQuery.addEventListener("change", function () { if (theme === "system") applyTheme("system"); });
  window.addEventListener("storage", function (e) { if (e.key === "theme") applyTheme(themePref()); });
  document.addEventListener("click", function (e) {
    if (!e.target.closest("[data-theme-toggle]")) return;
    var pref = { system: "light", light: "dark", dark: "system" }[theme];
    try { if (pref === "system") localStorage.removeItem("theme"); else localStorage.setItem("theme", pref); } catch (err) { /* storage blocked: the change lasts until the page reloads */ }
    applyTheme(pref);
  });

  // Inside the admin panel: tell the panel which page is showing, so its address bar, tab title and sidebar follow clicks made in here. Only the sites in data-embed-origins hear it (postMessage drops a message whose target origin is not the parent's).
  if (embedded) {
    var origins = (document.documentElement.getAttribute("data-embed-origins") || "").split(" ").filter(Boolean);
    var tellParent = function () {
      // ok and err are one-time messages after a form post; left out so reloading the admin page does not show them again.
      var q = new URLSearchParams(location.search);
      q.delete("ok");
      q.delete("err");
      var search = q.toString();
      var msg = { type: "meeting-recorder:page", path: location.pathname + (search ? "?" + search : ""), title: document.title };
      // The panel's sidebar shows the Health dot from this; pages without a health summary leave it as it was.
      var health = document.documentElement.getAttribute("data-health");
      if (health) { msg.health = health; msg.healthVerdict = document.documentElement.getAttribute("data-health-verdict") || ""; }
      origins.forEach(function (o) { try { window.parent.postMessage(msg, o); } catch (err) { /* not that parent */ } });
    };
    tellParent();
    // Tabs, search and grid/list change the address with replaceState; the parent's address follows those too.
    var replace = history.replaceState;
    history.replaceState = function () {
      var out = replace.apply(history, arguments);
      tellParent();
      return out;
    };
    window.addEventListener("pageshow", function (e) { if (e.persisted) tellParent(); });
    // A sidebar click in the panel moves this frame straight to the page, without a new frame and its sign-in step; only a same-site path from an allowed parent is followed.
    window.addEventListener("message", function (e) {
      if (e.source !== window.parent || origins.indexOf(e.origin) === -1) return;
      var data = e.data || {};
      if (data.type !== "meeting-recorder:navigate" || typeof data.path !== "string") return;
      var path = data.path;
      if (path.charAt(0) !== "/" || path.charAt(1) === "/" || /[\\\s\u0000-\u001f\u007f]/.test(path) || path.indexOf("/auth") === 0) return;
      location.assign(path);
    });
  }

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
    if (e.target.tagName === "DIALOG" && !e.target.hasAttribute("data-busy")) e.target.close();  // a click on the backdrop lands on the dialog element itself; a dialog with an upload running stays open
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

  // Player: timestamps seek, the line being spoken is highlighted, and a stream that fails to load shows the empty state. reindexTranscript re-reads the lines after Regenerate notes swaps the transcript in.
  var reindexTranscript = null;
  var video = $("[data-player]");
  if (video) {
    // The stream address redirects to a signed S3 link, which stops working after four hours or sooner; loading the address again gets a new one. A second failure within a minute is a real fault: the empty state shows and the custom bar, listening for the same event, hides itself.
    var streamUrl = video.getAttribute("src"), renewedAt = 0, playing = false;
    // Chrome already reports a failed video as paused, so what the viewer last asked for is kept here.
    video.addEventListener("play", function () { playing = true; });
    video.addEventListener("pause", function () { if (!video.error) playing = false; });
    video.addEventListener("error", function (e) {
      if (Date.now() - renewedAt > 60000) {
        e.stopImmediatePropagation();
        renewedAt = Date.now();
        var at = video.currentTime, resume = playing, rate = video.playbackRate;
        video.addEventListener("loadedmetadata", function () {
          video.currentTime = at;
          video.playbackRate = rate;
          if (resume) { var p = video.play(); if (p && p.catch) p.catch(function () { /* the browser wants a click first */ }); }
        }, { once: true });
        video.src = streamUrl;
        video.load();
        return;
      }
      video.hidden = true;
      $("[data-player-error]").classList.remove("hidden");
    });
    var lines, times, list, current = null;
    var userScrolledAt = 0;
    reindexTranscript = function () {
      lines = $$("[data-transcript-list] [data-t]");
      times = lines.map(function (l) { return Number(l.dataset.t); });
      list = $("[data-transcript-list]");
      current = null;
      if (list) list.addEventListener("wheel", function () { userScrolledAt = Date.now(); }, { passive: true });
    };
    reindexTranscript();
    document.addEventListener("click", function (e) {
      var b = e.target.closest("[data-seek]");
      if (!b) return;
      video.currentTime = Number(b.dataset.seek);
      var p = video.play();
      if (p && p.catch) p.catch(function () { /* the browser refused to start playback; the frame still moved */ });
      (video.closest("[data-player-wrap]") || video).scrollIntoView({ block: "nearest", behavior: "smooth" });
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

  // Custom player controls: play, time, a seek bar that previews frames from the sprite sheet as you hover or drag (the sheet loads only on first use), volume, speed and full screen. The <video controls> in the HTML is the fallback without this script.
  var wrap = $("[data-player-wrap]");
  if (video && wrap && $("[data-pl-bar]", wrap)) (function () {
    var bar = $("[data-pl-bar]", wrap), seek = $("[data-pl-seek]", wrap), played = $("[data-pl-played]", wrap), buffered = $("[data-pl-buffered]", wrap), hoverfill = $("[data-pl-hoverfill]", wrap), knob = $("[data-pl-knob]", wrap);
    var preview = $("[data-pl-preview]", wrap), frame = $("[data-pl-frame]", wrap), ptime = $("[data-pl-ptime]", wrap);
    var playBtn = $("[data-pl-play]", wrap), muteBtn = $("[data-pl-mute]", wrap), volume = $("[data-pl-volume]", wrap), nowEl = $("[data-pl-now]", wrap), totalEl = $("[data-pl-total]", wrap), speedBtn = $("[data-pl-speed]", wrap), fullBtn = $("[data-pl-full]", wrap), center = $("[data-pl-center]", wrap);
    var known = Number(wrap.dataset.duration) || 0;
    var sprite = wrap.dataset.stripUrl ? { url: wrap.dataset.stripUrl, interval: Number(wrap.dataset.stripInterval) || 1, cols: Number(wrap.dataset.stripCols) || 1, count: Number(wrap.dataset.stripCount) || 1, w: Number(wrap.dataset.stripW) || 160, h: Number(wrap.dataset.stripH) || 90, loaded: false } : null;
    video.controls = false;
    video.removeAttribute("controls");
    bar.hidden = false;
    wrap.classList.add("pl-on");
    if (!sprite) wrap.classList.add("pl-no-sprite");
    else { frame.style.width = sprite.w + "px"; frame.style.height = sprite.h + "px"; }

    function pad(n) { return (n < 10 ? "0" : "") + n; }
    function fmt(t) {
      t = Math.max(0, Math.floor(t || 0));
      var h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), sec = t % 60;
      return h ? h + ":" + pad(m) + ":" + pad(sec) : m + ":" + pad(sec);
    }
    function spoken(t) {
      t = Math.max(0, Math.floor(t || 0));
      var h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), sec = t % 60;
      function unit(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }
      return (h ? unit(h, "hour") + " " : "") + unit(m, "minute") + " " + unit(sec, "second");
    }
    // A recording still being written can report Infinity; the length the glue stored stands in until the browser knows.
    function dur() { var d = video.duration; return isFinite(d) && d > 0 ? d : known; }
    function clamp(x, a, b) { return Math.min(b, Math.max(a, x)); }

    function paint() {
      var d = dur(), t = video.currentTime, pct = d ? clamp(t / d, 0, 1) * 100 : 0;
      played.style.width = pct + "%";
      knob.style.left = pct + "%";
      nowEl.textContent = fmt(t);
      totalEl.textContent = fmt(d);
      seek.setAttribute("aria-valuemax", String(Math.round(d)));
      seek.setAttribute("aria-valuenow", String(Math.round(t)));
      seek.setAttribute("aria-valuetext", spoken(t) + " of " + spoken(d));
    }
    function paintBuffered() {
      var d = dur(), b = video.buffered;
      if (!d || !b.length) return;
      buffered.style.width = clamp(b.end(b.length - 1) / d, 0, 1) * 100 + "%";
    }
    function paintState() {
      var playing = !video.paused && !video.ended;
      wrap.classList.toggle("is-playing", playing);
      playBtn.setAttribute("aria-label", playing ? "Pause (k)" : "Play (k)");
      playBtn.title = playing ? "Pause (k)" : "Play (k)";
    }
    function paintVolume() {
      var muted = video.muted || video.volume === 0;
      wrap.classList.toggle("is-muted", muted);
      muteBtn.setAttribute("aria-label", muted ? "Unmute (m)" : "Mute (m)");
      muteBtn.title = muted ? "Unmute (m)" : "Mute (m)";
      volume.value = muted ? 0 : video.volume;
    }
    function toggle() { if (video.paused || video.ended) { var p = video.play(); if (p && p.catch) p.catch(function () { /* autoplay refused; the button stays on play */ }); } else video.pause(); }
    function seekTo(t) { var d = dur(); video.currentTime = clamp(t, 0, d ? d - 0.1 : t); paint(); }
    function jump(by) { seekTo(video.currentTime + by); showPreviewAt(video.currentTime, true); wake(); }

    // The sprite sheet is fetched the first time someone reaches for the seek bar, or once the video is playing and the browser is idle, never with the page.
    function loadSprite() {
      if (!sprite || sprite.loaded) return;
      sprite.loaded = true;
      frame.style.backgroundImage = "url('" + sprite.url.replace(/'/g, "%27") + "')";
    }
    function showPreview(t, x) {
      loadSprite();
      var width = seek.clientWidth, half = (sprite ? sprite.w : 56) / 2 + 4;
      preview.style.left = clamp(x, half, Math.max(half, width - half)) + "px";
      ptime.textContent = fmt(t);
      if (sprite) {
        var k = clamp(Math.floor(t / sprite.interval), 0, sprite.count - 1);
        frame.style.backgroundPosition = -(k % sprite.cols) * sprite.w + "px " + -Math.floor(k / sprite.cols) * sprite.h + "px";
      }
      hoverfill.style.width = (dur() ? clamp(t / dur(), 0, 1) * 100 : 0) + "%";
      wrap.classList.add("pl-previewing");
    }
    var keyPreviewTimer = null;
    function showPreviewAt(t, brief) {
      var d = dur();
      showPreview(t, d ? (t / d) * seek.clientWidth : 0);
      clearTimeout(keyPreviewTimer);
      if (brief) keyPreviewTimer = setTimeout(hidePreview, 900);
    }
    function hidePreview() { if (!dragging) { wrap.classList.remove("pl-previewing"); hoverfill.style.width = "0"; } }

    function timeAt(e) {
      var box = seek.getBoundingClientRect();
      var x = clamp(e.clientX - box.left, 0, box.width);
      return { x: x, t: box.width ? (x / box.width) * dur() : 0 };
    }
    var dragging = false, wasPlaying = false;
    seek.addEventListener("pointerenter", loadSprite);
    seek.addEventListener("focus", loadSprite);
    seek.addEventListener("pointermove", function (e) { var p = timeAt(e); showPreview(p.t, p.x); if (dragging) seekTo(p.t); });
    seek.addEventListener("pointerleave", function () { if (!dragging) hidePreview(); });
    seek.addEventListener("pointerdown", function (e) {
      if (e.button !== 0) return;
      e.preventDefault();
      seek.focus({ preventScroll: true });
      dragging = true;
      wasPlaying = !video.paused;
      if (wasPlaying) video.pause();
      wrap.classList.add("pl-dragging");
      seek.setPointerCapture(e.pointerId);
      var p = timeAt(e);
      showPreview(p.t, p.x);
      seekTo(p.t);
    });
    function endDrag() {
      if (!dragging) return;
      dragging = false;
      wrap.classList.remove("pl-dragging");
      if (wasPlaying) toggle();
      hidePreview();
    }
    seek.addEventListener("pointerup", endDrag);
    seek.addEventListener("pointercancel", endDrag);
    seek.addEventListener("keydown", function (e) {
      var d = dur(), step = { ArrowLeft: -5, ArrowDown: -5, ArrowRight: 5, ArrowUp: 5, PageDown: -60, PageUp: 60 }[e.key];
      if (e.key === "Home") { e.preventDefault(); seekTo(0); showPreviewAt(0, true); return; }
      if (e.key === "End") { e.preventDefault(); seekTo(d); showPreviewAt(d, true); return; }
      if (step === undefined) return;
      e.preventDefault();
      e.stopPropagation();
      jump(step);
    });
    seek.addEventListener("blur", hidePreview);

    playBtn.addEventListener("click", toggle);
    center.addEventListener("click", toggle);
    video.addEventListener("click", toggle);
    video.addEventListener("dblclick", function () { fullscreen(); });
    ["play", "pause", "ended", "playing"].forEach(function (ev) { video.addEventListener(ev, function () { paintState(); wake(); }); });
    ["timeupdate", "durationchange", "loadedmetadata", "seeking"].forEach(function (ev) { video.addEventListener(ev, paint); });
    video.addEventListener("progress", paintBuffered);
    video.addEventListener("volumechange", paintVolume);
    video.addEventListener("playing", function () { (window.requestIdleCallback || function (f) { return setTimeout(f, 1500); })(loadSprite); }, { once: true });
    video.addEventListener("error", function () { bar.hidden = true; center.hidden = true; });

    muteBtn.addEventListener("click", function () { if (video.muted || video.volume === 0) { video.muted = false; if (video.volume === 0) video.volume = 1; } else video.muted = true; });
    volume.addEventListener("input", function () { video.volume = Number(volume.value); video.muted = video.volume === 0; });

    var RATES = [1, 1.25, 1.5, 2];
    function setRate(r) {
      video.playbackRate = r;
      speedBtn.textContent = r + "x";
      speedBtn.setAttribute("aria-label", "Playback speed " + r + "x");
      try { localStorage.setItem("pl-rate", String(r)); } catch (err) { /* storage blocked */ }
    }
    speedBtn.addEventListener("click", function () { setRate(RATES[(RATES.indexOf(video.playbackRate) + 1) % RATES.length] || 1); });
    var savedRate = 1;
    try { savedRate = Number(localStorage.getItem("pl-rate")) || 1; } catch (err) { savedRate = 1; }
    if (RATES.indexOf(savedRate) >= 0 && savedRate !== 1) setRate(savedRate);
    video.addEventListener("loadedmetadata", function () { if (video.playbackRate !== savedRate && RATES.indexOf(savedRate) >= 0) video.playbackRate = savedRate; });

    function isFull() { return (document.fullscreenElement || document.webkitFullscreenElement) === wrap; }
    function fullscreen() {
      if (isFull()) { (document.exitFullscreen || document.webkitExitFullscreen).call(document); return; }
      if (wrap.requestFullscreen) wrap.requestFullscreen();
      else if (wrap.webkitRequestFullscreen) wrap.webkitRequestFullscreen();
      else if (video.webkitEnterFullscreen) video.webkitEnterFullscreen();  // iPhone Safari only lets the video itself go full screen
    }
    fullBtn.addEventListener("click", fullscreen);
    ["fullscreenchange", "webkitfullscreenchange"].forEach(function (ev) {
      document.addEventListener(ev, function () {
        var on = isFull();
        wrap.classList.toggle("is-full", on);
        fullBtn.setAttribute("aria-label", on ? "Exit full screen (f)" : "Full screen (f)");
        fullBtn.title = on ? "Exit full screen (f)" : "Full screen (f)";
      });
    });

    // The bar fades while playing and nobody is moving the mouse over the player; any movement, tap or focus inside brings it back.
    var idleTimer = null;
    function wake() {
      wrap.classList.remove("pl-idle");
      clearTimeout(idleTimer);
      idleTimer = setTimeout(function () { if (!video.paused && !dragging && !wrap.querySelector(":focus-visible")) wrap.classList.add("pl-idle"); }, 2600);
    }
    ["pointermove", "pointerdown", "focusin"].forEach(function (ev) { wrap.addEventListener(ev, wake); });

    // Keys work anywhere on the page except while typing, inside a dialog, or on a control that uses the same key (tabs, the folder tree, the volume slider).
    document.addEventListener("keydown", function (e) {
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
      var el = e.target;
      if (el.closest && (el.closest("input, textarea, select, [contenteditable], dialog[open]"))) return;
      var onControl = el.closest && el.closest("button, a, summary, [role=tab], [role=slider], [role=switch]");
      var key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
      if (key === " " && onControl && onControl !== seek) return;  // Space presses a focused button; on the seek bar it plays and pauses
      if ((key === "ArrowLeft" || key === "ArrowRight") && onControl && !wrap.contains(el)) return;
      var handled = true;
      if (key === " " || key === "k") toggle();
      else if (key === "j") jump(-10);
      else if (key === "l") jump(10);
      else if (key === "ArrowLeft") jump(-5);
      else if (key === "ArrowRight") jump(5);
      else if (key === "f") fullscreen();
      else if (key === "m") muteBtn.click();
      else handled = false;
      if (handled) e.preventDefault();
    });
    paint();
    paintState();
    paintVolume();
  })();

  // Watch page actions: start them with fetch, then poll the recording's JSON and swap in the server-rendered action bar when a status changes.
  var bar = $("[data-actions]");
  // The action line never wraps: when its labels do not fit (long states such as Uploading to YouTube… beside Retry Drive upload), it drops to icons, whose title and aria-label keep the words.
  function fitActions() {
    var row = bar && $(".act-row", bar);
    if (!row) return;
    row.classList.remove("act-snug", "act-tight");
    if (row.scrollWidth > row.clientWidth + 1) row.classList.add("act-snug");  // first only Download loses its word
    if (row.scrollWidth > row.clientWidth + 1) row.classList.add("act-tight");
  }
  fitActions();
  window.addEventListener("resize", function () { clearTimeout(fitActions.t); fitActions.t = setTimeout(fitActions, 100); });
  function signature(actions) {
    return Object.keys(actions).sort().map(function (k) { return k + ":" + ((actions[k] || {}).status || "") + ";"; }).join("");
  }
  function refreshBar() {
    return fetch(location.pathname, { headers: { Accept: "text/html" }, credentials: "same-origin" }).then(function (r) { return r.text(); }).then(function (html) {
      var page = new DOMParser().parseFromString(html, "text/html");
      var fresh = page.querySelector("[data-actions]");
      if (!fresh) return;
      // Regenerate notes rewrites the notes and the transcript: bring both panels up to date with the bar. Their hidden state (the open tab) stays as it is.
      var notesSig = function (el) { var m = /notes:([^;]*);/.exec(el.dataset.sig || ""); return m ? m[1] : ""; };
      if (notesSig(fresh) !== notesSig(bar)) {
        ["[data-notes-panel]", "[data-transcript-panel]"].forEach(function (sel) { var a = $(sel), b = page.querySelector(sel); if (a && b) a.innerHTML = b.innerHTML; });
        if (reindexTranscript) reindexTranscript();
      }
      bar.replaceWith(fresh);
      bar = fresh;
      fitActions();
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
        msg.className = "text-xs text-danger-foreground";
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

  // Access panel, Share with a group: the organisation's Google groups come live from /data/groups (cached ten minutes on the server), so groups made in Google Workspace appear without a release. If they cannot be loaded the picker says so and the rest of the dialog still works.
  $$("[data-access-group]").forEach(function (form) {
    var select = form.querySelector("select[name=group]");
    var button = form.querySelector("button[type=submit]");
    var msg = form.querySelector("[data-access-group-msg]");
    var taken = (form.getAttribute("data-shared") || "").split(" ").filter(Boolean);
    fetch(form.getAttribute("data-groups-src"), { headers: { Accept: "application/json" }, credentials: "same-origin" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (groups) {
      var left = groups.filter(function (g) { return taken.indexOf(g.email) === -1; });
      select.textContent = "";
      var first = document.createElement("option");
      first.value = "";
      first.textContent = left.length ? "Choose a group" : (groups.length ? "Every group already has access" : "No groups in Google Workspace");
      select.appendChild(first);
      left.forEach(function (g) {
        var o = document.createElement("option");
        o.value = g.email;
        o.textContent = g.name && g.name !== g.email ? g.name + " (" + g.email + ")" : g.email;
        select.appendChild(o);
      });
      select.disabled = !left.length;
      button.disabled = !left.length;
    }).catch(function () {
      select.textContent = "";
      var o = document.createElement("option");
      o.textContent = "Groups could not be loaded";
      select.appendChild(o);
      msg.textContent = "Google groups could not be loaded right now. You can still add people by email.";
    });
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      if (!select.value) return;
      var label = select.options[select.selectedIndex].textContent;
      msg.textContent = "";
      fetch(form.action, { method: "POST", headers: { Accept: "application/json", "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify({ group: select.value }) }).then(function (r) {
        if (r.ok) { location.assign(location.pathname + "?ok=" + encodeURIComponent("Everyone in " + label + " can now watch this recording.") + "#access"); return; }
        return r.json().then(function (d) { msg.textContent = d.detail || "Could not share with that group."; });
      }, function () { msg.textContent = "Network error. Try again."; });
    });
  });

  // Meetings and Directories: the page brings the first cards; the rest arrive as the person scrolls (/data/cards, server-rendered). Search filters in place when every card is on the page, and asks the server when some are not.
  function fetchCards(url) {
    return fetch(url, { headers: { Accept: "text/html" }, credentials: "same-origin" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.text();
    }).then(function (html) {
      var doc = new DOMParser().parseFromString(html, "text/html");
      var page = $("[data-card-page]", doc), marker = $("[data-more]", doc);
      return { cards: $$("article.rec", doc), more: marker ? marker.getAttribute("data-more") : "", matching: page ? page.getAttribute("data-matching") : "" };
    });
  }
  var moreObserver = "IntersectionObserver" in window ? new IntersectionObserver(function (entries) {
    entries.forEach(function (en) { if (en.isIntersecting) loadMore(en.target); });
  }, { rootMargin: "900px 0px" }) : null;
  function markerFor(list) { var m = list.nextElementSibling; return m && m.hasAttribute("data-more") ? m : null; }
  function setMarker(list, url) {
    var m = markerFor(list);
    if (!url) { if (m) { if (moreObserver) moreObserver.unobserve(m); m.remove(); } return; }
    if (!m) {
      m = document.createElement("div");
      m.className = "lib-more";
      m.setAttribute("aria-hidden", "true");
      list.after(m);
    }
    m.setAttribute("data-more", url);
    watchMarker(m);
  }
  function watchMarker(m) {
    var fallback = $("[data-more-fallback]", m);
    if (!moreObserver) return;  // old browsers keep the Show all link
    if (fallback) fallback.hidden = true;
    moreObserver.unobserve(m);
    moreObserver.observe(m);  // observing again fires at once if the marker is still on screen
  }
  function loadMore(m) {
    if (m.dataset.busy) return;
    var list = m.previousElementSibling;
    var ticket = list.dataset.ticket || "0";  // a search that replaces the list moves the ticket; this page then belongs to the old list and is dropped
    m.dataset.busy = "1";
    m.classList.add("loading");
    list.setAttribute("aria-busy", "true");
    fetchCards(m.getAttribute("data-more")).then(function (res) {
      delete m.dataset.busy;
      if ((list.dataset.ticket || "0") !== ticket) { m.classList.remove("loading"); return; }
      res.cards.forEach(function (c) { if (!$('.rec[data-bot="' + c.getAttribute("data-bot") + '"]', list)) list.appendChild(c); });
      m.classList.remove("loading");
      list.setAttribute("aria-busy", "false");
      watchRunningRows(list);
      setMarker(list, res.more);
    }, function () {
      delete m.dataset.busy;
      m.classList.remove("loading");
      list.setAttribute("aria-busy", "false");
      var fallback = $("[data-more-fallback]", m);
      if (fallback) fallback.hidden = false;
      if (moreObserver) moreObserver.unobserve(m);
      toast("More recordings did not load. Scroll again or use Show all.");
    });
  }
  $$("[data-more]").forEach(watchMarker);

  $$("[data-filter]").forEach(function (input) {
    var scope = $(input.dataset.filter);
    if (!scope) return;
    var empty = $$("[data-filter-empty]").filter(function (p) { return scope.parentNode.contains(p); })[0] || null;  // the message sits after the list, outside it
    var serverSide = !!markerFor(scope) || !!input.value.trim();
    var countEl = $("[data-match-count]");
    var timer = null, asked = 0;
    function local(q) {
      var shown = 0;
      $$("[data-row]", scope).forEach(function (row) {
        var hit = !row.hasAttribute("data-removed") && (!q || row.dataset.search.indexOf(q) >= 0);
        row.hidden = !hit;
        if (hit && row.offsetParent !== null) shown++;
      });
      if (empty) empty.classList.toggle("hidden", shown > 0 || !q);
    }
    function remote(q) {
      var ticket = ++asked;
      scope.dataset.ticket = String(Number(scope.dataset.ticket || "0") + 1);
      var url = new URL(scope.dataset.cards, location.href);
      url.searchParams.set("q", q);
      url.searchParams.set("offset", "0");
      scope.setAttribute("aria-busy", "true");
      fetchCards(url.toString()).then(function (res) {
        if (ticket !== asked) return;  // a later keystroke already asked again
        $$("article.rec", scope).forEach(function (a) { a.remove(); });
        res.cards.forEach(function (c) { scope.appendChild(c); });
        scope.setAttribute("aria-busy", "false");
        setMarker(scope, res.more);
        if (empty) empty.classList.toggle("hidden", res.cards.length > 0 || !q);
        if (countEl && res.matching) countEl.textContent = res.matching;
        var u = new URL(location.href);
        if (q) u.searchParams.set("q", input.value.trim()); else u.searchParams.delete("q");
        history.replaceState(null, "", u.pathname + u.search + u.hash);
      }, function () { scope.setAttribute("aria-busy", "false"); local(q); });
    }
    input.addEventListener("input", function () {
      var q = input.value.trim().toLowerCase();
      if (!serverSide || !scope.dataset.cards) { local(q); return; }
      local(q);  // narrow what is already here at once, then let the server fill in the rest
      clearTimeout(timer);
      timer = setTimeout(function () { remote(q); }, 250);
    });
  });

  // List rows: Download, Upload to YouTube and Upload to Drive run inline. A started action polls the recording's action states and redraws the card from the server when one changes, so the row shows Uploading and then the finished link, the same as the watch page.
  var rowPolls = {};
  function rowSig(actions) { return ["youtube", "drive_share"].map(function (k) { return k + ":" + ((actions[k] || {}).status || "") + ";"; }).join(""); }
  function pollRow(bot, until) {
    if (rowPolls[bot]) return;
    rowPolls[bot] = setTimeout(function tick() {
      var box = $('[data-row-actions][data-bot="' + bot + '"]');
      if (!box || Date.now() > until) { delete rowPolls[bot]; return; }
      if (document.hidden) { rowPolls[bot] = setTimeout(tick, 5000); return; }
      fetch(box.dataset.src, { headers: { Accept: "application/json" }, credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) {
        if (!d) { rowPolls[bot] = setTimeout(tick, 5000); return; }
        var sig = rowSig(d.actions), busy = /queued|running/.test(sig);
        var next = function () { if (busy) rowPolls[bot] = setTimeout(tick, 5000); else delete rowPolls[bot]; };
        if (sig === box.dataset.sig) return next();
        fetchCards(box.dataset.cardSrc).then(function (res) {
          var old = box.closest("article.rec");
          if (old && res.cards[0]) {
            var row = res.cards[0];
            if (old.hidden) row.hidden = true;
            old.replaceWith(row);
            if (!busy) { var label = d.actions.youtube && d.actions.youtube.status === "failed" || d.actions.drive_share && d.actions.drive_share.status === "failed" ? "An upload failed. Open the recording for the reason." : "Upload finished."; toast(label); }
          }
          next();
        }, next);
      }, function () { rowPolls[bot] = setTimeout(tick, 5000); });
    }, 3000);
  }
  function watchRunningRows(root) {
    $$("[data-row-actions]", root).forEach(function (box) { if (/queued|running|:done;/.test(box.dataset.sig) && $("button[disabled]", box)) pollRow(box.dataset.bot, Date.now() + 15 * 60 * 1000); });
  }
  watchRunningRows(document);
  document.addEventListener("submit", function (e) {
    var form = e.target.closest("[data-row-action]");
    if (!form) return;
    e.preventDefault();
    var btn = form.querySelector("button"), label = $(".rec-act-label", btn);
    btn.disabled = true;
    fetch(form.action, { method: "POST", headers: { Accept: "application/json" }, credentials: "same-origin" }).then(function (r) {
      if (r.ok && form.dataset.rowAction === "retry") {
        var shown = $(".rec-act-label-always", btn) || label;
        if (shown) shown.textContent = "Retrying";
        toast("Retrying from the failed step. Reload in a minute to see it.");
        return;
      }
      if (r.ok) {
        var running = /\/youtube$/.test(form.action) ? "Uploading to YouTube…" : "Uploading to Drive…";
        if (label) label.textContent = running;
        btn.setAttribute("aria-label", running);
        btn.title = running;
        toast("Started. This row updates when it finishes; you can leave the page.");
        pollRow(form.closest("[data-row-actions]").dataset.bot, Date.now() + 15 * 60 * 1000);
        return;
      }
      return r.json().catch(function () { return {}; }).then(function (d) { toast(d.detail || "That did not start."); btn.disabled = false; });
    }, function () { toast("Network error. Nothing started; try again."); btn.disabled = false; });
  });

  // Send recorder: the dialog posts the Meet link with fetch and says what happened inside the dialog; without the script it is a plain form that comes back with a message.
  var sendForm = $("[data-send-recorder]");
  if (sendForm) {
    var sendInput = sendForm.meeting_url, sendErr = $("[data-send-error]", sendForm), sendOk = $("[data-send-ok]", sendForm), sendBtn = $("[data-send-submit]", sendForm);
    var MEET = /https:\/\/meet\.google\.com\/[a-z]{3}-[a-z]{4}-[a-z]{3}/;
    function sendError(text) {
      sendErr.textContent = text;
      sendErr.classList.toggle("hidden", !text);
      if (text) { sendInput.setAttribute("aria-invalid", "true"); sendInput.focus(); } else sendInput.removeAttribute("aria-invalid");
    }
    sendInput.addEventListener("input", function () { if (sendErr.textContent) sendError(""); });
    $("#send-recorder").addEventListener("close", function () { sendError(""); sendOk.classList.add("hidden"); sendOk.classList.remove("flex"); });
    sendForm.addEventListener("submit", function (e) {
      e.preventDefault();
      sendOk.classList.add("hidden");
      sendOk.classList.remove("flex");
      var value = sendInput.value.trim();
      if (!value) return sendError("Paste the Google Meet link of the call.");
      if (!MEET.test(value)) return sendError("That is not a Google Meet link. It should look like https://meet.google.com/abc-defg-hij.");
      sendError("");
      sendBtn.disabled = true;
      fetch(sendForm.action, { method: "POST", headers: { Accept: "application/json", "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify({ meeting_url: value }) }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          sendBtn.disabled = false;
          if (!r.ok) return sendError(typeof d.detail === "string" ? d.detail : "The recorder was not sent. Try again.");
          $("[data-send-ok-text]", sendForm).textContent = d.message || "Recorder sent.";
          sendOk.classList.remove("hidden");
          sendOk.classList.add("flex");
          sendInput.value = "";
        });
      }, function () { sendBtn.disabled = false; sendError("Network error. Nothing was sent; try again."); });
    });
  }

  // Upload video: the file goes from this page straight to S3, never through the site (Cloudflare refuses bodies over 100 MB). The file goes up in 8 MB parts, each with its own write-only link and up to four tries, then /complete joins them and makes the recording.
  var upForm = $("[data-upload]");
  if (upForm) {
    var upDialog = upForm.closest("dialog");
    var upEls = { file: $("[data-up-file]", upForm), title: $("[data-up-title]", upForm), start: $("[data-up-start]", upForm), people: $("[data-up-people]", upForm), help: $("[data-up-file-help]", upForm), fields: $("[data-up-fields]", upForm), progress: $("[data-up-progress]", upForm), name: $("[data-up-name]", upForm), pct: $("[data-up-pct]", upForm), bar: $("[data-up-bar]", upForm), fill: $("[data-up-fill]", upForm), status: $("[data-up-status]", upForm), err: $("[data-up-error]", upForm), ok: $("[data-up-ok]", upForm), okText: $("[data-up-ok-text]", upForm), open: $("[data-up-open]", upForm), go: $("[data-up-submit]", upForm), cancel: $("[data-up-cancel]", upForm) };
    var upHelp = upEls.help.textContent, upTitleTyped = false;
    var up = null;  // the upload in flight: {id, token, xhr, stopped}
    var UP_TRIES = 4;  // the first try and three retries per part
    function upBytes(n) { var u = ["B", "KB", "MB", "GB"], i = 0; while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; } return (i && n < 100 ? n.toFixed(1) : Math.round(n)) + " " + u[i]; }
    function istInput(ms) { return new Date(ms + 330 * 60000).toISOString().slice(0, 16); }  // the datetime-local value for that moment in India time
    function upError(text) { upEls.err.textContent = text || ""; upEls.err.classList.toggle("hidden", !text); }
    function upBusy(on) {
      if (on) upDialog.setAttribute("data-busy", ""); else upDialog.removeAttribute("data-busy");
      upEls.fields.classList.toggle("hidden", on);
      upEls.go.classList.toggle("hidden", on);
      upEls.cancel.textContent = on ? "Cancel upload" : "Close";
    }
    function upProgress(done, total, text) {
      var pct = total ? Math.min(100, Math.floor(done * 100 / total)) : 0;
      upEls.fill.style.width = pct + "%";
      upEls.bar.setAttribute("aria-valuenow", String(pct));
      upEls.pct.textContent = pct + "%";
      upEls.status.textContent = text || (upBytes(done) + " of " + upBytes(total));
    }
    function upReset() {
      up = null;
      upBusy(false);
      upEls.progress.classList.add("hidden");
      upProgress(0, 0, "Starting…");
    }
    upEls.title.addEventListener("input", function () { upTitleTyped = !!upEls.title.value; });
    upEls.file.addEventListener("change", function () {
      var f = upEls.file.files[0];
      upError("");
      upEls.ok.classList.add("hidden"); upEls.ok.classList.remove("flex");
      if (!f) { upEls.help.textContent = upHelp; return; }
      if (!upTitleTyped) upEls.title.value = f.name.replace(/\.[^.]+$/, "");
      upEls.start.value = istInput(f.lastModified || Date.now());
      upEls.help.textContent = f.name + ", " + upBytes(f.size) + (/^audio\//.test(f.type) || /\.(m4a|mp3|wav)$/i.test(f.name) ? ". Audio: it gets a transcript and notes, no video." : ".");
    });
    if (upEls.start && !upEls.start.value) upEls.start.value = istInput(Date.now());
    // Every function below takes the upload it belongs to (me, captured once per submit): a chain left over from a cancelled upload must never touch, cancel or report on a newer one.
    function upSend(me, method, url, body, headers, onProgress) {
      return new Promise(function (resolve, reject) {
        var x = new XMLHttpRequest();
        me.xhr = x;
        x.open(method, url);
        Object.keys(headers || {}).forEach(function (k) { x.setRequestHeader(k, headers[k]); });
        if (onProgress) x.upload.onprogress = function (e) { if (!me.stopped) onProgress(e.loaded); };
        x.onload = function () { if (x.status >= 200 && x.status < 300) resolve(x); else { var err = new Error("Storage answered " + x.status); err.status = x.status; err.storage = true; reject(err); } };
        x.onerror = function () { reject(new Error("Network error")); };
        x.onabort = function () { reject(new Error("aborted")); };
        x.send(body);
      });
    }
    // A 4xx means the request itself is wrong (a file that does not match, an upload that was cancelled), so trying again cannot help; 408 and 429 are the exceptions, and so is a 403 from S3, whose cure is the new link the next try asks for.
    function upRetryable(e) { return !e.status || e.status >= 500 || e.status === 408 || e.status === 429 || (e.status === 403 && e.storage); }
    function upRetry(me, work, label) {
      var attempt = 0;
      function go() {
        attempt += 1;
        return work().catch(function (e) {
          if (me.stopped || attempt >= UP_TRIES || !upRetryable(e)) throw e;
          upEls.status.textContent = label + " failed (" + e.message + "). Trying again, " + (attempt + 1) + " of " + UP_TRIES + "…";
          return new Promise(function (r) { setTimeout(r, 1000 * Math.pow(2, attempt)); }).then(function () { if (me.stopped) throw new Error("aborted"); return go(); });
        });
      }
      return go();
    }
    function upParts(me, f, base, size) {
      var count = Math.ceil(f.size / size), i = 0, links = {};
      function link(n) {
        if (links[n]) return Promise.resolve(links[n]);
        return upJson(base + "/data/uploads/" + me.id + "/parts", { from: n }, me.token).then(function (d) {
          links = {};
          d.urls.forEach(function (u, k) { links[d.from + k] = u; });
          return links[n];
        });
      }
      function next() {
        if (me.stopped) return Promise.reject(new Error("aborted"));
        if (i >= count) return Promise.resolve();
        var n = i + 1, from = i * size, to = Math.min(f.size, from + size);
        return upRetry(me, function () {
          return link(n).then(function (url) {
            if (me.stopped) throw new Error("aborted");
            return upSend(me, "PUT", url, f.slice(from, to), {}, function (loaded) { upProgress(from + loaded, f.size); });
          }).catch(function (e) { links = {}; throw e; });  // the link may be what failed, so the next try gets a new one
        }, "Part " + n + " of " + count).then(function () { i += 1; return next(); });
      }
      return next();
    }
    // The token stands in for the session, which can end while a big file uploads.
    function upJson(url, body, token) {
      var headers = { Accept: "application/json", "Content-Type": "application/json" };
      if (token) headers["X-Upload-Token"] = token;
      return fetch(url, { method: "POST", headers: headers, credentials: "same-origin", body: JSON.stringify(body || {}) }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          if (!r.ok) { var err = new Error(typeof d.detail === "string" ? d.detail : "The site answered " + r.status + "."); err.status = r.status; throw err; }
          return d;
        });
      });
    }
    upForm.addEventListener("submit", function (e) {
      e.preventDefault();
      if (up) return;
      var f = upEls.file.files[0];
      upError("");
      if (!f) { upEls.file.focus(); return upError("Choose a file to upload."); }
      var base = upForm.dataset.base;
      var folders = $$("input[name=folder_ids]:checked", upForm).map(function (c) { return c.value; });
      var me = up = { id: "", token: "", xhr: null, stopped: false };
      upBusy(true);
      upEls.progress.classList.remove("hidden");
      upEls.name.textContent = f.name;
      upProgress(0, f.size, "Starting the upload…");
      var type = f.type || "";
      upJson(base + "/data/uploads", { filename: f.name, size: f.size, content_type: type, title: upEls.title.value, start: upEls.start.value, people: upEls.people.value, folder_ids: folders }).then(function (d) {
        if (me.stopped) throw new Error("aborted");
        me.id = d.id;
        me.token = d.token;
        return upParts(me, f, base, d.block_bytes);
      }).then(function () {
        if (me.stopped) throw new Error("aborted");
        upEls.status.textContent = "Putting the file together…";
        return upRetry(me, function () { return upJson(base + "/data/uploads/" + me.id + "/complete", {}, me.token); }, "Checking");
      }).then(function (d) {
        if (me.stopped || up !== me) return;  // cancelled meanwhile: the cancel message stays
        upReset();
        upForm.reset();
        upTitleTyped = false;
        upEls.help.textContent = upHelp;
        upEls.start.value = istInput(Date.now());
        upEls.okText.textContent = d.message || "Uploaded.";
        upEls.open.href = base + d.url;
        upEls.ok.classList.remove("hidden"); upEls.ok.classList.add("flex");
      }, function (err) {
        if (me.stopped || up !== me) return;  // the cancel already said what happened; a stale chain must not overwrite it
        upReset();
        upError(err.message === "aborted" ? "The upload stopped." : err.message + ". Nothing was added; try again.");
      });
    });
    function upStop() {
      var me = up;
      if (!me) return false;
      me.stopped = true;
      if (me.xhr) me.xhr.abort();
      if (me.id) upJson(upForm.dataset.base + "/data/uploads/" + me.id + "/cancel", {}, me.token).catch(function (e) { if (e.status === 409 && up === null) upError("Too late to cancel: the file was already being added. Reload to see it."); });
      upReset();
      upError("Upload cancelled. Nothing was added.");
      return true;
    }
    upEls.cancel.addEventListener("click", function () { if (!upStop()) upDialog.close(); });
    $("[data-up-x]", upForm).addEventListener("click", function (e) { e.preventDefault(); if (!up) upDialog.close(); else upEls.cancel.focus(); });
    upDialog.addEventListener("cancel", function (e) { if (up) e.preventDefault(); });  // Escape must not hide a running upload
    upDialog.addEventListener("close", function () { if (!up) { upError(""); upEls.ok.classList.add("hidden"); upEls.ok.classList.remove("flex"); } });
    window.addEventListener("beforeunload", function (e) { if (up) { e.preventDefault(); e.returnValue = ""; } });
  }

  // Calendar: open the week scrolled to the current time (a third of the way down), else the first meeting, else 08:00, and keep the now-line on the clock. Offsets are inside the hour grid; the sticky day header sits above it in the same scroller.
  var weekScroll = $("[data-week-scroll]");
  var weekBody = $("[data-week-body]");
  if (weekScroll && weekBody) {
    var nowLine = $("[data-now-line]");
    var blocks = $$(".ev-abs", weekScroll);
    var hourPx = Number(weekBody.dataset.hour), firstHour = Number(weekBody.dataset.first);
    var target = nowLine ? nowLine.offsetTop - weekScroll.clientHeight / 3 : blocks.length ? Math.min.apply(null, blocks.map(function (b) { return b.offsetTop; })) - 24 : Math.max(0, 8 - firstHour) * hourPx;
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
    // The colour a recording shows: the folder picked for it if it is still in that folder, else its first coloured folder in the picker's order (the server's views.FolderColors rule).
    var pickedColor = "";
    function effectiveColor() {
      var rows = $$("[data-fp-form]", picker).filter(function (f) { return f.dataset.color && f.querySelector("button").getAttribute("aria-pressed") === "true"; });
      var chosen = rows.filter(function (f) { return f.dataset.folder === pickedColor; })[0] || rows[0];
      return chosen ? { folder: chosen.dataset.folder, color: chosen.dataset.color } : { folder: "", color: "" };
    }
    function showColor() {
      var eff = effectiveColor();
      $$("[data-fp-color-form]", picker).forEach(function (f) {
        var on = f.dataset.folder === eff.folder;
        f.querySelector("button").setAttribute("aria-pressed", on ? "true" : "false");
        f.querySelector("[name=folder_id]").value = on && pickedColor ? "" : f.dataset.folder;
      });
      return eff;
    }
    function repaintCard(bot) {
      var eff = showColor();
      var card = $('.rec[data-bot="' + bot + '"]');
      var meta = card && $(".rec-meta", card), dot = card && $("[data-color-dot]", card);
      if (!dot && meta && eff.color) { dot = document.createElement("span"); dot.setAttribute("data-color-dot", ""); meta.insertBefore(dot, meta.firstChild); }
      if (dot) { dot.className = "cdot" + (eff.color ? " fc-" + eff.color : ""); dot.hidden = !eff.color; }
      if (pickerItem) pickerItem.dataset.colorFolder = pickedColor;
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
        a.className = "chip chip-link" + (f.dataset.color ? " fc fc-" + f.dataset.color : "");
        a.href = pickerBase + "/directories/" + f.dataset.folder;
        a.title = f.dataset.path;
        var svg = f.querySelectorAll(".fp-row svg")[1];
        if (svg) { var c = svg.cloneNode(true); c.setAttribute("class", "h-3 w-3 shrink-0"); a.appendChild(c); }
        var name = document.createElement("span");
        name.className = "truncate";
        name.textContent = f.dataset.name;
        a.appendChild(name);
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
      pickedColor = item.dataset.colorFolder || "";
      showColor();
      var name = $("[data-fp-name]", picker);
      if (name) name.textContent = item.dataset.title || "";
      if (fpError) fpError.classList.add("hidden");
      var menu = item.closest("details");
      pickerItem = item;
      if (menu) { menu.removeAttribute("open"); pickerOpener = menu.querySelector("summary") || item; }  // the menu item is hidden once the menu shuts, so focus goes back to the menu's button
      openDialog("folder-picker");
    });
    if (picker.hasAttribute("data-reload-on-change")) { var nameEl = $("[data-fp-name]", picker), h1 = $("h1"); if (nameEl && h1) nameEl.textContent = h1.textContent; var pressedColor = $("[data-fp-color-form] [aria-pressed=true]", picker); pickedColor = pressedColor ? pressedColor.closest("form").dataset.folder : ""; }
    document.addEventListener("submit", function (e) {
      var form = e.target.closest("[data-fp-color-form]");
      if (!form || !picker.contains(form)) return;
      e.preventDefault();
      var bot = picker.dataset.bot, btn = form.querySelector("button"), value = form.querySelector("[name=folder_id]").value;
      btn.disabled = true;
      fetch(pickerBase + "/data/recordings/" + encodeURIComponent(bot) + "/color", { method: "POST", headers: { Accept: "application/json", "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify({ folder_id: value ? Number(value) : null }) }).then(function (r) {
        btn.disabled = false;
        if (!r.ok) return r.json().catch(function () { return {}; }).then(function (d) { if (fpError) { fpError.textContent = d.detail || "That did not save. Try again."; fpError.classList.remove("hidden"); } });
        pickedColor = value;
        pickerChanged = true;
        repaintCard(bot);
      }, function () { btn.disabled = false; if (fpError) { fpError.textContent = "Network error. Try again."; fpError.classList.remove("hidden"); } });
    });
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
        if (on && pickedColor === fid) pickedColor = "";  // the server drops a colour picked from a folder the recording leaves
        repaintCard(bot);
        var lib = $("[data-lib][data-current-folder]");
        var card = $('.rec[data-bot="' + bot + '"]');
        if (lib && card && lib.dataset.currentFolder === fid) { card.hidden = on; if (on) card.setAttribute("data-removed", ""); else card.removeAttribute("data-removed"); }
        toast((on ? "Removed from " : "Added to ") + form.dataset.name);
      }, function () { btn.disabled = false; if (fpError) { fpError.textContent = "Network error. Try again."; fpError.classList.remove("hidden"); } });
    });
    picker.addEventListener("close", function () { if (pickerOpener && document.contains(pickerOpener) && !pickerOpener.closest("[hidden]")) pickerOpener.focus(); pickerOpener = null; if (pickerChanged && picker.hasAttribute("data-reload-on-change")) location.reload(); pickerChanged = false; });
  }

  // Delete recording… (founders) on Meetings and Directories: one dialog per page, pointed at the recording whose menu was used. Without this script the menu item opens the watch page, which renders the same dialog for its own recording.
  var delDialog = $("[data-delete-dialog]");
  if (delDialog) {
    document.addEventListener("click", function (e) {
      var opener = e.target.closest("[data-delete-for]");
      if (!opener) return;
      e.preventDefault();
      var copies = (opener.dataset.copies || "").split("|").filter(Boolean);
      var words = copies.length < 3 ? copies.join(" and ") : copies.slice(0, -1).join(", ") + " and " + copies[copies.length - 1];
      delDialog.querySelector("[data-delete-form]").action = (delDialog.dataset.base || "") + "/r/" + encodeURIComponent(opener.dataset.deleteFor) + "/delete";
      delDialog.querySelector("[data-del-name]").textContent = opener.dataset.title || "";
      delDialog.querySelector("[data-del-copies]").textContent = copies.length ? "Not removed: the " + words + " made from it. Delete " + (copies.length === 1 ? "that" : "those") + " on Google's side if " + (copies.length === 1 ? "it" : "they") + " should go too." : "It has no copy on YouTube, in Google Drive or in a Google Doc.";
      var back = delDialog.querySelector("[data-delete-back]");
      if (back) {
        var params = new URLSearchParams(location.search);
        params.delete("ok");
        params.delete("err");  // the flash from an earlier action must not pile up on every redirect
        var qs = params.toString();
        back.value = location.pathname.replace(/^.*?(\/(meetings|directories)(\/|$))/, "$1") + (qs ? "?" + qs : "");
      }
      var menu = opener.closest("details.menu");
      if (menu) menu.removeAttribute("open");
      if (!delDialog.open) delDialog.showModal();
    });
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

  // Back and Forward can restore a list page from the back/forward cache (HTML is private, no-cache): pick up a theme changed in another page meanwhile, and restart the pollers so running uploads keep updating.
  window.addEventListener("pageshow", function (e) {
    if (!e.persisted) return;
    applyTheme(themePref());
    watchRunningRows(document);
    if (bar && bar.dataset.busy) { pollUntil = Date.now() + 10 * 60 * 1000; poll(); }
  });
})();
