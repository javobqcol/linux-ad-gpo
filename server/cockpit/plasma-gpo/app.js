/* SPDX-License-Identifier: GPL-3.0-or-later */
(() => {
  "use strict";

  function initCockpitThemeSync() {
    const mql = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
    function resolveDark() {
      let style = "auto";
      try {
        style = (localStorage.getItem("shell:style") || "auto").toLowerCase();
      } catch (_) {}
      if (style === "dark") return true;
      if (style === "light") return false;
      try {
        const p = window.parent && window.parent !== window ? window.parent.document.documentElement : null;
        if (p && (p.classList.contains("pf-v6-theme-dark") || p.classList.contains("pf-v5-theme-dark"))) return true;
      } catch (_) {}
      return Boolean(mql && mql.matches);
    }
    function apply() {
      const dark = resolveDark();
      const root = document.documentElement;
      root.classList.toggle("pf-v6-theme-dark", dark);
      root.classList.toggle("pf-v5-theme-dark", dark);
      root.style.colorScheme = dark ? "dark" : "light";
    }
    apply();
    window.addEventListener("storage", (ev) => {
      if (!ev || ev.key === null || ev.key === "shell:style") apply();
    });
    if (mql) {
      if (typeof mql.addEventListener === "function") mql.addEventListener("change", apply);
      else if (typeof mql.addListener === "function") mql.addListener(apply);
    }
    try {
      const parentRoot = window.parent && window.parent !== window ? window.parent.document.documentElement : null;
      if (parentRoot && typeof MutationObserver === "function") {
        new MutationObserver(apply).observe(parentRoot, { attributes: true, attributeFilter: ["class"] });
      }
    } catch (_) {}
  }
  initCockpitThemeSync();

  const BACKEND = "/usr/share/cockpit/plasma-gpo/backend.py";
  const SUPPORTED_LANGS = ["en", "es"];
  let STATE = null;
  let CURRENT_GPO_ID = null;
  let CURRENT_RULES = {};
  let I18N = {};
  let LANG_PREF = localStorage.getItem("linux_ad_gpo_lang") || "auto";
  let LANG = "en";

  const $ = (id) => document.getElementById(id);

  function detectCockpitLang() {
    const raw = (typeof cockpit !== "undefined" && cockpit.language) || navigator.language || "en";
    const short = String(raw).toLowerCase().split(/[-_]/)[0];
    return SUPPORTED_LANGS.includes(short) ? short : "en";
  }

  function t(key, vars = {}) {
    let s = I18N[key] || key;
    for (const [k, v] of Object.entries(vars)) {
      s = s.replace(`{${k}}`, String(v));
    }
    return s;
  }

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v);
    }
    children.forEach((c) => {
      if (typeof c === "string") node.appendChild(document.createTextNode(c));
      else if (c) node.appendChild(c);
    });
    return node;
  }

  function showToast(msg, isErr = false) {
    const box = $("toast");
    box.textContent = msg;
    box.className = `toast show${isErr ? " err" : ""}`;
    clearTimeout(showToast._tmr);
    showToast._tmr = setTimeout(() => { box.className = "toast"; }, 3200);
  }

  function runBackend(args, stdinText = null) {
    return new Promise((resolve, reject) => {
      const proc = cockpit.spawn(["python3", BACKEND, ...args], { superuser: "require", err: "message" });
      if (stdinText !== null) proc.input(stdinText);
      proc.done((stdout) => {
        try {
          const data = JSON.parse(stdout || "{}");
          if (data.ok === false) reject(new Error(data.error || "Operation failed"));
          else resolve(data);
        } catch (err) {
          reject(new Error(`Invalid JSON: ${err.message}`));
        }
      }).fail((err) => reject(new Error(err.message || String(err))));
    });
  }

  async function loadLang(pref) {
    LANG_PREF = (pref === "auto" || SUPPORTED_LANGS.includes(pref)) ? pref : "auto";
    localStorage.setItem("linux_ad_gpo_lang", LANG_PREF);
    LANG = LANG_PREF === "auto" ? detectCockpitLang() : LANG_PREF;
    document.documentElement.lang = LANG;
    try {
      const resp = await fetch(`i18n/${LANG}.json`, { cache: "no-cache" });
      if (resp.ok) I18N = await resp.json();
    } catch (_) {
      I18N = {};
    }
    document.querySelectorAll("[data-i18n]").forEach((node) => {
      node.textContent = t(node.dataset.i18n);
    });
    document.querySelectorAll("[data-i18n-ph]").forEach((node) => {
      node.placeholder = t(node.dataset.i18nPh);
    });
    if ($("lang_select")) $("lang_select").value = LANG_PREF;
    if (STATE) renderAll();
  }

  const MACHINE_COMMON_TOGGLES = [
    ["disable_tty", "rule_disable_tty"],
    ["kwin_low_effects", "rule_kwin_low_effects"],
    ["disable_faillock", "rule_disable_faillock"],
    ["disable_sleep", "rule_disable_sleep"],
    ["disable_bluetooth", "rule_disable_bluetooth"],
    ["scheduled_shutdown", "rule_scheduled_shutdown"],
  ];

  const MACHINE_KDE_TOGGLES = [
    ["disable_baloo", "rule_disable_baloo"],
  ];

  const USER_DESKTOP_COMMON_TOGGLES = [
    ["kiosk_unlocked_desktop", "rule_kiosk_unlocked_desktop"],
    ["block_terminal_apps", "rule_block_terminal_apps"],
    ["disable_discover", "rule_disable_discover"],
    ["block_systemsettings", "rule_block_systemsettings"],
    ["screen_lock_autolock", "rule_screen_lock_autolock"],
    ["kiosk_lock_screen", "rule_kiosk_lock_screen"],
    ["kiosk_user_switching", "rule_kiosk_user_switching"],
    ["block_usb_storage", "rule_block_usb_storage"],
    ["clean_downloads_on_login", "rule_clean_downloads_on_login"],
  ];

  const USER_KDE_KIOSK_TOGGLES = [
    ["kiosk_configure_locked", "rule_kiosk_configure_locked"],
    ["kiosk_config_desktop", "rule_kiosk_config_desktop"],
    ["kiosk_menuedit", "rule_kiosk_menuedit"],
    ["kiosk_movable_toolbars", "rule_kiosk_movable_toolbars"],
    ["kiosk_editable_toolbars", "rule_kiosk_editable_toolbars"],
    ["kiosk_run_command", "rule_kiosk_run_command"],
    ["kiosk_shell_access", "rule_kiosk_shell_access"],
    ["kcm_networkmanagement", "rule_kcm_networkmanagement"],
    ["kcm_kscreen", "rule_kcm_kscreen"],
    ["kcm_powerdevil", "rule_kcm_powerdevil"],
    ["kcm_users", "rule_kcm_users"],
    ["kcm_autostart", "rule_kcm_autostart"],
  ];

  const BROWSER_TOGGLES = [
    ["block_incognito", "rule_block_incognito"],
    ["block_devtools", "rule_block_devtools"],
    ["block_add_person", "rule_block_add_person"],
    ["safe_search", "rule_safe_search"],
    ["disable_doh", "rule_disable_doh"],
    ["block_extensions", "rule_block_extensions"],
    ["browser_url_blocklist", "rule_browser_url_blocklist"],
    ["browser_homepage", "rule_browser_homepage"],
    ["browser_kerberos_sso", "rule_browser_kerberos_sso"],
  ];

  function makeTriSelect(ruleKey) {
    const sel = el("select", {}, [
      el("option", { value: "unset", text: t("tri_unset") }),
      el("option", { value: "true", text: t("tri_enabled") }),
      el("option", { value: "false", text: t("tri_disabled") }),
    ]);
    const val = CURRENT_RULES[ruleKey];
    sel.value = val === true ? "true" : (val === false ? "false" : "unset");
    sel.addEventListener("change", () => {
      if (sel.value === "unset") delete CURRENT_RULES[ruleKey];
      else CURRENT_RULES[ruleKey] = sel.value === "true";
    });
    return sel;
  }

  // Enumerated rule select: "" = not configured (key removed -> inherit / deploy default).
  function makeChoiceSelect(ruleKey, choices) {
    const sel = el("select", {}, choices.map(([value, i18nKey]) => el("option", { value, text: t(i18nKey) })));
    const cur = CURRENT_RULES[ruleKey];
    sel.value = choices.some(([v]) => v && v === cur) ? cur : "";
    sel.addEventListener("change", () => {
      if (!sel.value) delete CURRENT_RULES[ruleKey];
      else CURRENT_RULES[ruleKey] = sel.value;
    });
    return sel;
  }

  const SDDM_THEME_CHOICES = [
    ["", "sddm_theme_unset"],
    ["dark", "sddm_theme_dark"],
    ["light", "sddm_theme_light"],
    ["split", "sddm_theme_split"],
  ];

  const WALLPAPER_FIT_CHOICES = [
    ["", "wp_fit_unset"],
    ["fill", "wp_fit_fill"],
    ["fit", "wp_fit_fit"],
    ["center", "wp_fit_center"],
    ["stretch", "wp_fit_stretch"],
  ];

  // Map every GPO rule key to a localized human-readable label for Effective Result (Small UI Polish #1).
  const RULE_I18N_MAP = Object.fromEntries([
    ...MACHINE_COMMON_TOGGLES,
    ...MACHINE_KDE_TOGGLES,
    ...USER_DESKTOP_COMMON_TOGGLES,
    ...USER_KDE_KIOSK_TOGGLES,
    ["kiosk_start_new_session", "rule_kiosk_start_new_session"],
    ...BROWSER_TOGGLES,
    ["faillock_deny", "fld_faillock_deny"],
    ["faillock_unlock_time", "fld_faillock_unlock"],
    ["screen_off_minutes", "fld_screen_off"],
    ["scheduled_shutdown_time", "fld_shutdown_time"],
    ["screen_lock_timeout_minutes", "fld_screen_lock_timeout"],
    ["browser_homepage_url", "fld_homepage_url"],
    ["browser_kerberos_sso_domains", "fld_kerberos_sso_domains"],
    ["browser_url_blocklist_list", "fld_url_blocklist"],
    ["browser_url_allowlist_list", "fld_url_allowlist"],
    ["browser_bookmarks_list", "fld_managed_bookmarks"],
    ["flatpak_enabled", "fld_flatpak_master"],
    ["flatpak_remote_name", "fld_flatpak_remote_name"],
    ["flatpak_remote_url", "fld_flatpak_remote_url"],
    ["flatpak_apps", "eff_rule_flatpak_apps"],
    ["sddm_theme_style", "fld_sddm_theme"],
    ["sddm_login_wallpaper", "fld_wp_sddm"],
    ["desktop_wallpaper", "fld_wp_desktop"],
    ["lockscreen_wallpaper", "fld_wp_lock"],
    ["shared_resources", "sec_shares"],
    ["logon_scripts_enabled", "fld_scripts_master"],
    ["logon_scripts", "sec_scripts"],
    ["sudo_groups_enabled", "fld_sudo_master"],
    ["sudo_groups", "sec_sudo"],
    ["printers_enabled", "fld_printers_master"],
    ["printers", "sec_printers"],
    ["folder_redirection_enabled", "fld_fr_master"],
    ["folder_redirection_share", "fld_fr_share"],
    ["folder_redirection_folders", "fld_fr_folders"],
    ["folder_backup_enabled", "fld_fb_master"],
    ["folder_backup_folders", "fld_fb_folders"],
    ["folder_redirection_per_user_subdir", "fld_fr_per_user"],
  ]);

  const COMPOSITE_RULE_LABELS = {
    sddm_login_wallpaper_path: ["fld_wp_sddm", "wp_image"],
    sddm_login_wallpaper_fit: ["fld_wp_sddm", "wp_fit_label"],
    desktop_wallpaper_path: ["fld_wp_desktop", "wp_image"],
    desktop_wallpaper_fit: ["fld_wp_desktop", "wp_fit_label"],
    lockscreen_wallpaper_path: ["fld_wp_lock", "wp_image"],
    lockscreen_wallpaper_fit: ["fld_wp_lock", "wp_fit_label"],
  };

  function getRuleHumanLabel(ruleKey) {
    if (RULE_I18N_MAP[ruleKey]) return t(RULE_I18N_MAP[ruleKey]);
    if (COMPOSITE_RULE_LABELS[ruleKey]) {
      const [baseKey, subKey] = COMPOSITE_RULE_LABELS[ruleKey];
      return `${t(baseKey)} — ${t(subKey)}`;
    }
    return "";
  }

  function renderSddmThemeField() {
    return el("div", { class: "toolbar" }, [
      el("div", { class: "field" }, [
        el("label", { text: t("fld_sddm_theme") }),
        makeChoiceSelect("sddm_theme_style", SDDM_THEME_CHOICES),
        el("small", { class: "hint", text: t("hint_sddm_theme") }),
      ]),
    ]);
  }

  function makeTextField(label, ruleKey, placeholder = "", type = "text") {
    const inp = el("input", { type, value: CURRENT_RULES[ruleKey] ?? "", placeholder });
    inp.addEventListener("input", () => {
      const v = inp.value.trim();
      if (!v) delete CURRENT_RULES[ruleKey];
      else CURRENT_RULES[ruleKey] = type === "number" ? Number(v) : v;
    });
    return el("div", { class: "field" }, [el("label", { text: label }), inp]);
  }

  function makeRuleLabel(ruleKey, i18nKey) {
    const helpText = I18N[`help_${ruleKey}`];
    if (!helpText) return el("span", { class: "rule-label", text: t(i18nKey) });
    const tipBtn = el("button", {
      type: "button",
      class: "help-tip",
      "aria-label": helpText,
    }, [
      "?",
      el("span", { class: "help-tip-box", role: "tooltip", text: helpText }),
    ]);
    return el("span", { class: "rule-label" }, [
      el("span", { text: t(i18nKey) }),
      tipBtn,
    ]);
  }

  function makeToggleSection(title, items, extras = [], hintText = "", depFields = {}) {
    const grid = el("div", { class: "rule-grid" });
    items.forEach(([key, i18nKey]) => {
      const sel = makeTriSelect(key);
      const row = el("div", { class: "tri-row" }, [makeRuleLabel(key, i18nKey), sel]);
      const rawDep = depFields[key];
      const deps = Array.isArray(rawDep) ? rawDep : (rawDep && Array.isArray(rawDep.fields) ? rawDep.fields : null);
      const expectVal = Array.isArray(rawDep) ? true : (rawDep && typeof rawDep.when === "boolean" ? rawDep.when : true);
      if (deps && deps.length) {
        const sub = el("div", { class: "tri-sub" }, deps);
        const sync = () => {
          const on = CURRENT_RULES[key] === expectVal;
          sub.classList.toggle("is-hidden", !on);
          sub.querySelectorAll("input, select, textarea").forEach((inp) => { inp.disabled = !on; });
        };
        sel.addEventListener("change", sync);
        sync();
        grid.appendChild(el("div", { class: "tri-cell" }, [row, sub]));
      } else {
        grid.appendChild(row);
      }
    });
    const headChildren = [el("h3", { text: title })];
    if (hintText) headChildren.push(el("p", { class: "hint", text: hintText }));
    headChildren.push(grid);
    const sec = el("div", { class: "rule-sec" }, headChildren);
    if (extras.length) {
      const tb = el("div", { class: "toolbar" }, extras);
      tb.style.marginTop = "10px";
      sec.appendChild(tb);
    }
    return sec;
  }

  function renderFlatpakSection() {
    const sec = el("div", { class: "rule-sec" }, [el("h3", { text: t("sec_flatpak") })]);
    const masterSel = makeTriSelect("flatpak_enabled");
    const head = el("div", { class: "toolbar" }, [
      el("div", { class: "field" }, [el("label", { text: t("fld_flatpak_master") }), masterSel]),
      makeTextField(t("fld_flatpak_remote_name"), "flatpak_remote_name", "flathub"),
      makeTextField(t("fld_flatpak_remote_url"), "flatpak_remote_url", "https://dl.flathub.org/repo/flathub.flatpakrepo"),
    ]);
    sec.appendChild(head);

    const listWrap = el("div");
    const apps = Array.isArray(CURRENT_RULES.flatpak_apps) ? CURRENT_RULES.flatpak_apps : [];
    const enableFlatpakIfUnset = () => {
      if (masterSel.value === "unset") {
        masterSel.value = "true";
        masterSel.dispatchEvent(new Event("change"));
      }
    };
    const rerenderList = () => {
      listWrap.innerHTML = "";
      apps.forEach((item, idx) => {
        const inpId = el("input", { type: "text", value: item.id || "", placeholder: "org.libreoffice.LibreOffice" });
        inpId.addEventListener("input", () => { item.id = inpId.value.trim(); CURRENT_RULES.flatpak_apps = apps; });
        const selSt = el("select", {}, [
          el("option", { value: "install", text: t("fp_install") }),
          el("option", { value: "absent", text: t("fp_absent") }),
          el("option", { value: "unset", text: t("fp_unset") }),
        ]);
        selSt.value = item.state || "install";
        selSt.addEventListener("change", () => { item.state = selSt.value; CURRENT_RULES.flatpak_apps = apps; });
        const btnDel = el("button", {
          class: "btn danger sm", type: "button", text: "✕",
          onclick: () => { apps.splice(idx, 1); CURRENT_RULES.flatpak_apps = apps; rerenderList(); },
        });
        listWrap.appendChild(el("div", { class: "item-row" }, [inpId, selSt, btnDel]));
      });
    };

    const addFlatpakId = (appId) => {
      const clean = String(appId || "").trim();
      if (!clean) return;
      if (apps.some((a) => String(a.id || "").toLowerCase() === clean.toLowerCase())) {
        showToast(t("fp_already_added", { id: clean }));
        return;
      }
      apps.push({ id: clean, state: "install" });
      CURRENT_RULES.flatpak_apps = apps;
      enableFlatpakIfUnset();
      rerenderList();
    };

    // R-23: Search-as-you-type Flatpak catalog (Flathub API v2 + offline neutral catalog fallback)
    const searchWrap = el("div", { class: "fp-search-wrap" });
    const searchInp = el("input", {
      type: "text",
      class: "fp-search-input",
      placeholder: t("fp_search_ph"),
      autocomplete: "off",
    });
    const searchDrop = el("div", { class: "fp-search-dropdown is-hidden" });
    let searchTimer = null;
    let searchSeq = 0;

    const runSearch = async (query) => {
      const seq = ++searchSeq;
      searchDrop.innerHTML = "";
      searchDrop.appendChild(el("div", { class: "fp-search-empty", text: t("fp_searching") }));
      searchDrop.classList.remove("is-hidden");
      try {
        const res = await runBackend(["search_flatpak", query]);
        if (seq !== searchSeq) return;
        const hits = Array.isArray(res.results) ? res.results : [];
        searchDrop.innerHTML = "";
        if (res.offline) {
          searchDrop.appendChild(el("div", { class: "fp-search-meta", text: t("fp_offline_catalog_hint") }));
        } else if (!query.trim()) {
          searchDrop.appendChild(el("div", { class: "fp-search-meta", text: t("fp_popular_hint") }));
        }
        if (!hits.length) {
          searchDrop.appendChild(el("div", { class: "fp-search-empty", text: t("fp_no_results") }));
          return;
        }
        hits.forEach((h) => {
          const already = apps.some((a) => String(a.id || "").toLowerCase() === String(h.id || "").toLowerCase());
          const titleChildren = [el("strong", { text: h.name || h.id })];
          if (h.verified) titleChildren.push(" ", el("span", { class: "badge ok", text: "✓" }));
          if (already) titleChildren.push(" ", el("span", { class: "badge", text: t("fp_added_badge") }));
          const row = el("div", { class: `fp-search-item${already ? " is-added" : ""}` }, [
            el("div", { class: "fp-search-main" }, [
              el("div", { class: "fp-search-title" }, titleChildren),
              h.summary ? el("div", { class: "fp-search-sum", text: h.summary }) : null,
            ]),
            el("code", { class: "fp-search-id", text: h.id }),
          ]);
          row.addEventListener("mousedown", (ev) => {
            ev.preventDefault();
            addFlatpakId(h.id);
            searchInp.value = "";
            searchDrop.classList.add("is-hidden");
          });
          searchDrop.appendChild(row);
        });
      } catch (_) {
        if (seq !== searchSeq) return;
        searchDrop.innerHTML = "";
        searchDrop.appendChild(el("div", { class: "fp-search-empty", text: t("fp_no_results") }));
      }
    };

    searchInp.addEventListener("focus", () => {
      clearTimeout(searchTimer);
      runSearch(searchInp.value.trim());
    });
    searchInp.addEventListener("input", () => {
      clearTimeout(searchTimer);
      const q = searchInp.value.trim();
      searchTimer = setTimeout(() => runSearch(q), q ? 280 : 50);
    });
    searchInp.addEventListener("blur", () => setTimeout(() => searchDrop.classList.add("is-hidden"), 150));
    searchInp.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") searchDrop.classList.add("is-hidden");
    });

    searchWrap.append(searchInp, searchDrop);
    rerenderList();
    sec.append(
      el("div", { class: "field", style: "margin-bottom:10px;" }, [
        el("label", { text: t("fp_search_label") }),
        searchWrap,
      ]),
      listWrap,
      el("button", {
        class: "btn sm", type: "button", text: t("flatpak_add"),
        onclick: () => {
          apps.push({ id: "", state: "install" });
          CURRENT_RULES.flatpak_apps = apps;
          enableFlatpakIfUnset();
          rerenderList();
        },
      }),
    );
    return sec;
  }

  // ---- Wallpaper picker: library select + live preview + drag & drop upload ----
  const WP_THUMBS = new Map();
  const WP_DIMS = new Map();
  let WP_PICKERS = [];
  const WP_MAX_BYTES = 12 * 1024 * 1024;
  const WP_PREVIEW_W = 192;
  const WP_VIRTUAL_SCREEN_W = 1920;

  function loadThumbDims(name, dataUrl) {
    if (WP_DIMS.has(name)) return Promise.resolve(WP_DIMS.get(name));
    return new Promise((resolve) => {
      const probe = new Image();
      probe.onload = () => {
        const dims = { w: probe.naturalWidth || 0, h: probe.naturalHeight || 0 };
        WP_DIMS.set(name, dims);
        resolve(dims);
      };
      probe.onerror = () => resolve({ w: 0, h: 0 });
      probe.src = dataUrl;
    });
  }

  function applyWallpaperPreviewStyle(canvas, dataUrl, fitMode, dims) {
    const mode = fitMode || "fill";
    canvas.style.backgroundImage = `url("${dataUrl}")`;
    canvas.style.backgroundPosition = "center";
    canvas.style.backgroundRepeat = "no-repeat";
    if (mode === "fit") {
      canvas.style.backgroundSize = "contain";
    } else if (mode === "stretch") {
      canvas.style.backgroundSize = "100% 100%";
    } else if (mode === "center") {
      const nw = dims?.w || 0;
      const nh = dims?.h || 0;
      if (nw > 0 && nh > 0) {
        const scale = WP_PREVIEW_W / WP_VIRTUAL_SCREEN_W;
        const w = Math.max(16, Math.round(nw * scale));
        const h = Math.max(12, Math.round(nh * scale));
        canvas.style.backgroundSize = `${w}px ${h}px`;
      } else {
        canvas.style.backgroundSize = "55% auto";
      }
    } else {
      canvas.style.backgroundSize = "cover";
    }
  }

  async function renderWallpaperPreview(name, box, meta, fitMode = "fill") {
    const clean = String(name || "").trim();
    const reqId = (Number(box.dataset.reqId || "0") + 1);
    box.dataset.reqId = String(reqId);
    box.classList.remove("has-preview");
    box.replaceChildren();
    if (!clean) { box.textContent = t("wp_drop_here"); meta.textContent = ""; return; }
    meta.textContent = clean;
    if (!WP_THUMBS.has(clean)) {
      if (!(STATE?.wallpapers || []).includes(clean)) { box.textContent = t("wp_no_preview"); return; }
      box.textContent = t("wp_loading");
      try {
        const res = await runBackend(["read_wallpaper", clean]);
        WP_THUMBS.set(clean, `data:${res.mime};base64,${res.data_b64}`);
      } catch (_) { box.textContent = t("wp_no_preview"); return; }
    }
    const dataUrl = WP_THUMBS.get(clean);
    const dims = await loadThumbDims(clean, dataUrl);
    if (box.dataset.reqId !== String(reqId)) return;
    const canvas = el("div", { class: "wp-preview-canvas", role: "img", "aria-label": clean });
    applyWallpaperPreviewStyle(canvas, dataUrl, fitMode, dims);
    box.classList.add("has-preview");
    box.replaceChildren(canvas);
  }

  function uploadWallpaperFile(file) {
    return new Promise((resolve, reject) => {
      if (!file) return reject(new Error(t("err_wp_format")));
      if (!/\.(jpe?g|png|webp)$/i.test(file.name)) return reject(new Error(t("err_wp_format")));
      if (file.size > WP_MAX_BYTES) return reject(new Error(t("err_wp_size")));
      const reader = new FileReader();
      reader.onerror = () => reject(new Error(t("err_wp_format")));
      reader.onload = async () => {
        const dataUrl = String(reader.result || "");
        const b64 = dataUrl.split(",")[1] || "";
        try {
          const res = await runBackend(["upload_wallpaper"], JSON.stringify({ filename: file.name, data_b64: b64 }));
          WP_THUMBS.set(res.filename, dataUrl);
          WP_DIMS.delete(res.filename);
          if (STATE && Array.isArray(res.wallpapers)) STATE.wallpapers = res.wallpapers;
          resolve(res);
        } catch (err) { reject(err); }
      };
      reader.readAsDataURL(file);
    });
  }

  function makeWallpaperPicker(labelKey, toggleKey, pathKey, fitKey) {
    const triSel = makeTriSelect(toggleKey);
    const fitSel = makeChoiceSelect(fitKey, WALLPAPER_FIT_CHOICES);
    const wpSel = el("select", { class: "wp-select" });
    const customInp = el("input", { type: "text", class: "wp-custom", placeholder: "corp-wallpaper.jpg" });
    const fileInp = el("input", { type: "file", accept: ".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp", hidden: "true" });
    const uploadBtn = el("label", { class: "btn sm", title: t("wp_upload_hint") }, [t("wp_upload"), fileInp]);
    const box = el("div", { class: "wp-preview-box", title: t("wp_upload_hint") });
    const meta = el("div", { class: "wp-preview-meta" });

    const curPath = () => String(CURRENT_RULES[pathKey] || "");
    const curFit = () => String(CURRENT_RULES[fitKey] || "fill");
    const setPath = (v) => {
      const clean = String(v || "").trim();
      if (clean) CURRENT_RULES[pathKey] = clean; else delete CURRENT_RULES[pathKey];
      renderWallpaperPreview(clean, box, meta, curFit());
    };
    fitSel.addEventListener("change", () => renderWallpaperPreview(curPath(), box, meta, curFit()));
    const enableToggle = () => {
      if (triSel.value !== "true") { triSel.value = "true"; triSel.dispatchEvent(new Event("change")); }
    };
    const fillOptions = () => {
      const wps = STATE?.wallpapers || [];
      const cur = curPath();
      const known = !cur || wps.includes(cur);
      wpSel.replaceChildren(
        el("option", { value: "", text: t("wp_choose") }),
        ...wps.map((w) => el("option", { value: w, text: w })),
        el("option", { value: "__custom__", text: t("wp_other") }),
      );
      wpSel.value = known ? cur : "__custom__";
      customInp.value = known ? "" : cur;
      customInp.hidden = known;
    };

    wpSel.addEventListener("change", () => {
      if (wpSel.value === "__custom__") { customInp.hidden = false; customInp.focus(); return; }
      customInp.hidden = true;
      setPath(wpSel.value);
      if (wpSel.value) enableToggle();
    });
    customInp.addEventListener("change", () => setPath(customInp.value));

    const handleFile = async (file) => {
      if (!file) return;
      meta.textContent = t("wp_uploading", { name: file.name });
      try {
        const res = await uploadWallpaperFile(file);
        CURRENT_RULES[pathKey] = res.filename;
        WP_PICKERS.forEach((p) => p.fillOptions());
        setPath(res.filename);
        enableToggle();
        showToast(t("msg_wp_uploaded", { name: res.filename }));
      } catch (err) {
        meta.textContent = curPath();
        showToast(err.message || String(err), true);
      }
    };
    fileInp.addEventListener("change", () => { const f = fileInp.files?.[0]; fileInp.value = ""; handleFile(f); });
    box.addEventListener("click", () => fileInp.click());
    box.addEventListener("dragover", (ev) => { ev.preventDefault(); box.classList.add("is-dragover"); });
    box.addEventListener("dragleave", () => box.classList.remove("is-dragover"));
    box.addEventListener("drop", (ev) => {
      ev.preventDefault();
      box.classList.remove("is-dragover");
      handleFile(ev.dataTransfer?.files?.[0]);
    });

    fillOptions();
    renderWallpaperPreview(curPath(), box, meta, curFit());
    WP_PICKERS.push({ fillOptions });

    return el("div", { class: "wp-card" }, [
      el("div", { class: "field" }, [el("label", { text: t(labelKey) }), triSel]),
      el("div", { class: "field" }, [el("label", { text: t("wp_image") }), wpSel, customInp]),
      el("div", { class: "field" }, [el("label", { text: t("wp_fit_label") }), fitSel]),
      el("div", { class: "wp-preview-wrap" }, [box, el("div", { class: "wp-preview-side" }, [meta, uploadBtn])]),
    ]);
  }

  function renderWallpaperSection(scope) {
    const title = scope === "machine" ? t("sec_wallpapers_machine") : t("sec_wallpapers_user");
    const sec = el("div", { class: "rule-sec" }, [el("h3", { text: title })]);
    WP_PICKERS = [];
    const cards = [];
    if (scope === "machine") {
      sec.appendChild(renderSddmThemeField());
      cards.push(makeWallpaperPicker("fld_wp_sddm", "sddm_login_wallpaper", "sddm_login_wallpaper_path", "sddm_login_wallpaper_fit"));
    } else {
      cards.push(makeWallpaperPicker("fld_wp_desktop", "desktop_wallpaper", "desktop_wallpaper_path", "desktop_wallpaper_fit"));
    }
    cards.push(makeWallpaperPicker("fld_wp_lock", "lockscreen_wallpaper", "lockscreen_wallpaper_path", "lockscreen_wallpaper_fit"));
    sec.append(el("div", { class: "wp-grid" }, cards));
    return sec;
  }

  function renderSharesSection() {
    const sec = el("div", { class: "rule-sec" }, [
      el("h3", { text: t("sec_shares") }),
      el("p", { class: "hint", text: t("hint_shares") }),
    ]);
    const listWrap = el("div");
    const shares = Array.isArray(CURRENT_RULES.shared_resources) ? CURRENT_RULES.shared_resources : [];
    const defaultHost = STATE?.dc_fqdn || "fileserver.example.internal";
    const rerender = () => {
      listWrap.innerHTML = "";
      shares.forEach((sr, idx) => {
        const isNfs = (sr.protocol || "smb") === "nfs";
        const selProto = el("select", {}, [
          el("option", { value: "smb", text: "SMB3 (Kerberos)" }),
          el("option", { value: "nfs", text: "NFSv4" }),
        ]);
        selProto.value = isNfs ? "nfs" : "smb";

        const inpSrc = el("input", {
          type: "text",
          value: sr.source || "",
          placeholder: isNfs ? `${defaultHost}:/exports/data` : `//${defaultHost}/share`,
        });
        inpSrc.addEventListener("input", () => { sr.source = inpSrc.value.trim(); CURRENT_RULES.shared_resources = shares; });

        const inpName = el("input", {
          type: "text",
          class: "share-name-inp",
          value: sr.name || "",
          placeholder: t("share_name_ph"),
        });
        inpName.addEventListener("input", () => { sr.name = inpName.value.trim(); CURRENT_RULES.shared_resources = shares; });

        const selMode = el("select", {}, [
          el("option", { value: "ro", text: t("share_ro") }),
          el("option", { value: "rw", text: t("share_rw") }),
        ]);
        selMode.value = sr.mode || "ro";
        selMode.addEventListener("change", () => { sr.mode = selMode.value; CURRENT_RULES.shared_resources = shares; });

        const selSec = el("select", { class: isNfs ? "" : "is-hidden" }, [
          el("option", { value: "krb5", text: t("nfs_sec_krb5") }),
          el("option", { value: "krb5i", text: t("nfs_sec_krb5i") }),
          el("option", { value: "krb5p", text: t("nfs_sec_krb5p") }),
          el("option", { value: "sys", text: t("nfs_sec_sys") }),
        ]);
        selSec.value = sr.sec || "krb5";
        selSec.addEventListener("change", () => { sr.sec = selSec.value; CURRENT_RULES.shared_resources = shares; });

        selProto.addEventListener("change", () => {
          sr.protocol = selProto.value;
          if (sr.protocol === "nfs") {
            sr.sec = sr.sec || "krb5";
          } else {
            delete sr.sec;
          }
          CURRENT_RULES.shared_resources = shares;
          rerender();
        });

        const btnDel = el("button", {
          class: "btn danger sm", type: "button", text: "✕",
          onclick: () => { shares.splice(idx, 1); CURRENT_RULES.shared_resources = shares; rerender(); },
        });
        listWrap.appendChild(el("div", { class: "share-row" }, [selProto, inpSrc, inpName, selMode, selSec, btnDel]));
      });
    };
    rerender();
    sec.append(listWrap, el("div", { class: "row-actions" }, [
      el("button", {
        class: "btn sm", type: "button", text: t("share_add"),
        onclick: () => {
          shares.push({ protocol: "smb", name: "", source: "", mode: "rw", enabled: true });
          CURRENT_RULES.shared_resources = shares;
          rerender();
        },
      }),
    ]));
    return sec;
  }

  function renderScriptsSection() {
    const sec = el("div", { class: "rule-sec" }, [el("h3", { text: t("sec_scripts") })]);
    sec.appendChild(el("div", { class: "toolbar" }, [
      el("div", { class: "field" }, [el("label", { text: t("fld_scripts_master") }), makeTriSelect("logon_scripts_enabled")]),
    ]));
    const listWrap = el("div");
    const scripts = Array.isArray(CURRENT_RULES.logon_scripts) ? CURRENT_RULES.logon_scripts : [];
    const rerender = () => {
      listWrap.innerHTML = "";
      scripts.forEach((sc, idx) => {
        const inpName = el("input", { type: "text", value: sc.name || "", placeholder: "script-name" });
        inpName.addEventListener("input", () => { sc.name = inpName.value.trim(); CURRENT_RULES.logon_scripts = scripts; });
        const selSt = el("select", {}, [
          el("option", { value: "enabled", text: t("sc_enabled") }),
          el("option", { value: "disabled", text: t("sc_disabled") }),
          el("option", { value: "unset", text: t("sc_unset") }),
        ]);
        selSt.value = sc.state || "enabled";
        selSt.addEventListener("change", () => { sc.state = selSt.value; CURRENT_RULES.logon_scripts = scripts; });
        const taCode = el("textarea", { rows: "3", placeholder: "#!/usr/bin/env bash\n..." });
        taCode.value = sc.code || "";
        taCode.addEventListener("input", () => { sc.code = taCode.value; CURRENT_RULES.logon_scripts = scripts; });
        const btnDel = el("button", {
          class: "btn danger sm", type: "button", text: "✕",
          onclick: () => { scripts.splice(idx, 1); CURRENT_RULES.logon_scripts = scripts; rerender(); },
        });
        listWrap.appendChild(el("div", { class: "script-box" }, [
          el("div", { class: "item-row" }, [inpName, selSt, btnDel]),
          taCode,
        ]));
      });
    };
    rerender();
    sec.append(listWrap, el("button", {
      class: "btn sm", type: "button", text: t("script_add"),
      onclick: () => { scripts.push({ name: "", state: "enabled", code: "" }); CURRENT_RULES.logon_scripts = scripts; rerender(); },
    }));
    return sec;
  }

  function renderSudoGroupsSection() {
    const sec = el("div", { class: "rule-sec" }, [
      el("h3", { text: t("sec_sudo") }),
      el("p", { class: "hint", text: t("hint_sudo") }),
    ]);
    const masterSel = makeTriSelect("sudo_groups_enabled");
    sec.appendChild(el("div", { class: "toolbar" }, [
      el("div", { class: "field" }, [el("label", { text: t("fld_sudo_master") }), masterSel]),
    ]));

    const rawGroups = Array.isArray(CURRENT_RULES.sudo_groups) ? CURRENT_RULES.sudo_groups : [];
    const groups = rawGroups.map((g) => (typeof g === "string"
      ? { group: g, nopasswd: false }
      : { group: String(g?.group || ""), nopasswd: Boolean(g?.nopasswd) }));
    if (Array.isArray(CURRENT_RULES.sudo_groups)) CURRENT_RULES.sudo_groups = groups;

    const enableMasterIfUnset = () => {
      if (CURRENT_RULES.sudo_groups_enabled === undefined) {
        CURRENT_RULES.sudo_groups_enabled = true;
        masterSel.value = "true";
      }
    };

    // AD group choices: always offer Domain Admins first + all custom AD groups from STATE.tree.group
    const adChoices = ["Domain Admins"];
    (STATE?.tree?.group || []).forEach((g) => {
      const lbl = String(g.label || g.id || "").trim();
      if (lbl && !adChoices.some((x) => x.toLowerCase() === lbl.toLowerCase())) {
        adChoices.push(lbl);
      }
    });

    const pickerSel = el("select", {}, [
      el("option", { value: "", text: t("sudo_pick_ad_group") }),
      ...adChoices.map((g) => el("option", { value: g, text: g })),
    ]);

    const listWrap = el("div");
    const rerenderList = () => {
      listWrap.innerHTML = "";
      groups.forEach((item, idx) => {
        const inp = el("input", { type: "text", value: item.group || "", placeholder: "Domain Admins" });
        inp.addEventListener("input", () => {
          item.group = inp.value.trim();
          CURRENT_RULES.sudo_groups = groups;
        });
        const chk = el("input", { type: "checkbox" });
        chk.checked = Boolean(item.nopasswd);
        chk.addEventListener("change", () => {
          item.nopasswd = chk.checked;
          CURRENT_RULES.sudo_groups = groups;
        });
        const lblNp = el("label", { class: "chk-inline", title: t("sudo_nopasswd_hint") }, [
          chk,
          el("span", { text: "NOPASSWD" }),
        ]);
        const btnDel = el("button", {
          class: "btn danger sm", type: "button", text: "✕",
          onclick: () => {
            groups.splice(idx, 1);
            CURRENT_RULES.sudo_groups = groups;
            rerenderList();
          },
        });
        listWrap.appendChild(el("div", { class: "sudo-row" }, [inp, lblNp, btnDel]));
      });
    };

    const addGroup = (name) => {
      const clean = String(name || "").trim();
      if (clean && groups.some((x) => String(x.group || "").toLowerCase() === clean.toLowerCase())) {
        showToast(t("sudo_already_added", { group: clean }));
        return;
      }
      groups.push({ group: clean, nopasswd: false });
      CURRENT_RULES.sudo_groups = groups;
      enableMasterIfUnset();
      rerenderList();
    };

    const btnAddPicked = el("button", {
      class: "btn sm", type: "button", text: t("sudo_add_group"),
      onclick: () => {
        const picked = pickerSel.value;
        addGroup(picked);
        pickerSel.value = "";
      },
    });

    rerenderList();
    sec.append(
      el("div", { class: "toolbar" }, [
        el("div", { class: "field" }, [el("label", { text: t("sudo_ad_group_label") }), pickerSel]),
        btnAddPicked,
      ]),
      listWrap,
    );
    return sec;
  }

  function renderPrintersSection() {
    const sec = el("div", { class: "rule-sec" }, [
      el("h3", { text: t("sec_printers") }),
      el("p", { class: "hint", text: t("hint_printers") }),
    ]);
    const masterSel = makeTriSelect("printers_enabled");
    sec.appendChild(el("div", { class: "toolbar" }, [
      el("div", { class: "field" }, [el("label", { text: t("fld_printers_master") }), masterSel]),
    ]));
    const printers = Array.isArray(CURRENT_RULES.printers) ? CURRENT_RULES.printers : [];
    const enableMasterIfUnset = () => {
      if (CURRENT_RULES.printers_enabled === undefined) {
        CURRENT_RULES.printers_enabled = true;
        masterSel.value = "true";
      }
    };
    const listWrap = el("div");
    const rerender = () => {
      listWrap.innerHTML = "";
      printers.forEach((p, idx) => {
        const inName = el("input", { type: "text", class: "prn-name-inp", value: p.name || "", placeholder: "Lab1_LaserJet" });
        inName.addEventListener("input", () => { p.name = inName.value.trim(); CURRENT_RULES.printers = printers; });
        const inUri = el("input", { type: "text", value: p.uri || "", placeholder: "ipp://printer01.corp.internal/ipp/print" });
        inUri.addEventListener("input", () => { p.uri = inUri.value.trim(); CURRENT_RULES.printers = printers; });
        const inLoc = el("input", { type: "text", class: "prn-loc-inp", value: p.location || "", placeholder: t("prn_location_ph") });
        inLoc.addEventListener("input", () => { p.location = inLoc.value.trim(); CURRENT_RULES.printers = printers; });
        const selState = el("select", {}, [
          el("option", { value: "present", text: t("prn_present") }),
          el("option", { value: "absent", text: t("prn_absent") }),
        ]);
        selState.value = p.state === "absent" ? "absent" : "present";
        selState.addEventListener("change", () => { p.state = selState.value; CURRENT_RULES.printers = printers; });
        const chkDef = el("input", { type: "checkbox" });
        chkDef.checked = Boolean(p.default);
        chkDef.addEventListener("change", () => {
          if (chkDef.checked) printers.forEach((o, i) => { if (i !== idx) o.default = false; });
          p.default = chkDef.checked;
          CURRENT_RULES.printers = printers;
          rerender();
        });
        const lblDef = el("label", { class: "chk-inline" }, [chkDef, el("span", { text: t("prn_default") })]);
        const btnDel = el("button", {
          class: "btn danger sm", type: "button", text: "✕",
          onclick: () => { printers.splice(idx, 1); CURRENT_RULES.printers = printers; rerender(); },
        });
        listWrap.appendChild(el("div", { class: "share-row" }, [inName, inUri, inLoc, selState, lblDef, btnDel]));
      });
    };
    rerender();
    sec.append(listWrap, el("div", { class: "row-actions" }, [
      el("button", {
        class: "btn sm", type: "button", text: t("prn_add"),
        onclick: () => {
          printers.push({ name: "", uri: "", location: "", description: "", default: printers.length === 0, state: "present" });
          CURRENT_RULES.printers = printers;
          enableMasterIfUnset();
          rerender();
        },
      }),
    ]));
    return sec;
  }

  function renderFolderRedirectionSection() {
    const sec = el("div", { class: "rule-sec" }, [
      el("h3", { text: t("sec_folder_redirection") }),
      el("p", { class: "hint", text: t("hint_folder_redirection") }),
    ]);
    const masterSel = makeTriSelect("folder_redirection_enabled");
    const enableIfUnset = () => {
      if (CURRENT_RULES.folder_redirection_enabled === undefined) {
        CURRENT_RULES.folder_redirection_enabled = true;
        masterSel.value = "true";
      }
    };
    const shareList = el("datalist", { id: "fr_share_suggestions" });
    const populateShareSuggestions = () => {
      const seen = new Set();
      shareList.innerHTML = "";
      const addOpt = (rawName) => {
        const clean = String(rawName || "").trim();
        if (!clean || seen.has(clean.toLowerCase())) return;
        seen.add(clean.toLowerCase());
        shareList.appendChild(el("option", { value: clean }));
      };
      (CURRENT_RULES.shared_resources || []).forEach((sr) => {
        if (sr && sr.enabled !== false) addOpt(sr.name || String(sr.source || "").replace(/\/+$/, "").split("/").pop());
      });
      (STATE?.gpos || []).forEach((g) => {
        (g?.rules?.shared_resources || []).forEach((sr) => {
          if (sr && sr.enabled !== false) addOpt(sr.name || String(sr.source || "").replace(/\/+$/, "").split("/").pop());
        });
      });
    };
    populateShareSuggestions();
    const shareInp = el("input", {
      type: "text",
      list: "fr_share_suggestions",
      value: CURRENT_RULES.folder_redirection_share || "",
      placeholder: "Users",
    });
    shareInp.addEventListener("focus", populateShareSuggestions);
    shareInp.addEventListener("input", () => {
      const val = shareInp.value.trim();
      if (val) { CURRENT_RULES.folder_redirection_share = val; enableIfUnset(); }
      else delete CURRENT_RULES.folder_redirection_share;
    });
    const perUserChk = el("input", { type: "checkbox" });
    perUserChk.checked = CURRENT_RULES.folder_redirection_per_user_subdir !== false;
    perUserChk.addEventListener("change", () => {
      CURRENT_RULES.folder_redirection_per_user_subdir = perUserChk.checked;
    });

    const selected = new Set(Array.isArray(CURRENT_RULES.folder_redirection_folders) ? CURRENT_RULES.folder_redirection_folders : []);
    const folderDefs = [
      ["DESKTOP", "fr_dir_desktop"],
      ["DOCUMENTS", "fr_dir_documents"],
      ["DOWNLOAD", "fr_dir_download"],
      ["PICTURES", "fr_dir_pictures"],
      ["MUSIC", "fr_dir_music"],
      ["VIDEOS", "fr_dir_videos"],
    ];
    const folderChecks = folderDefs.map(([code, i18nKey]) => {
      const chk = el("input", { type: "checkbox" });
      chk.checked = selected.has(code);
      chk.addEventListener("change", () => {
        if (chk.checked) { selected.add(code); enableIfUnset(); }
        else selected.delete(code);
        CURRENT_RULES.folder_redirection_folders = Array.from(selected);
      });
      return el("label", { class: "chk-inline" }, [chk, el("span", { text: t(i18nKey) })]);
    });

    sec.append(
      el("div", { class: "toolbar" }, [
        el("div", { class: "field" }, [el("label", { text: t("fld_fr_master") }), masterSel]),
        el("div", { class: "field" }, [el("label", { text: t("fld_fr_share") }), shareInp, shareList]),
      ]),
      el("div", { class: "row-actions", style: "margin-bottom:8px;" }, [
        el("label", { class: "chk-inline" }, [perUserChk, el("span", { text: t("fld_fr_per_user") })]),
      ]),
      el("div", { class: "field" }, [
        el("label", { text: t("fld_fr_folders") }),
        el("div", { class: "row-actions" }, folderChecks),
      ]),
    );
    return sec;
  }

  function renderFolderBackupSection() {
    const sec = el("div", { class: "rule-sec" }, [
      el("h3", { text: t("sec_folder_backup") }),
      el("p", { class: "hint", text: t("hint_folder_backup") }),
    ]);
    const masterSel = makeTriSelect("folder_backup_enabled");
    const enableIfUnset = () => {
      if (CURRENT_RULES.folder_backup_enabled === undefined) {
        CURRENT_RULES.folder_backup_enabled = true;
        masterSel.value = "true";
      }
    };
    const selected = new Set(Array.isArray(CURRENT_RULES.folder_backup_folders) ? CURRENT_RULES.folder_backup_folders : []);
    const folderDefs = [
      ["DESKTOP", "fr_dir_desktop"],
      ["DOCUMENTS", "fr_dir_documents"],
      ["DOWNLOAD", "fr_dir_download"],
      ["PICTURES", "fr_dir_pictures"],
      ["MUSIC", "fr_dir_music"],
      ["VIDEOS", "fr_dir_videos"],
    ];
    const folderChecks = folderDefs.map(([code, i18nKey]) => {
      const chk = el("input", { type: "checkbox" });
      chk.checked = selected.has(code);
      chk.addEventListener("change", () => {
        if (chk.checked) { selected.add(code); enableIfUnset(); }
        else selected.delete(code);
        CURRENT_RULES.folder_backup_folders = Array.from(selected);
      });
      return el("label", { class: "chk-inline" }, [chk, el("span", { text: t(i18nKey) })]);
    });
    sec.append(
      el("div", { class: "toolbar" }, [
        el("div", { class: "field" }, [el("label", { text: t("fld_fb_master") }), masterSel]),
      ]),
      el("div", { class: "field" }, [
        el("label", { text: t("fld_fb_folders") }),
        el("div", { class: "row-actions" }, folderChecks),
      ]),
    );
    return sec;
  }

  function renderEditor() {
    const scope = $("gpo_scope").value;
    const container = $("rules_container");
    container.innerHTML = "";
    if (scope === "machine") {
      container.append(
        makeToggleSection(t("sec_system"), MACHINE_COMMON_TOGGLES, [], "", {
          disable_faillock: {
            when: false,
            fields: [
              makeTextField(t("fld_faillock_deny"), "faillock_deny", "5", "number"),
              makeTextField(t("fld_faillock_unlock"), "faillock_unlock_time", "60", "number"),
            ],
          },
          disable_sleep: [
            makeTextField(t("fld_screen_off"), "screen_off_minutes", "15", "number"),
          ],
          scheduled_shutdown: [
            makeTextField(t("fld_shutdown_time"), "scheduled_shutdown_time", "19:00", "time"),
          ],
        }),
        makeToggleSection(t("sec_kde_machine"), MACHINE_KDE_TOGGLES, [], t("hint_kde_only")),
        renderSudoGroupsSection(),
        renderPrintersSection(),
        renderFlatpakSection(),
        renderWallpaperSection("machine"),
      );
    } else {
      const taBlock = el("textarea", { rows: "2", placeholder: "facebook.com, tiktok.com" });
      taBlock.value = CURRENT_RULES.browser_url_blocklist_list || "";
      taBlock.addEventListener("input", () => { CURRENT_RULES.browser_url_blocklist_list = taBlock.value.trim(); });
      const taAllow = el("textarea", { rows: "2", placeholder: "docs.company.internal" });
      taAllow.value = CURRENT_RULES.browser_url_allowlist_list || "";
      taAllow.addEventListener("input", () => { CURRENT_RULES.browser_url_allowlist_list = taAllow.value.trim(); });
      const taBm = el("textarea", { rows: "2", placeholder: "Intranet | https://intranet.example.internal" });
      taBm.value = CURRENT_RULES.browser_bookmarks_list || "";
      taBm.addEventListener("input", () => { CURRENT_RULES.browser_bookmarks_list = taBm.value; });

      const fldHome = makeTextField(t("fld_homepage_url"), "browser_homepage_url", "https://intranet.example.internal");
      const fldSso = makeTextField(t("fld_kerberos_sso_domains"), "browser_kerberos_sso_domains", "example.internal (blank = joined domain)");
      const fldBlock = el("div", { class: "field" }, [el("label", { text: t("fld_url_blocklist") }), taBlock]);
      const fldAllow = el("div", { class: "field" }, [el("label", { text: t("fld_url_allowlist") }), taAllow]);
      const fldBm = el("div", { class: "field" }, [el("label", { text: t("fld_managed_bookmarks") }), taBm]);

      const makeBrowserGroup = (ruleKey, labelKey, fields) => {
        const grp = el("div", { class: "browser-dep-group" });
        grp.style.cssText = "margin-top:12px;padding-top:10px;border-top:1px solid var(--border,rgba(128,128,128,.25));";
        const sel = makeTriSelect(ruleKey);
        const head = el("div", { class: "tri-row" }, [makeRuleLabel(ruleKey, labelKey), sel]);
        head.style.maxWidth = "460px";
        const row = el("div", { class: "toolbar" }, fields);
        row.style.marginTop = "8px";
        const sync = () => {
          const on = CURRENT_RULES[ruleKey] === true;
          row.classList.toggle("is-hidden", !on);
          row.querySelectorAll("input, textarea, select").forEach((inp) => { inp.disabled = !on; });
        };
        sel.addEventListener("change", sync);
        sync();
        grp.append(head, row);
        return grp;
      };

      const standaloneBrowserToggles = BROWSER_TOGGLES.filter(
        ([k]) => !["browser_homepage", "browser_kerberos_sso", "browser_url_blocklist"].includes(k),
      );
      const browserSec = makeToggleSection(t("sec_browsers"), standaloneBrowserToggles);
      browserSec.append(
        makeBrowserGroup("browser_homepage", "rule_browser_homepage", [fldHome, fldBm]),
        makeBrowserGroup("browser_kerberos_sso", "rule_browser_kerberos_sso", [fldSso]),
        makeBrowserGroup("browser_url_blocklist", "rule_browser_url_blocklist", [fldBlock, fldAllow]),
      );

      container.append(
        makeToggleSection(t("sec_desktop_common"), USER_DESKTOP_COMMON_TOGGLES, [], "", {
          screen_lock_autolock: [
            makeTextField(t("fld_screen_lock_timeout"), "screen_lock_timeout_minutes", "10", "number"),
          ],
        }),
        makeToggleSection(t("sec_kde_kiosk"), USER_KDE_KIOSK_TOGGLES, [], t("hint_kde_only")),
        browserSec,
        renderWallpaperSection("user"),
        renderSharesSection(),
        renderFolderRedirectionSection(),
        renderFolderBackupSection(),
        renderScriptsSection(),
      );
    }
  }

  function isLinkScopeCompatible(scope, targetType) {
    const sc = String(scope || "user").toLowerCase();
    const tt = String(targetType || "").toLowerCase();
    if (sc === "machine") return ["ou", "group", "computer", "host", "machine"].includes(tt);
    return ["ou", "group", "user"].includes(tt);
  }

  function getOuScopeWarning(scope, targetId) {
    const tid = String(targetId || "").toLowerCase();
    const ou = (STATE?.tree?.ou || []).find((o) => o.id === tid);
    if (!ou || typeof ou.computer_count !== "number" || typeof ou.user_count !== "number") return "";
    if (scope === "machine" && ou.computer_count === 0 && ou.user_count > 0) return t("warn_ou_users_only");
    if (scope === "user" && ou.user_count === 0 && ou.computer_count > 0) return t("warn_ou_computers_only");
    return "";
  }

  function selectGpo(gpo) {
    CURRENT_GPO_ID = gpo ? gpo.id : null;
    $("gpo_name").value = gpo ? gpo.name : "";
    $("gpo_scope").value = gpo ? (gpo.scope || "user") : "user";
    CURRENT_RULES = gpo ? JSON.parse(JSON.stringify(gpo.rules || {})) : {};
    renderGpoList();
    renderEditor();
    if (CURRENT_GPO_ID && $("link_gpo")) {
      const hasOpt = Array.from($("link_gpo").options).some((o) => o.value === CURRENT_GPO_ID);
      if (hasOpt) {
        $("link_gpo").value = CURRENT_GPO_ID;
        syncLinkFormForSelectedGpo();
      }
    }
  }

  function renderGpoList() {
    const wrap = $("gpo_list");
    wrap.innerHTML = "";
    const gpos = STATE?.gpos || [];
    const links = STATE?.links || [];
    if ($("btn_seed_starter")) {
      $("btn_seed_starter").classList.toggle("is-hidden", gpos.length > 0);
    }
    if (!gpos.length) {
      wrap.appendChild(el("p", { class: "hint", text: t("gpo_empty_hint") }));
      return;
    }
    gpos.forEach((g) => {
      const scopeLabel = g.scope === "machine" ? t("scope_tag_machine") : t("scope_tag_user");
      const gLinks = links.filter((l) => l.gpo_id === g.id);
      const activeCompat = gLinks.filter((l) => l.enabled !== false && isLinkScopeCompatible(g.scope, l.target_type)).length;
      const incompatCount = gLinks.filter((l) => !isLinkScopeCompatible(g.scope, l.target_type)).length;
      let linkBadge;
      if (activeCompat > 0) {
        const txt = activeCompat === 1 ? t("badge_links_one") : t("badge_links_many", { n: activeCompat });
        linkBadge = el("span", { class: "badge ok", text: txt });
      } else if (incompatCount > 0) {
        linkBadge = el("span", { class: "badge err", text: t("badge_link_incompat_short") });
      } else {
        linkBadge = el("span", { class: "badge warn", text: t("badge_unlinked") });
      }
      const item = el("div", {
        class: `gpo-item${g.id === CURRENT_GPO_ID ? " active" : ""}`,
        onclick: () => selectGpo(g),
      }, [
        el("div", { class: "gpo-item-head" }, [
          el("div", { class: "gpo-item-name", text: g.name }),
          linkBadge,
        ]),
        el("div", { class: "scope-tag", text: `${scopeLabel} · ${g.id}` }),
      ]);
      wrap.appendChild(item);
    });
  }

  function getSelectedLinkGpoScope() {
    const gSel = $("link_gpo");
    const gpo = (STATE?.gpos || []).find((g) => g.id === gSel?.value);
    return gpo ? (gpo.scope || "user") : "user";
  }

  function syncLinkFormForSelectedGpo() {
    const scope = getSelectedLinkGpoScope();
    const selType = $("link_type");
    const prevType = selType.value;
    const allowed = scope === "machine"
      ? [["ou", "link_ou"], ["group", "link_group"], ["computer", "link_computer"]]
      : [["ou", "link_ou"], ["group", "link_group"], ["user", "link_user"]];
    selType.innerHTML = "";
    allowed.forEach(([val, i18nKey]) => selType.appendChild(el("option", { value: val, text: t(i18nKey) })));
    selType.value = allowed.some(([val]) => val === prevType) ? prevType : "ou";
    populateLinkTargets(scope);
  }

  function populateLinkTargets(scopeOverride = null) {
    const scope = scopeOverride || getSelectedLinkGpoScope();
    const ttype = $("link_type").value;
    const sel = $("link_target");
    sel.innerHTML = "";
    const items = (STATE?.tree || {})[ttype] || [];
    items.forEach((it) => {
      let displayText = it.label;
      if (ttype === "ou" && typeof it.computer_count === "number" && typeof it.user_count === "number") {
        const cnt = scope === "machine" ? it.computer_count : it.user_count;
        const unit = scope === "machine" ? t("unit_computers") : t("unit_users");
        displayText = `${it.label} (${cnt} ${unit})`;
      }
      const opt = el("option", { value: it.id, text: displayText });
      opt.dataset.rawLabel = it.label;
      sel.appendChild(opt);
    });
  }

  function renderLinks() {
    const gpos = STATE?.gpos || [];
    const gpoMap = Object.fromEntries(gpos.map((g) => [g.id, g]));
    const selGpo = $("link_gpo");
    const prevGpo = selGpo.value;
    selGpo.innerHTML = "";
    gpos.forEach((g) => {
      const scopeTag = g.scope === "machine" ? t("scope_tag_machine") : t("scope_tag_user");
      selGpo.appendChild(el("option", { value: g.id, text: `${g.name} (${scopeTag})` }));
    });
    if (CURRENT_GPO_ID && gpoMap[CURRENT_GPO_ID]) selGpo.value = CURRENT_GPO_ID;
    else if (prevGpo && gpoMap[prevGpo]) selGpo.value = prevGpo;
    syncLinkFormForSelectedGpo();

    const tbody = $("links_body");
    tbody.innerHTML = "";
    (STATE?.links || []).forEach((lnk) => {
      const enabled = lnk.enabled !== false;
      const gpo = gpoMap[lnk.gpo_id] || null;
      const incompat = !gpo || !isLinkScopeCompatible(gpo.scope, lnk.target_type);
      const ouWarn = (!incompat && gpo && lnk.target_type === "ou") ? getOuScopeWarning(gpo.scope, lnk.target_id) : "";

      const statusNodes = [];
      if (!gpo) {
        statusNodes.push(el("span", { class: "badge err", text: t("badge_missing_gpo") }));
      } else if (incompat) {
        statusNodes.push(el("span", { class: "badge err", text: t("badge_incompat_scope") }));
      } else {
        statusNodes.push(el("span", { class: `badge ${enabled ? "ok" : "err"}`, text: enabled ? t("enabled") : t("disabled") }));
        if (ouWarn) {
          statusNodes.push(" ", el("span", { class: "badge warn", text: ouWarn }));
        }
      }

      const gpoCellText = gpo
        ? `${gpo.name} (${gpo.scope === "machine" ? t("scope_tag_machine") : t("scope_tag_user")})`
        : lnk.gpo_id;

      tbody.appendChild(el("tr", { class: incompat ? "row-incompat" : "" }, [
        el("td", { text: `[${lnk.target_type}] ${lnk.target_label || lnk.target_id}` }),
        el("td", { text: gpoCellText }),
        el("td", {}, statusNodes),
        el("td", {}, [el("div", { class: "row-actions" }, [
          el("button", {
            class: "btn sm", type: "button", text: t("btn_toggle"),
            onclick: async () => { await runBackend(["toggle_link", lnk.id]); await refreshState(); },
          }),
          el("button", {
            class: "btn danger sm", type: "button", text: t("btn_remove"),
            onclick: async () => { await runBackend(["remove_link", lnk.id]); await refreshState(); },
          }),
        ])]),
      ]));
    });
  }

  function populateEffectiveSelectors() {
    const selHost = $("eff_host");
    const selUser = $("eff_user");
    if (!selHost || !selUser) return;
    const prevHost = selHost.value;
    const prevUser = selUser.value;

    const hostsMap = new Map();
    (STATE?.tree?.computer || []).forEach((c) => hostsMap.set(c.id.toLowerCase(), c.label));
    (STATE?.inventory || []).forEach((h) => {
      const name = String(h.host || "").trim();
      if (name && !hostsMap.has(name.toLowerCase())) hostsMap.set(name.toLowerCase(), name);
    });
    const hosts = Array.from(hostsMap.values()).sort((a, b) => a.localeCompare(b));

    selHost.innerHTML = "";
    hosts.forEach((h) => selHost.appendChild(el("option", { value: h, text: h })));
    if (prevHost && hosts.includes(prevHost)) selHost.value = prevHost;

    selUser.innerHTML = "";
    selUser.appendChild(el("option", { value: "", text: t("eff_no_user") }));
    (STATE?.tree?.user || []).forEach((u) => selUser.appendChild(el("option", { value: u.label, text: u.label })));
    if (prevUser && Array.from(selUser.options).some((o) => o.value === prevUser)) selUser.value = prevUser;
  }

  function renderEffectiveResult(res) {
    const out = $("effective_output");
    out.innerHTML = "";
    const comp = res.computer || {};
    const usr = res.user_principal || {};
    const meta = el("div", { class: "eff-meta" }, [
      el("div", {
        text: `${t("eff_host_label")}: ${res.host} · OUs: ${(comp.ancestor_ous || []).join(" → ") || "-"} · Groups: ${(comp.groups || []).join(", ") || "-"}`,
      }),
    ]);
    if (res.user) {
      meta.appendChild(el("div", {
        text: `${t("eff_user_label")}: ${res.user} · OUs: ${(usr.ancestor_ous || []).join(" → ") || "-"} · Groups: ${(usr.groups || []).join(", ") || "-"}`,
      }));
    }
    out.appendChild(meta);

    const policies = res.policies || [];
    const polWrap = el("div", { class: "eff-policies" });
    if (policies.length) {
      policies.forEach((p, idx) => polWrap.appendChild(el("span", { class: "badge ok", text: `${idx + 1}. ${p}` })));
    } else {
      polWrap.appendChild(el("span", { class: "badge warn", text: t("eff_no_policies") }));
    }
    out.appendChild(polWrap);

    const rules = res.rules || {};
    const keys = Object.keys(rules).sort();
    if (!keys.length) {
      out.appendChild(el("p", { class: "hint", text: t("eff_no_rules") }));
      return;
    }
    const tbody = el("tbody");
    keys.forEach((k) => {
      const v = rules[k];
      const formatted = (typeof v === "object" && v !== null) ? JSON.stringify(v) : String(v);
      const label = getRuleHumanLabel(k);
      const ruleCellChildren = label
        ? [el("div", { class: "eff-rule-label", text: label }), el("code", { class: "eff-rule-key", text: k })]
        : [el("code", { class: "eff-rule-key", text: k })];
      tbody.appendChild(el("tr", {}, [el("td", {}, ruleCellChildren), el("td", { text: formatted })]));
    });
    out.appendChild(el("table", { class: "eff-rules-table" }, [
      el("thead", {}, [el("tr", {}, [el("th", { text: t("eff_col_rule") }), el("th", { text: t("eff_col_value") })])]),
      tbody,
    ]));
  }

  function renderFlatpakStatusBadge(fp) {
    if (!fp || typeof fp !== "object" || !Object.keys(fp).length) return null;
    const state = String(fp.state || "").toLowerCase();
    const inst = Array.isArray(fp.installed) ? fp.installed : [];
    const rem = Array.isArray(fp.removed) ? fp.removed : [];
    const fail = Array.isArray(fp.failed) ? fp.failed : [];
    if (state === "running") {
      const cur = fp.current || (fp.pending_install || [])[0] || "";
      const pend = (fp.pending_install || []).length + (fp.pending_remove || []).length;
      return el("span", {
        class: "badge warn",
        text: t("inv_fp_running", { app: cur || "…", n: pend }),
        title: `Flatpak: ${cur} (${pend})`,
      });
    }
    if (fp.ok === false || fail.length > 0 || fp.error) {
      const tip = fp.error || fail.map((f) => `${f.id}: ${f.error || f.op}`).join("; ");
      return el("span", {
        class: "badge err",
        text: t("inv_fp_error", { n: fail.length || 1 }),
        title: tip,
      });
    }
    if (inst.length > 0 || rem.length > 0) {
      const parts = [];
      if (inst.length) parts.push(`+${inst.join(", ")}`);
      if (rem.length) parts.push(`-${rem.join(", ")}`);
      return el("span", {
        class: "badge ok",
        text: t("inv_fp_ok", { n: inst.length + rem.length }),
        title: `Flatpak (${fp.updated_at || ""}): ${parts.join(" · ")}`,
      });
    }
    return null;
  }

  function renderInventory() {
    const tbody = $("inventory_body");
    tbody.innerHTML = "";
    (STATE?.inventory || []).forEach((h) => {
      const extNames = Object.keys(h.extensions || {}).join(", ") || "-";
      const polText = (h.policies && h.policies.length) ? h.policies.join(", ") : (h.policy || "-");
      const hostCell = [el("strong", { text: h.host || "-" })];
      if (h.ad_enabled === false) {
        hostCell.push(" ", el("span", { class: "badge err", text: t("ad_disabled_badge") }));
      }
      const userPolCell = [el("div", { text: `${h.active_user || "-"} · ${polText}` })];
      const fpBadge = renderFlatpakStatusBadge(h.flatpak_status);
      if (fpBadge) {
        userPolCell.push(el("div", { style: "margin-top:4px;" }, [fpBadge]));
      }
      const actions = el("div", { class: "row-actions" }, []);
      if (h.ad_enabled === true) {
        actions.appendChild(el("button", {
          class: "btn danger sm", type: "button", text: t("btn_disable_ad"),
          onclick: async () => {
            if (!window.confirm(t("msg_confirm_disable_ad", { host: h.host }))) return;
            try {
              await runBackend(["disable_computer", h.host]);
              showToast(t("msg_computer_disabled", { host: h.host }));
              await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        }));
      } else if (h.ad_enabled === false) {
        actions.appendChild(el("button", {
          class: "btn sm", type: "button", text: t("btn_enable_ad"),
          onclick: async () => {
            try {
              await runBackend(["enable_computer", h.host]);
              showToast(t("msg_computer_enabled", { host: h.host }));
              await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        }));
      }
      actions.appendChild(el("button", {
        class: "btn sm", type: "button", text: t("btn_remove"),
        onclick: async () => {
          if (!window.confirm(t("msg_confirm_remove_inv", { host: h.host }))) return;
          try {
            await runBackend(["remove_inventory", h.host]);
            showToast(t("msg_inv_removed", { host: h.host }));
            await refreshState();
          } catch (err) { showToast(err.message, true); }
        },
      }));
      tbody.appendChild(el("tr", {}, [
        el("td", {}, hostCell),
        el("td", { text: `${h.ip || "-"} / ${h.mac || "-"}` }),
        el("td", { text: `${h.distro || "-"} (${h.agent_version || "-"})` }),
        el("td", {}, userPolCell),
        el("td", { text: extNames }),
        el("td", {}, [el("span", { class: `badge ${h.ok === false ? "err" : "ok"}`, text: h.updated_at || h.timestamp || "-" })]),
        el("td", {}, [actions]),
      ]));
    });
  }

  function renderAddons() {
    const box = $("addons_container");
    if (!box) return;
    box.innerHTML = "";
    const addons = STATE?.addons || [];
    if (!addons.length) {
      box.appendChild(el("p", { class: "hint", text: t("addons_empty") }));
      return;
    }
    addons.forEach((addon) => {
      const nameKey = `addon_${addon.id.replace(/-/g, "_")}_name`;
      const descKey = `addon_${addon.id.replace(/-/g, "_")}_desc`;
      const title = t(nameKey) !== nameKey ? t(nameKey) : addon.id;
      const desc = t(descKey) !== descKey ? t(descKey) : "";
      const badge = el("span", {
        class: `badge ${addon.enabled ? "ok" : ""}`,
        text: addon.enabled ? t("enabled") : t("disabled"),
      });
      const btn = el("button", {
        type: "button",
        class: `btn sm ${addon.enabled ? "danger" : "primary"}`,
        text: addon.enabled ? t("btn_disable_addon") : t("btn_enable_addon"),
        onclick: async () => {
          btn.disabled = true;
          try {
            await runBackend([addon.enabled ? "disable_addon" : "enable_addon", addon.id]);
            await refreshState();
            showToast(t("msg_addon_updated"));
          } catch (err) {
            showToast(err.message, true);
            btn.disabled = false;
          }
        },
      });
      if (!addon.available && !addon.enabled) btn.disabled = true;
      const head = el("div", { class: "row-between" }, [el("strong", { text: title }), badge]);
      const card = el("div", { class: "ext-card" }, [
        head,
        el("div", { class: "hint", text: desc }),
        el("div", { style: "margin-top:8px;" }, [btn]),
      ]);
      box.appendChild(card);
    });
  }

  function renderExtensions() {
    const box = $("extensions_container");
    box.innerHTML = "";
    const exts = STATE?.extensions || [];
    if (!exts.length) {
      box.appendChild(el("p", { class: "hint", text: t("ext_empty") }));
      return;
    }
    exts.forEach((ext) => {
      const presetCount = Array.isArray(ext.wizard_presets) ? ext.wizard_presets.length : 0;
      const meta = [el("strong", { text: `${ext.name} v${ext.version || ""}` })];
      if (presetCount) {
        meta.push(" ", el("span", { class: "badge", text: `${presetCount} presets` }));
      }
      const card = el("div", { class: "ext-card" }, [
        el("div", {}, meta),
        el("div", { class: "hint", text: ext.description || ext.id }),
      ]);
      if (ext.ui_url) {
        card.appendChild(el("a", { href: ext.ui_url, target: "_blank", rel: "noopener noreferrer", text: ext.ui_url }));
      }
      box.appendChild(card);
    });
  }

  function renderAll() {
    const current = (STATE?.gpos || []).find((g) => g.id === CURRENT_GPO_ID) || (STATE?.gpos || [])[0] || null;
    if (current && current.id !== CURRENT_GPO_ID) {
      CURRENT_GPO_ID = current.id;
      $("gpo_name").value = current.name;
      $("gpo_scope").value = current.scope || "user";
      CURRENT_RULES = JSON.parse(JSON.stringify(current.rules || {}));
    }
    renderGpoList();
    renderEditor();
    renderLinks();
    populateEffectiveSelectors();
    renderInventory();
    renderAddons();
    renderExtensions();
  }

  async function refreshState() {
    try {
      STATE = await runBackend(["state"]);
      $("admin_banner").classList.add("is-hidden");
      $("main_grid").classList.remove("is-hidden");
      renderAll();
    } catch (err) {
      $("admin_banner").classList.remove("is-hidden");
      $("main_grid").classList.add("is-hidden");
      showToast(err.message, true);
    }
  }

  document.addEventListener("DOMContentLoaded", async () => {
    $("lang_select").addEventListener("change", (ev) => loadLang(ev.target.value));
    $("btn_refresh").addEventListener("click", refreshState);
    $("btn_retry_admin").addEventListener("click", refreshState);
    $("gpo_scope").addEventListener("change", renderEditor);
    $("link_gpo").addEventListener("change", syncLinkFormForSelectedGpo);
    $("link_type").addEventListener("change", () => populateLinkTargets());
    $("btn_toggle_effective").addEventListener("click", () => {
      $("effective_panel").classList.toggle("is-hidden");
    });
    $("btn_run_effective").addEventListener("click", async () => {
      const host = $("eff_host").value;
      const user = $("eff_user").value;
      if (!host) { showToast(t("eff_select_host"), true); return; }
      try {
        const res = await runBackend(["evaluate", JSON.stringify({ host, user })]);
        renderEffectiveResult(res);
      } catch (err) { showToast(err.message, true); }
    });
    $("btn_new_gpo").addEventListener("click", () => selectGpo(null));
    $("btn_seed_starter").addEventListener("click", async () => {
      if (!window.confirm(t("msg_confirm_seed_starter"))) return;
      try {
        await runBackend(["seed_starter"]);
        showToast(t("msg_starter_loaded"));
        await refreshState();
      } catch (err) { showToast(err.message, true); }
    });
    $("btn_save_gpo").addEventListener("click", async () => {
      const name = $("gpo_name").value.trim();
      if (!name) { showToast(t("msg_name_required"), true); return; }
      try {
        const res = await runBackend(["save_gpo", JSON.stringify({
          id: CURRENT_GPO_ID || undefined,
          name,
          scope: $("gpo_scope").value,
          rules: CURRENT_RULES,
        })]);
        CURRENT_GPO_ID = res.id;
        showToast(t("msg_gpo_saved", { name }));
        await refreshState();
      } catch (err) { showToast(err.message, true); }
    });
    $("btn_del_gpo").addEventListener("click", async () => {
      if (!CURRENT_GPO_ID || !window.confirm(t("msg_confirm_delete", { id: CURRENT_GPO_ID }))) return;
      try {
        await runBackend(["delete_gpo", CURRENT_GPO_ID]);
        CURRENT_GPO_ID = null;
        showToast(t("msg_gpo_deleted"));
        await refreshState();
      } catch (err) { showToast(err.message, true); }
    });
    $("btn_add_link").addEventListener("click", async () => {
      const tSel = $("link_target");
      const gSel = $("link_gpo");
      if (!tSel.value || !gSel.value) return;
      const opt = tSel.options[tSel.selectedIndex];
      try {
        await runBackend(["add_link", JSON.stringify({
          target_type: $("link_type").value,
          target_id: tSel.value,
          target_label: opt?.dataset?.rawLabel || opt?.text || tSel.value,
          gpo_id: gSel.value,
        })]);
        showToast(t("msg_gpo_linked"));
        await refreshState();
      } catch (err) { showToast(err.message, true); }
    });

    await loadLang(LANG_PREF);
    if (typeof cockpit !== "undefined" && cockpit.permission) {
      const perm = cockpit.permission({ admin: true });
      perm.addEventListener("changed", () => {
        if (perm.allowed) refreshState();
      });
    }
    await refreshState();
  });
})();
