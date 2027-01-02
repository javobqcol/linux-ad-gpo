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

  const BACKEND = "/usr/share/cockpit/client-deploy/backend.py";
  const SUPPORTED_LANGS = ["en", "es"];
  let STATE = null;
  let I18N = {};
  let LANG_PREF = localStorage.getItem("linux_ad_gpo_lang") || "auto";
  let LANG = "en";
  let BUSY = false;

  const EYE_SVG_OPEN = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z"/><circle cx="12" cy="12" r="3"/></svg>';
  const EYE_SVG_OFF = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17.94 17.94A10.94 10.94 0 0 1 12 19c-7 0-11-7-11-7a21.8 21.8 0 0 1 5.06-5.94"/><path d="M9.9 4.24A10.94 10.94 0 0 1 12 5c7 0 11 7 11 7a21.8 21.8 0 0 1-3.17 4.26"/><path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>';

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

  function wrapPasswordInput(inp) {
    if (!inp || inp.parentElement?.classList.contains("pw-wrap")) return;
    const wrap = el("div", { class: "pw-wrap" });
    const btn = el("button", {
      type: "button",
      class: "pw-toggle",
      tabindex: "-1",
      "aria-pressed": "false",
      "aria-label": t("pw_show"),
      title: t("pw_show"),
    });
    btn.innerHTML = EYE_SVG_OPEN;
    btn.addEventListener("click", () => {
      const show = inp.type === "password";
      inp.type = show ? "text" : "password";
      btn.setAttribute("aria-pressed", show ? "true" : "false");
      const lbl = t(show ? "pw_hide" : "pw_show");
      btn.setAttribute("aria-label", lbl);
      btn.title = lbl;
      btn.innerHTML = show ? EYE_SVG_OFF : EYE_SVG_OPEN;
      inp.focus();
    });
    inp.parentNode.insertBefore(wrap, inp);
    wrap.append(inp, btn);
  }

  function callBackendJson(action, payloadObj = null) {
    return new Promise((resolve, reject) => {
      const proc = cockpit.spawn(["python3", BACKEND, action], { superuser: "require", err: "message" });
      if (payloadObj !== null) proc.input(JSON.stringify(payloadObj));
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
    document.querySelectorAll("[data-i18n-ph]").forEach((node) => { node.placeholder = t(node.dataset.i18nPh); });
    document.querySelectorAll(".pw-toggle").forEach((btn) => {
      const shown = btn.getAttribute("aria-pressed") === "true";
      const lbl = t(shown ? "pw_hide" : "pw_show");
      btn.setAttribute("aria-label", lbl);
      btn.title = lbl;
    });
    if ($("lang_select")) $("lang_select").value = LANG_PREF;
    if (STATE) renderState();
  }

  function setTasks(taskNames) {
    const wanted = new Set(taskNames);
    document.querySelectorAll(".task-chk").forEach((chk) => { chk.checked = wanted.has(chk.value); });
    syncAdCredsVisibility();
  }

  function getSelectedTasks() {
    return Array.from(document.querySelectorAll(".task-chk:checked")).map((c) => c.value);
  }

  function syncAdCredsVisibility() {
    const hasJoin = getSelectedTasks().includes("ad-join");
    $("ad_creds_row").classList.toggle("is-hidden", !hasJoin);
  }

  function setBusy(on) {
    BUSY = on;
    const hasCore = getSelectedTasks().length > 0;
    const hasExt = getSelectedExtDeployers().length > 0;
    $("btn_run").disabled = on || (!STATE?.deploy_ready && hasCore) || (!hasCore && !hasExt && !STATE?.deploy_ready);
    $("btn_probe").disabled = on;
    $("btn_init_key").disabled = on;
    if ($("btn_discover_lan")) $("btn_discover_lan").disabled = on;
    if ($("btn_queue_online")) $("btn_queue_online").disabled = on;
  }

  let FLEET_PAGE = 1;
  const FLEET_PAGE_SIZE = 25;
  const SELECTED_HOSTS = new Set();
  let LAST_FILTERED_FLEET = [];
  let LAN_EXTRA_HOSTS = [];

  function updateBatchButtons() {
    const btnSel = $("btn_queue_selected");
    if (btnSel) {
      const n = SELECTED_HOSTS.size;
      btnSel.disabled = n === 0;
      btnSel.textContent = t("btn_queue_selected", { n });
    }
    const chkAll = $("fleet_chk_all");
    if (chkAll) {
      const pageChks = Array.from(document.querySelectorAll(".fleet-row-chk"));
      const checkedOnPage = pageChks.filter((c) => c.checked).length;
      chkAll.checked = pageChks.length > 0 && checkedOnPage === pageChks.length;
      chkAll.indeterminate = checkedOnPage > 0 && checkedOnPage < pageChks.length;
    }
  }

  function getSelectedExtDeployers() {
    return Array.from(document.querySelectorAll(".ext-task-chk:checked")).map((c) => c.value);
  }

  function appendHostsToInput(addrs) {
    const existing = $("in_hosts").value.split(/[\s,;]+/).map((s) => s.trim()).filter(Boolean);
    const seen = new Set(existing.map((s) => s.toLowerCase()));
    addrs.forEach((a) => {
      const clean = String(a || "").trim();
      if (clean && !seen.has(clean.toLowerCase())) {
        seen.add(clean.toLowerCase());
        existing.push(clean);
      }
    });
    $("in_hosts").value = existing.join(", ");
  }

  function renderExtDeployers() {
    const coreBadge = $("core_agent_ver_badge");
    if (coreBadge) {
      const lv = String(STATE?.latest_version || "").trim();
      if (lv && lv !== "unknown") {
        coreBadge.textContent = `v${lv}`;
        coreBadge.classList.remove("is-hidden");
      } else {
        coreBadge.classList.add("is-hidden");
      }
    }
    const wrap = $("ext_tasks_wrap");
    const row = $("ext_tasks_row");
    if (!wrap || !row) return;
    const exts = STATE?.extension_deployers || [];
    const prevChecked = new Set(getSelectedExtDeployers());
    row.innerHTML = "";
    if (!exts.length) {
      wrap.classList.add("is-hidden");
      return;
    }
    wrap.classList.remove("is-hidden");
    exts.forEach((ext) => {
      const lblObj = ext.label || {};
      const lblTxt = typeof lblObj === "string" ? lblObj : (lblObj[LANG] || lblObj.en || ext.name || ext.id);
      const chk = el("input", { type: "checkbox", class: "ext-task-chk", value: ext.id });
      chk.checked = prevChecked.has(ext.id);
      row.appendChild(el("label", { class: "chk" }, [
        chk,
        el("span", { text: lblTxt }),
        ext.version ? el("span", { class: "badge", text: `v${ext.version}` }) : null,
      ]));
    });
  }

  function renderFleet() {
    const tbody = $("fleet_tbody");
    const pager = $("fleet_pager");
    const summary = $("fleet_summary");
    tbody.innerHTML = "";
    const baseFleet = STATE?.fleet || [];
    const knownIps = new Set(baseFleet.map((h) => String(h.ip || "").trim()).filter(Boolean));
    const knownNames = new Set(baseFleet.map((h) => String(h.host || "").trim().toUpperCase()).filter(Boolean));
    const mergedLan = LAN_EXTRA_HOSTS.filter((h) => !knownIps.has(h.ip) && !knownNames.has(String(h.host || "").toUpperCase()));
    const rawFleet = [...mergedLan, ...baseFleet];

    // Counters across full fleet
    const cntNew = rawFleet.filter((h) => h.status === "not_installed").length;
    const cntOut = rawFleet.filter((h) => h.status === "outdated").length;
    const cntOk = rawFleet.filter((h) => h.status === "up_to_date").length;
    if (summary) {
      summary.replaceChildren(
        el("span", { class: "badge err", text: `${t("st_not_installed")}: ${cntNew}` }),
        el("span", { class: "badge warn", text: `${t("st_outdated")}: ${cntOut}` }),
        el("span", { class: "badge ok", text: `${t("st_up_to_date")}: ${cntOk}` }),
      );
    }

    // Priority sort: not_installed FIRST -> outdated -> up_to_date
    const prio = { not_installed: 0, outdated: 1, up_to_date: 2 };
    const q = ($("fleet_search")?.value || "").trim().toLowerCase();
    const stFilter = $("fleet_status_filter")?.value || "";
    const filtered = rawFleet
      .filter((h) => {
        if (stFilter && h.status !== stFilter) return false;
        if (!q) return true;
        return [h.host, h.ip, h.dns_host, h.ou_rel, h.distro].some((v) => String(v || "").toLowerCase().includes(q));
      })
      .sort((a, b) => (prio[a.status] ?? 9) - (prio[b.status] ?? 9) || String(a.host).localeCompare(String(b.host)));

    LAST_FILTERED_FLEET = filtered;
    if (!filtered.length) {
      tbody.appendChild(el("tr", {}, [el("td", { colspan: "7", class: "hint", text: rawFleet.length ? t("fleet_no_match") : t("fleet_empty") })]));
      if (pager) pager.classList.add("is-hidden");
      updateBatchButtons();
      return;
    }

    const totalPages = Math.max(1, Math.ceil(filtered.length / FLEET_PAGE_SIZE));
    if (FLEET_PAGE > totalPages) FLEET_PAGE = totalPages;
    const startIdx = (FLEET_PAGE - 1) * FLEET_PAGE_SIZE;
    const pageItems = filtered.slice(startIdx, startIdx + FLEET_PAGE_SIZE);

    pageItems.forEach((h) => {
      let stCls = "badge err";
      let rowCls = "row-not-installed";
      let stTxt = t("st_not_installed");
      if (h.status === "up_to_date") { stCls = "badge ok"; rowCls = ""; stTxt = t("st_up_to_date"); }
      else if (h.status === "outdated") { stCls = "badge warn"; rowCls = "row-outdated"; stTxt = t("st_outdated"); }

      const targetAddr = h.ip || h.dns_host || h.host;
      const rowChk = el("input", { type: "checkbox", class: "fleet-row-chk", value: targetAddr });
      rowChk.checked = SELECTED_HOSTS.has(targetAddr);
      rowChk.addEventListener("change", () => {
        if (rowChk.checked) SELECTED_HOSTS.add(targetAddr);
        else SELECTED_HOSTS.delete(targetAddr);
        updateBatchButtons();
      });
      const acts = el("div", { class: "row-actions" }, [
        el("button", {
          class: "btn sm", type: "button",
          text: h.status === "not_installed" ? t("btn_onboard") : t("btn_update_agent"),
          onclick: () => {
            $("in_hosts").value = targetAddr;
            setTasks(h.status === "not_installed" ? ["ad-join", "base", "agent", "ssh-key"] : ["agent"]);
            $("in_hosts").focus();
            showToast(t("msg_target_selected", { host: targetAddr }));
          },
        }),
        el("button", {
          class: "btn sm", type: "button", text: t("btn_probe_short"),
          onclick: () => {
            $("in_hosts").value = targetAddr;
            if (!$("in_ssh_pass").value && !STATE?.dc_ssh_key_ready) {
              $("in_ssh_user").focus();
              showToast(t("msg_enter_ssh_creds", { host: targetAddr }));
              return;
            }
            runProbe();
          },
        }),
      ]);

      tbody.appendChild(el("tr", { class: rowCls }, [
        el("td", { style: "text-align:center;" }, [rowChk]),
        el("td", {}, [el("strong", { text: h.host }), h.ou_rel ? el("div", { class: "hint", text: h.ou_rel }) : null]),
        el("td", { text: h.ip || h.dns_host || "-" }),
        el("td", { text: h.distro || "-" }),
        el("td", { text: h.agent_version || "-" }),
        el("td", {}, [
          el("span", { class: stCls, text: stTxt }),
          h.reboot_required ? el("span", { class: "badge warn", style: "margin-left:6px;", text: t("st_reboot_required") }) : null,
        ]),
        el("td", {}, [acts]),
      ]));
    });

    if (pager) {
      if (totalPages > 1) {
        pager.classList.remove("is-hidden");
        const endIdx = Math.min(filtered.length, startIdx + pageItems.length);
        pager.replaceChildren(
          el("span", { text: t("pager_showing", { a: startIdx + 1, b: endIdx, total: filtered.length }) }),
          el("div", { class: "row-actions" }, [
            el("button", {
              class: "btn sm", type: "button", text: "←",
              ...(FLEET_PAGE <= 1 ? { disabled: "disabled" } : {}),
              onclick: () => { FLEET_PAGE = Math.max(1, FLEET_PAGE - 1); renderFleet(); },
            }),
            el("span", { text: `${FLEET_PAGE} / ${totalPages}` }),
            el("button", {
              class: "btn sm", type: "button", text: "→",
              ...(FLEET_PAGE >= totalPages ? { disabled: "disabled" } : {}),
              onclick: () => { FLEET_PAGE = Math.min(totalPages, FLEET_PAGE + 1); renderFleet(); },
            }),
          ]),
        );
      } else {
        pager.classList.add("is-hidden");
      }
    }
    updateBatchButtons();
  }

  async function queueAllOnlineHosts() {
    const candidates = LAST_FILTERED_FLEET.map((h) => h.ip || h.dns_host || h.host).filter(Boolean);
    if (!candidates.length) { showToast(t("fleet_empty"), true); return; }
    setBusy(true);
    showToast(t("msg_checking_online", { n: candidates.length }));
    try {
      const res = await callBackendJson("check_online", { hosts: candidates });
      const online = res.online || [];
      const offCount = (res.offline || []).length;
      if (!online.length) {
        showToast(t("msg_none_online"), true);
        return;
      }
      SELECTED_HOSTS.clear();
      online.forEach((h) => SELECTED_HOSTS.add(h));
      renderFleet();
      $("in_hosts").value = online.join(", ");
      setTasks(["agent"]);
      $("in_hosts").scrollIntoView({ behavior: "smooth", block: "center" });
      showToast(t("msg_queued_online", { on: online.length, off: offCount }));
    } catch (err) {
      showToast(err.message || String(err), true);
    } finally {
      setBusy(false);
    }
  }

  async function runLanDiscovery() {
    setBusy(true);
    showToast(t("lan_scanning"));
    try {
      const res = await callBackendJson("discover");
      const hosts = res.hosts || [];
      const newHosts = hosts.filter((h) => !h.known);
      LAN_EXTRA_HOSTS = newHosts.map((h) => ({
        host: (h.hostname || h.ip).replace(/\.local$/i, "").toUpperCase(),
        ip: h.ip,
        dns_host: h.hostname || "",
        ou_rel: t("lan_new_badge"),
        distro: h.banner || "SSH",
        agent_version: "",
        status: "not_installed",
      }));
      FLEET_PAGE = 1;
      renderFleet();
      if (!newHosts.length) {
        showToast(t("lan_all_known", { n: hosts.length }));
      } else {
        showToast(t("lan_merged_new", { n: newHosts.length }));
      }
    } catch (err) {
      showToast(err.message || String(err), true);
    } finally {
      setBusy(false);
    }
  }

  function renderState() {
    $("domain_badge").textContent = STATE.domain || "-";
    $("latest_badge").textContent = t("latest_badge", { ver: STATE.latest_version || "-" });

    const selOu = $("in_ad_ou");
    const prevOu = selOu.value;
    selOu.innerHTML = "";
    selOu.appendChild(el("option", { value: "", text: t("ou_default") }));
    (STATE.ous || []).forEach((ou) => selOu.appendChild(el("option", { value: ou, text: ou })));
    if (prevOu && (STATE.ous || []).includes(prevOu)) selOu.value = prevOu;

    const keyMsg = STATE.dc_ssh_key_ready
      ? t("ssh_key_ready")
      : t("ssh_key_missing");
    const extraWarn = !STATE.deploy_ready
      ? ` · ${t("warn_no_client_bundle")}`
      : (!STATE.sshpass_installed ? ` · ${t("warn_no_sshpass")}` : "");
    $("ssh_key_status").textContent = `${keyMsg}${extraWarn}`;

    const pubBox = $("pubkey_box");
    if (STATE.dc_ssh_pubkey) {
      pubBox.textContent = STATE.dc_ssh_pubkey;
      pubBox.classList.remove("is-hidden");
    } else {
      pubBox.classList.add("is-hidden");
    }

    setBusy(BUSY);
    renderExtDeployers();
    renderFleet();
  }

  async function refreshState() {
    try {
      STATE = await callBackendJson("state");
      $("admin_banner").classList.add("is-hidden");
      $("main_content").classList.remove("is-hidden");
      renderState();
    } catch (err) {
      $("admin_banner").classList.remove("is-hidden");
      $("main_content").classList.add("is-hidden");
      showToast(err.message, true);
    }
  }

  function isHostKeyMismatch(text) {
    const low = String(text || "").toLowerCase();
    return low.includes("remote host identification has changed") || low.includes("host key verification failed");
  }

  function extractMismatchHost(text, fallbackHost) {
    const raw = String(text || "");
    const m = raw.match(/ssh-keygen\s+-f\s+['"]?[^'"]+['"]?\s+-R\s+['"]?([A-Za-z0-9._-]+)['"]?/i);
    if (m && m[1]) return m[1];
    return fallbackHost || "";
  }

  function appendHostKeyResetAction(container, host) {
    if (!container || !host) return;
    const btn = el("button", {
      type: "button",
      class: "btn sm",
      text: t("btn_forget_host_key", { host }),
      onclick: async () => {
        btn.disabled = true;
        try {
          const res = await callBackendJson("forget_host_key", { host });
          showToast(t(res.removed ? "msg_host_key_removed" : "msg_host_key_not_found", { host }));
          btn.remove();
        } catch (err) {
          btn.disabled = false;
          showToast(err.message || String(err), true);
        }
      },
    });
    const bar = el("div", { class: "row-actions", style: "margin-top:8px;align-items:center;gap:8px;flex-wrap:wrap;" }, [
      el("span", { class: "hint", text: t("host_key_mismatch_hint", { host }) }),
      btn,
    ]);
    container.appendChild(bar);
  }

  async function runProbe() {
    const rawHosts = $("in_hosts").value.trim();
    if (!rawHosts) { showToast(t("err_hosts_required"), true); return; }
    const firstHost = rawHosts.split(/[\s,;]+/).filter(Boolean)[0];
    setBusy(true);
    const box = $("probe_result");
    box.textContent = t("msg_probing", { host: firstHost });
    box.classList.remove("is-hidden");
    try {
      const res = await callBackendJson("probe", {
        host: firstHost,
        ssh_user: $("in_ssh_user").value.trim() || "admin",
        ssh_pass: $("in_ssh_pass").value,
      });
      const p = res.probe || {};
      const stTxt = p.status === "up_to_date" ? t("st_up_to_date")
        : (p.status === "outdated" ? t("st_outdated") : t("st_not_installed"));
      box.replaceChildren(
        el("strong", { text: `${p.hostname || firstHost} (${p.distro || "linux"}) ` }),
        el("span", { class: `badge ${p.status === "up_to_date" ? "ok" : (p.status === "outdated" ? "warn" : "")}`, text: stTxt }),
        el("div", {
          class: "hint",
          text: t("probe_detail", {
            ver: p.agent_version || "-",
            latest: p.latest_version || "-",
            timer: p.timer || "inactive",
            ad: p.ad_joined ? "OK" : "No",
          }),
        }),
      );
    } catch (err) {
      const msg = err.message || String(err);
      box.textContent = msg;
      if (isHostKeyMismatch(msg)) {
        appendHostKeyResetAction(box, extractMismatchHost(msg, firstHost));
      }
      showToast(msg, true);
    } finally {
      setBusy(false);
    }
  }

  function runDeploy() {
    const hosts = $("in_hosts").value.trim();
    const tasks = getSelectedTasks();
    const extDeploy = getSelectedExtDeployers();
    if (!hosts) { showToast(t("err_hosts_required"), true); return; }
    if (!tasks.length && !extDeploy.length) { showToast(t("err_tasks_required"), true); return; }

    const summaryTasks = [...tasks, ...extDeploy.map((e) => `ext:${e}`)].join(", ");
    const logBox = $("deploy_log");
    logBox.textContent = `${t("msg_deploy_started", { hosts, tasks: summaryTasks })}\n`;
    logBox.classList.remove("is-hidden");
    setBusy(true);

    const payload = {
      hosts,
      tasks,
      ext_deploy: extDeploy,
      ssh_user: $("in_ssh_user").value.trim() || "admin",
      ssh_pass: $("in_ssh_pass").value,
      ad_ou: $("in_ad_ou").value,
      ad_user: $("in_ad_user").value.trim() || "Administrator",
      ad_pass: $("in_ad_pass").value,
    };

    const proc = cockpit.spawn(["python3", BACKEND, "deploy"], { superuser: "require", err: "out" });
    let capturedLog = "";
    proc.stream((chunk) => {
      capturedLog += chunk;
      logBox.textContent += chunk;
      logBox.scrollTop = logBox.scrollHeight;
    });
    proc.input(JSON.stringify(payload));
    proc.done(async () => {
      setBusy(false);
      $("in_ad_pass").value = "";
      logBox.textContent += `\n✔ ${t("msg_deploy_ok")}\n`;
      logBox.scrollTop = logBox.scrollHeight;
      showToast(t("msg_deploy_ok"));
      await refreshState();
    }).fail((err) => {
      setBusy(false);
      $("in_ad_pass").value = "";
      logBox.textContent += `\n✘ ${t("msg_deploy_fail")}: ${err.message || err}\n`;
      logBox.scrollTop = logBox.scrollHeight;
      if (isHostKeyMismatch(capturedLog)) {
        const firstHost = hosts.split(/[\s,;]+/).filter(Boolean)[0] || "";
        const target = extractMismatchHost(capturedLog, firstHost);
        const box = $("probe_result");
        box.textContent = "";
        box.classList.remove("is-hidden");
        appendHostKeyResetAction(box, target);
      }
      showToast(t("msg_deploy_fail"), true);
    });
  }

  document.addEventListener("DOMContentLoaded", async () => {
    wrapPasswordInput($("in_ssh_pass"));
    wrapPasswordInput($("in_ad_pass"));

    $("lang_select").addEventListener("change", (ev) => loadLang(ev.target.value));
    $("btn_refresh").addEventListener("click", refreshState);
    $("btn_retry_admin").addEventListener("click", refreshState);
    $("btn_probe").addEventListener("click", runProbe);
    $("btn_run").addEventListener("click", runDeploy);
    if ($("btn_discover_lan")) $("btn_discover_lan").addEventListener("click", runLanDiscovery);
    if ($("btn_queue_online")) $("btn_queue_online").addEventListener("click", queueAllOnlineHosts);
    if ($("fleet_chk_all")) {
      $("fleet_chk_all").addEventListener("change", (ev) => {
        const on = ev.target.checked;
        document.querySelectorAll(".fleet-row-chk").forEach((c) => {
          c.checked = on;
          if (on) SELECTED_HOSTS.add(c.value);
          else SELECTED_HOSTS.delete(c.value);
        });
        updateBatchButtons();
      });
    }
    if ($("btn_queue_selected")) {
      $("btn_queue_selected").addEventListener("click", () => {
        const hosts = Array.from(SELECTED_HOSTS);
        if (!hosts.length) return;
        $("in_hosts").value = hosts.join(", ");
        const hostMap = new Map([...LAN_EXTRA_HOSTS, ...(STATE?.fleet || [])].map((h) => [h.ip || h.dns_host || h.host, h]));
        const allNew = hosts.every((addr) => hostMap.get(addr)?.status === "not_installed");
        setTasks(allNew ? ["ad-join", "base", "agent", "ssh-key"] : ["agent"]);
        $("in_hosts").scrollIntoView({ behavior: "smooth", block: "center" });
        showToast(t("msg_queued_selected", { n: hosts.length }));
      });
    }
    if ($("fleet_search")) $("fleet_search").addEventListener("input", () => { FLEET_PAGE = 1; renderFleet(); });
    if ($("fleet_status_filter")) $("fleet_status_filter").addEventListener("change", () => { FLEET_PAGE = 1; renderFleet(); });
    $("btn_clear_log").addEventListener("click", () => {
      $("deploy_log").textContent = "";
      $("deploy_log").classList.add("is-hidden");
      $("probe_result").classList.add("is-hidden");
    });
    $("btn_init_key").addEventListener("click", async () => {
      try {
        await callBackendJson("init_key");
        showToast(t("msg_key_ready"));
        await refreshState();
      } catch (err) { showToast(err.message, true); }
    });
    document.querySelectorAll(".task-chk").forEach((c) => c.addEventListener("change", syncAdCredsVisibility));

    await loadLang(LANG_PREF);
    syncAdCredsVisibility();
    await refreshState();
  });
})();
