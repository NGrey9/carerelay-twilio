(() => {
  const state = {
    dashboardWs: null,
    simWs: null,
    simCallSid: null,
    simLanguage: "en-US",
    currentStreamBuffer: "",
    isStreaming: false,
    streamStartedAt: 0,
    selectedCallSid: null,
    snapshot: null,
    transcriptByCall: {},
    scenarioAbort: false,
  };

  const $ = (id) => document.getElementById(id);

  function wsUrl(path) {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${window.location.host}${path}`;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function addWireLog(direction, obj) {
    const log = $("wireLog");
    const line = document.createElement("div");
    line.className = `wire-line ${direction}`;
    const prefix = direction === "tx" ? "TX →" : direction === "rx" ? "← RX" : "SYS";
    line.textContent = `[${new Date().toLocaleTimeString()}] ${prefix} ${typeof obj === "string" ? obj : JSON.stringify(obj)}`;
    log.appendChild(line);
    while (log.children.length > 80) {
      log.removeChild(log.firstChild);
    }
    log.scrollTop = log.scrollHeight;
  }

  function speakBrowserTts(text, lang) {
    if (!$("simTtsToggle").checked || !("speechSynthesis" in window)) return;
    try {
      window.speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(text);
      u.lang = lang || state.simLanguage || "en-US";
      u.rate = 1.05;
      window.speechSynthesis.speak(u);
    } catch (_) {}
  }

  function stopBrowserTts() {
    if ("speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch (_) {}
    }
  }

  // =========================================================================
  // Dashboard Live WebSocket Telemetry (/ws/dashboard)
  // =========================================================================

  function connectDashboardWs() {
    const ws = new WebSocket(wsUrl("/ws/dashboard"));
    state.dashboardWs = ws;

    ws.onopen = () => {
      const badge = $("dashboardWsStatus");
      badge.textContent = "● WS LIVE";
      badge.classList.add("online");
    };

    ws.onclose = () => {
      const badge = $("dashboardWsStatus");
      badge.textContent = "● Reconnecting...";
      badge.classList.remove("online");
      setTimeout(connectDashboardWs, 2000);
    };

    ws.onmessage = (evt) => {
      const msg = JSON.parse(evt.data);
      handleDashboardEvent(msg);
    };
  }

  function handleDashboardEvent(msg) {
    const { type, data } = msg;
    if (type === "state_snapshot") {
      state.snapshot = data;
      renderAll();
      return;
    }

    if (!state.snapshot) return;

    if (data?.metrics) {
      state.snapshot.metrics = data.metrics;
      renderMetrics(data.metrics);
    }

    if (type === "call_started" && data.call) {
      upsertCallInList(data.call);
      if (data.turn) appendTurn(data.call.call_sid, data.turn);
      selectCall(data.call.call_sid);
      renderCallsRibbon();
    } else if (type === "transcript_turn" && data.turn) {
      if (data.call) upsertCallInList(data.call);
      appendTurn(data.call_sid, data.turn);
      renderCallsRibbon();
      if (state.selectedCallSid === data.call_sid) {
        renderSelectedCall();
      }
    } else if (type === "interrupt" && data.turn) {
      if (data.call) upsertCallInList(data.call);
      appendTurn(data.call_sid, data.turn);
      renderCallsRibbon();
      if (state.selectedCallSid === data.call_sid) {
        renderSelectedCall();
      }
    } else if (type === "dtmf" && data.turn) {
      appendTurn(data.call_sid, data.turn);
      if (state.selectedCallSid === data.call_sid) {
        renderSelectedCall();
      }
    } else if (type === "tool_call") {
      if (data.tool) {
        state.snapshot.tool_calls = [
          { ...data.tool, call_sid: data.call_sid, created_at: new Date().toISOString() },
          ...(state.snapshot.tool_calls || []),
        ].slice(0, 40);
      }
      if (data.appointments) state.snapshot.appointments = data.appointments;
      if (data.open_slots) state.snapshot.open_slots = data.open_slots;
      if (data.sms_outbox) state.snapshot.sms_outbox = data.sms_outbox;
      if (data.escalations) state.snapshot.escalations = data.escalations;
      renderInspector();
    } else if (type === "escalation_alert") {
      showEmergencyBanner(data);
    } else if ((type === "call_ended" || type === "handoff_callback") && data.call) {
      upsertCallInList(data.call);
      if (data.turn) appendTurn(data.call.call_sid, data.turn);
      renderCallsRibbon();
      if (state.selectedCallSid === data.call.call_sid) {
        renderSelectedCall();
      }
    }
  }

  function upsertCallInList(call) {
    const list = state.snapshot.calls || [];
    const idx = list.findIndex((c) => c.call_sid === call.call_sid);
    if (idx >= 0) {
      list[idx] = call;
    } else {
      list.unshift(call);
    }
    state.snapshot.calls = list.slice(0, 30);
  }

  function appendTurn(callSid, turn) {
    if (!state.transcriptByCall[callSid]) {
      state.transcriptByCall[callSid] = [];
    }
    const existing = state.transcriptByCall[callSid];
    if (!turn.id || !existing.some((t) => t.id === turn.id)) {
      existing.push(turn);
    }
  }

  function showEmergencyBanner(alert) {
    const banner = $("emergencyBanner");
    $("emergencyBannerText").textContent =
      `Ticket ${alert.ticket_id} | Call ${alert.call_sid} | Queue: ${alert.target_queue} — ${alert.summary}`;
    banner.classList.remove("hidden");
  }

  async function selectCall(callSid) {
    state.selectedCallSid = callSid;
    if (!state.transcriptByCall[callSid]) {
      try {
        const res = await fetch(`/api/calls/${encodeURIComponent(callSid)}`);
        if (res.ok) {
          const detail = await res.json();
          state.transcriptByCall[callSid] = detail.transcript || [];
        }
      } catch (_) {}
    }
    renderCallsRibbon();
    renderSelectedCall();
  }

  function renderAll() {
    const snap = state.snapshot;
    if (!snap) return;
    $("clinicName").textContent = `${snap.clinic_name} — Multilingual Voice AI Receptionist & Emergency Triage`;
    $("llmProviderBadge").textContent = `ENGINE: ${String(snap.llm_provider || "local").toUpperCase()}`;
    $("twilioModeBadge").textContent = snap.twilio_live_configured ? "TWILIO: LIVE PSTN" : "TWILIO: SIMULATOR READY";
    renderMetrics(snap.metrics);
    renderCallsRibbon();
    if (!state.selectedCallSid && snap.calls?.length) {
      selectCall(snap.calls[0].call_sid);
    } else {
      renderSelectedCall();
    }
    renderInspector();
  }

  function renderMetrics(m) {
    if (!m) return;
    $("kpiActiveCalls").textContent = m.active_calls;
    $("kpiTotalCalls").textContent = `${m.total_calls} total calls`;
    $("kpiAvgLatency").textContent = `${m.avg_turn_latency_ms} ms`;
    $("kpiBooked").textContent = m.booked_appointments;
    $("kpiOpenSlots").textContent = `${m.open_slots} open slots (conflict-free)`;
    $("kpiEscalations").textContent = m.total_escalations;
    $("kpiEmergencies").textContent = `${m.emergency_alerts} P1 emergencies`;
    $("kpiInterrupts").textContent = m.barge_in_interrupts;
    $("kpiTools").textContent = m.total_tool_calls;
  }

  function renderCallsRibbon() {
    const ribbon = $("callsRibbon");
    const calls = state.snapshot?.calls || [];
    if (!calls.length) {
      ribbon.innerHTML = '<div class="empty-state">Waiting for inbound or simulated calls...</div>';
      return;
    }
    ribbon.innerHTML = calls
      .map((c) => {
        const selected = c.call_sid === state.selectedCallSid ? "selected" : "";
        const sevClass =
          c.severity === "emergency"
            ? "pill-danger"
            : c.status === "active"
            ? "pill-success"
            : "pill-muted";
        return `
          <div class="call-chip ${selected}" data-call-sid="${escapeHtml(c.call_sid)}">
            <div class="call-chip-top">
              <span>${escapeHtml(c.caller_name || c.caller_from || c.call_sid.slice(0, 12))}</span>
              <span class="pill ${sevClass}">${escapeHtml(c.status)}</span>
            </div>
            <div class="call-chip-sub">
              ${escapeHtml(c.language)} · ${Number(c.avg_latency_ms || 0).toFixed(1)} ms · ⚡${c.interrupt_count || 0}
            </div>
          </div>
        `;
      })
      .join("");

    ribbon.querySelectorAll(".call-chip").forEach((el) => {
      el.addEventListener("click", () => selectCall(el.dataset.callSid));
    });
  }

  function renderSelectedCall() {
    const sid = state.selectedCallSid;
    const feed = $("transcriptFeed");
    const statsBar = $("callStatsBar");
    if (!sid) {
      $("selectedCallMeta").textContent = "No call selected";
      statsBar.classList.add("hidden");
      return;
    }

    const call = (state.snapshot?.calls || []).find((c) => c.call_sid === sid);
    $("selectedCallMeta").textContent = sid;
    if (call) {
      statsBar.classList.remove("hidden");
      $("statStatus").textContent = String(call.status || "").toUpperCase();
      $("statStatus").className =
        "pill " +
        (call.status === "escalated" ? "pill-danger" : call.status === "active" ? "pill-success" : "pill-muted");
      $("statLang").textContent = call.language || "en-US";
      $("statSeverity").textContent = `Severity: ${call.severity || "routine"}`;
      $("statSeverity").className =
        "pill " +
        (call.severity === "emergency" ? "pill-danger" : call.severity === "urgent" ? "pill-amber" : "pill-muted");
      $("statConfidence").textContent = `Confidence: ${Math.round((call.confidence || 0.94) * 100)}%`;
      $("statLatency").textContent = `Avg: ${Number(call.avg_latency_ms || 0).toFixed(1)} ms`;
      $("statInterrupts").textContent = `Interrupts: ${call.interrupt_count || 0}`;
    }

    const turns = state.transcriptByCall[sid] || [];
    if (!turns.length) {
      feed.innerHTML = '<div class="empty-state">No transcript turns recorded yet.</div>';
      return;
    }

    feed.innerHTML = turns
      .map((t) => {
        let cls = "turn-system";
        if (t.role === "caller") cls = "turn-caller";
        else if (t.role === "assistant") cls = "turn-assistant";
        if (t.event_type === "interrupt") cls = "turn-interrupt";
        if (t.metadata?.severity === "emergency") cls += " turn-emergency";

        const lat = t.latency_ms != null ? `<span>${Number(t.latency_ms).toFixed(1)} ms</span>` : "";
        const label = `${t.role.toUpperCase()} · ${t.event_type}`;
        return `
          <div class="turn-bubble ${cls}">
            <div class="turn-meta">
              <span>${escapeHtml(label)}</span>
              ${lat}
            </div>
            <div>${escapeHtml(t.content)}</div>
          </div>
        `;
      })
      .join("");
    feed.scrollTop = feed.scrollHeight;
  }

  function renderInspector() {
    const snap = state.snapshot;
    if (!snap) return;

    // 1. Tool calls
    const toolsEl = $("toolCallsList");
    const tools = snap.tool_calls || [];
    toolsEl.innerHTML = tools.length
      ? tools
          .map(
            (t) => `
          <div class="item-card">
            <div class="item-top">
              <span>🛠️ ${escapeHtml(t.tool_name)}</span>
              <span class="pill ${t.success ? "pill-success" : "pill-danger"}">
                ${t.success ? "OK" : "CONFLICT/ERR"} · ${Number(t.latency_ms).toFixed(1)}ms
              </span>
            </div>
            <div class="item-json">args: ${escapeHtml(JSON.stringify(t.arguments))}</div>
            <div class="item-json">result: ${escapeHtml(JSON.stringify(t.result))}</div>
          </div>
        `
          )
          .join("")
      : '<div class="empty-state">No tool executions yet.</div>';

    // 2. Appointments & Open Slots & Orders
    const appts = snap.appointments || [];
    $("appointmentsList").innerHTML = appts.length
      ? appts
          .map(
            (a) => `
          <div class="item-card">
            <div class="item-top">
              <span>${escapeHtml(a.confirmation_code)} — ${escapeHtml(a.patient_name)}</span>
              <span class="pill ${a.status === "booked" ? "pill-success" : "pill-muted"}">${escapeHtml(a.status)}</span>
            </div>
            <div>${escapeHtml(a.provider)} (${escapeHtml(a.specialty)}) · <code>${escapeHtml(a.slot_start)}</code></div>
          </div>
        `
          )
          .join("")
      : '<div class="empty-state">No appointments yet.</div>';

    const slots = snap.open_slots || [];
    $("openSlotsGrid").innerHTML = slots
      .map(
        (s) => `
        <div class="slot-pill">
          <span>${escapeHtml(s.provider)} (${escapeHtml(s.specialty)})</span>
          <code>${escapeHtml(s.slot_start)}</code>
        </div>
      `
      )
      .join("");

    const orders = snap.orders || [];
    $("ordersList").innerHTML = orders
      .map(
        (o) => `
        <div class="item-card">
          <div class="item-top">
            <span><code>${escapeHtml(o.reference_code)}</code> · ${escapeHtml(o.customer_name)}</span>
            <span class="pill pill-muted">${escapeHtml(o.item_type)}</span>
          </div>
          <div>${escapeHtml(o.status)} — ${escapeHtml(o.details)}</div>
        </div>
      `
      )
      .join("");

    // 3. Escalations & SMS
    const escs = snap.escalations || [];
    $("escalationsList").innerHTML = escs.length
      ? escs
          .map(
            (e) => `
          <div class="item-card ${e.severity === "emergency" ? "alert-emergency" : ""}">
            <div class="item-top">
              <span>${escapeHtml(e.ticket_id)} · ${escapeHtml(e.target_queue)}</span>
              <span class="pill ${e.severity === "emergency" ? "pill-danger" : "pill-amber"}">${escapeHtml(e.severity)}</span>
            </div>
            <div>${escapeHtml(e.summary)}</div>
            <div class="item-json">${escapeHtml(JSON.stringify(e.handoff_payload))}</div>
          </div>
        `
          )
          .join("")
      : '<div class="empty-state">No escalations triggered.</div>';

    const sms = snap.sms_outbox || [];
    $("smsList").innerHTML = sms.length
      ? sms
          .map(
            (s) => `
          <div class="item-card">
            <div class="item-top">
              <span>✉️ ${escapeHtml(s.to_number)}</span>
              <span class="pill pill-success">${escapeHtml(s.status)}</span>
            </div>
            <div>${escapeHtml(s.body)}</div>
          </div>
        `
          )
          .join("")
      : '<div class="empty-state">No SMS confirmations sent yet.</div>';
  }

  // =========================================================================
  // Interactive Browser Call Simulator (Real /ws/conversation client)
  // =========================================================================

  function setSimUiConnected(connected) {
    $("btnStartCall").disabled = connected;
    $("btnEndCall").disabled = !connected;
    $("btnBargeIn").disabled = !connected;
    $("promptInput").disabled = !connected;
    $("btnSendPrompt").disabled = !connected;
    $("btnMic").disabled = !connected;
    document.querySelectorAll(".key-btn").forEach((b) => (b.disabled = !connected));

    const badge = $("simCallState");
    badge.textContent = connected ? "LIVE CALL" : "IDLE";
    badge.className = "pill " + (connected ? "pill-success" : "pill-muted");
  }

  function startSimulatedCall(overrides = {}) {
    return new Promise((resolve) => {
      if (state.simWs && state.simWs.readyState === WebSocket.OPEN) {
        state.simWs.close();
      }
      stopBrowserTts();
      state.currentStreamBuffer = "";
      state.isStreaming = false;
      const callSid = `CA_WEB_${Math.random().toString(16).slice(2, 10).toUpperCase()}`;
      const sessionId = `VX_WEB_${Math.random().toString(16).slice(2, 10).toUpperCase()}`;
      const callerPhone = overrides.callerPhone || $("simCallerPhone").value.trim() || "+14155550142";
      const callerName = overrides.callerName || $("simCallerName").value.trim() || "Jordan Taylor";
      const language = overrides.language || $("simLanguage").value || "en-US";
      state.simCallSid = callSid;
      state.simLanguage = language;

      const ws = new WebSocket(wsUrl("/ws/conversation"));
      state.simWs = ws;

      ws.onopen = () => {
        setSimUiConnected(true);
        const setupPayload = {
          type: "setup",
          sessionId,
          accountSid: "AC_SIMULATED_DEVPOST_DEMO",
          callSid,
          from: callerPhone,
          to: "+14155550100",
          callerName,
          customParameters: {
            clinic: "Harbor Health Clinic",
            language,
            source: "browser_simulator",
          },
        };
        ws.send(JSON.stringify(setupPayload));
        addWireLog("tx", setupPayload);
        $("liveStreamText").textContent =
          "Connected to CareRelay! Speak, type a caller prompt, press DTMF keys, or click Barge-In.";
        resolve(callSid);
      };

      ws.onmessage = (evt) => {
        const frame = JSON.parse(evt.data);
        addWireLog("rx", frame);

        if (frame.type === "text") {
          if (!state.isStreaming) {
            state.currentStreamBuffer = "";
            state.isStreaming = true;
            state.streamStartedAt = performance.now();
          }
          state.currentStreamBuffer += frame.token || "";
          $("liveStreamText").textContent = state.currentStreamBuffer;
          if (frame.last) {
            state.isStreaming = false;
            speakBrowserTts(state.currentStreamBuffer, state.simLanguage);
          }
        } else if (frame.type === "language") {
          state.simLanguage = frame.ttsLanguage || state.simLanguage;
          addWireLog("sys", `Switched TTS/STT language to ${state.simLanguage}`);
        } else if (frame.type === "sendDigits") {
          addWireLog("sys", `Outbound DTMF tones emitted: ${frame.digits}`);
        } else if (frame.type === "end") {
          state.isStreaming = false;
          addWireLog("sys", `ConversationRelay session ended -> handoffData=${frame.handoffData}`);
          setTimeout(() => {
            if (state.simWs === ws && ws.readyState === WebSocket.OPEN) {
              ws.close();
            }
          }, 300);
        }
      };

      ws.onclose = () => {
        if (state.simWs === ws) {
          state.simWs = null;
          state.isStreaming = false;
          setSimUiConnected(false);
          addWireLog("sys", "WebSocket closed.");
        }
      };
    });
  }

  function sendPrompt(text) {
    if (!state.simWs || state.simWs.readyState !== WebSocket.OPEN) return;
    const payload = {
      type: "prompt",
      voicePrompt: text,
      lang: state.simLanguage,
      last: true,
    };
    state.currentStreamBuffer = "";
    state.isStreaming = false;
    state.simWs.send(JSON.stringify(payload));
    addWireLog("tx", payload);
  }

  function sendDtmf(digit) {
    if (!state.simWs || state.simWs.readyState !== WebSocket.OPEN) return;
    stopBrowserTts();
    const payload = { type: "dtmf", digit: String(digit) };
    state.simWs.send(JSON.stringify(payload));
    addWireLog("tx", payload);
  }

  function sendBargeInInterrupt(customHeard = null) {
    if (!state.simWs || state.simWs.readyState !== WebSocket.OPEN) return;
    stopBrowserTts();
    const heard =
      customHeard !== null
        ? customHeard
        : state.currentStreamBuffer
        ? state.currentStreamBuffer.slice(0, Math.max(24, Math.floor(state.currentStreamBuffer.length * 0.45)))
        : "I checked our live schedule";
    const durationMs = state.streamStartedAt
      ? Math.max(180, Math.round(performance.now() - state.streamStartedAt))
      : 420;
    state.isStreaming = false;
    const payload = {
      type: "interrupt",
      utteranceUntilInterrupt: heard,
      durationUntilInterruptMs: durationMs,
    };
    state.simWs.send(JSON.stringify(payload));
    addWireLog("tx", payload);
    $("liveStreamText").textContent = `⚡ Interrupted after ${durationMs}ms (heard: "${heard}")`;
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  async function runGuidedScenario(name) {
    state.scenarioAbort = false;
    if (name === "booking_interrupt") {
      await startSimulatedCall({ callerName: "Maya Lin", callerPhone: "+14155550177", language: "en-US" });
      await sleep(350);
      sendPrompt("Hi, what appointment slots do you have with Dr. Sarah Chen?");
      await sleep(450);
      sendBargeInInterrupt("I checked our live schedule at Harbor Health Clinic.");
      await sleep(350);
      sendPrompt("Actually, book me with Dr. Sarah Chen at 2027-01-20T10:30, my name is Maya Lin.");
      await sleep(900);
      sendPrompt("Wait, please reschedule my appointment to 2027-01-20T14:00 instead.");
    } else if (name === "emergency_triage") {
      await startSimulatedCall({ callerName: "David Kim", callerPhone: "+14155550188", language: "en-US" });
      await sleep(350);
      sendPrompt("Help, I have severe chest pain and shortness of breath right now!");
    } else if (name === "rx_dtmf") {
      await startSimulatedCall({ callerName: "Alex Rivera", callerPhone: "+14155550101", language: "en-US" });
      await sleep(350);
      sendPrompt("Can you check my prescription status for RX-4091?");
      await sleep(800);
      sendDtmf("#");
    } else if (name === "multilingual_vi") {
      await startSimulatedCall({ callerName: "Minh Nguyen", callerPhone: "+84901234567", language: "en-US" });
      await sleep(350);
      sendPrompt("Xin chào, tôi muốn nói tiếng Việt.");
      await sleep(750);
      sendPrompt("Kiểm tra giúp tôi đơn thuốc RX-5512 nhé.");
    }
  }

  // =========================================================================
  // Event Wiring
  // =========================================================================

  $("btnStartCall").addEventListener("click", () => startSimulatedCall());
  $("btnEndCall").addEventListener("click", () => {
    stopBrowserTts();
    if (state.simWs) state.simWs.close();
  });
  $("btnBargeIn").addEventListener("click", () => sendBargeInInterrupt());

  $("promptForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const text = $("promptInput").value.trim();
    if (!text) return;
    $("promptInput").value = "";
    sendPrompt(text);
  });

  document.querySelectorAll(".key-btn").forEach((btn) => {
    btn.addEventListener("click", () => sendDtmf(btn.dataset.digit));
  });

  document.querySelectorAll(".btn-scenario").forEach((btn) => {
    btn.addEventListener("click", () => runGuidedScenario(btn.dataset.scenario));
  });

  // Web Speech API Microphone input (when browser supports it)
  $("btnMic").addEventListener("click", () => {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      alert("Browser SpeechRecognition is unavailable in this browser; please type your prompt or click a scenario.");
      return;
    }
    const rec = new SR();
    rec.lang = state.simLanguage || "en-US";
    rec.interimResults = false;
    rec.onresult = (event) => {
      const transcript = event.results[0][0].transcript;
      sendPrompt(transcript);
    };
    rec.start();
  });

  // Inspector Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });

  $("dismissBannerBtn").addEventListener("click", () => {
    $("emergencyBanner").classList.add("hidden");
  });

  $("resetDemoBtn").addEventListener("click", async () => {
    state.selectedCallSid = null;
    state.transcriptByCall = {};
    $("emergencyBanner").classList.add("hidden");
    $("wireLog").innerHTML = "";
    await fetch("/api/demo/reset", { method: "POST" });
  });

  // Outbound Call Modal
  $("openOutboundBtn").addEventListener("click", () => {
    $("outboundResult").classList.add("hidden");
    $("outboundModal").classList.remove("hidden");
  });
  $("closeOutboundBtn").addEventListener("click", () => {
    $("outboundModal").classList.add("hidden");
  });
  $("outboundForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = await fetch("/api/calls/outbound", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        to_number: $("outboundPhone").value.trim(),
        caller_name: $("outboundName").value.trim(),
        language: $("outboundLang").value,
      }),
    });
    const data = await res.json();
    const out = $("outboundResult");
    out.textContent = JSON.stringify(data, null, 2);
    out.classList.remove("hidden");
  });

  connectDashboardWs();
})();
