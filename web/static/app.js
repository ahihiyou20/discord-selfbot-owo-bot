/* ==========================================================================
   STYDIS CONTROL CENTER - CORE APPLICATION & OVERVIEW TELEMETRY
   Vanilla ES6+ - Zero External Dependencies - Strict Security (XSS-Safe)
   Page data is always written with textContent; no innerHTML with API or log data.
   ========================================================================== */
(function () {
  "use strict";

  // Configuration Constants
  var POLL_MS = 3000;
  var FIRST_LINES = 100;
  var MORE_LINES = 100;
  var MAX_ROWS = 2500;
  var FX_BATCH_MAX = 20;                // more new log rows than this in one frame are added without animation
  var SEARCH_DEBOUNCE_MS = 120;
  var THEME_KEY = "stydis-theme";

  // CLI info rows the page already shows in its own cells (anything else goes to the info chips)
  var INFO_SHOWN = { account: 1, channel: 1, prefix: 1, gems: 1, sleep: 1, deep: 1, autostop: 1, captcha: 1 };

  var STATE_LABEL = {
    starting: "Starting",
    farming: "Farming",
    sleeping: "Sleeping",
    deep_sleep: "Deep sleep",
    paused: "Paused",
    captcha: "Captcha",
    stopped: "Stopped",
    offline: "Bot offline"
  };

  // Safe DOM Helper: Never throws if element is missing
  var $ = function (id) {
    return document.getElementById(id);
  };

  // ==========================================================================
  // MOTION HELPERS (p21): only opacity, transform and filter; none when the OS asks for reduced motion
  // ==========================================================================
  var reduceMotionQuery = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;

  function motionOn() {
    return !(reduceMotionQuery && reduceMotionQuery.matches);
  }

  // Removes and re-adds a class so its CSS animation plays again
  function restartFx(el, cls) {
    if (!el) return;
    el.classList.remove(cls);
    void el.offsetWidth;
    el.classList.add(cls);
  }

  // Shows or hides an element with a fade. `hidden` is set only after the 160 ms fade-out.
  function showFx(el, show) {
    if (!el) return;
    if (show) {
      if (el._fxTimer) {
        clearTimeout(el._fxTimer);
        el._fxTimer = 0;
        el.classList.remove("fx-out");
      }
      if (!el.hidden) return;
      el.hidden = false;
      if (motionOn()) restartFx(el, "fx-in");
      return;
    }
    if (el.hidden || el._fxTimer) return;
    if (!motionOn()) {
      el.hidden = true;
      return;
    }
    el.classList.remove("fx-in");
    restartFx(el, "fx-out");
    el._fxTimer = setTimeout(function () {
      el._fxTimer = 0;
      el.hidden = true;
      el.classList.remove("fx-out");
    }, 160);
  }

  // Safe DOM text setter (used by the 1 s clocks: no animation)
  function safeSetText(id, text) {
    var el = typeof id === "string" ? $(id) : id;
    if (el && el.textContent !== text) {
      el.textContent = (text === null || text === undefined) ? "" : String(text);
    }
  }

  // Text that changed from a poll: the element blurs-in to its new value (only when the text really changed)
  function setTextFx(id, text) {
    var el = typeof id === "string" ? $(id) : id;
    if (!el) return;
    var value = (text === null || text === undefined) ? "" : String(text);
    if (el.textContent === value) return;
    el.textContent = value;
    if (motionOn()) restartFx(el, "fx-swap");
  }

  // Telemetry Snapshots
  var snap = null;
  var snapAt = 0;
  var heroState = null;                 // the state the hero strip last showed (its content fades when it changes)

  // Terminal & Log Viewer State
  var autoScroll = true;
  var rawLogLines = [];
  var lastLevel = "INFO";
  var skipOnce = {};
  var activeLevelFilter = "ALL";
  var activeSearchQuery = "";
  var pendingLines = [];                // SSE lines waiting for the next animation frame
  var flushQueued = false;
  var searchTimer = 0;

  // Formatting Utilities
  function pad2(n) {
    return (n < 10 ? "0" : "") + n;
  }

  function fmtNumber(n) {
    if (n === null || n === undefined) return "—";
    return Number(n).toLocaleString("en-US");
  }

  function fmtDuration(sec) {
    sec = Math.max(0, Math.floor(sec));
    var h = Math.floor(sec / 3600);
    var m = Math.floor((sec % 3600) / 60);
    var s = sec % 60;
    if (h > 0) return h + "h " + pad2(m) + "m";
    if (m > 0) return m + "m " + pad2(s) + "s";
    return s + "s";
  }

  function fmtHM(sec) {
    sec = Math.max(0, Math.floor(sec));
    var h = Math.floor(sec / 3600);
    var m = Math.floor((sec % 3600) / 60);
    var s = sec % 60;
    return h > 0 ? h + "h " + pad2(m) + "m" : m + "m " + pad2(s) + "s";
  }

  // p21: "≈ 412/h" from a count (or a signed delta) per hour of active time
  function fmtRate(value, hours, signed) {
    if (value === null || value === undefined || !(hours > 0)) return "—";
    var perHour = Math.round(Number(value) / hours);
    var text = fmtNumber(perHour);
    if (signed && perHour > 0) text = "+" + text;
    return "≈ " + text + "/h";
  }

  function elapsedSince() {
    return (performance.now() - snapAt) / 1000;
  }

  function clockText() {
    var d = new Date();
    return pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + ":" + pad2(d.getSeconds());
  }

  function infoValue(doc, label) {
    var rows = doc.info || [];
    for (var i = 0; i < rows.length; i++) {
      if (rows[i][0] === label) return rows[i][1];
    }
    return "—";
  }

  // ==========================================================================
  // VIEWS: OVERVIEW <-> SETTINGS (fade out 160 ms, then the other fades in)
  // ==========================================================================
  var viewTimer = 0;

  // Shows `view` and hides every other view at once. `animate` plays fx-in on the one shown.
  function showView(view, animate) {
    ["view-overview", "view-settings"].forEach(function (id) {
      var other = $(id);
      if (other && other !== view) {
        other.hidden = true;
        other.classList.remove("active", "fx-in", "fx-out");
      }
    });
    if (!view) return;
    view.hidden = false;
    view.classList.add("active");
    view.classList.remove("fx-out");
    if (animate && motionOn()) restartFx(view, "fx-in");
  }

  // A switch during the fade finishes it at once, so no half-visible view is left behind.
  function setView(isOverview, animate) {
    var target = $(isOverview ? "view-overview" : "view-settings");
    if (!target) return;
    if (viewTimer) {
      clearTimeout(viewTimer);
      viewTimer = 0;
      showView(target, false);
      return;
    }
    if (!target.hidden) {
      target.classList.add("active");
      return;
    }
    var current = $(isOverview ? "view-settings" : "view-overview");
    if (!animate || !motionOn() || !current || current.hidden) {
      showView(target, animate);
      return;
    }
    current.classList.remove("fx-in");
    restartFx(current, "fx-out");
    viewTimer = setTimeout(function () {
      viewTimer = 0;
      showView(target, true);
    }, 160);
  }

  // ==========================================================================
  // TAB WORKSPACE SWITCHER & DEEP LINKING
  // ==========================================================================
  function switchTab(tabName, updateUrl) {
    var isOverview = tabName === "overview";
    var btnOverview = $("tab-btn-overview");
    var btnSettings = $("tab-btn-settings");

    if (btnOverview) {
      btnOverview.classList.toggle("active", isOverview);
      btnOverview.setAttribute("aria-selected", isOverview ? "true" : "false");
    }
    if (btnSettings) {
      btnSettings.classList.toggle("active", !isOverview);
      btnSettings.setAttribute("aria-selected", !isOverview ? "true" : "false");
    }

    setView(isOverview, updateUrl !== false);

    if (!isOverview && window.StydisSettings && typeof window.StydisSettings.load === "function") {
      window.StydisSettings.load();
    }

    if (updateUrl !== false) {
      try {
        var isSettingsRoute = window.location.pathname.replace(/\/+$/, "") === "/settings";
        var newUrl = isOverview ? (isSettingsRoute ? "/" : "/") : (isSettingsRoute ? "/settings" : "/?tab=settings");
        window.history.replaceState({ tab: tabName }, "", newUrl);
      } catch (e) {
        /* History navigation sandboxed fallback */
      }
    }
  }

  // ==========================================================================
  // TELEMETRY RENDERING (STATUS, polled every 3 s)
  // ==========================================================================
  function renderInfoChips(doc) {
    var box = $("info-chips");
    if (!box) return;
    var rows = (doc.info || []).filter(function (row) {
      return Array.isArray(row) && !Object.prototype.hasOwnProperty.call(INFO_SHOWN, row[0]);
    });
    box.textContent = "";
    rows.forEach(function (row) {
      var chip = document.createElement("span");
      chip.className = "info-chip";
      chip.textContent = row[0] + ": " + row[1];
      box.appendChild(chip);
    });
    box.hidden = rows.length === 0;
  }

  function render(doc) {
    if (!doc) return;

    // 1. State: top badge, hero strip (the content fades when the state changes)
    var state = doc.state || "starting";
    var badge = $("badge");
    if (badge) {
      badge.setAttribute("data-state", state);
    }
    setTextFx("badge-text", STATE_LABEL[state] || state);

    var hero = $("hero");
    if (hero) {
      hero.setAttribute("data-state", state);
      if (heroState !== null && heroState !== state) {
        restartFx(hero, "fx-swap");
      }
    }
    heroState = state;
    setTextFx("hero-state", STATE_LABEL[state] || state);

    // Version
    if (doc.version) {
      var versionText = "v" + String(doc.version).replace(/^v/, "");
      safeSetText("app-version", versionText);
      safeSetText("i-version", versionText);
      safeSetText("f-discum", doc.version);
    }

    var st = doc.stats || {};

    // 2. Alert pill: captcha (red) or low cowoncy (amber)
    var isCaptcha = state === "captcha" || Boolean(doc.captcha && doc.captcha.active);
    var isLowCow = Boolean(st.cowoncy_low);
    var alertBanner = $("alert-banner");
    if (alertBanner) {
      if (isCaptcha) {
        alertBanner.setAttribute("data-kind", "captcha");
        safeSetText("alert-icon", "🚨");
        safeSetText("alert-title", "CAPTCHA Resolution In Progress");
        safeSetText("alert-message", "Automation paused for captcha solver or manual intervention.");
        var lastEv = doc.captcha && doc.captcha.last_event;
        if (lastEv && lastEv.at) {
          var timePart = String(lastEv.at).substring(11, 19);
          safeSetText("alert-meta", (lastEv.event ? lastEv.event.toUpperCase() + " at " : "") + timePart);
        } else {
          safeSetText("alert-meta", "Active");
        }
        showFx(alertBanner, true);
      } else if (isLowCow) {
        alertBanner.setAttribute("data-kind", "cowoncy");
        safeSetText("alert-icon", "⚠️");
        safeSetText("alert-title", "Low Cowoncy Warning");
        safeSetText("alert-message", "Cowoncy balance is critically low (< 100). Commands may fail.");
        safeSetText("alert-meta", "Balance: " + fmtNumber(st.cowoncy));
        showFx(alertBanner, true);
      } else {
        showFx(alertBanner, false);
      }
    }

    // 3. KPI cards
    setTextFx("stat-hunts", fmtNumber(st.hunts));
    setTextFx("stat-battles", fmtNumber(st.battles));
    setTextFx("stat-prays", fmtNumber(st.prays));

    // Cowoncy: balance, delta (green / red) and the balance at the start of the run
    setTextFx("stat-cowoncy", fmtNumber(st.cowoncy));
    var hasDelta = st.cowoncy_delta !== null && st.cowoncy_delta !== undefined;
    var cowDelta = $("stat-cowoncy-delta");
    if (cowDelta) {
      setTextFx(cowDelta, hasDelta ? "Δ " + st.cowoncy_delta_formatted : "");
      cowDelta.classList.toggle("good", hasDelta && st.cowoncy_delta > 0);
      cowDelta.classList.toggle("bad", hasDelta && st.cowoncy_delta < 0);
      cowDelta.classList.toggle("off", !hasDelta || st.cowoncy_delta === 0);
    }
    var hasStart = st.cowoncy_initial !== null && st.cowoncy_initial !== undefined;
    setTextFx("stat-cowoncy-start", hasStart ? "start: " + fmtNumber(st.cowoncy_initial) : "");

    // Gems used / inventory checks
    setTextFx("stat-gems-used", fmtNumber(st.gems_used));
    setTextFx("stat-gems-inv", fmtNumber(st.gems_inv));

    // Boss joined (number + unit span, built with textContent)
    var bossEl = $("stat-boss");
    if (bossEl) {
      var bossText = fmtNumber(st.boss_joined) + " joined";
      if (bossEl.textContent !== bossText) {
        bossEl.textContent = "";
        bossEl.appendChild(document.createTextNode(fmtNumber(st.boss_joined) + " "));
        var unitSpan = document.createElement("span");
        unitSpan.className = "unit";
        unitSpan.textContent = "joined";
        bossEl.appendChild(unitSpan);
        if (motionOn()) restartFx(bossEl, "fx-swap");
      }
    }

    // Health (tri-metric pills)
    setTextFx("stat-warn", fmtNumber(st.warnings));
    setTextFx("stat-err", fmtNumber(st.errors));
    setTextFx("stat-timeouts", fmtNumber(st.reply_timeouts));

    var lowCow = $("stat-low-cowoncy");
    if (lowCow) {
      lowCow.hidden = !st.cowoncy_low;
      lowCow.textContent = st.cowoncy_low ? "Low balance: " + fmtNumber(st.cowoncy) : "";
    }

    var cardIssues = $("card-issues");
    if (cardIssues) {
      var hasErr = (st.errors || 0) > 0;
      var hasWarn = (st.warnings || 0) > 0 || (st.reply_timeouts || 0) > 0 || st.cowoncy_low;
      cardIssues.classList.toggle("has-err", hasErr);
      cardIssues.classList.toggle("has-warn", !hasErr && Boolean(hasWarn));
    }

    // 4. Details: gems, schedules, session and environment
    var gemsCfg = infoValue(doc, "gems");
    setTextFx("i-gems", gemsCfg);
    var gemsEl = $("i-gems");
    if (gemsEl) {
      gemsEl.classList.toggle("off", gemsCfg === "off" || gemsCfg === "—");
    }

    var gemsBadges = $("gems-badges");
    if (gemsBadges && doc.gems) {
      gemsBadges.textContent = "";
      var activeGems = Array.isArray(doc.gems.active) ? doc.gems.active : [];
      activeGems.forEach(function (gem) {
        var chip = document.createElement("span");
        chip.className = "gem-chip active";
        chip.textContent = "✦ " + gem;
        gemsBadges.appendChild(chip);
      });
      if (doc.gems.status && doc.gems.status !== "all active" && doc.gems.status !== "off") {
        var statusChip = document.createElement("span");
        statusChip.className = "gem-chip " + (doc.gems.status.indexOf("missing") === 0 ? "missing" : "");
        statusChip.textContent = doc.gems.status;
        gemsBadges.appendChild(statusChip);
      }
    }

    setTextFx("i-prefix", doc.prefix ? JSON.stringify(doc.prefix) : "—");

    var sVal = infoValue(doc, "sleep");
    setTextFx("i-sleep", sVal);
    var sleepEl = $("i-sleep");
    if (sleepEl) {
      sleepEl.classList.toggle("off", sVal === "off" || sVal === "—");
    }

    var dVal = infoValue(doc, "deep");
    setTextFx("i-deep", dVal);
    var deepEl = $("i-deep");
    if (deepEl) {
      deepEl.classList.toggle("off", dVal === "off" || dVal === "—");
    }

    setTextFx("i-account", doc.account || "—");
    setTextFx("i-channel", doc.channel_id || "—");
    setTextFx("i-started", doc.started_at ? doc.started_at.replace("T", " ") : "—");

    // Dashboard LAN address
    var here = window.location.protocol + "//" + window.location.host;
    var url = doc.dashboard_url || "";
    setTextFx("i-dashboard", url ? (url === here ? url : url + " (LAN)") : here);
    setTextFx("f-log", doc.log_file || "—");

    // Captcha status tag
    var capEl = $("i-captcha");
    if (capEl) {
      var capBefore = capEl.textContent;
      capEl.textContent = "";
      var capCfg = infoValue(doc, "captcha");
      capEl.appendChild(document.createTextNode(capCfg));
      if (doc.captcha) {
        var capBadge = document.createElement("span");
        if (doc.captcha.active) {
          capBadge.className = "gem-chip missing";
          capBadge.textContent = "in progress";
          capEl.appendChild(document.createTextNode(" "));
          capEl.appendChild(capBadge);
        } else if (doc.captcha.last_event) {
          var ev = doc.captcha.last_event;
          var when = ev.at ? ev.at.substring(11, 19) : "";
          capBadge.className = "gem-chip " + (ev.event === "failed" ? "missing" : "active");
          capBadge.textContent = "last: " + ev.event + (when ? " " + when : "");
          capEl.appendChild(document.createTextNode(" "));
          capEl.appendChild(capBadge);
        }
      }
      capEl.classList.toggle("off", capCfg.indexOf("off") === 0);
      if (capEl.textContent !== capBefore && motionOn()) restartFx(capEl, "fx-swap");
    }

    renderInfoChips(doc);

    // Local 1s countdown tick
    tick();
  }

  // ==========================================================================
  // LOCAL 1-SECOND TIMER TICK (CLOCKS, COUNTDOWNS, RATES): text only, no animation
  // ==========================================================================
  function tick() {
    if (!snap) return;

    var el = elapsedSince();
    var running = snap.state !== "stopped";

    // Master Uptime
    var upSec = (snap.uptime_seconds || 0) + (running ? el : 0);
    safeSetText("uptime", fmtDuration(upSec));

    // Active vs Idle
    var idleSec = (snap.idle_seconds || 0) + (running && snap.idle_now ? el : 0);
    idleSec = Math.min(idleSec, upSec);
    var activeSec = Math.max(0, upSec - idleSec);

    safeSetText("active-uptime", fmtHM(activeSec));
    safeSetText("time-uptime", fmtHM(upSec));
    safeSetText("time-active", fmtHM(activeSec));
    safeSetText("time-idle", fmtHM(idleSec));

    // Ratio & Idle Pct
    var idlePct = upSec > 0 ? (idleSec / upSec * 100) : 0;
    var activePct = Math.max(0, 100 - idlePct);
    var pctEl = $("time-idle-pct");
    if (pctEl) {
      pctEl.textContent = "(" + idlePct.toFixed(1) + "%)";
      pctEl.className = "pct " + (idlePct > 60 ? "bad" : (idlePct >= 30 ? "warn" : "good"));
    }

    var barActive = $("ratio-bar-active");
    var barIdle = $("ratio-bar-idle");
    if (barActive && barIdle) {
      barActive.style.width = activePct.toFixed(1) + "%";
      barIdle.style.width = idlePct.toFixed(1) + "%";
    }

    // Per-hour rates of active time (shown as "—" during the first minute)
    var st = snap.stats || {};
    var hours = activeSec / 3600;
    var rateOk = activeSec >= 60;
    safeSetText("rate-hunts", rateOk ? fmtRate(st.hunts, hours) : "—");
    safeSetText("rate-battles", rateOk ? fmtRate(st.battles, hours) : "—");
    safeSetText("rate-prays", rateOk ? fmtRate(st.prays, hours) : "—");
    safeSetText("rate-cowoncy", rateOk ? fmtRate(st.cowoncy_delta, hours, true) : "—");

    // Sleep / deep sleep countdown (in the hero) - hidden while a captcha takes the hero's place
    var captchaNow = snap.state === "captcha" || Boolean(snap.captcha && snap.captcha.active);
    var timers = $("hero-timers");
    if (timers) {
      timers.hidden = captchaNow;
    }

    var s = snap.sleep || {};
    var sleepWrap = $("sleep-countdown-wrap");
    var nowText = "";

    if (snap.state === "stopped") {
      nowText = "stopped";
      showFx(sleepWrap, false);
    } else if (s.active && s.remaining_seconds !== null) {
      var remSec = Math.max(0, s.remaining_seconds - el);
      var isDeep = s.type === "deep_sleep";
      nowText = (isDeep ? "deep sleep" : "sleeping") + " · " + fmtDuration(remSec) + " left (until " + (s.until || "—") + ")";

      if (sleepWrap) {
        showFx(sleepWrap, true);
        sleepWrap.classList.toggle("deep", isDeep);
        safeSetText("sleep-type-tag", isDeep ? "Deep Sleep" : "Short Sleep");
        var tagEl = $("sleep-type-tag");
        if (tagEl) {
          tagEl.classList.toggle("deep", isDeep);
        }
        safeSetText("sleep-countdown-timer", fmtDuration(remSec) + " left");
        safeSetText("sleep-box-footer", "Until " + (s.until || "—"));

        var fillEl = $("sleep-progress-fill");
        if (fillEl) {
          fillEl.classList.toggle("deep", isDeep);
          // Visual countdown percentage
          var totalApprox = Math.max(s.remaining_seconds, 60);
          var progressPct = Math.min(100, Math.max(5, (remSec / totalApprox) * 100));
          fillEl.style.width = progressPct.toFixed(1) + "%";
        }
      }
    } else {
      nowText = STATE_LABEL[snap.state] ? STATE_LABEL[snap.state].toLowerCase() : snap.state;
      showFx(sleepWrap, false);
    }
    safeSetText("i-now", nowText);

    // AutoStop countdown (details card and hero strip show the same text)
    var a = snap.autostop || {};
    var aText = "off";
    if (a.enabled) {
      var aRem = (a.remaining_seconds !== null && a.remaining_seconds !== undefined) ? Math.max(0, a.remaining_seconds - el) : null;
      aText = aRem === null ? (a.minutes + " min") : (fmtDuration(aRem) + " left of " + a.minutes + " min");
    }
    var autoEl = $("i-autostop");
    if (autoEl) {
      autoEl.classList.toggle("off", !a.enabled);
    }
    safeSetText("i-autostop", aText);
    safeSetText("hero-autostop", aText);
  }

  // ==========================================================================
  // STATUS POLLING
  // ==========================================================================
  function poll() {
    return fetch("/api/status", { cache: "no-store" })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (doc) {
        snap = doc;
        snapAt = performance.now();
        render(doc);
        safeSetText("last-updated", clockText());
      })
      .catch(function (err) {
        // Defensive: Log failure without breaking the UI
        console.warn("Status poll warning:", err);
        var badge = $("badge");
        if (badge) {
          badge.setAttribute("data-state", "offline");
        }
        var hero = $("hero");
        if (hero) {
          hero.setAttribute("data-state", "offline");
        }
        setTextFx("badge-text", STATE_LABEL.offline);
        setTextFx("hero-state", STATE_LABEL.offline);
      });
  }

  // ==========================================================================
  // LOG VIEWER & TERMINAL ENGINE
  // ==========================================================================
  var LINE_RE = /^(?:\d{4}-\d\d-\d\d )?(\d\d:\d\d:\d\d) \| (\w+)\s*\| ([^|]*?) \| ([\s\S]*)$/;
  var logBox = $("log");
  var rowsBox = $("log-rows");

  function makeRow(raw) {
    var row = document.createElement("div");
    var m = LINE_RE.exec(raw);
    var level = "INFO";
    var searchText = String(raw).toLowerCase();

    if (m) {
      level = m[2].toUpperCase();
      lastLevel = level;
      row.className = "row lv-" + level;
      row.setAttribute("data-level", level);
      row.setAttribute("data-raw", searchText);

      var t = document.createElement("span");
      t.className = "t";
      t.textContent = m[1] + " ";

      var lv = document.createElement("span");
      lv.className = "lv";
      lv.textContent = (m[2] + "     ").substring(0, 7) + " ";

      var c = document.createElement("span");
      c.className = "c";
      c.textContent = m[3] + " ";

      var msg = document.createElement("span");
      msg.className = "msg";
      msg.textContent = m[4].replace(/ {3,}/g, "  ");

      row.appendChild(t);
      row.appendChild(lv);
      row.appendChild(c);
      row.appendChild(msg);
    } else {
      level = lastLevel;
      row.className = "row lv-" + level;
      row.setAttribute("data-level", level);
      row.setAttribute("data-raw", searchText);
      row.textContent = raw;
    }

    // Check filter match
    var levelMatches = (activeLevelFilter === "ALL" || level === activeLevelFilter);
    var searchMatches = (!activeSearchQuery || searchText.indexOf(activeSearchQuery) >= 0);
    row.hidden = !(levelMatches && searchMatches);

    return row;
  }

  function nearBottom() {
    if (!logBox) return true;
    return logBox.scrollHeight - logBox.scrollTop - logBox.clientHeight < 50;
  }

  function scrollBottom() {
    if (logBox) {
      logBox.scrollTop = logBox.scrollHeight;
    }
  }

  function updateLogCounters() {
    var counterEl = $("log-counter");
    if (!counterEl || !rowsBox) return;
    var total = rowsBox.children.length;
    var visible = 0;
    for (var i = 0; i < total; i++) {
      if (!rowsBox.children[i].hidden) visible++;
    }
    counterEl.textContent = (visible === total) ? total + " lines" : visible + " / " + total + " lines";
  }

  function filterAllRows() {
    if (!rowsBox) return;
    var children = rowsBox.children;
    for (var i = 0; i < children.length; i++) {
      var row = children[i];
      var rLevel = row.getAttribute("data-level") || "INFO";
      var rText = row.getAttribute("data-raw") || "";

      var levelMatches = (activeLevelFilter === "ALL" || rLevel === activeLevelFilter);
      var searchMatches = (!activeSearchQuery || rText.indexOf(activeSearchQuery) >= 0);
      row.hidden = !(levelMatches && searchMatches);
    }
    updateLogCounters();
    if (autoScroll) scrollBottom();
  }

  // Drops the oldest rows beyond MAX_ROWS; when the user reads history the view stays on the same line
  function trimRows() {
    if (!rowsBox || !logBox) return;
    var extra = rowsBox.children.length - MAX_ROWS;
    if (extra <= 0) return;
    var before = logBox.scrollHeight;
    for (var i = 0; i < extra; i++) {
      rowsBox.removeChild(rowsBox.firstElementChild);
    }
    if (!autoScroll) {
      logBox.scrollTop = Math.max(0, logBox.scrollTop - (before - logBox.scrollHeight));
    }
  }

  // SSE lines are queued and written once per animation frame (one DOM update per frame, not per line)
  function addLines(lines) {
    lines.forEach(function (raw) {
      if (skipOnce[raw]) {
        skipOnce[raw]--;
        return;
      }
      pendingLines.push(raw);
    });
    if (pendingLines.length && !flushQueued) {
      flushQueued = true;
      requestAnimationFrame(flushLines);
    }
  }

  function flushLines() {
    flushQueued = false;
    if (!rowsBox || !pendingLines.length) {
      pendingLines = [];
      return;
    }
    var batch = pendingLines;
    pendingLines = [];

    // Small batches fade in (new rows only); a big batch is added at once
    var animate = motionOn() && batch.length <= FX_BATCH_MAX;
    var added = [];
    var frag = document.createDocumentFragment();
    batch.forEach(function (raw) {
      rawLogLines.push(raw);
      String(raw).split("\n").forEach(function (part) {
        var row = makeRow(part);
        if (animate) {
          row.classList.add("fx-in");
          added.push(row);
        }
        frag.appendChild(row);
      });
    });
    rowsBox.appendChild(frag);
    if (added.length) {
      setTimeout(function () {
        added.forEach(function (row) {
          row.classList.remove("fx-in");
        });
      }, 220);
    }

    trimRows();
    if (autoScroll) scrollBottom();
    updateLogCounters();
  }

  function loadLines(count, replace) {
    return fetch("/api/logs?lines=" + count, { cache: "no-store" })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (doc) {
        if (!rowsBox || !logBox) return doc;

        var oldHeight = logBox.scrollHeight;
        var oldTop = logBox.scrollTop;

        rowsBox.textContent = "";
        rawLogLines = [];
        skipOnce = {};

        doc.lines.slice(-40).forEach(function (l) {
          skipOnce[l] = (skipOnce[l] || 0) + 1;
        });

        var keep = autoScroll;
        var frag = document.createDocumentFragment();
        doc.lines.forEach(function (raw) {
          rawLogLines.push(raw);
          frag.appendChild(makeRow(raw));
        });
        rowsBox.appendChild(frag);

        var btnMore = $("btn-more");
        if (btnMore) {
          btnMore.hidden = doc.lines.length >= doc.total_lines;
        }

        updateLogCounters();

        if (replace && !keep) {
          logBox.scrollTop = logBox.scrollHeight - oldHeight + oldTop;
        } else {
          scrollBottom();
        }
        return doc;
      });
  }

  function openStream(afterSeq) {
    var conn = $("conn");
    var es = new EventSource("/api/logs/stream?after=" + (afterSeq || 0));

    es.onopen = function () {
      if (conn) {
        conn.setAttribute("data-state", "live");
        safeSetText(conn.querySelector(".conn-label") || conn, "live");
      }
    };

    es.onmessage = function (ev) {
      try {
        var data = JSON.parse(ev.data);
        if (data && data.line) {
          addLines([data.line]);
        }
      } catch (e) {
        /* Ignore malformed stream chunk */
      }
    };

    es.onerror = function () {
      if (conn) {
        conn.setAttribute("data-state", "retry");
        safeSetText(conn.querySelector(".conn-label") || conn, "reconnecting…");
      }
    };
  }

  function setAutoScroll(on) {
    autoScroll = on;
    var btn = $("btn-scroll");
    if (btn) {
      btn.setAttribute("aria-pressed", on ? "true" : "false");
      btn.textContent = "Auto-scroll: " + (on ? "on" : "off");
    }
    if (on) scrollBottom();
  }

  // ==========================================================================
  // COPY (p21): navigator.clipboard needs a secure context; the LAN address is plain http, so a textarea fallback is used
  // ==========================================================================
  function fallbackCopy(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.left = "-9999px";
    document.body.appendChild(area);
    area.select();
    var ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (e) {
      ok = false;
    }
    document.body.removeChild(area);
    return ok;
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(function () {
        return true;
      }, function () {
        return fallbackCopy(text);
      });
    }
    return Promise.resolve(fallbackCopy(text));
  }

  // One-Click Copy Handlers: the button shows "Copied" for 1.2 s
  function setupCopyButton(btnId, targetId) {
    var btn = $(btnId);
    if (!btn) return;
    var icon = btn.textContent;
    var timer = 0;
    btn.addEventListener("click", function () {
      var target = $(targetId);
      if (!target) return;
      var text = target.textContent.trim();
      if (!text || text === "—") return;
      copyText(text).then(function (ok) {
        if (!ok) return;
        clearTimeout(timer);
        btn.textContent = "Copied";
        btn.classList.add("copied");
        restartFx(btn, "fx-swap");
        timer = setTimeout(function () {
          btn.textContent = icon;
          btn.classList.remove("copied");
        }, 1200);
      });
    });
  }

  // ==========================================================================
  // EVENT BINDINGS & INTERACTIONS
  // ==========================================================================

  // Tab Switcher Click Handlers
  var btnTabOverview = $("tab-btn-overview");
  if (btnTabOverview) {
    btnTabOverview.addEventListener("click", function () {
      switchTab("overview", true);
    });
  }

  var btnTabSettings = $("tab-btn-settings");
  if (btnTabSettings) {
    btnTabSettings.addEventListener("click", function () {
      switchTab("settings", true);
    });
  }

  // Theme toggle (p21): the colour change fades for 300 ms, then the choice is saved
  var btnTheme = $("btn-theme");
  if (btnTheme) {
    btnTheme.addEventListener("click", function () {
      var root = document.documentElement;
      var next = root.dataset.theme === "light" ? "dark" : "light";
      root.classList.add("theme-switching");
      root.dataset.theme = next;
      try {
        window.localStorage.setItem(THEME_KEY, next);
      } catch (e) {
        /* storage blocked: the choice lasts for this page only */
      }
      setTimeout(function () {
        root.classList.remove("theme-switching");
      }, 300);
    });
  }

  // Refresh Button: the icon turns while the fetch runs; the rest of the page stays usable
  var btnRefresh = $("btn-refresh");
  if (btnRefresh) {
    btnRefresh.addEventListener("click", function () {
      var began = Date.now();
      btnRefresh.classList.add("spinning");
      poll().then(function () {
        var wait = Math.max(0, 450 - (Date.now() - began));
        setTimeout(function () {
          btnRefresh.classList.remove("spinning");
        }, wait);
      });
    });
  }

  // Auto-Scroll Toggle Button
  var btnScroll = $("btn-scroll");
  if (btnScroll) {
    btnScroll.addEventListener("click", function () {
      setAutoScroll(!autoScroll);
    });
  }

  // Load More Logs
  var btnMore = $("btn-more");
  if (btnMore) {
    btnMore.addEventListener("click", function () {
      btnMore.disabled = true;
      var curRows = rowsBox ? rowsBox.children.length : FIRST_LINES;
      loadLines(curRows + MORE_LINES, true).finally(function () {
        btnMore.disabled = false;
      });
    });
  }

  // Terminal Scroll Listener (Auto-scroll detector)
  if (logBox) {
    logBox.addEventListener("scroll", function () {
      if (!nearBottom() && autoScroll) {
        setAutoScroll(false);
      } else if (nearBottom() && !autoScroll) {
        setAutoScroll(true);
      }
    }, { passive: true });
  }

  // Level Filter Chips
  var filterContainer = $("log-filter-chips");
  if (filterContainer) {
    filterContainer.addEventListener("click", function (ev) {
      var chip = ev.target.closest(".chip");
      if (!chip) return;
      var level = chip.getAttribute("data-level") || "ALL";
      activeLevelFilter = level;
      var chips = filterContainer.querySelectorAll(".chip");
      chips.forEach(function (c) {
        c.classList.toggle("active", c === chip);
      });
      filterAllRows();
    });
  }

  // Keyword Search Input (the rows are filtered 120 ms after the last keystroke)
  var logSearchInput = $("log-search");
  var btnClearSearch = $("btn-clear-log-search");
  if (logSearchInput) {
    logSearchInput.addEventListener("input", function () {
      activeSearchQuery = logSearchInput.value.trim().toLowerCase();
      if (btnClearSearch) {
        btnClearSearch.hidden = !activeSearchQuery;
      }
      clearTimeout(searchTimer);
      searchTimer = setTimeout(filterAllRows, SEARCH_DEBOUNCE_MS);
    });
  }
  if (btnClearSearch) {
    btnClearSearch.addEventListener("click", function () {
      if (logSearchInput) logSearchInput.value = "";
      activeSearchQuery = "";
      btnClearSearch.hidden = true;
      clearTimeout(searchTimer);
      filterAllRows();
      if (logSearchInput) logSearchInput.focus();
    });
  }

  // Export .log Button
  var btnDownload = $("btn-download-log");
  if (btnDownload) {
    btnDownload.addEventListener("click", function () {
      if (!rawLogLines.length) return;
      var textData = rawLogLines.join("\n");
      var blob = new Blob([textData], { type: "text/plain;charset=utf-8" });
      var url = URL.createObjectURL(blob);
      var link = document.createElement("a");
      var nowIso = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
      link.href = url;
      link.download = "stydis-" + nowIso + ".log";
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(url);
    });
  }

  setupCopyButton("btn-copy-channel", "i-channel");
  setupCopyButton("btn-copy-url", "i-dashboard");

  // ==========================================================================
  // INITIALIZATION & ROUTING
  // ==========================================================================
  function initRouting() {
    var params = new URLSearchParams(window.location.search);
    var path = window.location.pathname.replace(/\/+$/, "");
    var isSettings = params.get("tab") === "settings" || window.location.hash === "#settings" || path === "/settings";
    switchTab(isSettings ? "settings" : "overview", false);

    if (isSettings) {
      // settings.js loads after this script: the form is requested once the page has finished loading
      window.addEventListener("load", function () {
        if (window.StydisSettings && typeof window.StydisSettings.load === "function") {
          window.StydisSettings.load();
        }
      });
    }

    window.addEventListener("popstate", function () {
      var p = new URLSearchParams(window.location.search);
      var pt = window.location.pathname.replace(/\/+$/, "");
      var s = p.get("tab") === "settings" || window.location.hash === "#settings" || pt === "/settings";
      switchTab(s ? "settings" : "overview", false);
    });
  }

  initRouting();
  poll();
  setInterval(poll, POLL_MS);
  setInterval(tick, 1000);

  loadLines(FIRST_LINES, false)
    .then(function (doc) {
      openStream(doc.last_seq);
    })
    .catch(function () {
      openStream(0);
    });

  // Global namespace export for inter-module coordination (settings.js uses the fade helpers)
  window.StydisApp = {
    switchTab: switchTab,
    poll: poll,
    showFx: showFx,
    restartFx: restartFx,
    motionOn: motionOn
  };
})();
