/* SPDX-License-Identifier: GPL-3.0-or-later */
(() => {
  "use strict";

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

  function t(key) {
    return I18N[key] || key;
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

  const MACHINE_TOGGLES = [
    ["disable_tty", "Disable virtual TTY consoles (NAutoVTs=0)"],
    ["disable_baloo", "Disable Baloo file indexing"],
    ["kwin_low_effects", "Low-overhead KWin compositing"],
    ["disable_faillock", "Disable PAM login lockout (faillock deny=0)"],
    ["disable_sleep", "Prevent automatic sleep/hibernate"],
    ["disable_bluetooth", "Disable Bluetooth radio & service"],
    ["scheduled_shutdown", "Enable daily scheduled poweroff"],
  ];

  const USER_KIOSK_TOGGLES = [
    ["kiosk_unlocked_desktop", "Lock desktop widgets/panels"],
    ["kiosk_configure_locked", "Block widget config when locked"],
    ["kiosk_config_desktop", "Block desktop settings"],
    ["kiosk_menuedit", "Disable application menu editor"],
    ["kiosk_movable_toolbars", "Lock toolbar movement"],
    ["kiosk_editable_toolbars", "Lock toolbar editing"],
    ["kiosk_run_command", "Disable KRunner (Alt+F2)"],
    ["kiosk_shell_access", "Disable KDE shell access"],
    ["block_terminal_apps", "Block terminal apps (Konsole, etc.)"],
    ["kiosk_lock_screen", "Disable manual screen lock"],
    ["screen_lock_autolock", "Configure automatic screen lock"],
    ["kiosk_user_switching", "Disable user switching"],
    ["kiosk_start_new_session", "Disable start new session"],
    ["disable_discover", "Hide & guard Plasma Discover"],
    ["block_systemsettings", "Hide & guard System Settings"],
    ["kcm_networkmanagement", "Block Network KCM"],
    ["kcm_kscreen", "Block Display (KScreen) KCM"],
    ["kcm_powerdevil", "Block PowerDevil KCM"],
    ["kcm_users", "Block Users KCM"],
    ["kcm_autostart", "Block Autostart KCM"],
    ["block_usb_storage", "Block USB storage mounts (Polkit)"],
    ["clean_downloads_on_login", "Clean Downloads & Trash on login"],
  ];

  const BROWSER_TOGGLES = [
    ["block_incognito", "Disable incognito / private browsing"],
    ["block_devtools", "Disable browser DevTools"],
    ["block_add_person", "Disable adding browser profiles"],
    ["safe_search", "Enforce Google SafeSearch & YouTube Restricted"],
    ["disable_doh", "Disable DNS-over-HTTPS (use AD DNS)"],
    ["block_extensions", "Block browser extension installs"],
    ["browser_url_blocklist", "Enable URL blocklist / allowlist"],
    ["browser_homepage", "Force homepage & managed bookmarks"],
  ];

  function makeTriSelect(ruleKey) {
    const sel = el("select", {}, [
      el("option", { value: "unset", text: "Unset" }),
      el("option", { value: "true", text: "Enabled" }),
      el("option", { value: "false", text: "Disabled" }),
    ]);
    const val = CURRENT_RULES[ruleKey];
    sel.value = val === true ? "true" : (val === false ? "false" : "unset");
    sel.addEventListener("change", () => {
      if (sel.value === "unset") delete CURRENT_RULES[ruleKey];
      else CURRENT_RULES[ruleKey] = sel.value === "true";
    });
    return sel;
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

  function makeToggleSection(title, items, extras = []) {
    const grid = el("div", { class: "rule-grid" });
    items.forEach(([key, label]) => {
      grid.appendChild(el("div", { class: "tri-row" }, [el("span", { text: label }), makeTriSelect(key)]));
    });
    const sec = el("div", { class: "rule-sec" }, [el("h3", { text: title }), grid]);
    if (extras.length) {
      const tb = el("div", { class: "toolbar" }, extras);
      tb.style.marginTop = "10px";
      sec.appendChild(tb);
    }
    return sec;
  }

  function renderFlatpakSection() {
    const sec = el("div", { class: "rule-sec" }, [el("h3", { text: t("sec_flatpak") })]);
    const head = el("div", { class: "toolbar" }, [
      el("div", { class: "field" }, [el("label", { text: "Flatpak GPO Master Switch" }), makeTriSelect("flatpak_enabled")]),
      makeTextField("Remote Name", "flatpak_remote_name", "flathub"),
      makeTextField("Remote URL (optional local mirror)", "flatpak_remote_url", "https://dl.flathub.org/repo/flathub.flatpakrepo"),
    ]);
    sec.appendChild(head);

    const listWrap = el("div");
    const apps = Array.isArray(CURRENT_RULES.flatpak_apps) ? CURRENT_RULES.flatpak_apps : [];
    const rerenderList = () => {
      listWrap.innerHTML = "";
      apps.forEach((item, idx) => {
        const inpId = el("input", { type: "text", value: item.id || "", placeholder: "org.libreoffice.LibreOffice" });
        inpId.addEventListener("input", () => { item.id = inpId.value.trim(); CURRENT_RULES.flatpak_apps = apps; });
        const selSt = el("select", {}, [
          el("option", { value: "install", text: "install" }),
          el("option", { value: "absent", text: "absent" }),
          el("option", { value: "unset", text: "unset" }),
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
    rerenderList();
    sec.appendChild(listWrap);
    sec.appendChild(el("button", {
      class: "btn sm", type: "button", text: t("flatpak_add"),
      onclick: () => {
        apps.push({ id: "", state: "install" });
        CURRENT_RULES.flatpak_apps = apps;
        rerenderList();
      },
    }));
    return sec;
  }

  function renderWallpaperSection(scope) {
    const sec = el("div", { class: "rule-sec" }, [el("h3", { text: t("sec_wallpapers") })]);
    const fields = [];
    if (scope === "machine") {
      fields.push(el("div", { class: "field" }, [el("label", { text: "SDDM Login Wallpaper" }), makeTriSelect("sddm_login_wallpaper")]));
      const inp = makeTextField("SDDM Wallpaper File", "sddm_login_wallpaper_path", "corp-login.jpg");
      inp.querySelector("input").setAttribute("list", "wallpaper_datalist");
      fields.push(inp);
    } else {
      fields.push(el("div", { class: "field" }, [el("label", { text: "Desktop Wallpaper" }), makeTriSelect("desktop_wallpaper")]));
      const inp = makeTextField("Desktop Wallpaper File", "desktop_wallpaper_path", "corp-desktop.jpg");
      inp.querySelector("input").setAttribute("list", "wallpaper_datalist");
      fields.push(inp);
    }
    fields.push(el("div", { class: "field" }, [el("label", { text: "Lockscreen Wallpaper" }), makeTriSelect("lockscreen_wallpaper")]));
    const lockInp = makeTextField("Lockscreen Wallpaper File", "lockscreen_wallpaper_path", "corp-lock.jpg");
    lockInp.querySelector("input").setAttribute("list", "wallpaper_datalist");
    fields.push(lockInp);

    const fileInput = el("input", { type: "file", accept: ".jpg,.jpeg,.png,.webp", hidden: "true" });
    fileInput.addEventListener("change", () => {
      const f = fileInput.files?.[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = async () => {
        const b64 = String(reader.result || "").split(",")[1] || "";
        try {
          const res = await runBackend(["upload_wallpaper"], JSON.stringify({ filename: f.name, data_b64: b64 }));
          showToast(`Uploaded: ${res.filename}`);
          await refreshState();
        } catch (err) { showToast(err.message, true); }
      };
      reader.readAsDataURL(f);
    });
    const uploadLabel = el("label", { class: "btn sm" }, [t("wp_upload"), fileInput]);

    sec.append(el("div", { class: "toolbar" }, fields), uploadLabel);
    return sec;
  }

  function renderSharesSection() {
    const sec = el("div", { class: "rule-sec" }, [el("h3", { text: t("sec_shares") })]);
    const listWrap = el("div");
    const shares = Array.isArray(CURRENT_RULES.shared_resources) ? CURRENT_RULES.shared_resources : [];
    const rerender = () => {
      listWrap.innerHTML = "";
      shares.forEach((sr, idx) => {
        const selProto = el("select", {}, [el("option", { value: "smb", text: "SMB" }), el("option", { value: "nfs", text: "NFS" })]);
        selProto.value = sr.protocol || "smb";
        selProto.addEventListener("change", () => { sr.protocol = selProto.value; CURRENT_RULES.shared_resources = shares; });
        const inpSrc = el("input", { type: "text", value: sr.source || "", placeholder: `//${STATE?.dc_fqdn || "dc01"}/shared` });
        inpSrc.addEventListener("input", () => { sr.source = inpSrc.value.trim(); CURRENT_RULES.shared_resources = shares; });
        const selMode = el("select", {}, [el("option", { value: "ro", text: "ro" }), el("option", { value: "rw", text: "rw" })]);
        selMode.value = sr.mode || "ro";
        selMode.addEventListener("change", () => { sr.mode = selMode.value; CURRENT_RULES.shared_resources = shares; });
        const btnDel = el("button", {
          class: "btn danger sm", type: "button", text: "✕",
          onclick: () => { shares.splice(idx, 1); CURRENT_RULES.shared_resources = shares; rerender(); },
        });
        listWrap.appendChild(el("div", { class: "item-row" }, [inpSrc, selProto, selMode, btnDel]));
      });
    };
    rerender();
    const discovered = (STATE?.shares || []).map((s) => el("button", {
      class: "btn sm", type: "button", text: `+ ${s.name} (${s.protocol.toUpperCase()})`,
      onclick: () => {
        shares.push({ protocol: s.protocol, name: s.name, source: s.source, mode: "ro", enabled: true });
        CURRENT_RULES.shared_resources = shares;
        rerender();
      },
    }));
    sec.append(listWrap, el("div", { class: "row-actions" }, [
      el("button", {
        class: "btn sm", type: "button", text: t("share_add"),
        onclick: () => { shares.push({ protocol: "smb", name: "", source: "", mode: "ro", enabled: true }); CURRENT_RULES.shared_resources = shares; rerender(); },
      }),
      ...discovered,
    ]));
    return sec;
  }

  function renderScriptsSection() {
    const sec = el("div", { class: "rule-sec" }, [el("h3", { text: t("sec_scripts") })]);
    sec.appendChild(el("div", { class: "toolbar" }, [
      el("div", { class: "field" }, [el("label", { text: "Logon Scripts Master Switch" }), makeTriSelect("logon_scripts_enabled")]),
    ]));
    const listWrap = el("div");
    const scripts = Array.isArray(CURRENT_RULES.logon_scripts) ? CURRENT_RULES.logon_scripts : [];
    const rerender = () => {
      listWrap.innerHTML = "";
      scripts.forEach((sc, idx) => {
        const inpName = el("input", { type: "text", value: sc.name || "", placeholder: "script-name" });
        inpName.addEventListener("input", () => { sc.name = inpName.value.trim(); CURRENT_RULES.logon_scripts = scripts; });
        const selSt = el("select", {}, [
          el("option", { value: "enabled", text: "enabled" }),
          el("option", { value: "disabled", text: "disabled" }),
          el("option", { value: "unset", text: "unset" }),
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

  function renderEditor() {
    const scope = $("gpo_scope").value;
    const container = $("rules_container");
    container.innerHTML = "";
    if (scope === "machine") {
      container.append(
        makeToggleSection(t("sec_system"), MACHINE_TOGGLES, [
          makeTextField("Faillock Max Failures", "faillock_deny", "5", "number"),
          makeTextField("Faillock Unlock (sec)", "faillock_unlock_time", "60", "number"),
          makeTextField("Screen Off Timeout (min, 0=never)", "screen_off_minutes", "15", "number"),
          makeTextField("Daily Poweroff Time (HH:MM)", "scheduled_shutdown_time", "19:00", "time"),
        ]),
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

      container.append(
        makeToggleSection(t("sec_kiosk"), USER_KIOSK_TOGGLES, [
          makeTextField("Screen Auto-Lock Timeout (min)", "screen_lock_timeout_minutes", "10", "number"),
        ]),
        makeToggleSection(t("sec_browsers"), BROWSER_TOGGLES, [
          makeTextField("Homepage URL", "browser_homepage_url", "https://intranet.example.internal"),
          el("div", { class: "field" }, [el("label", { text: "URL Blocklist" }), taBlock]),
          el("div", { class: "field" }, [el("label", { text: "URL Allowlist (Exceptions)" }), taAllow]),
          el("div", { class: "field" }, [el("label", { text: "Managed Bookmarks (Name | URL)" }), taBm]),
        ]),
        renderWallpaperSection("user"),
        renderSharesSection(),
        renderScriptsSection(),
      );
    }
  }

  function selectGpo(gpo) {
    CURRENT_GPO_ID = gpo ? gpo.id : null;
    $("gpo_name").value = gpo ? gpo.name : "";
    $("gpo_scope").value = gpo ? (gpo.scope || "user") : "user";
    CURRENT_RULES = gpo ? JSON.parse(JSON.stringify(gpo.rules || {})) : {};
    renderGpoList();
    renderEditor();
  }

  function renderGpoList() {
    const wrap = $("gpo_list");
    wrap.innerHTML = "";
    const gpos = STATE?.gpos || [];
    if (!gpos.length) {
      wrap.appendChild(el("p", { class: "hint", text: t("gpo_empty_hint") }));
      return;
    }
    gpos.forEach((g) => {
      const item = el("div", {
        class: `gpo-item${g.id === CURRENT_GPO_ID ? " active" : ""}`,
        onclick: () => selectGpo(g),
      }, [
        el("div", { text: g.name }),
        el("div", { class: "scope-tag", text: `${g.scope} · ${g.id}` }),
      ]);
      wrap.appendChild(item);
    });
  }

  function populateLinkTargets() {
    const ttype = $("link_type").value;
    const sel = $("link_target");
    sel.innerHTML = "";
    const items = (STATE?.tree || {})[ttype] || [];
    items.forEach((it) => sel.appendChild(el("option", { value: it.id, text: it.label })));
  }

  function renderLinks() {
    const gpoMap = Object.fromEntries((STATE?.gpos || []).map((g) => [g.id, g.name]));
    const selGpo = $("link_gpo");
    selGpo.innerHTML = "";
    (STATE?.gpos || []).forEach((g) => selGpo.appendChild(el("option", { value: g.id, text: `${g.name} (${g.scope})` })));

    const tbody = $("links_body");
    tbody.innerHTML = "";
    (STATE?.links || []).forEach((lnk) => {
      const enabled = lnk.enabled !== false;
      tbody.appendChild(el("tr", {}, [
        el("td", { text: `[${lnk.target_type}] ${lnk.target_label || lnk.target_id}` }),
        el("td", { text: gpoMap[lnk.gpo_id] || lnk.gpo_id }),
        el("td", {}, [el("span", { class: `badge ${enabled ? "ok" : "err"}`, text: enabled ? t("enabled") : t("disabled") })]),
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

  function renderInventory() {
    const tbody = $("inventory_body");
    tbody.innerHTML = "";
    (STATE?.inventory || []).forEach((h) => {
      const extNames = Object.keys(h.extensions || {}).join(", ") || "-";
      const polText = (h.policies && h.policies.length) ? h.policies.join(", ") : (h.policy || "-");
      tbody.appendChild(el("tr", {}, [
        el("td", {}, [el("strong", { text: h.host || "-" })]),
        el("td", { text: `${h.ip || "-"} / ${h.mac || "-"}` }),
        el("td", { text: `${h.distro || "-"} (${h.agent_version || "-"})` }),
        el("td", { text: `${h.active_user || "-"} · ${polText}` }),
        el("td", { text: extNames }),
        el("td", {}, [el("span", { class: `badge ${h.ok === false ? "err" : "ok"}`, text: h.updated_at || h.timestamp || "-" })]),
      ]));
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
      const card = el("div", { class: "ext-card" }, [
        el("strong", { text: `${ext.name} v${ext.version || ""}` }),
        el("div", { class: "hint", text: ext.description || ext.id }),
      ]);
      if (ext.ui_url) {
        card.appendChild(el("a", { href: ext.ui_url, target: "_blank", rel: "noopener noreferrer", text: ext.ui_url }));
      }
      box.appendChild(card);
    });
  }

  function renderAll() {
    const dl = $("wallpaper_datalist");
    dl.innerHTML = "";
    (STATE?.wallpapers || []).forEach((w) => dl.appendChild(el("option", { value: w })));

    const current = (STATE?.gpos || []).find((g) => g.id === CURRENT_GPO_ID) || (STATE?.gpos || [])[0] || null;
    if (current && current.id !== CURRENT_GPO_ID) {
      CURRENT_GPO_ID = current.id;
      $("gpo_name").value = current.name;
      $("gpo_scope").value = current.scope || "user";
      CURRENT_RULES = JSON.parse(JSON.stringify(current.rules || {}));
    }
    renderGpoList();
    renderEditor();
    populateLinkTargets();
    renderLinks();
    renderInventory();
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
    $("link_type").addEventListener("change", populateLinkTargets);
    $("btn_new_gpo").addEventListener("click", () => selectGpo(null));
    $("btn_seed_starter").addEventListener("click", async () => {
      try {
        await runBackend(["seed_starter"]);
        showToast("Starter GPOs loaded.");
        await refreshState();
      } catch (err) { showToast(err.message, true); }
    });
    $("btn_save_gpo").addEventListener("click", async () => {
      const name = $("gpo_name").value.trim();
      if (!name) { showToast("GPO name required", true); return; }
      try {
        const res = await runBackend(["save_gpo", JSON.stringify({
          id: CURRENT_GPO_ID || undefined,
          name,
          scope: $("gpo_scope").value,
          rules: CURRENT_RULES,
        })]);
        CURRENT_GPO_ID = res.id;
        showToast(`Saved GPO '${name}'`);
        await refreshState();
      } catch (err) { showToast(err.message, true); }
    });
    $("btn_del_gpo").addEventListener("click", async () => {
      if (!CURRENT_GPO_ID || !window.confirm(`Delete GPO '${CURRENT_GPO_ID}'?`)) return;
      try {
        await runBackend(["delete_gpo", CURRENT_GPO_ID]);
        CURRENT_GPO_ID = null;
        showToast("GPO deleted.");
        await refreshState();
      } catch (err) { showToast(err.message, true); }
    });
    $("btn_add_link").addEventListener("click", async () => {
      const tSel = $("link_target");
      const gSel = $("link_gpo");
      if (!tSel.value || !gSel.value) return;
      try {
        await runBackend(["add_link", JSON.stringify({
          target_type: $("link_type").value,
          target_id: tSel.value,
          target_label: tSel.options[tSel.selectedIndex]?.text || tSel.value,
          gpo_id: gSel.value,
        })]);
        showToast("GPO linked.");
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
