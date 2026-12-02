/* =====================================================================
   Философия религии: Совет и Софисты (Мафия) — Клиентское приложение
   ===================================================================== */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  // Application state
  const App = {
    mode: "join", // "join" | "student" | "admin"
    studentToken: localStorage.getItem("pm_student_token") || "",
    studentRoom: localStorage.getItem("pm_student_room") || "",
    adminToken: localStorage.getItem("pm_admin_token") || "",
    sse: null,
    state: null,
    info: null,
    lanIp: "127.0.0.1",
    port: location.port || "8080",
    linkMode: "origin", // "origin" | "lan"
    projectorMode: false,
    rolePeekOpen: false,
    acAwayActive: false,
    acInstalled: false,
    lastTimerSync: 0,
    syncedRemaining: 0,
    lastAcFeedId: null,
    questionsCache: [],
    activeAdminTab: "overview",
    settingsDirty: false,
  };

  // ===================================================================
  // Utilities: API, Toast, Modal, Audio Alert
  // ===================================================================
  async function api(url, opts = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    if (App.adminToken) headers["X-Admin-Token"] = App.adminToken;
    const res = await fetch(url, {
      method: opts.method || "GET",
      headers,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, status: res.status, data };
  }

  function showToast(message, level = "info") {
    const box = $("toast-container");
    const el = document.createElement("div");
    el.className = `toast toast-${level}`;
    el.textContent = message;
    box.prepend(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, 5200);
  }

  function openModal(title, html) {
    $("modal-title").textContent = title;
    $("modal-body").innerHTML = html;
    $("modal-overlay").classList.remove("hidden");
  }
  function closeModal() {
    $("modal-overlay").classList.add("hidden");
  }
  $("modal-close").addEventListener("click", closeModal);
  $("modal-overlay").addEventListener("click", (e) => {
    if (e.target === $("modal-overlay")) closeModal();
  });

  function playAlertBeep(urgent = false) {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = urgent ? "sawtooth" : "sine";
      osc.frequency.value = urgent ? 660 : 520;
      gain.gain.setValueAtTime(0.08, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + (urgent ? 0.35 : 0.18));
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + (urgent ? 0.36 : 0.2));
    } catch (_) {}
  }

  function fmtSec(sec) {
    const s = Math.max(0, Math.floor(sec));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }

  function switchView(viewName) {
    App.mode = viewName;
    $("view-join").classList.toggle("hidden", viewName !== "join");
    $("view-student").classList.toggle("hidden", viewName !== "student");
    $("view-admin").classList.toggle("hidden", viewName !== "admin");
  }

  // ===================================================================
  // Initialization & Routing
  // ===================================================================
  async function init() {
    // Load public server info + 13 topics pills
    const { data } = await api("/api/info");
    if (data && data.topics) {
      App.info = data;
      App.lanIp = data.lan_ip || "127.0.0.1";
      App.port = data.port || location.port || "8080";
      $("landing-topics-pills").innerHTML = data.topics
        .map((t) => `<span class="topic-pill">${t.id}. ${esc(t.short)}</span>`)
        .join("");
    }

    // Parse URL route (/join/CODE or /admin)
    const path = location.pathname;
    if (path.startsWith("/join/")) {
      const code = decodeURIComponent(path.slice(6)).replace(/[^A-Za-z0-9]/g, "").toUpperCase();
      if (code) $("inp-room").value = code;
      setJoinMode("student");
    } else if (path === "/admin") {
      setJoinMode("admin");
    } else {
      setJoinMode("student");
    }

    // Auto-resume Admin if saved token valid
    if (path === "/admin" && App.adminToken) {
      const chk = await api("/api/admin/state");
      if (chk.ok) {
        enterAdmin(chk.data);
        return;
      } else {
        App.adminToken = "";
        localStorage.removeItem("pm_admin_token");
      }
    }

    // Auto-resume Student if saved token matches URL room (or no specific room)
    if (path !== "/admin" && App.studentToken) {
      const urlCode = $("inp-room").value.trim().toUpperCase();
      const targetCode = urlCode || App.studentRoom;
      if (targetCode) {
        const res = await api("/api/join", {
          method: "POST",
          body: { room_code: targetCode, token: App.studentToken },
        });
        if (res.ok && res.data.ok) {
          enterStudent(res.data.state);
          return;
        }
      }
    }

    switchView("join");
  }

  function setJoinMode(mode) {
    const isAdmin = mode === "admin";
    $("form-student-join").classList.toggle("hidden", isAdmin);
    $("form-admin-auth").classList.toggle("hidden", !isAdmin);
    const heading = $("join-heading-text");
    if (heading) {
      heading.textContent = isAdmin ? "🛡️ Вход администратора" : "🎓 Вход для студента";
    }
  }

  // Student Join Submit
  $("form-student-join").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("join-error").classList.add("hidden");
    const room_code = $("inp-room").value.trim().toUpperCase();
    const name = $("inp-name").value.trim();
    const group = $("inp-group").value.trim();

    const res = await api("/api/join", {
      method: "POST",
      body: { room_code, name, group },
    });
    if (!res.ok || !res.data.ok) {
      $("join-error").textContent = res.data.error || "Ошибка подключения.";
      $("join-error").classList.remove("hidden");
      return;
    }
    App.studentToken = res.data.token;
    App.studentRoom = room_code;
    localStorage.setItem("pm_student_token", App.studentToken);
    localStorage.setItem("pm_student_room", room_code);
    enterStudent(res.data.state);
  });

  // Admin Login Submit
  $("form-admin-auth").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("admin-auth-error").classList.add("hidden");
    const pin = $("inp-pin").value.trim();
    const res = await api("/api/admin/auth", {
      method: "POST",
      body: { pin, existing_token: App.adminToken },
    });
    if (!res.ok || !res.data.ok) {
      $("admin-auth-error").textContent = res.data.error || "Неверный PIN-код.";
      $("admin-auth-error").classList.remove("hidden");
      return;
    }
    App.adminToken = res.data.admin_token;
    App.lanIp = res.data.lan_ip || App.lanIp;
    App.port = res.data.port || App.port;
    localStorage.setItem("pm_admin_token", App.adminToken);
    history.replaceState(null, "", "/admin");
    enterAdmin(res.data.state);
  });

  // ===================================================================
  // SSE Connection
  // ===================================================================
  function connectSSE(role, token) {
    if (App.sse) {
      App.sse.close();
      App.sse = null;
    }
    const url = `/api/stream?role=${encodeURIComponent(role)}&token=${encodeURIComponent(token)}`;
    const es = new EventSource(url);
    App.sse = es;

    es.addEventListener("state", (ev) => {
      try {
        const st = JSON.parse(ev.data);
        App.state = st;
        App.lastTimerSync = Date.now();
        App.syncedRemaining = st.remaining_sec || 0;
        if (role === "admin") {
          renderAdmin(st);
        } else {
          renderStudent(st);
        }
      } catch (err) {
        console.error("SSE state parse error", err);
      }
    });

    es.addEventListener("toast", (ev) => {
      try {
        const t = JSON.parse(ev.data);
        showToast(t.message, t.level || "info");
        if (role === "admin" && (t.level === "danger" || t.level === "warning")) {
          if ($("chk-ac-sound") && $("chk-ac-sound").checked) {
            playAlertBeep(t.level === "danger");
          }
        }
      } catch (_) {}
    });
  }

  // Smooth local 1-second timer & live away counter ticker
  setInterval(() => {
    if (!App.state) return;
    if (App.state.remaining_sec > 0 && !App.state.timer_paused) {
      const elapsed = Math.floor((Date.now() - App.lastTimerSync) / 1000);
      const rem = Math.max(0, App.syncedRemaining - elapsed);
      const txt = fmtSec(rem);
      if (App.mode === "student") {
        $("st-timer-text").textContent = txt;
        $("st-timer-box").classList.toggle("urgent", rem > 0 && rem <= 10);
      } else if (App.mode === "admin") {
        $("adm-timer-text").textContent = txt;
        $("adm-timer-box").classList.toggle("urgent", rem > 0 && rem <= 10);
      }
    }
    // Live tick away badges in admin table
    if (App.mode === "admin") {
      document.querySelectorAll(".js-live-away").forEach((el) => {
        const cur = parseFloat(el.dataset.sec || "0") + 1;
        el.dataset.sec = cur.toFixed(1);
        el.textContent = `🚨 ВНЕ ПРИЛОЖЕНИЯ (${Math.round(cur)}с)`;
      });
    }
  }, 1000);

  // ===================================================================
  // STUDENT: Anti-Cheat Client Engine
  // ===================================================================
  function sendAntiCheat(type, detail = "", useBeacon = false) {
    if (App.mode !== "student" || !App.studentToken) return;
    const payload = JSON.stringify({ token: App.studentToken, type, detail });
    if (useBeacon && navigator.sendBeacon) {
      try {
        navigator.sendBeacon("/api/anticheat", new Blob([payload], { type: "application/json" }));
        return;
      } catch (_) {}
    }
    fetch("/api/anticheat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: payload,
      keepalive: true,
    }).catch(() => {});
  }

  function installAntiCheat() {
    if (App.acInstalled) return;
    App.acInstalled = true;

    const triggerLeave = (detail, useBeacon = false) => {
      if (App.mode !== "student" || App.acAwayActive) return;
      App.acAwayActive = true;
      sendAntiCheat("leave", detail, useBeacon);
    };

    const triggerReturn = () => {
      if (App.mode !== "student" || !App.acAwayActive) return;
      App.acAwayActive = false;
      sendAntiCheat("return", "Возврат в приложение");
    };

    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        triggerLeave("Переключение вкладки или сворачивание браузера (visibilitychange)");
      } else {
        triggerReturn();
      }
    });

    window.addEventListener("blur", () => {
      triggerLeave("Потеря фокуса окна / переход в другое приложение (blur)");
    });

    window.addEventListener("focus", () => {
      triggerReturn();
    });

    window.addEventListener("pagehide", () => {
      triggerLeave("Закрытие или скрытие страницы (pagehide)", true);
    });

    document.addEventListener("fullscreenchange", () => {
      if (App.mode === "student" && !document.fullscreenElement && App.state && App.state.phase === "trial") {
        sendAntiCheat("fullscreen_exit", "Выход из полноэкранного режима во время вопроса");
      }
    });

    // Block copy & right-click during active game
    const isProtectedPhase = () =>
      App.mode === "student" && App.state && ["roles", "trial", "night", "day_vote"].includes(App.state.phase);

    document.addEventListener("copy", (e) => {
      if (isProtectedPhase()) {
        e.preventDefault();
        sendAntiCheat("copy", "Попытка скопировать текст вопроса");
        showToast("⚠️ Копирование текста запрещено системой античита!", "warning");
      }
    });

    document.addEventListener("contextmenu", (e) => {
      if (isProtectedPhase()) {
        e.preventDefault();
        sendAntiCheat("contextmenu", "Попытка открыть контекстное меню");
      }
    });

    document.addEventListener("keydown", (e) => {
      if (!isProtectedPhase()) return;
      const key = (e.key || "").toLowerCase();
      if (
        e.key === "F12" ||
        (e.ctrlKey && e.shiftKey && ["i", "j", "c"].includes(key)) ||
        (e.ctrlKey && key === "u")
      ) {
        e.preventDefault();
        sendAntiCheat("devtools", `Нажата комбинация клавиш (${e.key})`);
        showToast("🚨 Попытка открыть консоль разработчика зафиксирована!", "danger");
      } else if ((e.ctrlKey || e.metaKey) && key === "c") {
        e.preventDefault();
        sendAntiCheat("copy", "Горячая клавиша Ctrl+C");
        showToast("⚠️ Копирование запрещено!", "warning");
      }
    });
  }

  // Fullscreen toggle button
  $("btn-fullscreen").addEventListener("click", () => {
    if (!document.fullscreenElement) {
      document.documentElement.requestFullscreen?.().catch(() => {});
    } else {
      document.exitFullscreen?.().catch(() => {});
    }
  });

  // ===================================================================
  // STUDENT VIEW RENDERING
  // ===================================================================
  function enterStudent(initialState) {
    switchView("student");
    installAntiCheat();
    App.state = initialState;
    App.lastTimerSync = Date.now();
    App.syncedRemaining = initialState.remaining_sec || 0;
    renderStudent(initialState);
    connectSSE("player", App.studentToken);
  }

  $("btn-toggle-role-peek").addEventListener("click", () => {
    App.rolePeekOpen = !App.rolePeekOpen;
    $("st-role-peek").classList.toggle("hidden", !App.rolePeekOpen);
  });

  function renderStudent(st) {
    if (st.kicked) {
      localStorage.removeItem("pm_student_token");
      App.studentToken = "";
      if (App.sse) App.sse.close();
      switchView("join");
      showToast("Вы были исключены из комнаты администратором.", "danger");
      return;
    }

    const me = st.me;
    $("st-phase-badge").textContent = st.phase_name;
    $("st-round-badge").textContent = `Раунд ${st.round_num}`;
    $("st-round-badge").classList.toggle("hidden", st.round_num <= 0);
    $("st-score-pill").textContent = `${me.score} б.`;

    // Timer
    const hasTimer = st.remaining_sec > 0 || st.timer_paused;
    $("st-timer-box").classList.toggle("hidden", !hasTimer);
    $("st-timer-text").textContent = st.timer_paused ? `⏸ ${fmtSec(st.remaining_sec)}` : fmtSec(st.remaining_sec);

    // Anti-cheat shield badge
    const acShield = $("st-ac-shield");
    if (me.points_annulled) {
      acShield.className = "badge badge-crimson pulse-danger";
      acShield.textContent = `🚨 Аннулировано (${me.away_count})`;
    } else if (me.away_count > 0) {
      acShield.className = "badge badge-amber";
      acShield.textContent = `⚠️ Выходов: ${me.away_count}`;
    } else {
      acShield.className = "badge badge-emerald";
      acShield.textContent = "🛡️ Античит OK";
    }

    // Announcement
    const annEl = $("st-announcement");
    if (st.announcement && st.announcement.text) {
      annEl.textContent = `📢 Преподаватель (${st.announcement.time}): ${st.announcement.text}`;
      annEl.classList.remove("hidden");
    } else {
      annEl.classList.add("hidden");
    }

    // Annulment warning banner
    const annulEl = $("st-annul-banner");
    if (me.points_annulled) {
      annulEl.innerHTML = `🚨 <strong>Внимание! Ваши баллы были аннулированы системой античита:</strong> ${esc(me.annul_reason || "Выход из приложения")}`;
      annulEl.classList.remove("hidden");
    } else {
      annulEl.classList.add("hidden");
    }

    // Identity strip
    $("st-my-name").textContent = me.name;
    $("st-my-group").textContent = ` • ${me.group}`;
    const aliveBadge = $("st-my-alive");
    if (me.alive) {
      aliveBadge.className = "badge badge-emerald";
      aliveBadge.textContent = "В Совете";
    } else {
      aliveBadge.className = "badge badge-crimson";
      aliveBadge.textContent = "Выбыл (Наблюдатель)";
    }

    // Role peek
    const peekBtn = $("btn-toggle-role-peek");
    const peekCard = $("st-role-peek");
    if (me.role && st.phase !== "lobby") {
      peekBtn.classList.remove("hidden");
      peekCard.innerHTML = `
        <div style="font-size:2.1rem;">${me.role.icon}</div>
        <div>
          <strong style="color:${me.role.color}; font-size:1.05rem;">${esc(me.role.name)}</strong>
          <div class="muted small">${esc(me.role.description)}</div>
        </div>`;
      peekCard.classList.toggle("hidden", !App.rolePeekOpen);
    } else {
      peekBtn.classList.add("hidden");
      peekCard.classList.add("hidden");
    }

    // Render Stage by Phase
    renderStudentStage(st);

    // Render Players Roster
    $("st-players-count").textContent = st.players.length;
    $("st-players-list").innerHTML = st.players
      .map((p) => {
        const dotCls = p.is_away ? "dot-away" : p.online ? "dot-online" : "dot-offline";
        const roleTag = p.role
          ? `<span class="badge badge-gold" style="border-color:${p.role.color}; color:${p.role.color};">${p.role.icon} ${esc(p.role.name)}</span>`
          : "";
        return `
          <div class="player-chip ${p.alive ? "" : "dead"} ${p.id === me.id ? "is-me" : ""}">
            <div>
              <span class="dot ${dotCls}"></span>
              <strong>${esc(p.name)}</strong>
              <span class="muted small">(${esc(p.group)})</span>
            </div>
            <div style="display:flex; align-items:center; gap:6px;">
              ${roleTag}
              <span class="badge badge-muted">${p.score} б.</span>
            </div>
          </div>`;
      })
      .join("");

    // Render Day Chat
    $("st-chat-card").classList.toggle("hidden", !st.allow_day_chat && st.phase !== "lobby");
    renderChatBox($("st-chat-messages"), st.day_chat);
    const canChat = st.allow_day_chat && (me.alive || st.phase === "lobby" || st.phase === "finished");
    $("inp-day-chat").disabled = !canChat;
    $("inp-day-chat").placeholder = canChat ? "Выскажите философский аргумент..." : "Чат недоступен";
  }

  function renderStudentStage(st) {
    const stage = $("st-stage");
    const me = st.me;
    const phase = st.phase;

    if (phase === "lobby") {
      const ac = st.anticheat_policy;
      const modeText =
        ac.mode === "instant"
          ? "Мгновенный (любой выход из вкладки обнуляет баллы)"
          : ac.mode === "strict"
          ? `Строгий (выход > ${ac.away_threshold_sec} сек или ≥ ${ac.max_exits} раз аннулирует баллы)`
          : "Фиксация времени выходов в журнале преподавателя";

      stage.innerHTML = `
        <div class="glass-card stage-card">
          <div style="font-size:3rem; margin-bottom:8px;">🏛️</div>
          <h2 class="display-title" style="font-size:2rem;">Ожидание начала Совета</h2>
          <p class="muted">Преподаватель скоро запустит игру. Активных тем курса: <strong>${st.topics_count} из 13</strong>.</p>
          <div class="anticheat-notice" style="max-width:560px; margin:16px auto 0; text-align:left;">
            <span class="ac-icon">🛡️</span>
            <div>
              <strong>Правило честной игры:</strong> ${esc(modeText)}. Не сворачивайте браузер и не переключайте вкладки во время испытаний!
            </div>
          </div>
          ${
            ac.fullscreen_prompt
              ? `<div style="margin-top:16px;"><button class="btn btn-gold btn-sm" onclick="document.documentElement.requestFullscreen?.()">⛶ Включить полноэкранный режим</button></div>`
              : ""
          }
        </div>`;
      return;
    }

    if (phase === "roles") {
      const r = me.role || { icon: "📜", name: "Участник", color: "#d4af37", description: "" };
      const allies =
        r.key === "mafia"
          ? st.players.filter((p) => p.role && p.role.key === "mafia" && p.id !== me.id)
          : [];
      stage.innerHTML = `
        <div class="role-reveal-card" style="border-color:${r.color};">
          <div class="muted small" style="text-transform:uppercase; letter-spacing:0.14em;">Ваша тайная роль</div>
          <div class="role-big-icon">${r.icon}</div>
          <h2 class="role-title" style="color:${r.color};">${esc(r.name)}</h2>
          <p style="color:var(--text-main); max-width:440px; margin:0 auto 14px;">${esc(r.description)}</p>
          ${
            allies.length > 0
              ? `<div class="badge badge-crimson" style="margin-top:8px;">Союзники-Софисты: ${allies.map((a) => esc(a.name)).join(", ")}</div>`
              : ""
          }
          <div class="muted small" style="margin-top:18px;">Не показывайте экран соседям! Скоро начнётся Философское испытание…</div>
        </div>`;
      return;
    }

    if ((phase === "trial" || phase === "trial_results") && st.trial) {
      const tr = st.trial;
      const letters = ["A", "B", "C", "D", "E"];
      const canAnswer = phase === "trial" && !tr.answered && (me.alive || st.allow_dead_quiz);

      const optsHtml = tr.options
        .map((optText, idx) => {
          let cls = "option-btn";
          if (tr.revealed) {
            if (idx === tr.correct_idx) cls += " correct";
            else if (idx === tr.my_answer && idx !== tr.correct_idx) cls += " wrong";
          } else if (tr.answered && idx === tr.my_answer) {
            cls += " selected";
          }
          return `
            <button class="${cls}" ${canAnswer ? `data-opt="${idx}"` : "disabled"}>
              <span class="option-letter">${letters[idx] || idx + 1}</span>
              <span>${esc(optText)}</span>
            </button>`;
        })
        .join("");

      let statusBanner = "";
      if (phase === "trial" && tr.answered) {
        statusBanner = `<div class="badge badge-sky" style="margin-top:14px;">✓ Ответ отправлен! Ожидание остальных участников (${tr.answered_count})…</div>`;
      } else if (phase === "trial" && !canAnswer && !tr.answered) {
        statusBanner = `<div class="muted small" style="margin-top:12px;">Вы наблюдаете за испытанием.</div>`;
      } else if (tr.revealed) {
        const gotRight = tr.my_answer === tr.correct_idx;
        statusBanner = tr.answered
          ? gotRight
            ? `<div class="badge badge-emerald" style="margin-top:14px; font-size:0.95rem;">✅ Верно! Начислено +${tr.my_points} б.</div>`
            : `<div class="badge badge-crimson" style="margin-top:14px; font-size:0.95rem;">❌ Неверный ответ (0 б.)</div>`
          : `<div class="badge badge-muted" style="margin-top:14px;">Вы не успели ответить</div>`;
      }

      stage.innerHTML = `
        <div class="glass-card stage-card left no-select">
          <div class="trial-topic-tag">📚 Тема ${tr.topic_id}: ${esc(tr.topic_short)}</div>
          <div class="trial-question">${esc(tr.question)}</div>
          <div class="options-stack">${optsHtml}</div>
          <div style="text-align:center;">${statusBanner}</div>
          ${
            tr.revealed && tr.explanation
              ? `<div class="explanation-box"><strong>💡 Философское пояснение:</strong> ${esc(tr.explanation)}</div>`
              : ""
          }
        </div>`;

      stage.querySelectorAll("[data-opt]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const optIdx = parseInt(btn.dataset.opt, 10);
          btn.disabled = true;
          const res = await api("/api/trial/answer", {
            method: "POST",
            body: { token: App.studentToken, option_idx: optIdx },
          });
          if (!res.ok) showToast(res.data.message || "Ошибка отправки ответа", "danger");
        });
      });
      return;
    }

    if (phase === "night" && st.night) {
      const r = me.role;
      const aliveTargets = st.players.filter((p) => p.alive);

      if (!me.alive) {
        stage.innerHTML = `
          <div class="glass-card stage-card">
            <div style="font-size:2.6rem;">🌙</div>
            <h2>Ночь в Совете</h2>
            <p class="reflection-quote">${esc(st.night.reflection)}</p>
            <p class="muted">Вы выбыли из Совета и наблюдаете в тишине.</p>
          </div>`;
        return;
      }

      if (r && r.key === "mafia") {
        const targets = aliveTargets.filter((p) => !(p.role && p.role.key === "mafia"));
        const votesMap = st.night.mafia_votes || {};
        stage.innerHTML = `
          <div class="glass-card stage-card left" style="border-color:rgba(225,29,72,0.5);">
            <div class="card-head">
              <h3 style="color:#fda4af;">🎭 Ночь Софистов — Выберите цель для исключения</h3>
              <span class="badge badge-crimson">Тайный совет</span>
            </div>
            <div class="targets-grid">
              ${targets
                .map((t) => {
                  const chosen = st.night.my_vote === t.id;
                  const count = Object.values(votesMap).filter((v) => v === t.id).length;
                  return `
                    <button class="target-btn ${chosen ? "chosen" : ""}" data-night-target="${t.id}">
                      <strong>${esc(t.name)}</strong>
                      <span class="muted small">${esc(t.group)}</span>
                      ${count > 0 ? `<span class="badge badge-crimson">Голосов Софистов: ${count}</span>` : ""}
                    </button>`;
                })
                .join("")}
            </div>
            <div style="margin-top:18px;">
              <h4 style="margin:0 0 8px; color:#fda4af; font-size:0.9rem;">💬 Тайный чат Софистов</h4>
              <div id="st-mafia-chat" class="chat-box" style="height:140px;"></div>
              <form id="form-mafia-chat" class="chat-form">
                <input id="inp-mafia-chat" type="text" placeholder="Договоритесь с союзниками..." maxlength="220" autocomplete="off" />
                <button type="submit" class="btn btn-crimson btn-sm">➤</button>
              </form>
            </div>
          </div>`;
        renderChatBox($("st-mafia-chat"), st.night.mafia_chat || [], true);
        $("form-mafia-chat").addEventListener("submit", async (e) => {
          e.preventDefault();
          const inp = $("inp-mafia-chat");
          const txt = inp.value.trim();
          if (!txt) return;
          inp.value = "";
          await api("/api/chat", {
            method: "POST",
            body: { token: App.studentToken, text: txt, channel: "mafia" },
          });
        });
      } else if (r && r.key === "detective") {
        const targets = aliveTargets.filter((p) => p.id !== me.id);
        const done = st.night.detective_done;
        const res = st.night.detective_result;
        const notes = st.night.detective_notes || [];
        stage.innerHTML = `
          <div class="glass-card stage-card left" style="border-color:rgba(56,189,248,0.5);">
            <div class="card-head">
              <h3 style="color:#7dd3fc;">🔮 Ход Мудреца — Проверка истинной роли</h3>
            </div>
            ${
              res
                ? `<div class="explanation-box" style="margin-top:0; margin-bottom:14px;">
                    Результат проверки <strong>${esc(res.target_name)}</strong>:
                    <strong style="color:${res.is_mafia ? "#fda4af" : "#6ee7b7"};">
                      ${res.is_mafia ? "🎭 СОФИСТ (МАФИЯ)!" : "📜 Мирный Мыслитель"}
                    </strong>
                  </div>`
                : `<p class="muted small">Выберите одного участника, чтобы раскрыть его истинную сторону:</p>
                   <div class="targets-grid">
                     ${targets
                       .map(
                         (t) => `
                         <button class="target-btn" data-night-target="${t.id}" ${done ? "disabled" : ""}>
                           <strong>${esc(t.name)}</strong>
                           <span class="muted small">${esc(t.group)}</span>
                         </button>`
                       )
                       .join("")}
                   </div>`
            }
            ${
              notes.length > 0
                ? `<div style="margin-top:14px;"><strong class="small muted">Ваши прошлые проверки:</strong>
                    <div style="display:flex; flex-wrap:wrap; gap:6px; margin-top:6px;">
                      ${notes
                        .map(
                          (n) =>
                            `<span class="badge ${n.is_mafia ? "badge-crimson" : "badge-emerald"}">Р${n.round}: ${esc(n.target_name)} — ${
                              n.is_mafia ? "Софист" : "Мирный"
                            }</span>`
                        )
                        .join("")}
                    </div></div>`
                : ""
            }
          </div>`;
      } else if (r && r.key === "doctor") {
        const lastDoc = st.night.last_doctor_target;
        const chosenId = st.night.doctor_target;
        stage.innerHTML = `
          <div class="glass-card stage-card left" style="border-color:rgba(16,185,129,0.5);">
            <div class="card-head">
              <h3 style="color:#6ee7b7;">🛡️ Ход Хранителя — Защитите участника</h3>
            </div>
            <p class="muted small">Выберите участника, которого вы укроете от нападения Софистов этой ночью:</p>
            <div class="targets-grid">
              ${aliveTargets
                .map((t) => {
                  const disabled = lastDoc === t.id && aliveTargets.length > 2;
                  const chosen = chosenId === t.id;
                  return `
                    <button class="target-btn ${chosen ? "chosen-safe" : ""}" data-night-target="${t.id}" ${disabled ? "disabled" : ""}>
                      <strong>${esc(t.name)} ${t.id === me.id ? "(Себя)" : ""}</strong>
                      <span class="muted small">${disabled ? "Защищали прошлой ночью" : esc(t.group)}</span>
                    </button>`;
                })
                .join("")}
            </div>
          </div>`;
      } else {
        stage.innerHTML = `
          <div class="glass-card stage-card">
            <div style="font-size:3rem;">🌙</div>
            <h2>Ночь в Совете Философов</h2>
            <p class="reflection-quote">${esc(st.night.reflection)}</p>
            <p class="muted">Софисты, Мудрец и Хранитель делают свой тайный выбор. Оставайтесь на этой странице — скоро рассвет!</p>
          </div>`;
      }

      stage.querySelectorAll("[data-night-target]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const target_pid = btn.dataset.nightTarget;
          const res = await api("/api/night/action", {
            method: "POST",
            body: { token: App.studentToken, target_pid },
          });
          showToast(res.data.message || (res.ok ? "Выбор принят" : "Ошибка"), res.ok ? "success" : "danger");
        });
      });
      return;
    }

    if (phase === "morning") {
      const rep = st.morning_report || { message: "Наступило утро в Совете." };
      stage.innerHTML = `
        <div class="glass-card stage-card">
          <div style="font-size:3.2rem; margin-bottom:8px;">${rep.saved ? "🛡️" : rep.eliminated_pid ? "🕯️" : "🌅"}</div>
          <h2>Утренние вести Совета</h2>
          <p style="font-size:1.1rem; max-width:580px; margin:14px auto;">${esc(rep.message)}</p>
          <div class="muted small">Ожидайте начала Дневного диспута и голосования…</div>
        </div>`;
      return;
    }

    if (phase === "day_vote") {
      const aliveTargets = st.players.filter((p) => p.alive);
      const dv = st.day_vote || { my_vote: null, counts: {} };
      const canVote = me.alive;

      stage.innerHTML = `
        <div class="glass-card stage-card left">
          <div class="card-head">
            <h3>☀️ Дневное голосование — Кого исключить как Софиста?</h3>
            <span class="badge badge-gold">Проголосовало: ${dv.total_voted || 0}</span>
          </div>
          <p class="muted small">${
            canVote
              ? "Обсудите аргументы в чате (или в аудитории) и выберите подозреваемого:"
              : "Вы выбыли из Совета и не участвуете в голосовании."
          }</p>
          <div class="targets-grid">
            ${aliveTargets
              .filter((t) => t.id !== me.id)
              .map((t) => {
                const cnt = (dv.counts && dv.counts[t.id]) || 0;
                const isMine = dv.my_vote === t.id;
                return `
                  <button class="target-btn ${isMine ? "chosen" : ""}" data-day-target="${t.id}" ${canVote ? "" : "disabled"}>
                    <strong>${esc(t.name)}</strong>
                    <span class="muted small">${esc(t.group)} • ${t.score} б.</span>
                    ${cnt > 0 ? `<span class="badge badge-crimson">Голосов: ${cnt}</span>` : ""}
                  </button>`;
              })
              .join("")}
            <button class="target-btn ${dv.my_vote === "skip" ? "chosen-sky" : ""}" data-day-target="skip" ${canVote ? "" : "disabled"}>
              <strong>🕊️ Воздержаться</strong>
              <span class="muted small">Никого не исключать</span>
              ${dv.counts && dv.counts.skip ? `<span class="badge badge-sky">Голосов: ${dv.counts.skip}</span>` : ""}
            </button>
          </div>
        </div>`;

      stage.querySelectorAll("[data-day-target]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const target_pid = btn.dataset.dayTarget;
          const res = await api("/api/day/vote", {
            method: "POST",
            body: { token: App.studentToken, target_pid },
          });
          showToast(res.data.message || "Голос учтён", res.ok ? "success" : "danger");
        });
      });
      return;
    }

    if (phase === "finished") {
      const icon = st.winner === "citizens" ? "🏆" : st.winner === "mafia" ? "🎭" : "🏛️";
      const title =
        st.winner === "citizens"
          ? "Победа Мыслителей!"
          : st.winner === "mafia"
          ? "Победа Софистов!"
          : "Совет завершён";
      stage.innerHTML = `
        <div class="glass-card stage-card">
          <div style="font-size:3.5rem;">${icon}</div>
          <h2 class="display-title" style="font-size:2.3rem;">${title}</h2>
          <p style="font-size:1.05rem; margin-bottom:18px;">${esc(st.winner_reason)}</p>
          <div class="table-wrap" style="text-align:left;">
            <table class="data-table">
              <thead>
                <tr><th>#</th><th>Студент</th><th>Роль</th><th>Ответы</th><th>Баллы</th></tr>
              </thead>
              <tbody>
                ${st.players
                  .map(
                    (p, i) => `
                  <tr class="${p.points_annulled ? "row-annulled" : ""}">
                    <td><strong>${i + 1}</strong></td>
                    <td><strong>${esc(p.name)}</strong> <span class="muted small">${esc(p.group)}</span></td>
                    <td>${p.role ? `${p.role.icon} ${esc(p.role.name)}` : "—"}</td>
                    <td>${p.correct_answers}/${p.total_answers}</td>
                    <td><strong>${p.score} б.</strong> ${p.points_annulled ? `<span class="badge badge-crimson">Аннулировано</span>` : ""}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>`;
    }
  }

  // Student Day Chat Submit
  $("form-day-chat").addEventListener("submit", async (e) => {
    e.preventDefault();
    const inp = $("inp-day-chat");
    const txt = inp.value.trim();
    if (!txt) return;
    inp.value = "";
    const res = await api("/api/chat", {
      method: "POST",
      body: { token: App.studentToken, text: txt, channel: "day" },
    });
    if (!res.ok) showToast(res.data.message || "Не удалось отправить", "warning");
  });

  function renderChatBox(container, messages, isMafia = false) {
    if (!container) return;
    const nearBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 60;
    container.innerHTML = (messages || [])
      .map(
        (m) => `
        <div class="chat-msg ${m.system ? "system" : isMafia ? "mafia-msg" : ""}">
          <div class="chat-meta"><strong>${esc(m.sender)}</strong> ${m.group ? `(${esc(m.group)})` : ""} • ${esc(m.time)}</div>
          <div>${esc(m.text)}</div>
        </div>`
      )
      .join("");
    if (nearBottom) container.scrollTop = container.scrollHeight;
  }

  // ===================================================================
  // ADMIN PANEL
  // ===================================================================
  function enterAdmin(initialState) {
    switchView("admin");
    App.state = initialState;
    App.lastTimerSync = Date.now();
    App.syncedRemaining = initialState.remaining_sec || 0;
    $("btn-adm-csv").href = `/api/admin/export.csv?admin_token=${encodeURIComponent(App.adminToken)}`;
    populateSettingsForm(initialState.settings);
    renderAdmin(initialState);
    loadAdminQuestions();
    connectSSE("admin", App.adminToken);
  }

  // Admin Tabs
  document.querySelectorAll(".admin-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.tab;
      App.activeAdminTab = tab;
      document.querySelectorAll(".admin-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
      document.querySelectorAll(".admin-tab-panel").forEach((p) => p.classList.add("hidden"));
      $(`admin-tab-${tab}`).classList.remove("hidden");
      if (tab === "topics") loadAdminQuestions();
    });
  });

  // Top Controls
  $("btn-adm-start").addEventListener("click", async () => {
    const res = await api("/api/admin/start", { method: "POST" });
    showToast(res.data.message || (res.ok ? "Игра начата!" : "Ошибка"), res.ok ? "success" : "danger");
  });
  $("btn-adm-next").addEventListener("click", async () => {
    const res = await api("/api/admin/next", { method: "POST" });
    showToast(res.data.message || "Переход выполнен", res.ok ? "info" : "danger");
  });
  $("btn-adm-reset").addEventListener("click", async () => {
    if (!confirm("Вернуть комнату в Лобби? Текущий раунд будет сброшен, но подключённые студенты останутся.")) return;
    await api("/api/admin/reset", { method: "POST" });
    showToast("Комната возвращена в Лобби.", "info");
  });
  document.querySelectorAll(".js-jump").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const phase = btn.dataset.phase;
      const res = await api("/api/admin/jump", { method: "POST", body: { phase } });
      showToast(res.data.message || "Фаза переключена", res.ok ? "info" : "danger");
    });
  });
  $("btn-adm-pause").addEventListener("click", () => adminAct("toggle_pause"));
  $("btn-adm-plus30").addEventListener("click", () => adminAct("add_time", { seconds: 30 }));
  $("btn-adm-newcode").addEventListener("click", () => adminAct("new_room_code"));
  $("btn-adm-clearbans").addEventListener("click", () => adminAct("clear_bans"));

  $("btn-adm-projector").addEventListener("click", () => {
    App.projectorMode = !App.projectorMode;
    $("btn-adm-projector").textContent = App.projectorMode ? "👁️ Показать роли" : "🙈 Скрыть роли";
    $("btn-adm-projector").classList.toggle("active", App.projectorMode);
    if (App.state) renderAdmin(App.state);
  });

  $("btn-adm-logout").addEventListener("click", async () => {
    if (App.adminToken) {
      await api("/api/admin/logout", { method: "POST" }).catch(() => {});
    }
    localStorage.removeItem("pm_admin_token");
    App.adminToken = "";
    if (App.sse) App.sse.close();
    setJoinMode("admin");
    history.replaceState(null, "", "/admin");
    switchView("join");
    showToast("Вы вышли из панели администратора.", "info");
  });

  $("form-adm-announce").addEventListener("submit", async (e) => {
    e.preventDefault();
    const inp = $("inp-adm-announce");
    const message = inp.value.trim();
    if (!message) return;
    inp.value = "";
    await adminAct("announce", { message });
  });

  // Link Mode Switcher & Copy
  $("btn-link-origin").addEventListener("click", () => {
    App.linkMode = "origin";
    $("btn-link-origin").classList.add("active");
    $("btn-link-lan").classList.remove("active");
    if (App.state) updateShareLink(App.state.room_code);
  });
  $("btn-link-lan").addEventListener("click", () => {
    App.linkMode = "lan";
    $("btn-link-lan").classList.add("active");
    $("btn-link-origin").classList.remove("active");
    if (App.state) updateShareLink(App.state.room_code);
  });
  $("btn-copy-link").addEventListener("click", async () => {
    const val = $("adm-share-link").value;
    try {
      await navigator.clipboard.writeText(val);
      showToast("Ссылка скопирована! Отправьте её студентам.", "success");
    } catch (_) {
      $("adm-share-link").select();
      document.execCommand("copy");
      showToast("Ссылка скопирована!", "success");
    }
  });

  function updateShareLink(roomCode) {
    const base =
      App.linkMode === "lan"
        ? `http://${App.lanIp}:${App.port}`
        : location.origin;
    const url = `${base}/join/${roomCode}`;
    $("adm-room-code").textContent = roomCode;
    $("adm-share-link").value = url;
    $("adm-lan-hint").textContent = `В локальной сети Wi-Fi: http://${App.lanIp}:${App.port}/join/${roomCode}`;
    if (window.SimpleQR) {
      $("adm-qr-box").innerHTML = window.SimpleQR.renderSVG(url, 150);
    }
  }

  async function adminAct(action, extra = {}) {
    const res = await api("/api/admin/action", {
      method: "POST",
      body: Object.assign({ action }, extra),
    });
    if (!res.ok) showToast(res.data.message || "Ошибка действия", "danger");
    return res;
  }

  // Render Admin Dashboard
  function renderAdmin(st) {
    $("adm-phase-badge").textContent = st.phase_name;
    $("adm-round-badge").textContent = `Раунд ${st.round_num}`;
    $("adm-timer-text").textContent =
      st.remaining_sec > 0 || st.timer_paused
        ? (st.timer_paused ? `⏸ ${fmtSec(st.remaining_sec)}` : fmtSec(st.remaining_sec))
        : "--:--";
    $("btn-adm-pause").textContent = st.timer_paused ? "▶️" : "⏸️";

    const inLobby = st.phase === "lobby";
    $("btn-adm-start").classList.toggle("hidden", !inLobby);
    $("btn-adm-next").classList.toggle("hidden", inLobby || st.phase === "finished");

    // Counts
    $("nav-count-players").textContent = st.players.length;
    $("adm-players-total").textContent = st.players.length;
    $("nav-count-ac").textContent = (st.anticheat_feed || []).length;
    $("nav-count-q").textContent = st.questions_count || 52;

    // Banned button
    const banBtn = $("btn-adm-clearbans");
    banBtn.classList.toggle("hidden", !st.banned_count);
    $("adm-banned-count").textContent = st.banned_count || 0;

    // Share link & QR
    updateShareLink(st.room_code);

    // Away alert pill
    const anyAway = st.players.some((p) => p.is_away);
    $("adm-away-alert-pill").classList.toggle("hidden", !anyAway);

    // Phase Monitor
    renderAdminMonitor(st);

    // Players Table
    renderAdminPlayers(st);

    // Chats
    renderChatBox($("adm-day-chat"), st.day_chat);
    renderChatBox($("adm-mafia-chat"), st.mafia_chat, true);

    // Anti-cheat Feed Table
    renderAdminAntiCheatFeed(st.anticheat_feed || []);

    // Topics Checklist
    renderAdminTopics(st);
  }

  function renderAdminMonitor(st) {
    const box = $("adm-phase-monitor");
    const sub = $("adm-monitor-sub");
    sub.textContent = st.forced_next_topic ? `След. тема: №${st.forced_next_topic}` : "Случайная из выбранных тем";

    if (st.phase === "lobby") {
      box.innerHTML = `
        <p>Студенты подключаются по ссылке или QR-коду.</p>
        <p class="muted small">Включено тем: <strong>${st.settings.enabled_topics.length} из 13</strong> • Режим античита: <strong>${esc(st.settings.anticheat_mode)}</strong> (${
        st.settings.annul_scope === "total" ? "аннулирование всех баллов" : "аннулирование баллов раунда"
      }).</p>
        <p class="muted small">Когда все студенты зайдут в список ниже, нажмите <strong>«🚀 Начать игру»</strong>.</p>`;
    } else if ((st.phase === "trial" || st.phase === "trial_results") && st.trial) {
      const tr = st.trial;
      const answeredN = Object.keys(tr.answers || {}).length;
      const correctOpt = tr.options[tr.correct_idx];
      box.innerHTML = `
        <div class="badge badge-gold mb-12">Тема ${tr.topic_id}: ${esc(tr.topic_short)}</div>
        <div style="font-weight:700; margin-bottom:8px;">${esc(tr.question)}</div>
        ${
          App.projectorMode
            ? `<div class="muted small">🙈 Правильный ответ скрыт в режиме проектора</div>`
            : `<div class="badge badge-emerald" style="white-space:normal; text-align:left; border-radius:9px;">✓ Ответ: ${esc(correctOpt)}</div>`
        }
        <div class="muted small" style="margin-top:10px;">Ответили: <strong>${answeredN} / ${st.players.length}</strong></div>`;
    } else if (st.phase === "night") {
      const na = st.night_actions || {};
      const mVotes = Object.keys(na.mafia_votes || {}).length;
      box.innerHTML = `
        <p>🌙 Идёт ночная фаза (Раунд ${st.round_num}).</p>
        ${
          App.projectorMode
            ? `<p class="muted small">🙈 Детали ночных ходов скрыты в режиме проектора.</p>`
            : `<ul class="small" style="margin:8px 0 0 18px; color:var(--text-muted);">
                <li>Голосов Софистов: <strong>${mVotes}</strong></li>
                <li>Проверка Мудреца: <strong>${na.detective_target ? "Выполнена ✓" : "Ожидание…"}</strong></li>
                <li>Защита Хранителя: <strong>${na.doctor_target ? "Выполнена ✓" : "Ожидание…"}</strong></li>
              </ul>`
        }`;
    } else if (st.phase === "morning" && st.morning_report) {
      box.innerHTML = `<p>${esc(st.morning_report.message)}</p><p class="muted small">Нажмите «▶ Следующая фаза» для перехода к дневному голосованию.</p>`;
    } else if (st.phase === "day_vote") {
      box.innerHTML = `
        <p>☀️ Дневной диспут и голосование.</p>
        <p class="muted small">Проголосовало: <strong>${st.day_vote.total_voted}</strong> живых участников. После завершения таймера (или нажатия «▶ Следующая фаза») подозреваемый будет исключён.</p>`;
    } else if (st.phase === "finished") {
      box.innerHTML = `
        <p><strong>🏁 ${esc(st.winner_reason)}</strong></p>
        <p class="muted small">Вы можете скачать ведомость с баллами и журналом античита кнопкой <strong>«📥 Excel CSV»</strong> вверху справа.</p>`;
    } else {
      box.innerHTML = `<p>Фаза: <strong>${esc(st.phase_name)}</strong></p>`;
    }
  }

  function renderAdminPlayers(st) {
    const tbody = $("adm-players-tbody");
    if (!st.players.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="muted" style="text-align:center; padding:24px;">Пока никто из студентов не подключился. Отправьте им ссылку выше!</td></tr>`;
      return;
    }

    tbody.innerHTML = st.players
      .map((p) => {
        const rowCls = p.is_away ? "row-away" : p.points_annulled ? "row-annulled" : "";
        const roleHtml = App.projectorMode
          ? `<span class="badge badge-muted">🙈 Скрыто</span>`
          : p.role
          ? `<span class="badge" style="border-color:${p.role.color}; color:${p.role.color};">${p.role.icon} ${esc(p.role.name)}</span>`
          : `<span class="muted small">—</span>`;

        let presenceHtml = "";
        if (p.is_away) {
          presenceHtml = `<span class="badge badge-crimson pulse-danger js-live-away" data-sec="${p.current_away_sec}">🚨 ВНЕ ПРИЛОЖЕНИЯ (${Math.round(p.current_away_sec)}с)</span>`;
        } else if (p.online) {
          presenceHtml = `<span class="badge badge-emerald">● На месте</span>`;
        } else {
          presenceHtml = `<span class="badge badge-muted">○ Офлайн</span>`;
        }
        const aliveHtml = p.alive
          ? `<span class="badge badge-gold">Жив</span>`
          : `<span class="badge badge-muted">Выбыл</span>`;

        const trialDot =
          st.phase === "trial" || st.phase === "trial_results"
            ? p.answered_current
              ? p.answered_correct
                ? `<span class="badge badge-emerald">✓</span>`
                : `<span class="badge badge-crimson">✕</span>`
              : `<span class="badge badge-muted">…</span>`
            : "";

        const acHtml =
          p.away_count > 0 || p.violations_count > 0
            ? `<div><strong style="color:${p.points_annulled ? "#fda4af" : "#fcd34d"};">Выходов: ${p.away_count}</strong> (${p.total_away_sec}с)</div>
               ${p.points_annulled ? `<span class="badge badge-crimson">Аннулировано (-${p.annulled_points_lost} б.)</span>` : ""}`
            : `<span class="muted small">Чисто ✓</span>`;

        return `
          <tr class="${rowCls}">
            <td>
              <strong>${esc(p.name)}</strong>
              <div class="muted small">${esc(p.group)} • вход ${esc(p.joined_at)}</div>
            </td>
            <td>${roleHtml}</td>
            <td><div style="display:flex; gap:5px; flex-wrap:wrap;">${presenceHtml} ${aliveHtml}</div></td>
            <td>
              <strong>${p.score} б.</strong> ${trialDot}
              <div class="muted small">Верно: ${p.correct_answers}/${p.total_answers}</div>
            </td>
            <td>${acHtml}</td>
            <td>
              <div class="actions-cell">
                <button class="btn btn-xs btn-crimson-outline js-act" data-act="annul_points" data-pid="${p.id}" title="Аннулировать все баллы (0)">0 б.</button>
                ${
                  p.points_annulled
                    ? `<button class="btn btn-xs btn-emerald js-act" data-act="restore_points" data-pid="${p.id}" title="Восстановить списанные баллы">↺</button>`
                    : ""
                }
                <button class="btn btn-xs btn-ghost js-act" data-act="plus5" data-pid="${p.id}" title="+5 баллов">+5</button>
                <button class="btn btn-xs btn-ghost js-act" data-act="minus5" data-pid="${p.id}" title="-5 баллов">-5</button>
                <button class="btn btn-xs btn-ghost js-act" data-act="${p.alive ? "eliminate" : "revive"}" data-pid="${p.id}" title="${
          p.alive ? "Вывести из диспута (в Мафии)" : "Вернуть в игру"
        }">${p.alive ? "🕯️" : "✨"}</button>
                <button class="btn btn-xs btn-sky js-log" data-pid="${p.id}" title="Лог античита (точное время)">📋 Лог</button>
                <button class="btn btn-xs btn-crimson-outline js-act" data-act="kick" data-pid="${p.id}" title="Исключить (Кик)">🚫</button>
                <button class="btn btn-xs btn-crimson js-act" data-act="ban" data-pid="${p.id}" title="Заблокировать (Бан)">⛔</button>
              </div>
            </td>
          </tr>`;
      })
      .join("");

    tbody.querySelectorAll(".js-act").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const act = btn.dataset.act;
        const pid = btn.dataset.pid;
        if (act === "kick" && !confirm("Исключить этого студента из комнаты?")) return;
        if (act === "ban" && !confirm("Заблокировать этого студента (не сможет зайти повторно)?")) return;
        if (act === "plus5") return adminAct("adjust_score", { player_id: pid, delta: 5 });
        if (act === "minus5") return adminAct("adjust_score", { player_id: pid, delta: -5 });
        await adminAct(act, { player_id: pid });
      });
    });

    tbody.querySelectorAll(".js-log").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = st.players.find((x) => x.id === btn.dataset.pid);
        if (!p) return;
        const rows = (p.violations || [])
          .map(
            (v) => `
            <tr>
              <td>${esc(v.type_label)}<div class="muted small">${esc(v.detail)}</div></td>
              <td>${esc(v.phase_label)}</td>
              <td><strong>${esc(v.left_at)}</strong></td>
              <td>${v.returned_at ? esc(v.returned_at) : `<span class="badge badge-crimson">Ещё не вернулся!</span>`}</td>
              <td>${v.duration_sec !== null ? `${v.duration_sec} сек` : "—"}</td>
              <td>${v.penalized ? `<span class="badge badge-crimson">Аннулировано</span>` : `<span class="badge badge-amber">Зафиксировано</span>`}</td>
            </tr>`
          )
          .join("");
        openModal(
          `🛡️ Журнал античита: ${p.name} (${p.group})`,
          `<div style="margin-bottom:12px; display:flex; gap:10px; flex-wrap:wrap;">
             <span class="badge badge-gold">Баллы: ${p.score}</span>
             <span class="badge badge-amber">Всего выходов: ${p.away_count}</span>
             <span class="badge badge-crimson">Суммарно вне приложения: ${p.total_away_sec} сек</span>
           </div>
           ${
             p.annul_reason
               ? `<div class="error-box mb-12">Причина аннулирования: ${esc(p.annul_reason)}</div>`
               : ""
           }
           ${
             rows
               ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Событие</th><th>Фаза</th><th>Выход</th><th>Возврат</th><th>Время</th><th>Итог</th></tr></thead><tbody>${rows}</tbody></table></div>`
               : `<p class="muted">Нарушений античита не зафиксировано. Студент не покидал приложение.</p>`
           }`
        );
      });
    });
  }

  function renderAdminAntiCheatFeed(feed) {
    const tbody = $("adm-ac-tbody");
    if (!feed.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center; padding:24px;">Нарушений пока нет. Система отслеживает переключения вкладок, сворачивание окна и копирование.</td></tr>`;
      return;
    }
    tbody.innerHTML = feed
      .map(
        (v) => `
        <tr class="${v.penalized ? "row-away" : ""}">
          <td><strong>${esc(v.player_name)}</strong><div class="muted small">${esc(v.player_group)}</div></td>
          <td>${esc(v.type_label)}<div class="muted small">${esc(v.detail)}</div></td>
          <td><span class="badge badge-muted">${esc(v.phase_label)}</span></td>
          <td><strong>${esc(v.left_at)}</strong></td>
          <td>${v.returned_at ? esc(v.returned_at) : `<span class="badge badge-crimson pulse-danger">Вне приложения</span>`}</td>
          <td>${v.duration_sec !== null ? `<strong>${v.duration_sec} сек</strong>` : "…"}</td>
          <td>${v.penalized ? `<span class="badge badge-crimson">🚨 Баллы аннулированы</span>` : `<span class="badge badge-amber">⚠️ Зафиксировано</span>`}</td>
        </tr>`
      )
      .join("");
  }

  // Topics & Questions Management
  function renderAdminTopics(st) {
    const list = $("adm-topics-list");
    const enabled = new Set(st.settings.enabled_topics || []);
    list.innerHTML = (st.topics || [])
      .map((t) => {
        const isForced = st.forced_next_topic === t.id;
        return `
          <div class="topic-row ${isForced ? "forced" : ""}">
            <label>
              <input type="checkbox" class="js-topic-chk" value="${t.id}" ${enabled.has(t.id) ? "checked" : ""} />
              <span>${esc(t.title)}</span>
            </label>
            <button class="btn btn-xs ${isForced ? "btn-gold" : "btn-ghost"} js-force-topic" data-tid="${t.id}">
              ${isForced ? "★ Выбрана след." : "Следующий"}
            </button>
          </div>`;
      })
      .join("");

    list.querySelectorAll(".js-topic-chk").forEach((chk) => {
      chk.addEventListener("change", () => {
        const checked = Array.from(list.querySelectorAll(".js-topic-chk:checked")).map((c) => parseInt(c.value, 10));
        adminAct("update_settings", { settings: { enabled_topics: checked } });
      });
    });

    list.querySelectorAll(".js-force-topic").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tid = parseInt(btn.dataset.tid, 10);
        const nextVal = st.forced_next_topic === tid ? null : tid;
        adminAct("force_topic", { topic_id: nextVal });
        showToast(nextVal ? `Следующий вопрос будет по Теме №${nextVal}` : "Сброшен ручной выбор темы", "info");
      });
    });

    // Populate dropdowns once
    const qTopicSel = $("q-topic-select");
    const qFilterSel = $("q-filter-topic");
    if (qTopicSel.options.length === 0 && st.topics) {
      qTopicSel.innerHTML = st.topics.map((t) => `<option value="${t.id}">${esc(t.title)}</option>`).join("");
      qFilterSel.innerHTML =
        `<option value="0">Все 13 тем</option>` +
        st.topics.map((t) => `<option value="${t.id}">Тема ${t.id}: ${esc(t.short)}</option>`).join("");
    }
  }

  $("btn-topics-all").addEventListener("click", () => {
    adminAct("update_settings", { settings: { enabled_topics: [1,2,3,4,5,6,7,8,9,10,11,12,13] } });
  });
  $("btn-topics-none").addEventListener("click", () => {
    adminAct("update_settings", { settings: { enabled_topics: [] } });
  });

  async function loadAdminQuestions() {
    const res = await api("/api/admin/questions");
    if (res.ok && res.data.questions) {
      App.questionsCache = res.data.questions;
      renderQuestionsBrowser();
    }
  }

  $("q-filter-topic").addEventListener("change", renderQuestionsBrowser);

  function renderQuestionsBrowser() {
    const filterTid = parseInt($("q-filter-topic").value || "0", 10);
    const items = App.questionsCache.filter((q) => !filterTid || q.topic_id === filterTid);
    const box = $("adm-questions-list");
    const forcedQid = App.state ? App.state.forced_next_question_id : null;

    box.innerHTML = items
      .map(
        (q) => `
        <div class="q-item">
          <div class="q-item-head">
            <span class="badge badge-gold">Тема ${q.topic_id} ${q.custom ? "• Авторский" : ""}</span>
            <div class="head-actions">
              <button class="btn btn-xs ${forcedQid === q.id ? "btn-gold" : "btn-ghost"} js-force-q" data-qid="${esc(q.id)}">
                ${forcedQid === q.id ? "★ Задан след." : "Задать следующим"}
              </button>
              ${q.custom ? `<button class="btn btn-xs btn-crimson-outline js-del-q" data-qid="${esc(q.id)}">Удалить</button>` : ""}
            </div>
          </div>
          <div style="font-weight:600;">${esc(q.question)}</div>
          <div class="q-item-opts">
            ${q.options
              .map((o, i) => `<div class="q-opt-tag ${i === q.correct ? "is-correct" : ""}">${i === q.correct ? "✓ " : ""}${esc(o)}</div>`)
              .join("")}
          </div>
        </div>`
      )
      .join("");

    box.querySelectorAll(".js-force-q").forEach((btn) => {
      btn.addEventListener("click", () => {
        const qid = btn.dataset.qid;
        adminAct("force_question", { question_id: qid });
        showToast("Этот вопрос будет задан в следующем Философском испытании!", "success");
        setTimeout(renderQuestionsBrowser, 200);
      });
    });

    box.querySelectorAll(".js-del-q").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/admin/questions/delete", { method: "POST", body: { id: btn.dataset.qid } });
        loadAdminQuestions();
        showToast("Вопрос удалён.", "info");
      });
    });
  }

  $("form-add-question").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      topic_id: parseInt($("q-topic-select").value, 10),
      question: $("q-text").value.trim(),
      options: [$("q-opt-0").value.trim(), $("q-opt-1").value.trim(), $("q-opt-2").value.trim(), $("q-opt-3").value.trim()].filter(Boolean),
      correct: parseInt($("q-correct").value, 10),
      explanation: $("q-explanation").value.trim(),
    };
    const res = await api("/api/admin/questions", { method: "POST", body: payload });
    if (res.ok && res.data.ok) {
      $("form-add-question").reset();
      showToast("Новый вопрос добавлен в банк!", "success");
      loadAdminQuestions();
    } else {
      showToast(res.data.error || "Ошибка сохранения вопроса", "danger");
    }
  });

  // Settings Form
  function populateSettingsForm(s) {
    if (!s) return;
    $("set-ac-mode").value = s.anticheat_mode;
    $("set-annul-scope").value = s.annul_scope;
    $("set-away-threshold").value = s.away_threshold_sec;
    $("set-max-exits").value = s.max_exits;
    $("set-fullscreen-prompt").checked = !!s.fullscreen_prompt;
    $("set-mafia-count").value = s.mafia_count;
    $("set-detective").checked = !!s.enable_detective;
    $("set-doctor").checked = !!s.enable_doctor;
    $("set-trial-dur").value = s.trial_duration;
    $("set-night-dur").value = s.night_duration;
    $("set-day-dur").value = s.day_duration;
    $("set-dead-quiz").checked = !!s.allow_dead_quiz;
    $("set-day-chat").checked = !!s.allow_day_chat;
  }

  $("form-adm-settings").addEventListener("submit", async (e) => {
    e.preventDefault();
    const settings = {
      anticheat_mode: $("set-ac-mode").value,
      annul_scope: $("set-annul-scope").value,
      away_threshold_sec: Math.max(1, parseInt($("set-away-threshold").value || "3", 10)),
      max_exits: Math.max(1, parseInt($("set-max-exits").value || "2", 10)),
      fullscreen_prompt: $("set-fullscreen-prompt").checked,
      mafia_count: Math.max(0, parseInt($("set-mafia-count").value || "0", 10)),
      enable_detective: $("set-detective").checked,
      enable_doctor: $("set-doctor").checked,
      trial_duration: Math.max(15, parseInt($("set-trial-dur").value || "45", 10)),
      night_duration: Math.max(15, parseInt($("set-night-dur").value || "40", 10)),
      day_duration: Math.max(20, parseInt($("set-day-dur").value || "75", 10)),
      allow_dead_quiz: $("set-dead-quiz").checked,
      allow_day_chat: $("set-day-chat").checked,
    };
    const res = await adminAct("update_settings", { settings });
    if (res.ok) showToast("Настройки игры и античита сохранены!", "success");
  });

  $("form-adm-changepin").addEventListener("submit", async (e) => {
    e.preventDefault();
    const inp = $("inp-new-pin");
    const new_pin = inp.value.trim();
    const res = await api("/api/admin/change-pin", { method: "POST", body: { new_pin } });
    if (res.ok && res.data.ok) {
      inp.value = "";
      showToast("🔐 PIN-код администратора успешно изменён!", "success");
    } else {
      showToast(res.data.error || "Ошибка смены PIN", "danger");
    }
  });

  // Boot!
  init();
})();
