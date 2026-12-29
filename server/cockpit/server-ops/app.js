/* SPDX-License-Identifier: GPL-3.0-or-later */
(() => {
  "use strict";

  const BACKEND = "/usr/share/cockpit/server-ops/backend.py";
  const $ = (id) => document.getElementById(id);
  let I18N = {};
  let TIMER_ACTIVE = false;

  const t = (k) => I18N[k] || k;

  async function loadLang(lang) {
    localStorage.setItem("gpo_srvops_lang", lang);
    document.documentElement.lang = lang;
    try {
      const r = await fetch(`i18n/${lang}.json`, { cache: "no-cache" });
      if (r.ok) I18N = await r.json();
    } catch (_) {}
    document.querySelectorAll("[data-i18n]").forEach((el) => { el.textContent = t(el.dataset.i18n); });
    updateTimerUi();
    $("lang_sel").value = lang;
  }

  function updateTimerUi() {
    const b = $("timer_badge");
    b.textContent = TIMER_ACTIVE ? t("st_active") : t("st_inactive");
    b.className = `badge ${TIMER_ACTIVE ? "ok" : ""}`.trim();
    $("btn_timer_toggle").textContent = TIMER_ACTIVE ? t("btn_timer_off") : t("btn_timer_on");
  }

  function setBusy(busy, msgKey = "") {
    document.querySelectorAll("button").forEach((b) => { b.disabled = busy; });
    $("status_msg").textContent = msgKey ? t(msgKey) : "";
  }

  async function runBackend(args, stdinText = "") {
    const proc = cockpit.spawn(["python3", BACKEND, ...args], { superuser: "require", err: "message" });
    if (stdinText) proc.input(stdinText);
    const out = await proc;
    return JSON.parse(out);
  }

  async function refreshStatus() {
    try {
      const res = await runBackend(["status"]);
      TIMER_ACTIVE = Boolean(res.timer_active);
      updateTimerUi();
      const isReplica = (res.dc_role || "primary") === "replica";
      $("standby_banner").classList.toggle("is-hidden", !isReplica);
      const tb = $("snap_tbody");
      tb.innerHTML = "";
      const list = res.snapshots || [];
      if (!list.length) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 4;
        td.className = "muted";
        td.textContent = t("no_snapshots");
        tr.appendChild(td);
        tb.appendChild(tr);
        return;
      }
      list.forEach((s) => {
        const tr = document.createElement("tr");
        [s.name, s.size, s.mtime].forEach((val) => {
          const td = document.createElement("td");
          td.textContent = val;
          tr.appendChild(td);
        });
        const tdAct = document.createElement("td");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn sm";
        btn.textContent = t("btn_inspect");
        btn.addEventListener("click", async () => {
          setBusy(true, "msg_running");
          try {
            const r = await runBackend(["inspect", s.name]);
            $("out_log").textContent = r.output || "—";
            setBusy(false, "msg_done");
          } catch (e) {
            $("out_log").textContent = String(e.message || e);
            setBusy(false, "msg_err");
          }
        });
        tdAct.appendChild(btn);
        tr.appendChild(tdAct);
        tb.appendChild(tr);
      });
    } catch (e) {
      $("out_log").textContent = String(e.message || e);
    }
  }

  async function runAction(args, stdinText = "") {
    setBusy(true, "msg_running");
    $("out_log").textContent = t("msg_running");
    try {
      const r = await runBackend(args, stdinText);
      $("out_log").textContent = r.output || JSON.stringify(r, null, 2);
      setBusy(false, r.ok ? "msg_done" : "msg_err");
      await refreshStatus();
    } catch (e) {
      try {
        const parsed = JSON.parse(String(e.stdout || ""));
        $("out_log").textContent = parsed.output || String(e.message || e);
      } catch (_) {
        $("out_log").textContent = String(e.message || e);
      }
      setBusy(false, "msg_err");
    }
  }

  function switchTab(tab) {
    const isB = tab === "backups";
    $("tab_backups").classList.toggle("active", isB);
    $("tab_servers").classList.toggle("active", !isB);
    $("panel_backups").classList.toggle("is-hidden", !isB);
    $("panel_servers").classList.toggle("is-hidden", isB);
  }

  document.addEventListener("DOMContentLoaded", async () => {
    const saved = localStorage.getItem("gpo_srvops_lang") || ((navigator.language || "en").toLowerCase().startsWith("es") ? "es" : "en");
    await loadLang(saved);
    $("lang_sel").addEventListener("change", (ev) => loadLang(ev.target.value));
    $("btn_refresh").addEventListener("click", refreshStatus);
    $("tab_backups").addEventListener("click", () => switchTab("backups"));
    $("tab_servers").addEventListener("click", () => switchTab("servers"));
    $("srv_role").addEventListener("change", () => {
      const isFs = $("srv_role").value === "fileserver";
      $("wrap_dc2").classList.toggle("is-hidden", !isFs);
      $("wrap_copy_shares").classList.toggle("is-hidden", !isFs);
    });

    $("btn_backup_now").addEventListener("click", () => runAction(["backup"]));
    $("btn_timer_toggle").addEventListener("click", () => runAction(["timer", TIMER_ACTIVE ? "off" : "on"]));
    $("btn_promote").addEventListener("click", () => {
      if (window.confirm(t("confirm_promote"))) runAction(["promote"]);
    });

    const doProvision = (dryRun) => {
      const payload = {
        role: $("srv_role").value,
        ip: $("srv_ip").value.trim(),
        hostname: $("srv_host").value.trim(),
        dc2: $("srv_dc2").value.trim(),
        ssh_user: $("srv_ssh_user").value.trim() || "admin",
        ssh_pass: $("srv_ssh_pass").value,
        ad_user: $("srv_ad_user").value.trim() || "Administrator",
        ad_pass: $("srv_ad_pass").value,
        dry_run: dryRun,
        copy_shares: $("srv_role").value === "fileserver" && Boolean($("srv_copy_shares").checked),
      };
      if (!payload.ip || !payload.hostname || (!dryRun && !payload.ad_pass)) {
        $("status_msg").textContent = t("err_required");
        return;
      }
      runAction(["provision"], JSON.stringify(payload));
    };
    $("btn_dry_run").addEventListener("click", () => doProvision(true));
    $("btn_provision").addEventListener("click", () => doProvision(false));

    await refreshStatus();
  });
})();
