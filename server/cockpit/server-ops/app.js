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

  function escSvg(s) {
    return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function renderTopology(data) {
    const wrap = $("topo_wrap");
    if (!wrap) return;
    $("topo_time").textContent = data && data.checked_at ? `${t("lbl_checked")} ${data.checked_at}` : "";
    const nodes = (data && data.nodes) || [];
    const wsCount = Number((data && data.workstation_count) || 0);
    if (!nodes.length) {
      wrap.innerHTML = `<div class="muted" style="padding:20px;text-align:center;">${escSvg(t("topo_empty"))}</div>`;
      return;
    }

    const dcs = nodes.filter((n) => n.role === "dc_primary" || n.role === "dc_replica");
    const fileservers = nodes.filter((n) => n.role === "fileserver");

    const cardW = 228;
    const cardH = 122;
    const gapX = 76;
    const padX = 32;
    const topY = 36;
    const maxRowCount = Math.max(dcs.length || 1, fileservers.length || 1);
    const contentW = maxRowCount * cardW + (maxRowCount - 1) * gapX;
    const svgW = Math.max(660, contentW + padX * 2);
    const hasFs = fileservers.length > 0;
    const fsY = topY + cardH + 68;
    const footY = hasFs ? fsY + cardH + 24 : topY + cardH + 34;
    const svgH = footY + (wsCount > 0 ? 46 : 14);

    const rowPositions = (arr, y) => {
      const rowW = arr.length * cardW + Math.max(0, arr.length - 1) * gapX;
      const startX = (svgW - rowW) / 2;
      return arr.map((n, i) => ({ node: n, x: startX + i * (cardW + gapX), y }));
    };

    const dcPos = rowPositions(dcs, topY);
    const fsPos = rowPositions(fileservers, fsY);

    const roleTheme = {
      dc_primary: { a: "#2563eb", b: "#1d4ed8", badge: t("topo_primary") },
      dc_replica: { a: "#0d9488", b: "#0f766e", badge: t("topo_replica") },
      fileserver: { a: "#7c3aed", b: "#6d28d9", badge: t("topo_fileserver") },
    };
    const ledColor = { online: "#22c55e", degraded: "#f59e0b", offline: "#ef4444" };
    const svcLabels = { ldap: "AD:389", dns: "DNS:53", cockpit: "Cockpit", api: "API:8760", smb: "SMB:445", ssh: "SSH:22" };

    const defs = `
      <defs>
        <linearGradient id="gPrimary" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0%" stop-color="#2563eb"/><stop offset="100%" stop-color="#1d4ed8"/>
        </linearGradient>
        <linearGradient id="gReplica" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0%" stop-color="#0d9488"/><stop offset="100%" stop-color="#0f766e"/>
        </linearGradient>
        <linearGradient id="gFs" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0%" stop-color="#7c3aed"/><stop offset="100%" stop-color="#6d28d9"/>
        </linearGradient>
        <marker id="arrBlue" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M0 1 L10 5 L0 9 z" fill="#0d9488"/>
        </marker>
        <marker id="arrViolet" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0 1 L10 5 L0 9 z" fill="#7c3aed"/>
        </marker>
        <filter id="cardShadow" x="-8%" y="-10%" width="116%" height="130%">
          <feDropShadow dx="0" dy="4" stdDeviation="6" flood-color="#0f172a" flood-opacity="0.16"/>
        </filter>
      </defs>`;

    let links = "";
    // Bidirectional AD/DRS replication arrows between consecutive DCs
    for (let i = 0; i < dcPos.length - 1; i++) {
      const a = dcPos[i];
      const b = dcPos[i + 1];
      const x1 = a.x + cardW + 4;
      const x2 = b.x - 4;
      const cy = a.y + cardH / 2;
      const okBoth = a.node.status !== "offline" && b.node.status !== "offline";
      const stroke = okBoth ? "#0d9488" : "#ef4444";
      links += `
        <line x1="${x1}" y1="${cy}" x2="${x2}" y2="${cy}" stroke="${stroke}" stroke-width="2.5"
              class="${okBoth ? "topo-link-drs" : ""}" marker-start="url(#arrBlue)" marker-end="url(#arrBlue)"/>
        <rect x="${(x1 + x2) / 2 - 34}" y="${cy - 19}" width="68" height="16" rx="8" fill="${stroke}" opacity="0.16"/>
        <text x="${(x1 + x2) / 2}" y="${cy - 7}" text-anchor="middle" font-size="9.5" font-weight="700" fill="${stroke}">AD · DRS</text>`;
    }

    // SMB / Domain Member links from Primary DC (or first DC) to each File Server
    if (dcPos.length && fsPos.length) {
      const anchor = dcPos[0];
      const ax = anchor.x + cardW / 2;
      const ay = anchor.y + cardH + 2;
      const busY = anchor.y + cardH + 40;
      links += `<line x1="${ax}" y1="${ay}" x2="${ax}" y2="${busY}" stroke="#7c3aed" stroke-width="2" opacity="0.7"/>`;
      fsPos.forEach((fp) => {
        const fx = fp.x + cardW / 2;
        const fy = fp.y - 4;
        const ok = fp.node.status !== "offline";
        const sc = ok ? "#7c3aed" : "#ef4444";
        links += `<path d="M ${ax} ${busY} L ${fx} ${busY} L ${fx} ${fy}" fill="none" stroke="${sc}" stroke-width="2"
                        stroke-dasharray="${ok ? "none" : "5 4"}" marker-end="url(#arrViolet)" opacity="0.85"/>`;
      });
      const midX = (ax + fsPos[0].x + cardW / 2) / 2;
      links += `
        <rect x="${midX - 42}" y="${busY - 18}" width="84" height="16" rx="8" fill="#7c3aed" opacity="0.14"/>
        <text x="${midX}" y="${busY - 6}" text-anchor="middle" font-size="9.5" font-weight="700" fill="#7c3aed">SMB · ADS</text>`;
    }

    const drawServerIcon = (role, x, y) => {
      if (role === "fileserver") {
        // Sleek drive-array vector icon
        return `
          <g transform="translate(${x},${y})" fill="none" stroke="#fff" stroke-width="1.6" stroke-linecap="round">
            <rect x="0" y="0" width="20" height="7" rx="2" fill="rgba(255,255,255,0.18)"/>
            <rect x="0" y="10" width="20" height="7" rx="2" fill="rgba(255,255,255,0.18)"/>
            <circle cx="4" cy="3.5" r="1" fill="#fff"/><circle cx="4" cy="13.5" r="1" fill="#fff"/>
            <line x1="8" y1="3.5" x2="16" y2="3.5"/><line x1="8" y1="13.5" x2="16" y2="13.5"/>
          </g>`;
      }
      // Rack server tower icon (+ tiny shield/crown dot for primary DC)
      return `
        <g transform="translate(${x},${y})" fill="none" stroke="#fff" stroke-width="1.5">
          <rect x="0" y="0" width="20" height="5" rx="1.5" fill="rgba(255,255,255,0.18)"/>
          <rect x="0" y="6.5" width="20" height="5" rx="1.5" fill="rgba(255,255,255,0.18)"/>
          <rect x="0" y="13" width="20" height="5" rx="1.5" fill="rgba(255,255,255,0.18)"/>
          <circle cx="16.5" cy="2.5" r="1" fill="#fff" stroke="none"/>
          <circle cx="16.5" cy="9" r="1" fill="#fff" stroke="none"/>
          <circle cx="16.5" cy="15.5" r="1" fill="#fff" stroke="none"/>
        </g>`;
    };

    const drawNode = ({ node, x, y }) => {
      const th = roleTheme[node.role] || roleTheme.dc_replica;
      const grad = node.role === "dc_primary" ? "url(#gPrimary)" : (node.role === "fileserver" ? "url(#gFs)" : "url(#gReplica)");
      const led = ledColor[node.status] || "#9ca3af";
      const svcs = Object.entries(node.services || {});
      const pillW = svcs.length > 2 ? 52 : 76;
      const pillGap = 4;
      const pillStart = x + (cardW - (svcs.length * pillW + Math.max(0, svcs.length - 1) * pillGap)) / 2;

      const pillsSvg = svcs.map(([k, up], i) => {
        const px = pillStart + i * (pillW + pillGap);
        const py = y + 92;
        const isStandby = !up && k === "api" && node.role === "dc_replica";
        const fill = up ? "rgba(34,197,94,0.16)" : (isStandby ? "rgba(100,116,139,0.15)" : "rgba(239,68,68,0.14)");
        const stroke = up ? "rgba(34,197,94,0.55)" : (isStandby ? "rgba(100,116,139,0.5)" : "rgba(239,68,68,0.5)");
        const fg = up ? "#16a34a" : (isStandby ? "#64748b" : "#dc2626");
        const label = isStandby ? "API:stby" : (svcLabels[k] || k);
        return `
          <rect x="${px}" y="${py}" width="${pillW}" height="22" rx="6" fill="${fill}" stroke="${stroke}" stroke-width="1"/>
          <text x="${px + pillW / 2}" y="${py + 14.5}" text-anchor="middle" font-size="9.5" font-weight="700" fill="${fg}">${escSvg(label)}</text>`;
      }).join("");

      const statusText = t(`st_${node.status}`) || node.status;
      const titleHref = node.role.startsWith("dc_") && node.services && node.services.cockpit && node.ip
        ? `https://${escSvg(node.ip)}:9090`
        : "";
      const body = `
        <g class="${titleHref ? "topo-node-link" : ""}">
          <rect class="node-shell" x="${x}" y="${y}" width="${cardW}" height="${cardH}" rx="12"
                fill="var(--card)" stroke="${node.status === "offline" ? "#ef4444" : "var(--border)"}" stroke-width="1.5" filter="url(#cardShadow)"/>
          <path d="M ${x} ${y + 12} Q ${x} ${y} ${x + 12} ${y} L ${x + cardW - 12} ${y} Q ${x + cardW} ${y} ${x + cardW} ${y + 12} L ${x + cardW} ${y + 38} L ${x} ${y + 38} Z"
                fill="${grad}"/>
          ${drawServerIcon(node.role, x + 12, y + 10)}
          <text x="${x + 40}" y="${y + 20}" font-size="13.5" font-weight="700" fill="#fff">${escSvg(node.name)}</text>
          <text x="${x + 40}" y="${y + 32}" font-size="9.5" font-weight="600" fill="rgba(255,255,255,0.88)">${escSvg(th.badge)}</text>
          <circle cx="${x + cardW - 16}" cy="${y + 19}" r="5" fill="${led}" class="${node.status === "online" ? "topo-led-on" : ""}"/>
          <text x="${x + 14}" y="${y + 59}" font-size="11" font-weight="600" fill="var(--fg)">${escSvg(node.ip || "—")}</text>
          <text x="${x + cardW - 14}" y="${y + 59}" text-anchor="end" font-size="10.5" font-weight="700" fill="${led}">${escSvg(statusText)}</text>
          <text x="${x + 14}" y="${y + 76}" font-size="9.8" fill="var(--muted)">${escSvg(node.fqdn)}</text>
          ${pillsSvg}
        </g>`;
      return titleHref ? `<a href="${titleHref}" target="_blank" rel="noopener">${body}</a>` : body;
    };

    const wsPill = wsCount > 0 ? `
      <g transform="translate(${svgW / 2 - 125}, ${footY})">
        <rect width="250" height="36" rx="18" fill="var(--card)" stroke="var(--border)" stroke-width="1.2"/>
        <circle cx="22" cy="18" r="5" fill="#3b82f6"/>
        <text x="36" y="22" font-size="11.5" font-weight="600" fill="var(--fg)">${escSvg(t("topo_workstations"))}: ${wsCount}</text>
      </g>` : "";

    const domainHdr = data.domain
      ? `<text x="${svgW / 2}" y="24" text-anchor="middle" font-size="11" font-weight="700" fill="var(--muted)" letter-spacing="0.06em">${escSvg(data.domain.toUpperCase())}</text>`
      : "";

    wrap.innerHTML = `<svg class="topo-svg" viewBox="0 0 ${svgW} ${svgH}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Infrastructure topology">${defs}${domainHdr}${links}${dcPos.map(drawNode).join("")}${fsPos.map(drawNode).join("")}${wsPill}</svg>`;
    renderServersTable(nodes);
  }

  function renderServersTable(nodes) {
    const tb = $("srv_tbody");
    if (!tb) return;
    tb.innerHTML = "";
    if (!nodes || !nodes.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 5;
      td.className = "muted";
      td.textContent = t("topo_empty");
      tr.appendChild(td);
      tb.appendChild(tr);
      return;
    }
    const roleLabel = {
      dc_primary: t("topo_primary"),
      dc_replica: t("topo_replica"),
      fileserver: t("topo_fileserver"),
    };
    const svcLabels = { ldap: "AD:389", dns: "DNS:53", cockpit: "Cockpit", api: "API:8760", smb: "SMB:445", ssh: "SSH:22" };
    nodes.forEach((n) => {
      const tr = document.createElement("tr");
      const tdHost = document.createElement("td");
      tdHost.innerHTML = `<strong>${escSvg(n.name)}</strong><div class="muted" style="font-size:11px;">${escSvg(n.fqdn || "")}</div>`;
      tr.appendChild(tdHost);

      const tdRole = document.createElement("td");
      tdRole.textContent = roleLabel[n.role] || n.role;
      tr.appendChild(tdRole);

      const tdIp = document.createElement("td");
      tdIp.textContent = n.ip || "—";
      tr.appendChild(tdIp);

      const tdSt = document.createElement("td");
      const stCls = n.status === "online" ? "ok" : (n.status === "degraded" ? "warn" : "err");
      const b = document.createElement("span");
      b.className = `badge ${stCls}`;
      b.textContent = t(`st_${n.status}`) || n.status;
      tdSt.appendChild(b);
      tr.appendChild(tdSt);

      const tdSvc = document.createElement("td");
      Object.entries(n.services || {}).forEach(([k, up]) => {
        const isStandby = !up && k === "api" && n.role === "dc_replica";
        const chip = document.createElement("span");
        chip.className = `svc-chip ${up ? "ok" : (isStandby ? "stby" : "err")}`;
        chip.textContent = isStandby ? "API:standby" : (svcLabels[k] || k);
        tdSvc.appendChild(chip);
      });
      tr.appendChild(tdSvc);

      tb.appendChild(tr);
    });
  }

  async function refreshTopology() {
    try {
      const res = await runBackend(["topology"]);
      renderTopology(res);
    } catch (e) {
      const wrap = $("topo_wrap");
      const msg = String(e.message || e);
      const hint = /permission|not allowed|superuser|auth/i.test(msg) ? t("topo_need_admin") : msg;
      if (wrap) wrap.innerHTML = `<div class="muted" style="padding:16px;text-align:center;">${escSvg(hint)}</div>`;
      const tb = $("srv_tbody");
      if (tb) tb.innerHTML = `<tr><td colspan="5" class="muted">${escSvg(hint)}</td></tr>`;
    }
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
    $("btn_refresh").addEventListener("click", () => { refreshStatus(); refreshTopology(); });
    $("btn_topo_refresh").addEventListener("click", refreshTopology);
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

    await Promise.all([refreshStatus(), refreshTopology()]);
  });
})();
