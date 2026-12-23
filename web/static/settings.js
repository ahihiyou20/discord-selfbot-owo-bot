/* ==========================================================================
   STYDIS CONTROL CENTER - INTEGRATED SCHEMA-DRIVEN SETTINGS EDITOR
   Vanilla ES6+ - Zero External Dependencies - Strict Security (XSS-Safe)
   ========================================================================== */
(function () {
  "use strict";

  var $ = function (id) {
    return document.getElementById(id);
  };

  // Safe DOM text setter
  function safeSetText(id, text) {
    var el = typeof id === "string" ? $(id) : id;
    if (el && el.textContent !== text) {
      el.textContent = (text === null || text === undefined) ? "" : String(text);
    }
  }

  // Fades come from app.js (window.StydisApp, p21); a plain hidden toggle when app.js is not there
  function setShown(el, show) {
    var fx = window.StydisApp;
    if (!el) return;
    if (fx && typeof fx.showFx === "function") {
      fx.showFx(el, show);
    } else {
      el.hidden = !show;
    }
  }

  function playFx(el, cls) {
    var fx = window.StydisApp;
    if (el && fx && typeof fx.restartFx === "function" && typeof fx.motionOn === "function" && fx.motionOn()) {
      fx.restartFx(el, cls);
    }
  }

  // Registry of controls: key -> { meta, ctl, errEl, rowEl, originalValue }
  var controls = {};
  var loadedSections = [];
  var dirtyCount = 0;
  var isLoaded = false;
  var isLoading = false;
  var activeCategory = "all";
  var activeSearchText = "";

  // Dashboard password (p17): kept for this browser session only; asked for only when the server answers 401
  var PW_STORAGE_KEY = "stydis.dashboardPassword";
  var dashPassword = readStoredPassword();
  var pendingRetry = null;   // repeats the POST that the server refused with 401

  // Category mapping for the 13 schema sections
  var CATEGORY_MAP = {
    general: ["General", "Dashboard", "CLI"],
    sleep: ["Sleep", "Deep Sleep"],
    gems: ["Gems", "Weapons"],
    automation: ["Boss", "Pray", "Sell", "Chat Experience"],
    webhooks: ["Webhook", "Log"]
  };

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function same(a, b) {
    return JSON.stringify(a) === JSON.stringify(b);
  }

  // ==========================================================================
  // ACCURATE HOT-RELOAD VS. RESTART CLASSIFICATION
  // ==========================================================================
  function isHotReloadKey(meta) {
    var k = meta.key;

    // Explicit Hot-Reload runtime overrides per system behavior
    if (
      k === "boss" ||
      k === "boss_join_chance_percent" ||
      k === "gems.kinds" ||
      k === "gems.tier_order" ||
      k === "gems.special_enabled" ||
      k.indexOf("chat_exp.") === 0
    ) {
      return true;
    }

    // Explicit Restart-Only keys
    if (
      k === "auto_stop_minutes" ||
      k.indexOf("cli.") === 0 ||
      k.indexOf("deep_sleep.") === 0 ||
      k.indexOf("dashboard.") === 0 ||
      k === "log.max_files" ||
      k === "gems.enabled" ||
      k === "weapons.enabled"
    ) {
      return false;
    }

    // Default to API hot_reload schema flag
    return Boolean(meta.hot_reload);
  }

  // ==========================================================================
  // SMART INPUT CONTROLS FACTORY
  // ==========================================================================
  function makeControl(meta, value) {
    var input;

    // 1. Boolean Toggle Switch
    if (meta.type === "bool") {
      var switchLabel = el("label", "switch");
      input = el("input");
      input.type = "checkbox";
      input.checked = value === true;
      var slider = el("span", "slider");
      switchLabel.appendChild(input);
      switchLabel.appendChild(slider);

      return {
        node: switchLabel,
        input: input,
        read: function () {
          return input.checked;
        },
        reset: function (val) {
          input.checked = val === true;
        },
        error: function () {
          return null;
        }
      };
    }

    // 2. Select: YES / NO -> Animated Toggle Switch
    if (meta.type === "select" && Array.isArray(meta.options) &&
        meta.options.length === 2 && meta.options.indexOf("YES") >= 0 && meta.options.indexOf("NO") >= 0) {
      var ynSwitchLabel = el("label", "switch");
      input = el("input");
      input.type = "checkbox";
      input.checked = (value === "YES");
      var ynSlider = el("span", "slider");
      ynSwitchLabel.appendChild(input);
      ynSwitchLabel.appendChild(ynSlider);

      return {
        node: ynSwitchLabel,
        input: input,
        read: function () {
          return input.checked ? "YES" : "NO";
        },
        reset: function (val) {
          input.checked = (val === "YES");
        },
        error: function () {
          return null;
        }
      };
    }

    // 3. Select: Standard Multi-Option Dropdown
    if (meta.type === "select") {
      input = el("select", "field");
      (meta.options || []).forEach(function (optVal) {
        var opt = el("option", null, optVal);
        opt.value = optVal;
        if (optVal === value) opt.selected = true;
        input.appendChild(opt);
      });

      return {
        node: input,
        input: input,
        read: function () {
          return input.value;
        },
        reset: function (val) {
          input.value = String(val);
        },
        error: function () {
          return null;
        }
      };
    }

    // 4. List: Pair of Integers [min, max] -> Side-by-Side Min/Max Inputs
    if (meta.type === "list" && meta.item_type === "int" && meta.length === 2) {
      var rangeGroup = el("div", "range-group");
      var arrVal = Array.isArray(value) && value.length === 2 ? value : [meta.min || 0, meta.max || 100];

      var minItem = el("div", "range-item");
      minItem.appendChild(el("span", "range-label", "Min"));
      var inputMin = el("input", "field");
      inputMin.type = "number";
      inputMin.step = "1";
      if (meta.min !== undefined) inputMin.min = String(meta.min);
      if (meta.max !== undefined) inputMin.max = String(meta.max);
      inputMin.value = String(arrVal[0]);
      minItem.appendChild(inputMin);

      var maxItem = el("div", "range-item");
      maxItem.appendChild(el("span", "range-label", "Max"));
      var inputMax = el("input", "field");
      inputMax.type = "number";
      inputMax.step = "1";
      if (meta.min !== undefined) inputMax.min = String(meta.min);
      if (meta.max !== undefined) inputMax.max = String(meta.max);
      inputMax.value = String(arrVal[1]);
      maxItem.appendChild(inputMax);

      rangeGroup.appendChild(minItem);
      rangeGroup.appendChild(maxItem);

      return {
        node: rangeGroup,
        input: inputMin, // primary input for event binding
        extraInput: inputMax,
        read: function () {
          var v1 = parseInt(inputMin.value, 10);
          var v2 = parseInt(inputMax.value, 10);
          return [isNaN(v1) ? NaN : v1, isNaN(v2) ? NaN : v2];
        },
        reset: function (val) {
          if (Array.isArray(val) && val.length === 2) {
            inputMin.value = String(val[0]);
            inputMax.value = String(val[1]);
          }
        },
        error: function () {
          var v1 = parseInt(inputMin.value, 10);
          var v2 = parseInt(inputMax.value, 10);
          if (isNaN(v1) || isNaN(v2)) return "Enter two whole numbers";
          if (meta.min !== undefined && (v1 < meta.min || v2 < meta.min)) return "The minimum is " + meta.min;
          if (meta.max !== undefined && (v1 > meta.max || v2 > meta.max)) return "The maximum is " + meta.max;
          if (meta.ordered && v1 > v2) return "Min cannot be larger than Max";
          return null;
        }
      };
    }

    // 5. List: Options Set (gems.kinds, chat_exp.types) -> Multi-Select Tag Chips
    if (meta.type === "list" && Array.isArray(meta.options) && meta.options.length > 0) {
      var chipsWrap = el("div", "tag-chips-wrap");
      var selectedSet = new Set(Array.isArray(value) ? value : []);
      var dummyInput = el("input");
      dummyInput.type = "hidden";
      chipsWrap.appendChild(dummyInput);

      meta.options.forEach(function (optName) {
        var isSelected = selectedSet.has(optName);
        var chip = el("button", "tag-toggle-chip" + (isSelected ? " selected" : ""), optName);
        chip.type = "button";
        chip.addEventListener("click", function (ev) {
          ev.preventDefault();
          if (selectedSet.has(optName)) {
            selectedSet.delete(optName);
            chip.classList.remove("selected");
          } else {
            selectedSet.add(optName);
            chip.classList.add("selected");
          }
          dummyInput.dispatchEvent(new Event("input", { bubbles: true }));
        });
        chipsWrap.appendChild(chip);
      });

      return {
        node: chipsWrap,
        input: dummyInput,
        read: function () {
          return Array.from(selectedSet);
        },
        reset: function (val) {
          selectedSet = new Set(Array.isArray(val) ? val : []);
          var buttons = chipsWrap.querySelectorAll(".tag-toggle-chip");
          buttons.forEach(function (b) {
            b.classList.toggle("selected", selectedSet.has(b.textContent.trim()));
          });
        },
        error: function () {
          return null;
        }
      };
    }

    // 6. Numbers: Int / Float
    if (meta.type === "int" || meta.type === "float") {
      input = el("input", "field");
      input.type = "number";
      input.step = meta.type === "int" ? "1" : "any";
      if (meta.min !== undefined) input.min = String(meta.min);
      if (meta.max !== undefined) input.max = String(meta.max);
      input.value = (value === null || value === undefined) ? "" : String(value);

      return {
        node: input,
        input: input,
        read: function () {
          return input.value === "" ? NaN : Number(input.value);
        },
        reset: function (val) {
          input.value = (val === null || val === undefined) ? "" : String(val);
        },
        error: function () {
          var n = Number(input.value);
          if (input.value === "" || isNaN(n)) return "Enter a valid number";
          if (meta.type === "int" && !Number.isInteger(n)) return "Enter a whole number";
          if (meta.min !== undefined && n < meta.min) return "The minimum is " + meta.min;
          if (meta.max !== undefined && n > meta.max) return "The maximum is " + meta.max;
          return null;
        }
      };
    }

    // 7. Text: String
    if (meta.type === "string") {
      input = el("input", "field");
      input.type = "text";
      if (meta.max_length) input.maxLength = meta.max_length;
      input.value = (value === null || value === undefined) ? "" : String(value);

      return {
        node: input,
        input: input,
        read: function () {
          return input.value;
        },
        reset: function (val) {
          input.value = (val === null || val === undefined) ? "" : String(val);
        },
        error: function () {
          var v = input.value;
          if (meta.validator === "prefix" && (v.trim() === "" || v !== v.replace(/^\s+/, ""))) {
            return "Prefix must not be empty or start with spaces";
          }
          if (meta.validator === "ipv4_or_empty" && v.trim() !== "") {
            var parts = v.trim().split(".");
            if (parts.length !== 4 || parts.some(function (p) {
              var n = parseInt(p, 10);
              return isNaN(n) || n < 0 || n > 255 || String(n) !== p;
            })) {
              return "Enter a valid IPv4 address (e.g. 192.168.1.100) or leave empty";
            }
          }
          return null;
        }
      };
    }

    // 8. Fallback: Generic Input
    input = el("input", "field");
    input.value = String(value);
    return {
      node: input,
      input: input,
      read: function () {
        return input.value;
      },
      reset: function (val) {
        input.value = String(val);
      },
      error: function () {
        return null;
      }
    };
  }

  // ==========================================================================
  // TOAST NOTIFICATIONS
  // ==========================================================================
  var toastTimer = null;
  function toast(message, kind) {
    var box = $("toast");
    if (!box) return;
    box.textContent = message;
    box.className = "toast " + (kind || "info");
    setShown(box, true);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      setShown(box, false);
    }, 4500);
  }

  // ==========================================================================
  // DIRTY CHANGE TRACKING & SAVE BAR
  // ==========================================================================
  function updateDirty() {
    dirtyCount = 0;
    var keys = Object.keys(controls);

    keys.forEach(function (k) {
      var item = controls[k];
      var isChanged = !same(item.ctl.read(), item.originalValue);
      item.rowEl.classList.toggle("changed", isChanged);
      if (isChanged) dirtyCount++;
    });

    var savebar = $("savebar");
    var dirtyLabel = $("dirtyCount");
    var btnSave = $("btnSave");

    if (dirtyLabel) {
      dirtyLabel.textContent = dirtyCount === 0 ? "No changes" : dirtyCount + (dirtyCount === 1 ? " change" : " changes") + " not saved";
    }

    if (btnSave) {
      btnSave.disabled = (dirtyCount === 0);
    }

    setShown(savebar, dirtyCount > 0);
  }

  function showFieldErrors() {
    var hasErrors = false;
    Object.keys(controls).forEach(function (k) {
      var item = controls[k];
      var isChanged = !same(item.ctl.read(), item.originalValue);
      var err = isChanged ? item.ctl.error() : null;
      if (err) {
        item.errEl.textContent = err;
        item.errEl.hidden = false;
        hasErrors = true;
      } else {
        item.errEl.textContent = "";
        item.errEl.hidden = true;
      }
    });
    return hasErrors;
  }

  // ==========================================================================
  // CATEGORY & SEARCH FILTERING
  // ==========================================================================
  function applyFilters() {
    var query = activeSearchText.toLowerCase();
    var allowedSections = activeCategory === "all" ? null : (CATEGORY_MAP[activeCategory] || []);

    loadedSections.forEach(function (sec) {
      var secCard = sec.cardEl;
      if (!secCard) return;

      var secMatch = (allowedSections === null || allowedSections.indexOf(sec.section) >= 0);
      var matchedRowsCount = 0;

      sec.keys.forEach(function (meta) {
        var item = controls[meta.key];
        if (!item || !item.rowEl) return;

        var textMatch = !query ||
          (meta.label && meta.label.toLowerCase().indexOf(query) >= 0) ||
          (meta.key && meta.key.toLowerCase().indexOf(query) >= 0) ||
          (meta.help && meta.help.toLowerCase().indexOf(query) >= 0);

        var rowVisible = secMatch && textMatch;
        item.rowEl.hidden = !rowVisible;
        if (rowVisible) matchedRowsCount++;
      });

      secCard.hidden = (matchedRowsCount === 0);
    });
  }

  // ==========================================================================
  // SCHEMA FORM RENDERING
  // ==========================================================================
  function render(sections, animateIn) {
    var form = $("settingsForm");
    if (!form) return;

    form.textContent = "";
    controls = {};
    loadedSections = [];

    var totalKeysCount = 0;

    sections.forEach(function (sec) {
      var card = el("section", "card settings-card");
      var head = el("div", "settings-card-head");

      var title = el("h3", "settings-card-title", sec.section);
      head.appendChild(title);

      var btnReset = el("button", "btn btn-sm btn-secondary", "Reset Section to Defaults");
      btnReset.type = "button";
      btnReset.title = "Restore default settings for " + sec.section;
      btnReset.addEventListener("click", function () {
        resetSection(sec);
      });
      head.appendChild(btnReset);
      card.appendChild(head);

      sec.keys.forEach(function (meta) {
        totalKeysCount++;
        var row = el("div", "setting-row");
        var labelCol = el("div", "setting-label-col");

        var titleRow = el("div", "setting-title-row");
        titleRow.appendChild(el("span", "setting-title", meta.label));

        var isPreview = document.body.hasAttribute("data-preview");
        var isLive = !isPreview && isHotReloadKey(meta);
        var badgeLabel = isPreview ? "Demo" : (isLive ? "Live" : "Requires restart");
        var badge = el("span", "badge " + (isLive ? "live" : "restart"), badgeLabel);
        badge.title = isPreview ? "Kept for this preview session" :
          (isLive ? "Hot-reload: takes effect immediately" : "Takes effect on next bot restart");
        titleRow.appendChild(badge);

        labelCol.appendChild(titleRow);
        labelCol.appendChild(el("div", "setting-key", meta.key));

        if (meta.help) {
          labelCol.appendChild(el("div", "setting-help", meta.help));
        }

        var fieldCol = el("div", "setting-field-col");
        var ctl = makeControl(meta, meta.value);
        fieldCol.appendChild(ctl.node);

        var errEl = el("div", "field-error");
        errEl.hidden = true;
        fieldCol.appendChild(errEl);

        row.appendChild(labelCol);
        row.appendChild(fieldCol);
        card.appendChild(row);

        var regItem = {
          meta: meta,
          ctl: ctl,
          errEl: errEl,
          rowEl: row,
          originalValue: ctl.read()
        };
        controls[meta.key] = regItem;

        // Change listener
        var triggerInput = ctl.input;
        var eventType = (meta.type === "bool" || (meta.type === "select" && ctl.node.tagName === "LABEL")) ? "change" : "input";
        triggerInput.addEventListener(eventType, function () {
          errEl.hidden = true;
          updateDirty();
        });

        if (ctl.extraInput) {
          ctl.extraInput.addEventListener("input", function () {
            errEl.hidden = true;
            updateDirty();
          });
        }
      });

      sec.cardEl = card;
      loadedSections.push(sec);
      form.appendChild(card);
    });

    // Update Counter Badges
    safeSetText("settings-count", totalKeysCount);
    safeSetText("cat-count-all", totalKeysCount);

    applyFilters();
    updateDirty();
    if (animateIn) playFx(form, "fx-in");
  }

  // ==========================================================================
  // DASHBOARD PASSWORD (p17)
  // ==========================================================================
  function readStoredPassword() {
    try {
      return window.sessionStorage.getItem(PW_STORAGE_KEY) || "";
    } catch (e) {
      return "";
    }
  }

  // Keeps the password in memory and, when the browser allows it, for this session only (never localStorage)
  function rememberPassword(value) {
    dashPassword = value;
    try {
      if (value) {
        window.sessionStorage.setItem(PW_STORAGE_KEY, value);
      } else {
        window.sessionStorage.removeItem(PW_STORAGE_KEY);
      }
    } catch (e) {
      // storage blocked: the password stays in memory for this page only
    }
  }

  function postHeaders() {
    var headers = { "Content-Type": "application/json" };
    if (dashPassword) headers["X-Dashboard-Password"] = dashPassword;
    return headers;
  }

  // Shows the password box. `retry` repeats the refused save; `wrong` = a password was sent and refused.
  function askPassword(retry, wrong) {
    var box = $("pwPrompt");
    if (!box) {
      toast("Password required: dashboard.password is set", "error");
      return;
    }
    pendingRetry = retry;
    var err = $("pwError");
    if (err) {
      err.textContent = wrong ? "Wrong password. Try again." : "";
      err.hidden = !wrong;
    }
    var input = $("pwInput");
    if (input) input.value = "";
    setShown(box, true);
    if (input) input.focus();
  }

  function closePasswordBox() {
    var box = $("pwPrompt");
    if (box) setShown(box, false);
    pendingRetry = null;
  }

  // ==========================================================================
  // SERVER API OPERATIONS (POST /api/settings)
  // ==========================================================================
  function post(payload, okMessage) {
    return fetch("/api/settings", {
      method: "POST",
      headers: postHeaders(),
      body: JSON.stringify(payload),
      cache: "no-store"
    })
      .then(function (r) {
        return r.json().then(
          function (body) { return { status: r.status, body: body }; },
          function () { return { status: r.status, body: { ok: false, errors: ["HTTP " + r.status] } }; }
        );
      })
      .then(function (res) {
        if (res.status === 401) {
          // p17: a password is set and missing or wrong: ask for it, then repeat this save (nothing is lost)
          var wasSent = dashPassword !== "";
          rememberPassword("");
          askPassword(function () { return post(payload, okMessage); }, wasSent);
          return null;
        }
        if (res.body && res.body.ok) {
          var note = res.body.notes && res.body.notes.length ? " (" + res.body.notes.join("; ") + ")" : "";
          toast(okMessage + note, "success");

          // Animate saved rows
          (res.body.applied || []).forEach(function (k) {
            var item = controls[k];
            if (item && item.rowEl) {
              item.rowEl.classList.remove("saved");
              void item.rowEl.offsetWidth; // restart keyframe animation
              item.rowEl.classList.add("saved");
            }
          });

          return load();
        }

        var errors = (res.body && res.body.errors) || ["HTTP " + res.status];
        toast("Not saved: " + errors.join("; "), "error");
        return null;
      })
      .catch(function () {
        toast("Could not reach dashboard server", "error");
      });
  }

  function save() {
    var changes = {};
    var hasErrors = showFieldErrors();

    if (hasErrors) {
      toast("Please fix the marked fields first", "error");
      return;
    }

    Object.keys(controls).forEach(function (k) {
      var item = controls[k];
      var current = item.ctl.read();
      if (!same(current, item.originalValue)) {
        changes[k] = current;
      }
    });

    if (!Object.keys(changes).length) {
      toast("No changes to save", "info");
      return;
    }

    var btnSave = $("btnSave");
    if (btnSave) btnSave.disabled = true;

    post(changes, "Settings saved successfully").finally(function () {
      updateDirty();
    });
  }

  function discard() {
    Object.keys(controls).forEach(function (k) {
      var item = controls[k];
      item.ctl.reset(item.originalValue);
      item.errEl.textContent = "";
      item.errEl.hidden = true;
    });
    updateDirty();
    toast("Changes discarded", "info");
  }

  function resetSection(sec) {
    var payload = {};
    sec.keys.forEach(function (meta) {
      payload[meta.key] = meta.default;
    });
    post(payload, "Restored defaults in " + sec.section);
  }

  // ==========================================================================
  // FETCH SCHEMA (GET /api/settings)
  // ==========================================================================
  function load() {
    if (isLoading) return Promise.resolve();
    isLoading = true;

    var form = $("settingsForm");
    if (!isLoaded && form) {
      form.innerHTML = '<div class="skeleton-wrap"><div class="skeleton-card"></div><div class="skeleton-card"></div><div class="skeleton-card"></div></div>';
    }

    return fetch("/api/settings", { cache: "no-store" })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (sections) {
        var firstLoad = !isLoaded;
        isLoaded = true;
        render(sections, firstLoad);
      })
      .catch(function (e) {
        if (form) {
          form.textContent = "";
          var errAlert = el("div", "alert-banner", "Could not load settings (" + e.message + "). Ensure the bot configuration is loaded.");
          form.appendChild(errAlert);
        }
      })
      .finally(function () {
        isLoading = false;
      });
  }

  // ==========================================================================
  // EVENT BINDINGS
  // ==========================================================================

  // Dashboard password prompt (p17)
  var pwForm = $("pwForm");
  if (pwForm) {
    pwForm.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var input = $("pwInput");
      var value = input ? input.value : "";
      if (!value) return;
      rememberPassword(value);
      var retry = pendingRetry;
      closePasswordBox();
      if (retry) retry();
    });
  }
  var btnPwCancel = $("pwCancel");
  if (btnPwCancel) {
    btnPwCancel.addEventListener("click", function () {
      closePasswordBox();
      toast("Not saved: the dashboard password is needed to change settings", "error");
    });
  }

  // Save & Discard Buttons
  var btnSave = $("btnSave");
  if (btnSave) {
    btnSave.addEventListener("click", save);
  }

  var btnDiscard = $("btnDiscard");
  if (btnDiscard) {
    btnDiscard.addEventListener("click", discard);
  }

  // Category Nav Pills
  var catNav = $("category-nav");
  if (catNav) {
    catNav.addEventListener("click", function (ev) {
      var pill = ev.target.closest(".cat-pill");
      if (!pill) return;
      var cat = pill.getAttribute("data-category") || "all";
      activeCategory = cat;

      catNav.querySelectorAll(".cat-pill").forEach(function (p) {
        p.classList.toggle("active", p === pill);
      });

      applyFilters();
    });
  }

  // Setting Search Input
  var settingSearch = $("setting-search");
  var btnClearSetting = $("btn-clear-setting-search");
  if (settingSearch) {
    settingSearch.addEventListener("input", function () {
      activeSearchText = settingSearch.value.trim();
      if (btnClearSetting) {
        btnClearSetting.hidden = !activeSearchText;
      }
      applyFilters();
    });
  }
  if (btnClearSetting) {
    btnClearSetting.addEventListener("click", function () {
      if (settingSearch) settingSearch.value = "";
      activeSearchText = "";
      btnClearSetting.hidden = true;
      applyFilters();
      if (settingSearch) settingSearch.focus();
    });
  }

  // Prevent accidental navigation when unsaved changes exist
  window.addEventListener("beforeunload", function (ev) {
    if (dirtyCount > 0) {
      ev.preventDefault();
      ev.returnValue = "";
    }
  });

  // Export module interface
  window.StydisSettings = {
    load: load,
    save: save,
    discard: discard
  };
})();
