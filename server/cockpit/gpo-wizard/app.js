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

  const BACKEND = "/usr/share/cockpit/gpo-wizard/backend.py";
  const SUPPORTED_LANGS = ["en", "es"];
  let STATE = null;
  let I18N = {};
  let LANG_PREF = localStorage.getItem("linux_ad_gpo_lang") || "auto";
  let LANG = "en";

  const WIZ = {
    step: 1,
    scope: "user",
    presetId: "",
    linkNow: true,
    targetType: "ou",
    targetId: "",
    targetLabel: "",
    rules: {},
    name: "",
    conflicts: [],
    created: null,
  };

  // Plain-language statements for non-specialist admins.
  // kind: "restriction" -> Allow sets key(s)=false, Block sets key(s)=true, Unset removes key(s).
  // kind: "feature"     -> Yes sets key=true, No sets key=false, Unset removes key.
  const USER_STATEMENTS = [
    { id: "desktop_lock", keys: ["kiosk_unlocked_desktop", "kiosk_configure_locked", "kiosk_config_desktop"], kind: "restriction", label: "st_desktop_lock", help: "st_desktop_lock_h" },
    { id: "menuedit", keys: ["kiosk_menuedit"], kind: "restriction", label: "st_menuedit", help: "st_menuedit_h" },
    { id: "discover", keys: ["disable_discover"], kind: "restriction", label: "st_discover", help: "st_discover_h" },
    { id: "syssettings", keys: ["block_systemsettings"], kind: "restriction", label: "st_syssettings", help: "st_syssettings_h" },
    { id: "terminal", keys: ["block_terminal_apps"], kind: "restriction", label: "st_terminal", help: "st_terminal_h" },
    { id: "krunner", keys: ["kiosk_run_command"], kind: "restriction", label: "st_krunner", help: "st_krunner_h" },
    { id: "usb", keys: ["block_usb_storage"], kind: "restriction", label: "st_usb", help: "st_usb_h" },
    { id: "incognito", keys: ["block_incognito"], kind: "restriction", label: "st_incognito", help: "st_incognito_h" },
    { id: "extensions", keys: ["block_extensions"], kind: "restriction", label: "st_extensions", help: "st_extensions_h" },
    { id: "devtools", keys: ["block_devtools"], kind: "restriction", label: "st_devtools", help: "st_devtools_h" },
    { id: "safesearch", keys: ["safe_search"], kind: "feature", label: "st_safesearch", help: "st_safesearch_h" },
    { id: "clean_dl", keys: ["clean_downloads_on_login"], kind: "feature", label: "st_clean_dl", help: "st_clean_dl_h" },
    { id: "autolock", keys: ["screen_lock_autolock"], kind: "feature", label: "st_autolock", help: "st_autolock_h", extra: { key: "screen_lock_timeout_minutes", type: "number", def: 10, label: "lbl_minutes" } },
  ];

  const USER_ADVANCED = [
    { id: "doh", keys: ["disable_doh"], kind: "feature", label: "st_doh", help: "st_doh_h" },
    { id: "add_person", keys: ["block_add_person"], kind: "restriction", label: "st_add_person", help: "st_add_person_h" },
    { id: "kcm_net", keys: ["kcm_networkmanagement"], kind: "restriction", label: "st_kcm_net", help: "st_kcm_net_h" },
    { id: "kcm_screen", keys: ["kcm_kscreen"], kind: "restriction", label: "st_kcm_screen", help: "st_kcm_screen_h" },
    { id: "switch_user", keys: ["kiosk_user_switching", "kiosk_start_new_session"], kind: "restriction", label: "st_switch_user", help: "st_switch_user_h" },
  ];

  const MACHINE_STATEMENTS = [
    { id: "no_sleep", keys: ["disable_sleep"], kind: "feature", label: "st_no_sleep", help: "st_no_sleep_h", extra: { key: "screen_off_minutes", type: "number", def: 15, label: "lbl_screen_off_min" } },
    { id: "no_baloo", keys: ["disable_baloo"], kind: "feature", label: "st_no_baloo", help: "st_no_baloo_h" },
    { id: "low_kwin", keys: ["kwin_low_effects"], kind: "feature", label: "st_low_kwin", help: "st_low_kwin_h" },
    { id: "no_bt", keys: ["disable_bluetooth"], kind: "feature", label: "st_no_bt", help: "st_no_bt_h" },
    { id: "shutdown", keys: ["scheduled_shutdown"], kind: "feature", label: "st_shutdown", help: "st_shutdown_h", extra: { key: "scheduled_shutdown_time", type: "time", def: "19:00", label: "lbl_time" } },
  ];

  const MACHINE_ADVANCED = [
    { id: "no_tty", keys: ["disable_tty"], kind: "feature", label: "st_no_tty", help: "st_no_tty_h" },
    { id: "no_faillock", keys: ["disable_faillock"], kind: "feature", label: "st_no_faillock", help: "st_no_faillock_h" },
  ];

  const $ = (id) => document.getElementById(id);

  function detectCockpitLang() {
    const raw = (typeof cockpit !== "undefined" && cockpit.language) || navigator.language || "en";
    const short = String(raw).toLowerCase().split(/[-_]/)[0];
    return SUPPORTED_LANGS.includes(short) ? short : "en";
  }

  function t(key, vars = {}) {
    let s = I18N[key] || key;
    for (const [k, v] of Object.entries(vars)) s = s.replace(`{${k}}`, String(v));
    return s;
  }

  function pickLoc(obj) {
    if (!obj) return "";
    if (typeof obj === "string") return obj;
    return obj[LANG] || obj.en || obj.es || "";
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
    showToast._tmr = setTimeout(() => { box.className = "toast"; }, 3600);
  }

  function runBackend(args) {
    return new Promise((resolve, reject) => {
      const proc = cockpit.spawn(["python3", BACKEND, ...args], { superuser: "require", err: "message" });
      proc.done((stdout) => {
        try {
          const data = JSON.parse(stdout || "{}");
          if (data.ok === false) reject(new Error(data.error || "Operation failed"));
          else resolve(data);
        } catch (err) { reject(new Error(`Invalid JSON: ${err.message}`)); }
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
    } catch (_) { I18N = {}; }
    document.querySelectorAll("[data-i18n]").forEach((node) => { node.textContent = t(node.dataset.i18n); });
    if ($("lang_select")) $("lang_select").value = LANG_PREF;
    if (STATE) renderWizard();
  }

  function getStatementState(st) {
    const first = WIZ.rules[st.keys[0]];
    if (first === true) return "true";
    if (first === false) return "false";
    return "unset";
  }

  function setStatementState(st, val) {
    st.keys.forEach((k) => {
      if (val === "unset") delete WIZ.rules[k];
      else WIZ.rules[k] = (val === "true");
    });
    if (st.extra) {
      if (val === "true" && WIZ.rules[st.extra.key] === undefined) {
        WIZ.rules[st.extra.key] = st.extra.def;
      } else if (val !== "true") {
        delete WIZ.rules[st.extra.key];
      }
    }
  }

  function applyPreset(preset) {
    WIZ.presetId = preset.id;
    WIZ.scope = preset.scope;
    WIZ.rules = JSON.parse(JSON.stringify(preset.rules || {}));
    WIZ.name = pickLoc(preset.suggested_name) || pickLoc(preset.label);
    if (preset.suggested_ou) {
      const match = (STATE?.tree?.ou || []).find((o) => o.id === preset.suggested_ou.toLowerCase());
      if (match) {
        WIZ.targetType = "ou";
        WIZ.targetId = match.id;
        WIZ.targetLabel = match.label;
      }
    }
    WIZ.step = 2;
    renderWizard();
  }

  function renderStepper() {
    const labels = [t("step1_short"), t("step2_short"), t("step3_short"), t("step4_short"), t("step5_short")];
    const ol = $("stepper");
    ol.innerHTML = "";
    labels.forEach((lbl, idx) => {
      const n = idx + 1;
      const cls = n === WIZ.step ? "step-pill active" : (n < WIZ.step ? "step-pill done" : "step-pill");
      const li = el("li", {
        class: cls,
        onclick: () => { if (n < WIZ.step && !WIZ.created) { WIZ.step = n; renderWizard(); } },
      }, [el("span", { class: "step-num", text: n < WIZ.step ? "✓" : String(n) }), el("span", { text: lbl })]);
      ol.appendChild(li);
    });
  }

  function renderStep1(card) {
    card.append(
      el("h2", { text: t("step1_title") }),
      el("p", { class: "hint", text: t("step1_hint") }),
      el("div", { class: "choice-grid" }, [
        el("div", {
          class: `choice-card${WIZ.scope === "user" ? " selected" : ""}`,
          onclick: () => { if (WIZ.scope !== "user") { WIZ.scope = "user"; WIZ.rules = {}; WIZ.presetId = ""; WIZ.targetId = ""; } renderWizard(); },
        }, [
          el("div", { class: "choice-title" }, [t("scope_people_title"), el("span", { class: "badge", text: t("scope_tag_user") })]),
          el("div", { class: "choice-desc", text: t("scope_people_desc") }),
        ]),
        el("div", {
          class: `choice-card${WIZ.scope === "machine" ? " selected" : ""}`,
          onclick: () => { if (WIZ.scope !== "machine") { WIZ.scope = "machine"; WIZ.rules = {}; WIZ.presetId = ""; WIZ.targetId = ""; } renderWizard(); },
        }, [
          el("div", { class: "choice-title" }, [t("scope_computers_title"), el("span", { class: "badge", text: t("scope_tag_machine") })]),
          el("div", { class: "choice-desc", text: t("scope_computers_desc") }),
        ]),
      ]),
    );

    const presets = STATE?.presets || [];
    if (presets.length) {
      card.append(
        el("h3", { text: t("presets_heading") }),
        el("p", { class: "hint", text: t("presets_hint") }),
        el("div", { class: "choice-grid" }, presets.map((p) => {
          const isExt = p.source && p.source !== "core";
          const badges = [el("span", { class: "badge", text: p.scope === "machine" ? t("scope_tag_machine") : t("scope_tag_user") })];
          if (isExt) badges.push(" ", el("span", { class: "badge ext", text: p.source }));
          return el("div", {
            class: `choice-card${WIZ.presetId === p.id ? " selected" : ""}`,
            onclick: () => applyPreset(p),
          }, [
            el("div", { class: "choice-title" }, [el("span", { text: pickLoc(p.label) }), el("span", {}, badges)]),
            el("div", { class: "choice-desc", text: pickLoc(p.description) }),
          ]);
        })),
      );
    }
  }

  function renderStep2(card) {
    card.append(
      el("h2", { text: WIZ.scope === "machine" ? t("step2_title_machine") : t("step2_title_user") }),
      el("p", { class: "hint", text: t("step2_hint") }),
    );

    const chkLink = el("input", { type: "checkbox" });
    chkLink.checked = WIZ.linkNow;
    chkLink.addEventListener("change", () => { WIZ.linkNow = chkLink.checked; renderWizard(); });
    card.appendChild(el("label", { class: "chk-inline" }, [chkLink, t("link_now_label")]));

    if (!WIZ.linkNow) {
      card.appendChild(el("p", { class: "hint", text: t("unlinked_hint") }));
      return;
    }

    const allowedTypes = WIZ.scope === "machine"
      ? [["ou", "type_ou"], ["group", "type_group"], ["computer", "type_computer"]]
      : [["ou", "type_ou"], ["group", "type_group"], ["user", "type_user"]];
    if (!allowedTypes.some(([v]) => v === WIZ.targetType)) WIZ.targetType = "ou";

    const selType = el("select", {}, allowedTypes.map(([v, k]) => el("option", { value: v, text: t(k) })));
    selType.value = WIZ.targetType;
    selType.addEventListener("change", () => { WIZ.targetType = selType.value; WIZ.targetId = ""; WIZ.targetLabel = ""; renderWizard(); });

    const items = (STATE?.tree || {})[WIZ.targetType] || [];
    const selTarget = el("select");
    if (!items.length) {
      selTarget.appendChild(el("option", { value: "", text: t("no_targets_found") }));
    } else {
      items.forEach((it) => {
        let lbl = it.label;
        if (WIZ.targetType === "ou" && typeof it.computer_count === "number") {
          const cnt = WIZ.scope === "machine" ? it.computer_count : it.user_count;
          const unit = WIZ.scope === "machine" ? t("unit_computers") : t("unit_users");
          lbl = `${it.label} (${cnt} ${unit})`;
        }
        selTarget.appendChild(el("option", { value: it.id, text: lbl }));
      });
      if (!WIZ.targetId || !items.some((i) => i.id === WIZ.targetId)) {
        WIZ.targetId = items[0].id;
        WIZ.targetLabel = items[0].label;
      }
      selTarget.value = WIZ.targetId;
    }
    selTarget.addEventListener("change", () => {
      const picked = items.find((i) => i.id === selTarget.value);
      WIZ.targetId = picked ? picked.id : "";
      WIZ.targetLabel = picked ? picked.label : "";
      renderWizard();
    });

    card.append(
      el("div", { class: "field" }, [el("label", { text: t("fld_target_type") }), selType]),
      el("div", { class: "field" }, [el("label", { text: t("fld_target_pick") }), selTarget]),
    );

    if (WIZ.targetType === "ou" && WIZ.targetId) {
      const ou = items.find((i) => i.id === WIZ.targetId);
      if (ou) {
        const cnt = WIZ.scope === "machine" ? ou.computer_count : ou.user_count;
        if (cnt === 0) {
          card.appendChild(el("div", {
            class: "warn-box",
            text: WIZ.scope === "machine" ? t("warn_ou_zero_computers") : t("warn_ou_zero_users"),
          }));
        }
      }
    }
  }

  function renderStatementRow(st) {
    const cur = getStatementState(st);
    const isRestr = st.kind === "restriction";
    const opts = isRestr
      ? [["false", t("opt_allow"), "active-allow"], ["true", t("opt_block"), "active-block"], ["unset", t("opt_dont_care"), "active-unset"]]
      : [["true", t("opt_yes"), "active-yes"], ["false", t("opt_no"), "active-no"], ["unset", t("opt_dont_care"), "active-unset"]];

    const seg = el("div", { class: "seg-group" }, opts.map(([val, lbl, activeCls]) => el("button", {
      type: "button",
      class: `seg-btn${cur === val ? ` ${activeCls}` : ""}`,
      text: lbl,
      onclick: () => { setStatementState(st, val); renderWizard(); },
    })));

    const textCol = el("div", { class: "stmt-text" }, [
      el("div", { class: "stmt-label", text: t(st.label) }),
      el("div", { class: "stmt-help", text: t(st.help) }),
    ]);

    if (st.extra && cur === "true") {
      const inp = el("input", {
        type: st.extra.type,
        value: String(WIZ.rules[st.extra.key] ?? st.extra.def),
      });
      inp.addEventListener("input", () => {
        WIZ.rules[st.extra.key] = st.extra.type === "number" ? Number(inp.value || 0) : inp.value;
      });
      textCol.appendChild(el("div", { class: "extra-inline" }, [el("span", { text: t(st.extra.label) }), inp]));
    }
    return el("div", { class: "stmt-row" }, [textCol, seg]);
  }

  function renderStep3(card) {
    const mainList = WIZ.scope === "machine" ? MACHINE_STATEMENTS : USER_STATEMENTS;
    const advList = WIZ.scope === "machine" ? MACHINE_ADVANCED : USER_ADVANCED;

    card.append(
      el("h2", { text: t("step3_title") }),
      el("p", { class: "hint", text: t("step3_hint") }),
      el("div", { class: "stmt-list" }, mainList.map(renderStatementRow)),
    );

    if (WIZ.scope === "machine") {
      const selSddm = el("select", {}, [
        el("option", { value: "", text: t("opt_dont_care") }),
        el("option", { value: "dark", text: t("sddm_dark") }),
        el("option", { value: "light", text: t("sddm_light") }),
        el("option", { value: "split", text: t("sddm_split") }),
      ]);
      selSddm.value = WIZ.rules.sddm_theme_style || "";
      selSddm.addEventListener("change", () => {
        if (selSddm.value) WIZ.rules.sddm_theme_style = selSddm.value;
        else delete WIZ.rules.sddm_theme_style;
      });
      card.appendChild(el("div", { class: "stmt-row", style: "margin-top:8px;" }, [
        el("div", { class: "stmt-text" }, [
          el("div", { class: "stmt-label", text: t("st_sddm_theme") }),
          el("div", { class: "stmt-help", text: t("st_sddm_theme_h") }),
        ]),
        el("div", { style: "min-width:190px;" }, [selSddm]),
      ]));
    }

    const advDetails = el("details", { class: "adv-box" }, [
      el("summary", { text: t("adv_summary") }),
      el("div", { class: "stmt-list" }, advList.map(renderStatementRow)),
    ]);
    if (advList.some((st) => getStatementState(st) !== "unset")) advDetails.open = true;
    card.appendChild(advDetails);
  }

  function summarizeDecisions() {
    const all = WIZ.scope === "machine"
      ? [...MACHINE_STATEMENTS, ...MACHINE_ADVANCED]
      : [...USER_STATEMENTS, ...USER_ADVANCED];
    const lines = [];
    all.forEach((st) => {
      const cur = getStatementState(st);
      if (cur === "unset") return;
      const outcome = st.kind === "restriction"
        ? (cur === "true" ? t("opt_block") : t("opt_allow"))
        : (cur === "true" ? t("opt_yes") : t("opt_no"));
      let extraTxt = "";
      if (st.extra && cur === "true" && WIZ.rules[st.extra.key] !== undefined) {
        extraTxt = ` (${WIZ.rules[st.extra.key]})`;
      }
      lines.push(`${t(st.label)}: ${outcome}${extraTxt}`);
    });
    if (WIZ.scope === "machine" && WIZ.rules.sddm_theme_style) {
      lines.push(`${t("st_sddm_theme")}: ${WIZ.rules.sddm_theme_style}`);
    }
    return lines;
  }

  function renderStep4(card) {
    card.append(
      el("h2", { text: t("step4_title") }),
      el("p", { class: "hint", text: t("step4_hint") }),
    );
    const scopeTxt = WIZ.scope === "machine" ? t("scope_computers_title") : t("scope_people_title");
    const targetTxt = WIZ.linkNow && WIZ.targetId ? `[${WIZ.targetType}] ${WIZ.targetLabel || WIZ.targetId}` : t("summary_unlinked");
    card.append(
      el("div", { class: "stmt-row" }, [
        el("div", { class: "stmt-text" }, [
          el("div", { class: "stmt-label", text: `${t("summary_scope")}: ${scopeTxt}` }),
          el("div", { class: "stmt-help", text: `${t("summary_target")}: ${targetTxt}` }),
        ]),
      ]),
    );

    const lines = summarizeDecisions();
    if (!lines.length) {
      card.appendChild(el("div", { class: "warn-box", text: t("warn_no_rules") }));
    } else {
      card.appendChild(el("h3", { text: t("summary_rules_heading", { n: lines.length }) }));
      card.appendChild(el("ul", { class: "summary-list" }, lines.map((ln) => el("li", { text: ln }))));
    }

    if (WIZ.conflicts.length) {
      card.appendChild(el("div", { class: "warn-box" }, [
        el("strong", { text: t("warn_conflicts_title", { n: WIZ.conflicts.length }) }),
        el("ul", { class: "summary-list" }, WIZ.conflicts.map((c) => el("li", {
          text: `${c.gpo_name}: ${c.key} (${String(c.existing_value)} → ${String(c.new_value)})`,
        }))),
      ]));
    }
  }

  function renderStep5(card) {
    if (WIZ.created) {
      card.append(
        el("div", { class: "ok-box" }, [
          el("h2", { text: t("done_title") }),
          el("p", { text: WIZ.created.linked ? t("done_linked_msg", { name: WIZ.created.name }) : t("done_unlinked_msg", { name: WIZ.created.name }) }),
          el("div", { class: "nav-right", style: "margin-top:12px;" }, [
            el("button", { class: "btn primary", type: "button", text: t("btn_create_another"), onclick: resetWizard }),
            el("button", {
              class: "btn", type: "button", text: t("btn_open_pro"),
              onclick: () => { if (typeof cockpit !== "undefined" && cockpit.jump) cockpit.jump("/plasma-gpo"); },
            }),
          ]),
        ]),
      );
      return;
    }

    if (!WIZ.name) {
      const targetPart = WIZ.targetLabel ? ` — ${WIZ.targetLabel}` : "";
      WIZ.name = `${WIZ.scope === "machine" ? t("default_name_machine") : t("default_name_user")}${targetPart}`;
    }

    const inpName = el("input", { type: "text", value: WIZ.name, placeholder: t("name_ph") });
    inpName.addEventListener("input", () => { WIZ.name = inpName.value; });

    card.append(
      el("h2", { text: t("step5_title") }),
      el("p", { class: "hint", text: t("step5_hint") }),
      el("div", { class: "field" }, [el("label", { text: t("fld_policy_name") }), inpName]),
    );
  }

  function renderWizard() {
    renderStepper();
    const card = $("step_card");
    card.innerHTML = "";
    if (WIZ.step === 1) renderStep1(card);
    else if (WIZ.step === 2) renderStep2(card);
    else if (WIZ.step === 3) renderStep3(card);
    else if (WIZ.step === 4) renderStep4(card);
    else renderStep5(card);

    $("nav_bar").classList.toggle("is-hidden", Boolean(WIZ.created));
    $("btn_prev").disabled = WIZ.step <= 1;
    const nextBtn = $("btn_next");
    if (WIZ.step === 5) {
      nextBtn.textContent = WIZ.linkNow ? t("btn_create_and_link") : t("btn_create_only");
      nextBtn.className = "btn success";
    } else {
      nextBtn.textContent = t("btn_next");
      nextBtn.className = "btn primary";
    }
  }

  function resetWizard() {
    WIZ.step = 1;
    WIZ.scope = "user";
    WIZ.presetId = "";
    WIZ.linkNow = true;
    WIZ.targetType = "ou";
    WIZ.targetId = "";
    WIZ.targetLabel = "";
    WIZ.rules = {};
    WIZ.name = "";
    WIZ.conflicts = [];
    WIZ.created = null;
    renderWizard();
  }

  async function handleNext() {
    if (WIZ.step === 2 && WIZ.linkNow && !WIZ.targetId) {
      showToast(t("err_pick_target"), true);
      return;
    }
    if (WIZ.step === 3) {
      if (!Object.keys(WIZ.rules).length) {
        showToast(t("warn_no_rules"), true);
        return;
      }
      WIZ.conflicts = [];
      if (WIZ.linkNow && WIZ.targetId) {
        try {
          const res = await runBackend(["check_conflicts", JSON.stringify({
            scope: WIZ.scope, target_type: WIZ.targetType, target_id: WIZ.targetId, rules: WIZ.rules,
          })]);
          WIZ.conflicts = res.conflicts || [];
        } catch (_) { WIZ.conflicts = []; }
      }
      WIZ.step = 4;
      renderWizard();
      return;
    }
    if (WIZ.step === 5) {
      const cleanName = (WIZ.name || "").trim();
      if (!cleanName) { showToast(t("err_name_required"), true); return; }
      try {
        const res = await runBackend(["create_and_link", JSON.stringify({
          name: cleanName,
          scope: WIZ.scope,
          rules: WIZ.rules,
          link_now: WIZ.linkNow,
          target_type: WIZ.targetType,
          target_id: WIZ.targetId,
          target_label: WIZ.targetLabel,
        })]);
        WIZ.created = res;
        showToast(t("done_title"));
        await refreshState(false);
        renderWizard();
      } catch (err) {
        showToast(err.message || String(err), true);
      }
      return;
    }
    WIZ.step = Math.min(5, WIZ.step + 1);
    renderWizard();
  }

  async function refreshState(rerender = true) {
    try {
      STATE = await runBackend(["state"]);
      $("domain_badge").textContent = STATE.domain || "-";
      $("admin_banner").classList.add("is-hidden");
      $("main_content").classList.remove("is-hidden");
      if (rerender) renderWizard();
    } catch (err) {
      $("admin_banner").classList.remove("is-hidden");
      $("main_content").classList.add("is-hidden");
      showToast(err.message || String(err), true);
    }
  }

  document.addEventListener("DOMContentLoaded", async () => {
    $("lang_select").addEventListener("change", (ev) => loadLang(ev.target.value));
    $("btn_retry_admin").addEventListener("click", () => refreshState(true));
    $("btn_open_pro").addEventListener("click", () => {
      if (typeof cockpit !== "undefined" && cockpit.jump) cockpit.jump("/plasma-gpo");
    });
    $("btn_prev").addEventListener("click", () => { if (WIZ.step > 1) { WIZ.step -= 1; renderWizard(); } });
    $("btn_next").addEventListener("click", handleNext);
    $("btn_reset").addEventListener("click", resetWizard);
    await loadLang(LANG_PREF);
    await refreshState(true);
  });
})();
