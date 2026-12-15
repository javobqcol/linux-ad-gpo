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
    $("btn_run").disabled = on || !STATE?.deploy_ready;
    $("btn_probe").disabled = on;
    $("btn_init_key").disabled = on;
  }

  function renderFleet() {
    const tbody = $("fleet_tbody");
    tbody.innerHTML = "";
    const fleet = STATE?.fleet || [];
    if (!fleet.length) {
      tbody.appendChild(el("tr", {}, [el("td", { colspan: "6", class: "hint", text: t("fleet_empty") })]));
      return;
    }
    fleet.forEach((h) => {
      let stCls = "badge";
      let stTxt = t("st_not_installed");
      if (h.status === "up_to_date") { stCls = "badge ok"; stTxt = t("st_up_to_date"); }
      else if (h.status === "outdated") { stCls = "badge warn"; stTxt = t("st_outdated"); }

      const targetAddr = h.ip || h.dns_host || h.host;
      const acts = el("div", { class: "row-actions" }, [
        el("button", {
          class: "btn sm", type: "button",
          text: h.status === "not_installed" ? t("btn_onboard") : t("btn_update_agent"),
          onclick: () => {
            $("in_hosts").value = targetAddr;
            setTasks(h.status === "not_installed" ? ["ad-join", "base", "agent"] : ["agent"]);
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

      tbody.appendChild(el("tr", {}, [
        el("td", {}, [el("strong", { text: h.host }), h.ou_rel ? el("div", { class: "hint", text: h.ou_rel }) : null]),
        el("td", { text: h.ip || h.dns_host || "-" }),
        el("td", { text: h.distro || "-" }),
        el("td", { text: h.agent_version || "-" }),
        el("td", {}, [el("span", { class: stCls, text: stTxt })]),
        el("td", {}, [acts]),
      ]));
    });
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
      box.textContent = err.message || String(err);
      showToast(err.message, true);
    } finally {
      setBusy(false);
    }
  }

  function runDeploy() {
    const hosts = $("in_hosts").value.trim();
    const tasks = getSelectedTasks();
    if (!hosts) { showToast(t("err_hosts_required"), true); return; }
    if (!tasks.length) { showToast(t("err_tasks_required"), true); return; }

    const logBox = $("deploy_log");
    logBox.textContent = `${t("msg_deploy_started", { hosts, tasks: tasks.join(", ") })}\n`;
    logBox.classList.remove("is-hidden");
    setBusy(true);

    const payload = {
      hosts,
      tasks,
      ssh_user: $("in_ssh_user").value.trim() || "admin",
      ssh_pass: $("in_ssh_pass").value,
      ad_ou: $("in_ad_ou").value,
      ad_user: $("in_ad_user").value.trim() || "Administrator",
      ad_pass: $("in_ad_pass").value,
    };

    const proc = cockpit.spawn(["python3", BACKEND, "deploy"], { superuser: "require", err: "out" });
    proc.stream((chunk) => {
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
    $("btn_select_outdated").addEventListener("click", () => {
      const outdated = (STATE?.fleet || []).filter((h) => h.status === "outdated").map((h) => h.ip || h.dns_host || h.host);
      if (!outdated.length) { showToast(t("msg_all_up_to_date")); return; }
      $("in_hosts").value = outdated.join(", ");
      setTasks(["agent"]);
      showToast(t("msg_queued_outdated", { n: outdated.length }));
    });
    document.querySelectorAll(".task-chk").forEach((c) => c.addEventListener("change", syncAdCredsVisibility));

    await loadLang(LANG_PREF);
    syncAdCredsVisibility();
    await refreshState();
  });
})();
