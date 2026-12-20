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

  const BACKEND = "/usr/share/cockpit/ad-directory/backend.py";
  const SUPPORTED_LANGS = ["en", "es"];
  let STATE = null;
  let I18N = {};
  let LANG_PREF = localStorage.getItem("linux_ad_gpo_lang") || "auto";
  let LANG = "en";
  const SELECTED_USERS = new Set();
  let LAST_BULK_CREDS = [];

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
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = t(el.dataset.i18n);
    });
    document.querySelectorAll("[data-i18n-ph]").forEach((el) => {
      el.placeholder = t(el.dataset.i18nPh);
    });
    document.querySelectorAll(".pw-toggle").forEach((btn) => {
      const shown = btn.getAttribute("aria-pressed") === "true";
      const lbl = t(shown ? "pw_hide" : "pw_show");
      btn.setAttribute("aria-label", lbl);
      btn.title = lbl;
    });
    if ($("lang_select")) $("lang_select").value = LANG_PREF;
    if (STATE) renderAll();
  }

  function showToast(msg, isErr = false, opts = {}) {
    const elToast = $("toast");
    const sticky = Boolean(isErr || opts.sticky);
    elToast.innerHTML = "";
    const span = document.createElement("span");
    span.className = "toast-msg";
    span.textContent = msg;
    elToast.appendChild(span);
    if (opts.copyValue) {
      const btnCopy = document.createElement("button");
      btnCopy.type = "button";
      btnCopy.className = "toast-btn";
      btnCopy.textContent = LANG === "es" ? "Copiar" : "Copy";
      btnCopy.addEventListener("click", () => {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(String(opts.copyValue)).catch(() => {});
        }
        btnCopy.textContent = LANG === "es" ? "Copiado" : "Copied";
      });
      elToast.appendChild(btnCopy);
    }
    if (sticky) {
      const btnClose = document.createElement("button");
      btnClose.type = "button";
      btnClose.className = "toast-btn";
      btnClose.setAttribute("aria-label", LANG === "es" ? "Cerrar" : "Close");
      btnClose.textContent = "×";
      btnClose.addEventListener("click", () => { elToast.className = "toast"; });
      elToast.appendChild(btnClose);
    }
    elToast.className = `toast show${isErr ? " err" : ""}`;
    clearTimeout(showToast._tmr);
    if (!sticky) {
      showToast._tmr = setTimeout(() => { elToast.className = "toast"; }, 3600);
    }
  }

  function callBackend(action, payload = null) {
    return new Promise((resolve, reject) => {
      const proc = cockpit.spawn(["python3", BACKEND, action], { superuser: "require", err: "message" });
      if (payload !== null) {
        proc.input(JSON.stringify(payload));
      }
      proc.done((stdout) => {
        try {
          const data = JSON.parse(stdout || "{}");
          if (data.ok === false) {
            reject(new Error(data.error || "Operation failed"));
          } else {
            resolve(data);
          }
        } catch (err) {
          reject(new Error(`Invalid backend JSON: ${err.message}`));
        }
      }).fail((err) => {
        reject(new Error(err.message || String(err)));
      });
    });
  }

  function closeModal() {
    $("modal_backdrop").classList.add("is-hidden");
    $("modal_body").innerHTML = "";
    $("modal_foot").innerHTML = "";
  }

  function openModal(title, bodyEl, buttons) {
    $("modal_title").textContent = title;
    const body = $("modal_body");
    const foot = $("modal_foot");
    body.innerHTML = "";
    foot.innerHTML = "";
    body.appendChild(bodyEl);
    let busy = false;
    const footerBtns = [];
    buttons.forEach((b) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `btn ${b.cls || ""}`.trim();
      btn.textContent = b.label;
      btn.addEventListener("click", async () => {
        if (busy) return;
        const ret = b.onClick && b.onClick();
        if (ret && typeof ret.then === "function") {
          busy = true;
          footerBtns.forEach((x) => { x.disabled = true; });
          try {
            await ret;
          } finally {
            busy = false;
            footerBtns.forEach((x) => { x.disabled = false; });
          }
        }
      });
      footerBtns.push(btn);
      foot.appendChild(btn);
    });
    $("modal_backdrop").classList.remove("is-hidden");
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

  function populateSelect(sel, options, firstLabel = null, keepValue = true) {
    const prev = keepValue ? sel.value : "";
    sel.innerHTML = "";
    if (firstLabel !== null) {
      sel.appendChild(el("option", { value: "", text: firstLabel }));
    }
    options.forEach((o) => {
      sel.appendChild(el("option", { value: o.value, text: o.label }));
    });
    if (keepValue && prev) sel.value = prev;
  }

  function ouOptions(includeRoot = false) {
    const list = (STATE?.ous || []).filter((o) => !o.protected).map((o) => ({
      value: o.rel_dn,
      label: `${"— ".repeat(o.depth || 0)}${o.rel_dn}`,
    }));
    if (includeRoot) list.unshift({ value: "", label: t("domain_root") });
    return list;
  }

  function groupOptions() {
    return (STATE?.groups || []).filter((g) => !g.is_system).map((g) => ({ value: g.name, label: g.name }));
  }

  function updateBatchBar() {
    const bar = $("batch_bar");
    if (SELECTED_USERS.size === 0) {
      bar.classList.add("is-hidden");
    } else {
      bar.classList.remove("is-hidden");
      $("batch_count").textContent = t("selected_count", { n: SELECTED_USERS.size });
    }
  }

  function renderPolicyBar() {
    const p = STATE.password_policy || {};
    const profKey = p.profile === "strict" ? "policy_strict" : (p.profile === "relaxed" ? "policy_relaxed" : "policy_custom");
    $("policy_bar").textContent = t("policy_summary", {
      profile: t(profKey),
      min: p.min_length ?? "-",
      cx: p.complexity ?? "-",
      age: p.max_pwd_age ?? "-",
      lock: p.lockout_threshold ?? "-",
    });
  }

  const TABLE_VIEW = {
    users: { sort: "username", dir: 1, page: 1, pageSize: 25 },
    groups: { sort: "name", dir: 1, page: 1, pageSize: 25 },
    computers: { sort: "name", dir: 1, page: 1, pageSize: 25 },
  };

  function updateSortHeaders(tableKey) {
    const view = TABLE_VIEW[tableKey];
    document.querySelectorAll(`th.sortable[data-table="${tableKey}"]`).forEach((th) => {
      th.classList.remove("sort-asc", "sort-desc");
      if (th.dataset.sort === view.sort) {
        th.classList.add(view.dir === 1 ? "sort-asc" : "sort-desc");
      }
    });
  }

  function sortAndPaginate(tableKey, items, getVal, pagerId, onRender) {
    const view = TABLE_VIEW[tableKey];
    const sorted = items.slice().sort((a, b) => {
      const av = getVal(a, view.sort);
      const bv = getVal(b, view.sort);
      if (typeof av === "number" && typeof bv === "number") return (av - bv) * view.dir;
      return String(av ?? "").localeCompare(String(bv ?? ""), undefined, { numeric: true, sensitivity: "base" }) * view.dir;
    });
    const total = sorted.length;
    const ps = view.pageSize > 0 ? view.pageSize : (total || 1);
    const totalPages = Math.max(1, Math.ceil(total / ps));
    if (view.page > totalPages) view.page = totalPages;
    if (view.page < 1) view.page = 1;
    const start = (view.page - 1) * ps;
    const pageItems = view.pageSize > 0 ? sorted.slice(start, start + ps) : sorted;

    updateSortHeaders(tableKey);
    const pager = $(pagerId);
    if (pager) {
      pager.innerHTML = "";
      if (total > 0) {
        const from = start + 1;
        const to = Math.min(total, view.pageSize > 0 ? start + ps : total);
        const info = el("span", { text: t("pager_range", { from, to, total }) });
        const controls = el("div", { class: "pager-controls" });
        const selSize = el("select", {});
        [25, 50, 100, 0].forEach((n) => {
          const opt = el("option", { value: String(n), text: n === 0 ? t("pager_all") : String(n) });
          if (view.pageSize === n) opt.selected = true;
          selSize.appendChild(opt);
        });
        selSize.addEventListener("change", () => {
          view.pageSize = Number(selSize.value);
          view.page = 1;
          onRender();
        });
        controls.appendChild(selSize);

        if (totalPages > 1) {
          const mkBtn = (label, target, disabled, active) => {
            const b = el("button", { class: `btn sm${active ? " active" : ""}`, type: "button", text: label });
            b.disabled = Boolean(disabled);
            if (!disabled && !active) {
              b.addEventListener("click", () => { view.page = target; onRender(); });
            }
            return b;
          };
          controls.appendChild(mkBtn(t("pager_prev"), view.page - 1, view.page <= 1, false));
          const winStart = Math.max(1, view.page - 2);
          const winEnd = Math.min(totalPages, winStart + 4);
          for (let p = Math.max(1, winEnd - 4); p <= winEnd; p++) {
            controls.appendChild(mkBtn(String(p), p, false, p === view.page));
          }
          controls.appendChild(mkBtn(t("pager_next"), view.page + 1, view.page >= totalPages, false));
        }
        pager.append(info, controls);
      }
    }
    return pageItems;
  }

  function renderUsers() {
    const q = ($("u_search").value || "").trim().toLowerCase();
    const fOu = $("u_filter_ou").value;
    const fGrp = $("u_filter_group").value;
    const fSt = $("u_filter_status").value;

    const filtered = (STATE.users || []).filter((u) => {
      if (fOu && u.ou_rel !== fOu) return false;
      if (fGrp && !(u.groups || []).includes(fGrp)) return false;
      if (fSt === "enabled" && !u.enabled) return false;
      if (fSt === "disabled" && u.enabled) return false;
      if (fSt === "restricted" && !(u.workstations || []).length) return false;
      if (fSt === "unrestricted" && (u.workstations || []).length) return false;
      if (q) {
        const hay = `${u.username} ${u.display_name} ${u.ou_rel} ${(u.workstations || []).join(" ")} ${(u.groups || []).join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const tbody = $("users_tbody");
    tbody.innerHTML = "";
    if (!filtered.length) {
      tbody.appendChild(el("tr", {}, [el("td", { colspan: "7", class: "empty", text: "-" })]));
      return;
    }

    const pageUsers = sortAndPaginate("users", filtered, (u, col) => {
      if (col === "workstations") return (u.workstations || []).join(", ");
      if (col === "enabled") return u.enabled ? 1 : 0;
      return u[col] || "";
    }, "users_pager", renderUsers);

    pageUsers.forEach((u) => {
      const chk = el("input", { type: "checkbox" });
      chk.checked = SELECTED_USERS.has(u.username);
      chk.disabled = u.protected;
      chk.addEventListener("change", () => {
        if (chk.checked) SELECTED_USERS.add(u.username);
        else SELECTED_USERS.delete(u.username);
        updateBatchBar();
      });

      const grpWrap = el("div", {}, (u.groups || []).map((g) => el("span", { class: "pill", text: g })));
      const wsText = (u.workstations || []).length ? u.workstations.join(", ") : t("any_pc");
      const stNodes = [el("span", { class: `badge ${u.enabled ? "ok" : "err"}`, text: u.enabled ? t("enabled") : t("disabled") })];
      if (u.pwd_must_change && u.enabled) {
        stNodes.push(" ", el("span", { class: "badge warn", text: t("pwd_must_change_badge") }));
      }

      const actions = el("div", { class: "row-actions" }, [
        el("button", { class: "btn sm", type: "button", text: t("btn_edit"), onclick: () => openUserModal(u) }),
        el("button", { class: "btn sm", type: "button", text: t("btn_password"), onclick: () => openResetPwModal(u.username) }),
      ]);
      if (!u.protected) {
        actions.appendChild(el("button", {
          class: "btn sm", type: "button", text: u.enabled ? t("batch_disable") : t("batch_enable"),
          onclick: async () => {
            try {
              const res = await callBackend("set-enabled", { username: u.username, enabled: !u.enabled });
              showToast(res.message);
              await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        }));
        actions.appendChild(el("button", {
          class: "btn sm danger", type: "button", text: t("btn_delete"),
          onclick: async () => {
            if (!window.confirm(t("confirm_delete_user", { name: u.username }))) return;
            try {
              const res = await callBackend("delete-user", { username: u.username });
              showToast(res.message);
              SELECTED_USERS.delete(u.username);
              await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        }));
      }

      const subText = u.uid_number ? `${u.display_name} · UID ${u.uid_number}` : u.display_name;
      const nameRow = [el("strong", { text: u.username })];
      if (u.has_photo) {
        nameRow.push(" ", el("span", { class: "photo-dot", title: t("has_photo_tip"), text: t("badge_photo") }));
      }
      tbody.appendChild(el("tr", {}, [
        el("td", {}, [chk]),
        el("td", {}, [el("div", { class: "user-name-line" }, nameRow), el("div", { class: "hint", text: subText })]),
        el("td", { text: u.ou_rel }),
        el("td", {}, [grpWrap]),
        el("td", { text: wsText }),
        el("td", {}, stNodes),
        el("td", {}, [actions]),
      ]));
    });
    updateBatchBar();
  }

  function renderGroups() {
    const showSys = $("g_show_system").checked;
    const q = ($("g_search") ? $("g_search").value : "").trim().toLowerCase();
    const list = (STATE.groups || []).filter((g) => {
      if (!showSys && g.is_system) return false;
      if (q) {
        const hay = `${g.name} ${g.ou_rel} ${g.description || ""} ${(g.members || []).join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    const tbody = $("groups_tbody");
    tbody.innerHTML = "";
    const pageGroups = sortAndPaginate("groups", list, (g, col) => {
      if (col === "member_count") return Number(g.member_count || 0);
      return g[col] || "";
    }, "groups_pager", renderGroups);
    if (!pageGroups.length) {
      tbody.appendChild(el("tr", {}, [el("td", { colspan: "5", class: "empty", text: "-" })]));
      return;
    }
    pageGroups.forEach((g) => {
      const actions = el("div", { class: "row-actions" }, [
        el("button", { class: "btn sm", type: "button", text: t("btn_members"), onclick: () => openGroupMembersModal(g) }),
      ]);
      if (!g.protected) {
        actions.appendChild(el("button", {
          class: "btn sm danger", type: "button", text: t("btn_delete"),
          onclick: async () => {
            if (!window.confirm(t("confirm_delete_group", { name: g.name }))) return;
            try {
              const res = await callBackend("delete-group", { name: g.name });
              showToast(res.message);
              await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        }));
      }
      const gNameCell = [el("strong", { text: g.name })];
      if (g.gid_number) gNameCell.push(" ", el("span", { class: "pill", text: `GID ${g.gid_number}` }));
      tbody.appendChild(el("tr", {}, [
        el("td", {}, gNameCell),
        el("td", { text: g.ou_rel }),
        el("td", { text: g.description || "-" }),
        el("td", { text: `${g.member_count} (${(g.members || []).slice(0, 5).join(", ")}${g.member_count > 5 ? "…" : ""})` }),
        el("td", {}, [actions]),
      ]));
    });
  }

  function renderOUs() {
    const tbody = $("ous_tbody");
    tbody.innerHTML = "";
    (STATE.ous || []).forEach((o) => {
      const actions = el("div", { class: "row-actions" });
      if (!o.protected) {
        actions.appendChild(el("button", {
          class: "btn sm danger", type: "button", text: t("btn_delete"),
          onclick: async () => {
            if (!window.confirm(t("confirm_delete_ou", { name: o.rel_dn }))) return;
            try {
              const res = await callBackend("delete-ou", { ou_rel: o.rel_dn, force: false });
              showToast(res.message);
              await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        }));
      } else {
        actions.appendChild(el("span", { class: "badge", text: t("protected") }));
      }
      tbody.appendChild(el("tr", {}, [
        el("td", { text: `${"— ".repeat(o.depth || 0)}${o.name}` }),
        el("td", {}, [el("code", { text: o.rel_dn })]),
        el("td", { text: String(o.object_count || 0) }),
        el("td", { text: o.description || "-" }),
        el("td", {}, [actions]),
      ]));
    });
  }

  function renderComputers() {
    const q = ($("c_search") ? $("c_search").value : "").trim().toLowerCase();
    const list = (STATE.computers || []).filter((c) => {
      if (!q) return true;
      const hay = `${c.name} ${c.dns_host || ""} ${c.ou_rel || ""} ${c.os || ""}`.toLowerCase();
      return hay.includes(q);
    });
    const tbody = $("computers_tbody");
    tbody.innerHTML = "";
    const pageComputers = sortAndPaginate("computers", list, (c, col) => {
      if (col === "enabled") return c.enabled ? 1 : 0;
      return c[col] || "";
    }, "computers_pager", renderComputers);
    if (!pageComputers.length) {
      tbody.appendChild(el("tr", {}, [el("td", { colspan: "6", class: "empty", text: "-" })]));
      return;
    }
    pageComputers.forEach((c) => {
      const actions = el("div", { class: "row-actions" });
      if (!c.is_dc) {
        actions.appendChild(el("button", { class: "btn sm", type: "button", text: t("btn_move"), onclick: () => openMoveComputerModal(c) }));
        actions.appendChild(el("button", {
          class: `btn sm${c.enabled ? " danger" : ""}`, type: "button",
          text: c.enabled ? t("batch_disable") : t("batch_enable"),
          onclick: async () => {
            if (c.enabled && !window.confirm(t("confirm_disable_computer", { name: c.name }))) return;
            try {
              const res = await callBackend("set-computer-enabled", { name: c.name, enabled: !c.enabled });
              showToast(res.message);
              await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        }));
        actions.appendChild(el("button", {
          class: "btn sm danger", type: "button", text: t("btn_delete"),
          onclick: async () => {
            const targetLow = String(c.name || "").toLowerCase();
            const refs = (STATE.users || [])
              .filter((u) => (u.workstations || []).some((w) => String(w).toLowerCase() === targetLow))
              .map((u) => u.username);
            const promptMsg = refs.length
              ? t("confirm_delete_computer_refs", {
                  name: c.name,
                  count: refs.length,
                  list: refs.slice(0, 10).join(", ") + (refs.length > 10 ? "…" : ""),
                })
              : t("confirm_delete_computer", { name: c.name });
            if (!window.confirm(promptMsg)) return;
            try {
              const res = await callBackend("delete-computer", { name: c.name });
              showToast(res.message);
              await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        }));
      } else {
        actions.appendChild(el("span", { class: "badge ok", text: "DC" }));
      }
      tbody.appendChild(el("tr", {}, [
        el("td", {}, [el("strong", { text: c.name })]),
        el("td", { text: c.dns_host || "-" }),
        el("td", { text: c.ou_rel }),
        el("td", { text: c.os || "-" }),
        el("td", {}, [el("span", { class: `badge ${c.enabled ? "ok" : "err"}`, text: c.enabled ? t("enabled") : t("disabled") })]),
        el("td", {}, [actions]),
      ]));
    });
  }

  function renderAll() {
    $("domain_badge").textContent = STATE.domain || "-";
    const sb = $("samba_badge");
    sb.textContent = STATE.samba_active ? t("samba_active") : t("samba_inactive");
    sb.className = `badge ${STATE.samba_active ? "ok" : "err"}`;

    $("cnt_users").textContent = String((STATE.users || []).length);
    $("cnt_groups").textContent = String((STATE.groups || []).filter((g) => !g.is_system).length);
    $("cnt_ous").textContent = String((STATE.ous || []).length);
    $("cnt_computers").textContent = String((STATE.computers || []).length);

    populateSelect($("u_filter_ou"), ouOptions(false), t("all_ous"));
    populateSelect($("u_filter_group"), groupOptions(), t("all_groups"));
    populateSelect($("bulk_default_ou"), ouOptions(false), "CN=Users");
    populateSelect($("bulk_default_group"), groupOptions(), t("bulk_none"));
    populateSelect($("g_new_ou"), ouOptions(false), "CN=Users");
    populateSelect($("ou_new_parent"), ouOptions(false), t("domain_root"));
    if ($("g_new_gid") && STATE?.rfc2307?.next_gid) {
      $("g_new_gid").placeholder = String(STATE.rfc2307.next_gid);
    }

    renderPolicyBar();
    renderUsers();
    renderGroups();
    renderOUs();
    renderComputers();
  }

  function createGroupPicker(initialGroups = []) {
    const selected = [];
    const seen = new Set();
    (initialGroups || []).forEach((g) => {
      const clean = String(g || "").trim();
      if (clean && clean.toLowerCase() !== "domain users" && !seen.has(clean.toLowerCase())) {
        seen.add(clean.toLowerCase());
        selected.push(clean);
      }
    });

    const wrap = el("div", { class: "group-picker" });
    const chipBox = el("div", { class: "chip-list" });
    const inp = el("input", { type: "text", placeholder: t("ph_search_groups"), autocomplete: "off" });
    const drop = el("div", { class: "picker-dropdown is-hidden" });

    const renderChips = () => {
      chipBox.innerHTML = "";
      if (!selected.length) {
        chipBox.appendChild(el("span", { class: "hint", text: t("grp_none_selected") }));
        return;
      }
      selected.forEach((name, idx) => {
        chipBox.appendChild(el("span", { class: "chip" }, [
          name,
          el("button", {
            type: "button",
            text: "×",
            onclick: () => {
              selected.splice(idx, 1);
              seen.delete(name.toLowerCase());
              renderChips();
              if (!drop.classList.contains("is-hidden")) renderDropdown();
            },
          }),
        ]));
      });
    };

    const availableGroups = () => (STATE?.groups || [])
      .filter((g) => !g.is_system && g.name.toLowerCase() !== "domain users");

    const addGroup = (name) => {
      const clean = String(name || "").trim();
      if (!clean || seen.has(clean.toLowerCase())) return;
      seen.add(clean.toLowerCase());
      selected.push(clean);
      inp.value = "";
      renderChips();
      renderDropdown();
    };

    let currentMatches = [];
    const renderDropdown = () => {
      const q = inp.value.trim().toLowerCase();
      currentMatches = availableGroups()
        .filter((g) => !seen.has(g.name.toLowerCase()))
        .filter((g) => !q || g.name.toLowerCase().includes(q) || (g.description || "").toLowerCase().includes(q))
        .slice(0, 25);
      drop.innerHTML = "";
      if (!currentMatches.length) {
        drop.appendChild(el("div", { class: "picker-empty", text: t("no_matching_groups") }));
      } else {
        currentMatches.forEach((g) => {
          const row = el("div", { class: "picker-item" }, [
            el("span", { text: g.name }),
            g.description ? el("span", { class: "picker-item-desc", text: g.description }) : null,
          ]);
          row.addEventListener("mousedown", (ev) => {
            ev.preventDefault();
            addGroup(g.name);
            inp.focus();
          });
          drop.appendChild(row);
        });
      }
      drop.classList.remove("is-hidden");
    };

    inp.addEventListener("focus", renderDropdown);
    inp.addEventListener("input", renderDropdown);
    inp.addEventListener("blur", () => setTimeout(() => drop.classList.add("is-hidden"), 120));
    inp.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        if (currentMatches.length) addGroup(currentMatches[0].name);
      } else if (ev.key === "Escape") {
        drop.classList.add("is-hidden");
      } else if (ev.key === "Backspace" && !inp.value && selected.length) {
        const last = selected.pop();
        seen.delete(last.toLowerCase());
        renderChips();
        renderDropdown();
      }
    });

    renderChips();
    wrap.append(chipBox, inp, drop);
    return { element: wrap, getValues: () => [...selected] };
  }

  const EYE_SVG_OPEN = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z"/><circle cx="12" cy="12" r="3"/></svg>';
  const EYE_SVG_OFF = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17.94 17.94A10.94 10.94 0 0 1 12 19c-7 0-11-7-11-7a21.8 21.8 0 0 1 5.06-5.94"/><path d="M9.9 4.24A10.94 10.94 0 0 1 12 5c7 0 11 7 11 7a21.8 21.8 0 0 1-3.17 4.26"/><path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>';

  function wrapPasswordInput(inp) {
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
    if (inp.parentNode) {
      inp.parentNode.insertBefore(wrap, inp);
    }
    wrap.append(inp, btn);
    return wrap;
  }

  function createWorkstationPicker(initialWorkstations = []) {
    const selected = [];
    const seen = new Set();
    const validHostRe = /^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$/;
    (initialWorkstations || []).forEach((w) => {
      const clean = String(w || "").trim().toUpperCase();
      if (clean && !seen.has(clean.toLowerCase())) {
        seen.add(clean.toLowerCase());
        selected.push(clean);
      }
    });

    const wrap = el("div", { class: "group-picker ws-picker" });
    const chipBox = el("div", { class: "chip-list" });
    const inp = el("input", { type: "text", placeholder: t("ph_search_workstations"), autocomplete: "off" });
    const drop = el("div", { class: "picker-dropdown is-hidden" });

    const renderChips = () => {
      chipBox.innerHTML = "";
      if (!selected.length) {
        chipBox.appendChild(el("span", { class: "hint", text: t("ws_none_selected") }));
        return;
      }
      selected.forEach((name, idx) => {
        chipBox.appendChild(el("span", { class: "chip" }, [
          name,
          el("button", {
            type: "button",
            text: "×",
            onclick: () => {
              selected.splice(idx, 1);
              seen.delete(name.toLowerCase());
              renderChips();
              if (!drop.classList.contains("is-hidden")) renderDropdown();
            },
          }),
        ]));
      });
    };

    const availableComputers = () => (STATE?.computers || []).filter((c) => !c.is_dc);

    const addWorkstation = (name) => {
      const clean = String(name || "").trim().toUpperCase();
      if (!clean || !validHostRe.test(clean) || seen.has(clean.toLowerCase())) return;
      seen.add(clean.toLowerCase());
      selected.push(clean);
      inp.value = "";
      renderChips();
      renderDropdown();
    };

    let currentMatches = [];
    const renderDropdown = () => {
      const rawQ = inp.value.trim();
      const q = rawQ.toLowerCase();
      currentMatches = availableComputers()
        .filter((c) => !seen.has(String(c.name || "").toLowerCase()))
        .filter((c) => !q
          || String(c.name || "").toLowerCase().includes(q)
          || String(c.dns_host || "").toLowerCase().includes(q)
          || String(c.ou_rel || "").toLowerCase().includes(q))
        .slice(0, 25);
      drop.innerHTML = "";
      currentMatches.forEach((c) => {
        const sub = c.ou_rel || c.dns_host || "";
        const row = el("div", { class: "picker-item" }, [
          el("span", { text: c.name }),
          sub ? el("span", { class: "picker-item-desc", text: sub }) : null,
        ]);
        row.addEventListener("mousedown", (ev) => {
          ev.preventDefault();
          addWorkstation(c.name);
          inp.focus();
        });
        drop.appendChild(row);
      });
      const exactMatch = currentMatches.some((c) => String(c.name || "").toLowerCase() === q);
      if (rawQ && validHostRe.test(rawQ) && !exactMatch && !seen.has(q)) {
        const customName = rawQ.toUpperCase();
        const customRow = el("div", { class: "picker-item" }, [
          el("span", { text: t("ws_add_custom", { name: customName }) }),
        ]);
        customRow.addEventListener("mousedown", (ev) => {
          ev.preventDefault();
          addWorkstation(customName);
          inp.focus();
        });
        drop.appendChild(customRow);
      } else if (!currentMatches.length) {
        drop.appendChild(el("div", { class: "picker-empty", text: t("no_matching_workstations") }));
      }
      drop.classList.remove("is-hidden");
    };

    inp.addEventListener("focus", renderDropdown);
    inp.addEventListener("input", renderDropdown);
    inp.addEventListener("blur", () => setTimeout(() => drop.classList.add("is-hidden"), 120));
    inp.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        if (currentMatches.length) addWorkstation(currentMatches[0].name);
        else if (inp.value.trim()) addWorkstation(inp.value.trim());
      } else if (ev.key === "Escape") {
        drop.classList.add("is-hidden");
      } else if (ev.key === "Backspace" && !inp.value && selected.length) {
        const last = selected.pop();
        seen.delete(last.toLowerCase());
        renderChips();
        renderDropdown();
      }
    });

    renderChips();
    wrap.append(chipBox, inp, drop);
    return { element: wrap, getValues: () => [...selected] };
  }

  function userInitials(user, fallbackName = "") {
    const src = (user?.display_name || `${user?.given_name || ""} ${user?.surname || ""}` || user?.username || fallbackName || "?").trim();
    const parts = src.split(/[\s._-]+/).filter(Boolean);
    if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
    return src.slice(0, 2).toUpperCase() || "?";
  }

  function resizeImageToSquareJpeg(file, size = 256, maxBytes = 95000) {
    return new Promise((resolve, reject) => {
      if (!file || !file.type || !file.type.startsWith("image/")) {
        reject(new Error(t("err_photo_invalid")));
        return;
      }
      const reader = new FileReader();
      reader.onerror = () => reject(new Error(t("err_photo_read")));
      reader.onload = () => {
        const img = new Image();
        img.onerror = () => reject(new Error(t("err_photo_invalid")));
        img.onload = () => {
          const canvas = document.createElement("canvas");
          canvas.width = size;
          canvas.height = size;
          const ctx = canvas.getContext("2d");
          if (!ctx) {
            reject(new Error(t("err_photo_read")));
            return;
          }
          ctx.fillStyle = "#ffffff";
          ctx.fillRect(0, 0, size, size);
          const side = Math.min(img.naturalWidth || img.width, img.naturalHeight || img.height);
          const sx = Math.max(0, Math.floor(((img.naturalWidth || img.width) - side) / 2));
          const sy = Math.max(0, Math.floor(((img.naturalHeight || img.height) - side) / 2));
          ctx.drawImage(img, sx, sy, side, side, 0, 0, size, size);

          let dataUrl = "";
          let b64 = "";
          for (const q of [0.86, 0.74, 0.62, 0.5]) {
            dataUrl = canvas.toDataURL("image/jpeg", q);
            b64 = dataUrl.split(",", 2)[1] || "";
            const estBytes = Math.ceil((b64.length * 3) / 4);
            if (estBytes <= maxBytes) {
              resolve({ dataUrl, b64, bytes: estBytes });
              return;
            }
          }
          reject(new Error(t("err_photo_too_large")));
        };
        img.src = String(reader.result || "");
      };
      reader.readAsDataURL(file);
    });
  }

  function openUserModal(user = null) {
    const isEdit = Boolean(user);
    const wrap = el("div", { class: "modal-body" });

    // Profile photo (AD thumbnailPhoto — standard 256x256 JPEG <= 100 KB)
    let photoState = "unchanged"; // "unchanged" | "set" | "clear"
    let photoB64 = "";
    const avatarBox = el("div", { class: "avatar-preview" });
    const avatarInitials = el("span", { class: "avatar-initials", text: userInitials(user) });
    const avatarImg = el("img", { class: "avatar-img is-hidden", alt: "Profile photo" });
    avatarBox.append(avatarInitials, avatarImg);

    const fileInput = el("input", { type: "file", accept: "image/jpeg,image/png,image/webp", class: "is-hidden" });
    const btnUploadPhoto = el("button", {
      class: "btn sm", type: "button", text: t("btn_upload_photo"),
      onclick: () => fileInput.click(),
    });
    const btnRemovePhoto = el("button", {
      class: "btn sm danger", type: "button", text: t("btn_remove_photo"),
      onclick: () => {
        photoState = "clear";
        photoB64 = "";
        avatarImg.src = "";
        avatarImg.classList.add("is-hidden");
        avatarInitials.classList.remove("is-hidden");
        btnRemovePhoto.disabled = true;
      },
    });
    btnRemovePhoto.disabled = !(isEdit && user?.has_photo);

    fileInput.addEventListener("change", async () => {
      const f = fileInput.files && fileInput.files[0];
      fileInput.value = "";
      if (!f) return;
      try {
        const res = await resizeImageToSquareJpeg(f, 256, 95000);
        photoState = "set";
        photoB64 = res.b64;
        avatarImg.src = res.dataUrl;
        avatarImg.classList.remove("is-hidden");
        avatarInitials.classList.add("is-hidden");
        btnRemovePhoto.disabled = false;
      } catch (err) {
        showToast(err.message || t("err_photo_invalid"), true);
      }
    });

    if (isEdit && user?.has_photo) {
      callBackend("get-user-photo", { username: user.username }).then((res) => {
        if (photoState !== "unchanged") return;
        if (res?.has_photo && res.photo_b64) {
          avatarImg.src = `data:${res.mime || "image/jpeg"};base64,${res.photo_b64}`;
          avatarImg.classList.remove("is-hidden");
          avatarInitials.classList.add("is-hidden");
          btnRemovePhoto.disabled = false;
        }
      }).catch(() => {});
    }

    const photoRow = el("div", { class: "avatar-editor" }, [
      avatarBox,
      el("div", { class: "avatar-editor-meta" }, [
        el("div", { class: "avatar-editor-title", text: t("fld_profile_photo") }),
        el("div", { class: "hint", text: t("hint_profile_photo") }),
        el("div", { class: "row-actions", style: "margin-top:6px;margin-bottom:0;" }, [btnUploadPhoto, btnRemovePhoto, fileInput]),
      ]),
    ]);

    const inUser = el("input", { type: "text", value: user?.username || "", placeholder: "j.doe" });
    inUser.disabled = isEdit;
    const inGiven = el("input", { type: "text", value: user?.given_name || "" });
    const inSur = el("input", { type: "text", value: user?.surname || "" });
    if (!isEdit) {
      const updateInit = () => {
        avatarInitials.textContent = userInitials(
          { given_name: inGiven.value, surname: inSur.value, username: inUser.value },
        );
      };
      inUser.addEventListener("input", updateInit);
      inGiven.addEventListener("input", updateInit);
      inSur.addEventListener("input", updateInit);
    }
    const inPw = el("input", { type: "password", placeholder: t("fld_password_auto_ph") });
    const pwWrap = wrapPasswordInput(inPw);
    const selOu = el("select");
    populateSelect(selOu, ouOptions(false), "CN=Users", false);
    if (user?.ou_rel) selOu.value = user.ou_rel;
    const grpPicker = createGroupPicker(user?.groups || []);
    const wsPicker = createWorkstationPicker(user?.workstations || []);
    const inMail = el("input", { type: "text", value: user?.mail || "" });

    const rfc = STATE?.rfc2307 || { next_uid: 10000, domain_users_gid: 10000 };
    const inUid = el("input", { type: "number", min: "1000", value: user?.uid_number ?? "", placeholder: String(rfc.next_uid) });
    const inGid = el("input", { type: "number", min: "1000", value: user?.gid_number ?? "", placeholder: String(rfc.domain_users_gid) });
    const inUnixHome = el("input", { type: "text", value: user?.unix_home || "", placeholder: `/home/${user?.username || "j.doe"}` });
    const inShell = el("input", { type: "text", value: user?.login_shell || "", placeholder: "/bin/bash" });
    const btnAutoUnix = el("button", {
      class: "btn sm", type: "button", text: t("btn_auto_rfc2307"),
      onclick: () => {
        const uName = inUser.value.trim() || "user";
        if (!inUid.value) inUid.value = String(rfc.next_uid);
        if (!inGid.value) inGid.value = String(rfc.domain_users_gid);
        if (!inUnixHome.value) inUnixHome.value = `/home/${uName}`;
        if (!inShell.value) inShell.value = "/bin/bash";
      },
    });
    const unixDetails = el("details", { class: "unix-details" }, [
      el("summary", { text: t("sec_rfc2307") }),
      el("div", { class: "unix-grid" }, [
        el("label", {}, [t("fld_uid_number"), inUid]),
        el("label", {}, [t("fld_gid_number"), inGid]),
        el("label", {}, [t("fld_unix_home"), inUnixHome]),
        el("label", {}, [t("fld_login_shell"), inShell]),
      ]),
      el("div", { class: "row-actions", style: "margin-top:8px;margin-bottom:0;" }, [btnAutoUnix]),
    ]);
    if (user?.uid_number || user?.gid_number || user?.unix_home || user?.login_shell) {
      unixDetails.open = true;
    }

    wrap.append(
      photoRow,
      el("label", {}, [t("fld_username"), inUser]),
      el("label", {}, [t("fld_first_name"), inGiven]),
      el("label", {}, [t("fld_last_name"), inSur]),
      ...(isEdit ? [] : [el("label", {}, [t("fld_password_auto"), pwWrap])]),
      el("label", {}, [t("col_ou"), selOu]),
      el("label", {}, [t("fld_groups_picker"), grpPicker.element]),
      el("label", {}, [t("fld_allowed_ws"), wsPicker.element]),
      el("label", {}, [t("fld_email"), inMail]),
      unixDetails,
    );

    openModal(isEdit ? `${t("btn_edit")}: ${user.username}` : t("btn_new_user"), wrap, [
      { label: t("btn_cancel"), onClick: closeModal },
      {
        label: t("btn_save"), cls: "primary",
        onClick: async () => {
          const payload = {
            username: inUser.value.trim(),
            given_name: inGiven.value.trim(),
            surname: inSur.value.trim(),
            ou_rel: selOu.value,
            groups: grpPicker.getValues(),
            workstations: wsPicker.getValues(),
            mail: inMail.value.trim(),
            uid_number: inUid.value.trim(),
            gid_number: inGid.value.trim(),
            unix_home: inUnixHome.value.trim(),
            login_shell: inShell.value.trim(),
          };
          if (!isEdit) {
            payload.password = inPw.value;
            payload.auto_password = !inPw.value;
            payload.no_expiry = true;
          }
          if (photoState === "set" && photoB64) {
            payload.photo_b64 = photoB64;
          } else if (photoState === "clear" && isEdit) {
            payload.photo_b64 = "";
          }
          try {
            const res = await callBackend(isEdit ? "update-user" : "create-user", payload);
            closeModal();
            showToast(
              res.user?.password ? `${res.message} (Password: ${res.user.password})` : res.message,
              false,
              res.user?.password ? { sticky: true, copyValue: res.user.password } : {},
            );
            await refreshState();
          } catch (err) { showToast(err.message, true); }
        },
      },
    ]);
  }

  function openResetPwModal(username) {
    const wrap = el("div", { class: "modal-body" });
    const inPw = el("input", { type: "password", placeholder: t("fld_password_auto_ph") });
    const pwWrap = wrapPasswordInput(inPw);
    const chkMust = el("input", { type: "checkbox" });
    wrap.append(
      el("label", {}, [t("fld_new_password_auto"), pwWrap]),
      el("label", { class: "chk-inline" }, [chkMust, t("bulk_must_change")]),
      el("p", { class: "hint", text: t("hint_must_change_sddm") }),
    );
    openModal(`${t("btn_password")}: ${username}`, wrap, [
      { label: t("btn_cancel"), onClick: closeModal },
      {
        label: t("btn_save"), cls: "primary",
        onClick: async () => {
          try {
            const res = await callBackend("reset-password", {
              username, password: inPw.value, auto_password: !inPw.value, must_change: chkMust.checked, no_expiry: !chkMust.checked,
            });
            closeModal();
            showToast(`${res.message} (${res.password})`, false, { sticky: true, copyValue: res.password });
            await refreshState();
          } catch (err) { showToast(err.message, true); }
        },
      },
    ]);
  }

  function createMemberPicker(getCandidates) {
    const selected = [];
    const seen = new Set();

    const wrap = el("div", { class: "group-picker member-picker" });
    const chipBox = el("div", { class: "chip-list" });
    const inp = el("input", { type: "text", placeholder: t("ph_search_members"), autocomplete: "off" });
    const drop = el("div", { class: "picker-dropdown is-hidden" });

    const userMap = new Map();
    (STATE.users || []).forEach((u) => userMap.set(u.username.toLowerCase(), u.display_name || u.username));

    const renderChips = () => {
      chipBox.innerHTML = "";
      if (!selected.length) {
        chipBox.appendChild(el("span", { class: "hint", text: t("members_none_selected") }));
        return;
      }
      selected.forEach((uname, idx) => {
        const rm = el("button", { type: "button", class: "chip-x", text: "×" });
        rm.addEventListener("click", () => {
          selected.splice(idx, 1);
          seen.delete(uname.toLowerCase());
          renderChips();
          renderDrop();
        });
        const disp = userMap.get(uname.toLowerCase());
        const lbl = disp && disp !== uname ? `${disp} (${uname})` : uname;
        chipBox.appendChild(el("span", { class: "chip" }, [el("span", { text: lbl }), rm]));
      });
    };

    const addVal = (raw) => {
      const uname = String(raw || "").trim();
      if (!uname || seen.has(uname.toLowerCase())) return;
      seen.add(uname.toLowerCase());
      selected.push(uname);
      inp.value = "";
      renderChips();
      renderDrop();
    };

    const renderDrop = () => {
      const q = inp.value.trim().toLowerCase();
      const pool = getCandidates().filter((u) => !seen.has(u.username.toLowerCase()));
      const matches = q
        ? pool.filter((u) => `${u.username} ${u.display_name || ""}`.toLowerCase().includes(q))
        : pool;
      drop.innerHTML = "";
      matches.slice(0, 12).forEach((u) => {
        const lbl = u.display_name && u.display_name !== u.username ? `${u.display_name} (${u.username})` : u.username;
        const item = el("div", { class: "picker-item", text: lbl });
        item.addEventListener("mousedown", (ev) => {
          ev.preventDefault();
          addVal(u.username);
        });
        drop.appendChild(item);
      });
      if (!matches.length) drop.classList.add("is-hidden");
      else drop.classList.remove("is-hidden");
    };

    inp.addEventListener("focus", renderDrop);
    inp.addEventListener("input", renderDrop);
    inp.addEventListener("blur", () => setTimeout(() => drop.classList.add("is-hidden"), 150));
    inp.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        const first = drop.querySelector(".picker-item");
        if (first) first.dispatchEvent(new Event("mousedown"));
        else if (inp.value.trim()) addVal(inp.value.trim());
      } else if (ev.key === "Backspace" && !inp.value && selected.length) {
        const removed = selected.pop();
        seen.delete(removed.toLowerCase());
        renderChips();
        renderDrop();
      }
    });

    renderChips();
    wrap.append(chipBox, inp, drop);
    return {
      element: wrap,
      getValues: () => selected.slice(),
      reset: () => {
        selected.length = 0;
        seen.clear();
        inp.value = "";
        renderChips();
      },
    };
  }

  function openGroupMembersModal(group) {
    const wrap = el("div", { class: "modal-body" });
    const selOp = el("select", {}, [
      el("option", { value: "add", text: t("op_add_members") }),
      el("option", { value: "remove", text: t("op_remove_members") }),
    ]);
    const currentSet = new Set((group.members || []).map((m) => m.toLowerCase()));
    const userMap = new Map();
    (STATE.users || []).forEach((u) => userMap.set(u.username.toLowerCase(), u.display_name || u.username));

    const picker = createMemberPicker(() => {
      if (selOp.value === "remove") {
        return (group.members || []).map((m) => ({
          username: m,
          display_name: userMap.get(m.toLowerCase()) || m,
        }));
      }
      return (STATE.users || []).filter((u) => !currentSet.has(u.username.toLowerCase()));
    });
    selOp.addEventListener("change", () => picker.reset());

    wrap.append(
      el("p", { class: "hint", text: t("lbl_current_members", { list: (group.members || []).join(", ") || "-" }) }),
      el("label", {}, [t("fld_operation"), selOp]),
      el("label", {}, [t("fld_members_picker"), picker.element]),
    );
    openModal(`${t("btn_members")}: ${group.name}`, wrap, [
      { label: t("btn_cancel"), onClick: closeModal },
      {
        label: t("btn_save"), cls: "primary",
        onClick: async () => {
          const members = picker.getValues();
          try {
            const res = await callBackend("group-members", { name: group.name, op: selOp.value, members });
            closeModal();
            showToast(res.message);
            await refreshState();
          } catch (err) { showToast(err.message, true); }
        },
      },
    ]);
  }

  function openMoveComputerModal(comp) {
    const wrap = el("div", { class: "modal-body" });
    const selOu = el("select");
    populateSelect(selOu, ouOptions(false), "CN=Computers", false);
    selOu.value = comp.ou_rel;
    wrap.append(el("label", {}, [t("target_ou"), selOu]));
    openModal(`${t("btn_move")}: ${comp.name}`, wrap, [
      { label: t("btn_cancel"), onClick: closeModal },
      {
        label: t("btn_save"), cls: "primary",
        onClick: async () => {
          try {
            const res = await callBackend("move-computer", { name: comp.name, ou_rel: selOu.value });
            closeModal();
            showToast(res.message);
            await refreshState();
          } catch (err) { showToast(err.message, true); }
        },
      },
    ]);
  }

  function openPolicyModal() {
    const p = STATE.password_policy || {};
    const wrap = el("div", { class: "modal-body" });
    const inMin = el("input", { type: "number", value: String(p.min_length ?? 8), min: "1", max: "24" });
    const selCx = el("select", {}, [
      el("option", { value: "on", text: t("opt_on") }),
      el("option", { value: "off", text: t("opt_off") }),
    ]);
    selCx.value = p.complexity || "on";
    const inMaxAge = el("input", { type: "number", value: String(p.max_pwd_age ?? 90), min: "0", max: "999" });
    const inLock = el("input", { type: "number", value: String(p.lockout_threshold ?? 5), min: "0", max: "999" });

    wrap.append(
      el("div", { class: "row-actions" }, [
        el("button", {
          class: "btn sm primary", type: "button", text: t("policy_strict"),
          onclick: async () => {
            try {
              const res = await callBackend("set-password-policy", { preset: "strict" });
              closeModal(); showToast(res.message); await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        }),
        el("button", {
          class: "btn sm", type: "button", text: t("policy_relaxed"),
          onclick: async () => {
            try {
              const res = await callBackend("set-password-policy", { preset: "relaxed" });
              closeModal(); showToast(res.message); await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        }),
      ]),
      el("label", {}, [t("fld_min_length"), inMin]),
      el("label", {}, [t("fld_complexity"), selCx]),
      el("label", {}, [t("fld_max_age"), inMaxAge]),
      el("label", {}, [t("fld_lockout"), inLock]),
    );

    openModal(t("btn_policy"), wrap, [
      { label: t("btn_cancel"), onClick: closeModal },
      {
        label: t("btn_save"), cls: "primary",
        onClick: async () => {
          try {
            const res = await callBackend("set-password-policy", {
              min_length: Number(inMin.value),
              complexity: selCx.value,
              max_pwd_age: Number(inMaxAge.value),
              lockout_threshold: Number(inLock.value),
            });
            closeModal(); showToast(res.message); await refreshState();
          } catch (err) { showToast(err.message, true); }
        },
      },
    ]);
  }

  async function runBatch(op) {
    const usernames = Array.from(SELECTED_USERS);
    if (!usernames.length) return;
    if (op === "move_ou") {
      const wrap = el("div", { class: "modal-body" });
      const selOu = el("select");
      populateSelect(selOu, ouOptions(false), "CN=Users", false);
      wrap.append(el("label", {}, [t("target_ou"), selOu]));
      openModal(`${t("batch_move_ou")} (${usernames.length})`, wrap, [
        { label: t("btn_cancel"), onClick: closeModal },
        {
          label: t("btn_save"), cls: "primary",
          onClick: async () => {
            try {
              const res = await callBackend("batch-action", { op: "move_ou", usernames, ou_rel: selOu.value });
              closeModal();
              showToast(res.message);
              SELECTED_USERS.clear();
              await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        },
      ]);
      return;
    }
    if (op === "add_group" || op === "remove_group") {
      const wrap = el("div", { class: "modal-body" });
      const selGrp = el("select");
      const opts = groupOptions().filter((g) => g.value.toLowerCase() !== "domain users");
      populateSelect(selGrp, opts, null, false);
      wrap.append(el("label", {}, [t("col_group"), selGrp]));
      openModal(`${op === "add_group" ? t("batch_add_group") : t("batch_remove_group")} (${usernames.length})`, wrap, [
        { label: t("btn_cancel"), onClick: closeModal },
        {
          label: t("btn_save"), cls: "primary",
          onClick: async () => {
            if (!selGrp.value) return;
            try {
              const res = await callBackend("batch-action", { op, usernames, group: selGrp.value });
              closeModal();
              showToast(res.message);
              SELECTED_USERS.clear();
              await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        },
      ]);
      return;
    }
    if (op === "set_workstations") {
      const wrap = el("div", { class: "modal-body" });
      const wsPicker = createWorkstationPicker([]);
      wrap.append(el("label", {}, [t("fld_allowed_ws"), wsPicker.element]));
      openModal(`${t("batch_workstations")} (${usernames.length})`, wrap, [
        { label: t("btn_cancel"), onClick: closeModal },
        {
          label: t("btn_save"), cls: "primary",
          onClick: async () => {
            try {
              const res = await callBackend("batch-action", { op, usernames, workstations: wsPicker.getValues() });
              closeModal();
              showToast(res.message);
              SELECTED_USERS.clear();
              await refreshState();
            } catch (err) { showToast(err.message, true); }
          },
        },
      ]);
      return;
    }
    const payload = { op, usernames };
    if (op === "delete" && !window.confirm(t("confirm_delete_batch", { n: usernames.length }))) {
      return;
    }
    try {
      const res = await callBackend("batch-action", payload);
      showToast(res.message);
      SELECTED_USERS.clear();
      await refreshState();
    } catch (err) { showToast(err.message, true); }
  }

  function buildBulkPayload() {
    const defGrp = $("bulk_default_group").value;
    return {
      csv_text: $("bulk_text").value,
      default_ou: $("bulk_default_ou").value,
      default_groups: defGrp ? [defGrp] : [],
      password_mode: $("bulk_pw_mode").value,
      common_password: $("bulk_common_pw").value,
      existing_mode: $("bulk_existing_mode").value,
      auto_create_missing: $("bulk_auto_create").checked,
      no_expiry: $("bulk_no_expiry").checked,
      must_change: $("bulk_must_change").checked,
    };
  }

  function downloadCsv(filename, text) {
    const blob = new Blob([text], { type: "text/csv;charset=utf-8;" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  async function refreshState() {
    try {
      STATE = await callBackend("state");
      $("admin_banner").classList.add("is-hidden");
      $("main_content").classList.remove("is-hidden");
      renderAll();
    } catch (err) {
      $("admin_banner").classList.remove("is-hidden");
      $("main_content").classList.add("is-hidden");
      showToast(err.message, true);
    }
  }

  function bindEvents() {
    if ($("bulk_common_pw")) wrapPasswordInput($("bulk_common_pw"));
    $("lang_select").addEventListener("change", (ev) => loadLang(ev.target.value));
    $("btn_refresh").addEventListener("click", refreshState);
    $("btn_retry_admin").addEventListener("click", refreshState);
    $("btn_policy").addEventListener("click", openPolicyModal);
    $("btn_new_user").addEventListener("click", () => openUserModal(null));
    $("modal_close").addEventListener("click", closeModal);

    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        $(`tab_${btn.dataset.tab}`).classList.add("active");
      });
    });

    ["u_search", "u_filter_ou", "u_filter_group", "u_filter_status"].forEach((id) => {
      $(id).addEventListener("input", () => { TABLE_VIEW.users.page = 1; renderUsers(); });
      $(id).addEventListener("change", () => { TABLE_VIEW.users.page = 1; renderUsers(); });
    });
    $("g_show_system").addEventListener("change", () => { TABLE_VIEW.groups.page = 1; renderGroups(); });
    if ($("g_search")) $("g_search").addEventListener("input", () => { TABLE_VIEW.groups.page = 1; renderGroups(); });
    if ($("c_search")) $("c_search").addEventListener("input", () => { TABLE_VIEW.computers.page = 1; renderComputers(); });

    document.querySelectorAll("th.sortable[data-table][data-sort]").forEach((th) => {
      th.addEventListener("click", () => {
        const tbl = th.dataset.table;
        const col = th.dataset.sort;
        const view = TABLE_VIEW[tbl];
        if (!view) return;
        if (view.sort === col) view.dir *= -1;
        else { view.sort = col; view.dir = 1; }
        view.page = 1;
        if (tbl === "users") renderUsers();
        else if (tbl === "groups") renderGroups();
        else if (tbl === "computers") renderComputers();
      });
    });

    $("u_check_all").addEventListener("change", (ev) => {
      const on = ev.target.checked;
      document.querySelectorAll("#users_tbody input[type='checkbox']:not(:disabled)").forEach((chk) => {
        chk.checked = on;
        chk.dispatchEvent(new Event("change"));
      });
    });
    $("btn_clear_sel").addEventListener("click", () => {
      SELECTED_USERS.clear();
      $("u_check_all").checked = false;
      renderUsers();
    });
    document.querySelectorAll("[data-batch]").forEach((btn) => {
      btn.addEventListener("click", () => runBatch(btn.dataset.batch));
    });

    $("btn_create_group").addEventListener("click", async () => {
      try {
        const res = await callBackend("create-group", {
          name: $("g_new_name").value.trim(),
          ou_rel: $("g_new_ou").value,
          description: $("g_new_desc").value.trim(),
          gid_number: $("g_new_gid")?.value.trim() || "",
        });
        $("g_new_name").value = "";
        $("g_new_desc").value = "";
        if ($("g_new_gid")) $("g_new_gid").value = "";
        showToast(res.message);
        await refreshState();
      } catch (err) { showToast(err.message, true); }
    });

    $("btn_create_ou").addEventListener("click", async () => {
      try {
        const res = await callBackend("create-ou", {
          name: $("ou_new_name").value.trim(),
          parent_rel: $("ou_new_parent").value,
          description: $("ou_new_desc").value.trim(),
        });
        $("ou_new_name").value = "";
        $("ou_new_desc").value = "";
        showToast(res.message);
        await refreshState();
      } catch (err) { showToast(err.message, true); }
    });

    $("btn_dl_template").addEventListener("click", () => {
      downloadCsv("ad-users-template.csv", "username;given_name;surname;password;ou;groups;workstations\nj.doe;Jane;Doe;Corp2026!;OU=Users;Engineering;WKST-01\n");
    });
    $("bulk_file").addEventListener("change", (ev) => {
      const f = ev.target.files?.[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = () => { $("bulk_text").value = String(reader.result || ""); };
      reader.readAsText(f);
    });
    $("btn_bulk_preview").addEventListener("click", async () => {
      try {
        const res = await callBackend("preview-bulk", buildBulkPayload());
        const s = res.summary || {};
        $("bulk_summary").textContent = t("bulk_summary_tpl", {
          total: s.total, create: s.create, update: s.update, skip: s.skip, error: s.error,
        });
        $("bulk_summary").classList.remove("is-hidden");
        const tbody = $("bulk_preview_tbody");
        tbody.innerHTML = "";
        (res.rows || []).forEach((r) => {
          tbody.appendChild(el("tr", {}, [
            el("td", { text: String(r.row) }),
            el("td", {}, [el("span", { class: `badge ${r.status === "error" ? "err" : (r.status === "create" ? "ok" : "warn")}`, text: r.status })]),
            el("td", { text: r.username }),
            el("td", { text: r.display_name }),
            el("td", { text: r.ou_rel }),
            el("td", { text: (r.groups || []).join(", ") }),
            el("td", { text: (r.workstations || []).join(", ") }),
            el("td", { text: (r.errors || []).join("; ") || r.pw_source }),
          ]));
        });
        $("bulk_preview_wrap").classList.remove("is-hidden");
        $("btn_bulk_run").disabled = (s.create || 0) + (s.update || 0) === 0;
      } catch (err) { showToast(err.message, true); }
    });
    $("btn_bulk_run").addEventListener("click", async () => {
      try {
        const res = await callBackend("bulk-users", buildBulkPayload());
        LAST_BULK_CREDS = res.created || [];
        $("btn_bulk_dl_creds").classList.toggle("is-hidden", LAST_BULK_CREDS.length === 0);
        showToast(res.message);
        await refreshState();
      } catch (err) { showToast(err.message, true); }
    });
    $("btn_bulk_dl_creds").addEventListener("click", () => {
      const lines = ["username;display_name;password;ou;groups;workstations"];
      LAST_BULK_CREDS.forEach((c) => {
        lines.push(`${c.username};${c.display_name};${c.password};${c.ou_rel};${(c.groups || []).join("|")};${(c.workstations || []).join(",")}`);
      });
      downloadCsv("ad-created-credentials.csv", lines.join("\n") + "\n");
    });
  }

  document.addEventListener("DOMContentLoaded", async () => {
    bindEvents();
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
