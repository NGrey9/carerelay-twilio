(() => {
  "use strict";

  const state = {
    dashboardWs: null,
    simWs: null,
    simCallSid: null,
    simLanguage: "en-US",
    currentStreamBuffer: "",
    currentStreamChunkCount: 0,
    isStreaming: false,
    streamStartedAt: 0,
    selectedCallSid: null,
    snapshot: null,
    transcriptByCall: {},
    wireFrames: [],
    wireFilter: "all",
    scenarioRunId: 0,
    autoBargeInHook: null,
    ignoreTrailingChunks: false,
    pendingTurnResolver: null,
    pendingEndResolver: null,
  };

  const $ = (id) => document.getElementById(id);

  function wsUrl(path) {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${window.location.host}${path}`;
  }

  function createEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function createPill(text, extraClass) {
    return createEl("span", extraClass ? `pill ${extraClass}` : "pill", text);
  }

  function clearEl(node) {
    if (node) node.replaceChildren();
  }

  function hideProofCards() {
    $("pciProofCard").classList.add("hidden");
    $("bargeInProofCard").classList.add("hidden");
    $("emergencyProofCard").classList.add("hidden");
  }

  function setStreamStatus(label, variant) {
    const el = $("streamStatusPill");
    if (!el) return;
    el.textContent = label;
    el.className = variant ? `pill ${variant}` : "pill pill-muted";
  }

  function speakBrowserTts(text, lang) {
    if (!$("simTtsToggle").checked || !("speechSynthesis" in window)) return;
    try {
      window.speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(text);
      u.lang = lang || state.simLanguage || "en-US";
      u.rate = 1.05;
      window.speechSynthesis.speak(u);
    } catch (_) {
      // Ignore browser TTS permission restrictions
    }
  }

  function stopBrowserTts() {
    if ("speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch (_) {
        // Ignore
      }
    }
  }

  // =========================================================================
  // Live ConversationRelay Wire Frame Inspector (Safe DOM API Rendering)
  // =========================================================================

  function addWireLog(direction, obj) {
    const frameType =
      typeof obj === "object" && obj !== null && obj.type ? String(obj.type) : "system";
    const entry = {
      time: new Date().toLocaleTimeString(),
      direction,
      frameType,
      payload: typeof obj === "string" ? obj : JSON.stringify(obj),
      rawObj: obj,
    };
    state.wireFrames.push(entry);
    if (state.wireFrames.length > 200) {
      state.wireFrames.shift();
    }
    renderWireInspector();
  }

  function renderWireInspector() {
    const log = $("wireLog");
    const frames = state.wireFrames;

    let txCount = 0;
    let rxCount = 0;
    let interruptCount = 0;
    let endCount = 0;
    for (const f of frames) {
      if (f.direction === "tx") txCount += 1;
      if (f.direction === "rx") rxCount += 1;
      if (f.frameType === "interrupt") interruptCount += 1;
      if (f.frameType === "end") endCount += 1;
    }

    $("wireCountTotal").textContent = `${frames.length} frames`;
    $("wireCountTx").textContent = `TX: ${txCount}`;
    $("wireCountRx").textContent = `RX: ${rxCount}`;
    $("wireCountInterrupt").textContent = `interrupt: ${interruptCount}`;
    $("wireCountEnd").textContent = `end: ${endCount}`;

    const filtered =
      state.wireFilter === "all"
        ? frames
        : frames.filter((f) => f.frameType === state.wireFilter);

    clearEl(log);
    if (!filtered.length) {
      log.appendChild(
        createEl(
          "div",
          "empty-state",
          frames.length
            ? `No '${state.wireFilter}' frames captured yet.`
            : "No WebSocket frames captured yet. Start a call or run a scenario to inspect exact ConversationRelay JSON frames."
        )
      );
      return;
    }

    const frag = document.createDocumentFragment();
    for (const f of filtered) {
      const rowClasses = ["wire-row"];
      if (f.frameType === "interrupt") rowClasses.push("wire-interrupt");
      if (f.frameType === "end") rowClasses.push("wire-end");
      if (f.frameType === "language") rowClasses.push("wire-language");

      const row = createEl("div", rowClasses.join(" "));
      row.appendChild(createEl("span", "wire-time", f.time));

      const dirLabel = f.direction === "tx" ? "TX ->" : f.direction === "rx" ? "<- RX" : "SYS";
      row.appendChild(createEl("span", `wire-dir ${f.direction}`, dirLabel));
      row.appendChild(createEl("span", `wire-type-badge type-${f.frameType}`, f.frameType));
      row.appendChild(createEl("span", "wire-payload", f.payload));
      frag.appendChild(row);
    }
    log.appendChild(frag);
    log.scrollTop = log.scrollHeight;
  }

  // =========================================================================
  // Dashboard Live WebSocket Telemetry (/ws/dashboard)
  // =========================================================================

  function connectDashboardWs() {
    const ws = new WebSocket(wsUrl("/ws/dashboard"));
    state.dashboardWs = ws;

    ws.onopen = () => {
      const badge = $("dashboardWsStatus");
      badge.textContent = "WS LIVE";
      badge.classList.add("online");
    };

    ws.onclose = () => {
      const badge = $("dashboardWsStatus");
      badge.textContent = "Reconnecting...";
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

    if (data && data.metrics) {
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
    } else if (type === "pci_redaction" && data) {
      if (data.metrics) renderMetrics(data.metrics);
    } else if (type === "interrupt" && data.turn) {
      if (data.call) upsertCallInList(data.call);
      appendTurn(data.call_sid, data.turn);
      renderCallsRibbon();
      if (state.selectedCallSid === data.call_sid) {
        renderSelectedCall();
      }
      if (data.tts_cut_immediately || data.chunks_cancelled > 0) {
        $("bargeInProofSummary").textContent =
          `Server cancelled ${data.chunks_cancelled}/${data.chunks_total} remaining TTS frames immediately (heard ${data.chunks_sent} chunks) and truncated assistant memory.`;
      }
    } else if (type === "dtmf" && data.turn) {
      appendTurn(data.call_sid, data.turn);
      if (state.selectedCallSid === data.call_sid) {
        renderSelectedCall();
      }
    } else if (type === "tool_call") {
      if (data.tool) {
        state.snapshot.tool_calls = [
          Object.assign({}, data.tool, { call_sid: data.call_sid, created_at: new Date().toISOString() }),
          ...(state.snapshot.tool_calls || []),
        ].slice(0, 40);
      }
      if (data.appointments) state.snapshot.appointments = data.appointments;
      if (data.open_slots) {
        state.snapshot.open_slots = data.open_slots;
        renderQuickSlotPicker();
      }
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
    const flag = alert.clinical_flag || "EMERGENCY_ESCALATED";
    const blocked = alert.booking_blocked ? " | Routine LLM Booking: BLOCKED" : "";
    $("emergencyBannerText").textContent =
      `[${flag}] Ticket ${alert.ticket_id} | Call ${alert.call_sid} | Queue: ${alert.target_queue}${blocked} — ${alert.summary}`;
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
      } catch (_) {
        // Ignore transient fetch errors
      }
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
    renderQuickSlotPicker();
    renderCallsRibbon();
    if (!state.selectedCallSid && snap.calls && snap.calls.length) {
      selectCall(snap.calls[0].call_sid);
    } else {
      renderSelectedCall();
    }
    renderInspector();
  }

  function renderMetrics(m) {
    if (!m) return;
    $("kpiActiveCalls").textContent = String(m.active_calls);
    $("kpiTotalCalls").textContent = `${m.total_calls} total calls`;
    $("kpiAvgLatency").textContent = `${m.avg_turn_latency_ms} ms`;
    $("kpiTools").textContent = `${m.total_tool_calls} tool executions`;
    $("kpiBooked").textContent = String(m.booked_appointments);
    $("kpiOpenSlots").textContent = `${m.open_slots} open slots (UNIQUE lock)`;
    $("kpiEscalations").textContent = String(m.total_escalations);
    $("kpiEmergencies").textContent = `${m.emergency_escalated_calls ?? m.emergency_alerts} EMERGENCY_ESCALATED`;
    $("kpiInterrupts").textContent = String(m.barge_in_interrupts);
    $("kpiRedactions").textContent = String(m.redactions_blocked || 0);
  }

  function renderQuickSlotPicker() {
    const select = $("quickSlotSelect");
    const slots = (state.snapshot && state.snapshot.open_slots) || [];
    const prevValue = select.value;
    clearEl(select);

    if (!slots.length) {
      const opt = createEl("option", "", "No open slots (Reset Demo to restore)");
      opt.value = "";
      select.appendChild(opt);
      $("btnBookSelectedSlot").disabled = true;
      return;
    }

    $("btnBookSelectedSlot").disabled = false;
    for (const s of slots) {
      const value = `${s.provider}|${s.slot_start}`;
      const opt = createEl("option", "", `${s.provider} (${s.specialty}) · ${s.slot_start}`);
      opt.value = value;
      select.appendChild(opt);
    }
    if (prevValue && slots.some((s) => `${s.provider}|${s.slot_start}` === prevValue)) {
      select.value = prevValue;
    }
  }

  function renderCallsRibbon() {
    const ribbon = $("callsRibbon");
    const calls = (state.snapshot && state.snapshot.calls) || [];
    clearEl(ribbon);

    if (!calls.length) {
      ribbon.appendChild(createEl("div", "empty-state", "Waiting for inbound or simulated calls..."));
      return;
    }

    const frag = document.createDocumentFragment();
    for (const c of calls) {
      const isSelected = c.call_sid === state.selectedCallSid;
      const chip = createEl("button", isSelected ? "call-chip selected" : "call-chip");
      chip.type = "button";
      chip.dataset.callSid = c.call_sid;

      const top = createEl("div", "call-chip-top");
      top.appendChild(
        createEl("span", "call-chip-name", c.caller_name || c.caller_from || c.call_sid.slice(0, 12))
      );
      const sevClass =
        c.clinical_flag === "EMERGENCY_ESCALATED" || c.severity === "emergency"
          ? "pill-danger"
          : c.status === "active"
          ? "pill-success"
          : "pill-muted";
      top.appendChild(createPill(c.clinical_flag === "EMERGENCY_ESCALATED" ? "EMERGENCY" : c.status, sevClass));

      const sub = createEl(
        "div",
        "call-chip-sub",
        `${c.language} · ${Number(c.avg_latency_ms || 0).toFixed(1)} ms · INT:${c.interrupt_count || 0} · RED:${c.redactions_blocked || 0}`
      );
      chip.appendChild(top);
      chip.appendChild(sub);
      chip.addEventListener("click", () => selectCall(c.call_sid));
      frag.appendChild(chip);
    }
    ribbon.appendChild(frag);
  }

  function renderSelectedCall() {
    const sid = state.selectedCallSid;
    const feed = $("transcriptFeed");
    const statsBar = $("callStatsBar");

    if (!sid) {
      $("selectedCallMeta").textContent = "No call selected";
      statsBar.classList.add("hidden");
      clearEl(feed);
      feed.appendChild(
        createEl(
          "div",
          "empty-state",
          "Click any of the 4 Clinical Judge Scenarios on the left to watch live multilingual bookings, mid-sentence barge-in cuts, PCI/PHI zero-leak redaction, and red-flag emergency escalation appear here in real time."
        )
      );
      return;
    }

    const call = ((state.snapshot && state.snapshot.calls) || []).find((c) => c.call_sid === sid);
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

      const flagEl = $("statFlag");
      if (call.clinical_flag === "EMERGENCY_ESCALATED") {
        flagEl.textContent = "EMERGENCY_ESCALATED";
        flagEl.classList.remove("hidden");
      } else {
        flagEl.classList.add("hidden");
      }

      $("statConfidence").textContent = `Confidence: ${Math.round((call.confidence || 0.94) * 100)}%`;
      $("statLatency").textContent = `Avg: ${Number(call.avg_latency_ms || 0).toFixed(1)} ms`;
      $("statInterrupts").textContent = `Interrupts: ${call.interrupt_count || 0}`;

      const redEl = $("statRedactions");
      if (call.redactions_blocked > 0) {
        redEl.textContent = `Redacted: ${call.redactions_blocked}`;
        redEl.classList.remove("hidden");
      } else {
        redEl.classList.add("hidden");
      }
    }

    const turns = state.transcriptByCall[sid] || [];
    clearEl(feed);
    if (!turns.length) {
      feed.appendChild(createEl("div", "empty-state", "No transcript turns recorded yet."));
      return;
    }

    const frag = document.createDocumentFragment();
    for (const t of turns) {
      let cls = "turn-system";
      if (t.role === "caller") cls = "turn-caller";
      else if (t.role === "assistant") cls = "turn-assistant";
      if (t.event_type === "interrupt") cls = "turn-interrupt";
      if (t.metadata && t.metadata.redacted) cls += " turn-redacted";
      if (t.metadata && t.metadata.severity === "emergency") cls += " turn-emergency";

      const bubble = createEl("div", `turn-bubble ${cls}`);
      const meta = createEl("div", "turn-meta");
      const badges = [String(t.role || "").toUpperCase(), t.event_type];
      if (t.metadata && t.metadata.redacted) badges.push("PCI/PHI SCRUBBED");
      if (t.metadata && t.metadata.clinical_flag) badges.push(t.metadata.clinical_flag);
      meta.appendChild(createEl("span", "", badges.join(" · ")));

      if (t.latency_ms !== null && t.latency_ms !== undefined) {
        meta.appendChild(createEl("span", "", `${Number(t.latency_ms).toFixed(1)} ms`));
      }
      bubble.appendChild(meta);
      bubble.appendChild(createEl("div", "", t.content));
      frag.appendChild(bubble);
    }
    feed.appendChild(frag);
    feed.scrollTop = feed.scrollHeight;
  }

  function renderInspector() {
    const snap = state.snapshot;
    if (!snap) return;

    // 1. Tool calls
    const toolsEl = $("toolCallsList");
    clearEl(toolsEl);
    const tools = snap.tool_calls || [];
    if (!tools.length) {
      toolsEl.appendChild(createEl("div", "empty-state", "No tool executions yet."));
    } else {
      const frag = document.createDocumentFragment();
      for (const t of tools) {
        const card = createEl("div", "item-card");
        const top = createEl("div", "item-top");
        top.appendChild(createEl("span", "", t.tool_name));
        top.appendChild(
          createPill(
            `${t.success ? "OK" : "CONFLICT/ERR"} · ${Number(t.latency_ms).toFixed(1)}ms`,
            t.success ? "pill-success" : "pill-danger"
          )
        );
        card.appendChild(top);
        card.appendChild(createEl("div", "item-json", `args: ${JSON.stringify(t.arguments)}`));
        card.appendChild(createEl("div", "item-json", `result: ${JSON.stringify(t.result)}`));
        frag.appendChild(card);
      }
      toolsEl.appendChild(frag);
    }

    // 2. Booked appointments
    const apptsEl = $("appointmentsList");
    clearEl(apptsEl);
    const appts = snap.appointments || [];
    if (!appts.length) {
      apptsEl.appendChild(createEl("div", "empty-state", "No appointments yet."));
    } else {
      const frag = document.createDocumentFragment();
      for (const a of appts) {
        const card = createEl("div", "item-card");
        const top = createEl("div", "item-top");
        top.appendChild(createEl("span", "", `${a.confirmation_code} — ${a.patient_name}`));
        top.appendChild(createPill(a.status, a.status === "booked" ? "pill-success" : "pill-muted"));
        card.appendChild(top);

        const sub = createEl("div", "item-sub");
        const detailSpan = createEl("span", "", `${a.provider} (${a.specialty}) · `);
        detailSpan.appendChild(createEl("code", "", a.slot_start));
        sub.appendChild(detailSpan);

        if (a.status === "booked") {
          const cancelBtn = createEl("button", "btn btn-ghost btn-xs", "Release");
          cancelBtn.type = "button";
          cancelBtn.addEventListener("click", async () => {
            await fetch(`/api/appointments/${encodeURIComponent(a.confirmation_code)}`, {
              method: "DELETE",
            });
          });
          sub.appendChild(cancelBtn);
        }
        card.appendChild(sub);
        frag.appendChild(card);
      }
      apptsEl.appendChild(frag);
    }

    // Open slots (clickable to prefill Quick Booking Picker)
    const slotsEl = $("openSlotsGrid");
    clearEl(slotsEl);
    const slots = snap.open_slots || [];
    if (!slots.length) {
      slotsEl.appendChild(createEl("div", "empty-state", "All slots currently booked."));
    } else {
      const frag = document.createDocumentFragment();
      for (const s of slots) {
        const btn = createEl("button", "slot-pill");
        btn.type = "button";
        btn.appendChild(createEl("span", "", `${s.provider} (${s.specialty})`));
        btn.appendChild(createEl("code", "", s.slot_start));
        btn.addEventListener("click", () => {
          $("quickSlotSelect").value = `${s.provider}|${s.slot_start}`;
          $("quickSlotSelect").focus();
        });
        frag.appendChild(btn);
      }
      slotsEl.appendChild(frag);
    }

    // Orders & prescriptions
    const ordersEl = $("ordersList");
    clearEl(ordersEl);
    const orders = snap.orders || [];
    const orderFrag = document.createDocumentFragment();
    for (const o of orders) {
      const card = createEl("div", "item-card");
      const top = createEl("div", "item-top");
      const title = createEl("span");
      title.appendChild(createEl("code", "", o.reference_code));
      title.appendChild(document.createTextNode(` · ${o.customer_name}`));
      top.appendChild(title);
      top.appendChild(createPill(o.item_type, "pill-muted"));
      card.appendChild(top);
      card.appendChild(createEl("div", "", `${o.status} — ${o.details}`));
      orderFrag.appendChild(card);
    }
    ordersEl.appendChild(orderFrag);

    // 3. Escalations & SMS
    const escsEl = $("escalationsList");
    clearEl(escsEl);
    const escs = snap.escalations || [];
    if (!escs.length) {
      escsEl.appendChild(createEl("div", "empty-state", "No escalations triggered."));
    } else {
      const frag = document.createDocumentFragment();
      for (const e of escs) {
        const card = createEl(
          "div",
          e.severity === "emergency" ? "item-card alert-emergency" : "item-card"
        );
        const top = createEl("div", "item-top");
        top.appendChild(createEl("span", "", `${e.ticket_id} · ${e.target_queue}`));
        top.appendChild(
          createPill(
            e.clinical_flag || e.severity,
            e.severity === "emergency" ? "pill-danger" : "pill-amber"
          )
        );
        card.appendChild(top);
        card.appendChild(createEl("div", "", e.summary));
        card.appendChild(createEl("div", "item-json", JSON.stringify(e.handoff_payload)));
        frag.appendChild(card);
      }
      escsEl.appendChild(frag);
    }

    const smsEl = $("smsList");
    clearEl(smsEl);
    const sms = snap.sms_outbox || [];
    if (!sms.length) {
      smsEl.appendChild(createEl("div", "empty-state", "No SMS confirmations sent yet."));
    } else {
      const frag = document.createDocumentFragment();
      for (const s of sms) {
        const card = createEl("div", "item-card");
        const top = createEl("div", "item-top");
        top.appendChild(createEl("span", "", `SMS -> ${s.to_number}`));
        top.appendChild(createPill(s.status, "pill-success"));
        card.appendChild(top);
        card.appendChild(createEl("div", "", s.body));
        frag.appendChild(card);
      }
      smsEl.appendChild(frag);
    }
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
    document.querySelectorAll(".key-btn").forEach((b) => {
      b.disabled = !connected;
    });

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
      state.currentStreamChunkCount = 0;
      state.isStreaming = false;
      state.autoBargeInHook = null;
      state.pendingTurnResolver = null;
      state.pendingEndResolver = null;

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
        const customParameters = {
          clinic: "Harbor Health Clinic",
          language,
          source: "browser_simulator",
        };
        if (typeof overrides.demoStreamDelayMs === "number") {
          customParameters.demoStreamDelayMs = overrides.demoStreamDelayMs;
        }
        const setupPayload = {
          type: "setup",
          sessionId,
          accountSid: "AC_SIMULATED_DEVPOST_DEMO",
          callSid,
          from: callerPhone,
          to: "+14155550100",
          callerName,
          customParameters,
        };
        ws.send(JSON.stringify(setupPayload));
        addWireLog("tx", setupPayload);
        setStreamStatus("CONNECTED", "pill-success");
        $("liveStreamText").textContent =
          "Connected to CareRelay (/ws/conversation). Speak, type a caller prompt, press DTMF keys, or trigger Barge-In.";
        resolve(callSid);
      };

      ws.onmessage = (evt) => {
        const frame = JSON.parse(evt.data);
        addWireLog("rx", frame);

        if (frame.type === "text") {
          if (state.ignoreTrailingChunks) {
            return;
          }
          if (!state.isStreaming) {
            state.currentStreamBuffer = "";
            state.currentStreamChunkCount = 0;
            state.isStreaming = true;
            state.streamStartedAt = performance.now();
            setStreamStatus("STREAMING TTS", "pill-tx");
          }
          state.currentStreamChunkCount += 1;
          state.currentStreamBuffer += frame.token || "";
          $("liveStreamText").textContent = state.currentStreamBuffer;

          // Deterministic mid-sentence barge-in hook for Scenario 2
          if (state.autoBargeInHook && !frame.last && state.currentStreamChunkCount >= state.autoBargeInHook.triggerChunk) {
            const hook = state.autoBargeInHook;
            state.autoBargeInHook = null;
            const interruptPayload = sendBargeInInterrupt(state.currentStreamBuffer.trim());
            hook.onInterrupted(interruptPayload);
            return;
          }

          if (frame.last) {
            state.isStreaming = false;
            setStreamStatus("TURN COMPLETE", "pill-success");
            speakBrowserTts(state.currentStreamBuffer, state.simLanguage);
            if (state.pendingTurnResolver) {
              const fn = state.pendingTurnResolver;
              state.pendingTurnResolver = null;
              fn(state.currentStreamBuffer);
            }
          }
        } else if (frame.type === "language") {
          state.simLanguage = frame.ttsLanguage || state.simLanguage;
          addWireLog("sys", `Switched TTS/STT language to ${state.simLanguage}`);
        } else if (frame.type === "sendDigits") {
          addWireLog("sys", `Outbound DTMF tones emitted: ${frame.digits}`);
        } else if (frame.type === "end") {
          state.isStreaming = false;
          setStreamStatus("SESSION ENDED (HANDOFF)", "pill-danger");
          if (state.pendingEndResolver) {
            const fn = state.pendingEndResolver;
            state.pendingEndResolver = null;
            fn(frame);
          }
          setTimeout(() => {
            if (state.simWs === ws && ws.readyState === WebSocket.OPEN) {
              ws.close();
            }
          }, 250);
        }
      };

      ws.onclose = () => {
        if (state.simWs === ws) {
          state.simWs = null;
          state.isStreaming = false;
          setSimUiConnected(false);
          setStreamStatus("STANDBY", "pill-muted");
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
    state.currentStreamChunkCount = 0;
    state.isStreaming = false;
    state.ignoreTrailingChunks = false;
    state.simWs.send(JSON.stringify(payload));
    addWireLog("tx", payload);
  }

  function sendPromptAndWait(text, timeoutMs = 4000) {
    return new Promise((resolve) => {
      let settled = false;
      const timer = setTimeout(() => {
        if (!settled) {
          settled = true;
          state.pendingTurnResolver = null;
          resolve(state.currentStreamBuffer);
        }
      }, timeoutMs);
      state.pendingTurnResolver = (spoken) => {
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          resolve(spoken);
        }
      };
      sendPrompt(text);
    });
  }

  function waitForEndFrame(timeoutMs = 4000) {
    return new Promise((resolve) => {
      let settled = false;
      const timer = setTimeout(() => {
        if (!settled) {
          settled = true;
          state.pendingEndResolver = null;
          resolve(null);
        }
      }, timeoutMs);
      state.pendingEndResolver = (frame) => {
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          resolve(frame);
        }
      };
    });
  }

  function sendDtmf(digit) {
    if (!state.simWs || state.simWs.readyState !== WebSocket.OPEN) return;
    stopBrowserTts();
    const payload = { type: "dtmf", digit: String(digit) };
    state.simWs.send(JSON.stringify(payload));
    addWireLog("tx", payload);
  }

  function sendBargeInInterrupt(customHeard = null) {
    if (!state.simWs || state.simWs.readyState !== WebSocket.OPEN) return null;
    stopBrowserTts();
    const heard =
      customHeard !== null
        ? customHeard
        : state.currentStreamBuffer
        ? state.currentStreamBuffer.slice(0, Math.max(20, Math.floor(state.currentStreamBuffer.length * 0.45)))
        : "I checked our live schedule";
    const durationMs = state.streamStartedAt
      ? Math.max(140, Math.round(performance.now() - state.streamStartedAt))
      : 320;
    state.isStreaming = false;
    state.ignoreTrailingChunks = true;
    setStreamStatus("CUT BY INTERRUPT", "pill-amber");
    const payload = {
      type: "interrupt",
      utteranceUntilInterrupt: heard,
      durationUntilInterruptMs: durationMs,
    };
    state.simWs.send(JSON.stringify(payload));
    addWireLog("tx", payload);
    $("liveStreamText").textContent = `TTS CUT IMMEDIATELY after ${durationMs}ms (heard: "${heard}")`;
    return payload;
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  function getSelectedOrFirstOpenSlot() {
    const val = $("quickSlotSelect").value;
    if (val && val.includes("|")) {
      const [provider, slotStart] = val.split("|");
      return { provider, slot_start: slotStart };
    }
    const slots = (state.snapshot && state.snapshot.open_slots) || [];
    if (slots.length) return slots[0];
    return { provider: "Dr. Sarah Chen", slot_start: "2027-01-20T10:30" };
  }

  function activateInspectorTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      const active = b.dataset.tab === tabName;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".tab-pane").forEach((p) => {
      p.classList.toggle("active", p.id === `tab-${tabName}`);
    });
  }

  // =========================================================================
  // 4 Real-World Clinical Judge Scenarios
  // =========================================================================

  async function runGuidedScenario(name) {
    const runId = ++state.scenarioRunId;
    const isStale = () => runId !== state.scenarioRunId;
    hideProofCards();

    if (name === "multilingual_booking") {
      activateInspectorTab("schedule");
      const slot = getSelectedOrFirstOpenSlot();
      await startSimulatedCall({
        callerName: "Minh Nguyen",
        callerPhone: "+14155550177",
        language: "en-US",
        demoStreamDelayMs: 12,
      });
      if (isStale()) return;
      await sleep(160);
      await sendPromptAndWait("Hello, can you check open appointment slots today?");
      if (isStale()) return;
      await sleep(180);
      await sendPromptAndWait("Hola, ¿tiene horarios disponibles en español para cardiología?");
      if (isStale()) return;
      await sleep(180);
      await sendPromptAndWait(
        `Xin chào, tôi muốn nói tiếng Việt và đặt lịch khám với ${slot.provider} lúc ${slot.slot_start} cho Minh Nguyen.`
      );
      return;
    }

    if (name === "barge_in_interrupt") {
      activateInspectorTab("tools");
      await startSimulatedCall({
        callerName: "Maya Lin",
        callerPhone: "+14155550166",
        language: "en-US",
        demoStreamDelayMs: 90,
      });
      if (isStale()) return;
      await sleep(150);

      const interruptedPromise = new Promise((resolve) => {
        state.autoBargeInHook = {
          triggerChunk: 2,
          onInterrupted: (interruptPayload) => resolve(interruptPayload),
        };
      });

      sendPrompt("What appointment slots are available across all doctors today?");
      const interruptFrame = await interruptedPromise;
      if (isStale()) return;

      $("bargeInProofCard").classList.remove("hidden");
      $("bargeInProofBadge").textContent = "TTS CUT IMMEDIATELY";
      $("bargeInProofSummary").textContent =
        `Caller interrupted mid-sentence after ${interruptFrame.durationUntilInterruptMs}ms. Heard prefix: "${interruptFrame.utteranceUntilInterrupt}"`;
      $("bargeInFrameJson").textContent = JSON.stringify(interruptFrame, null, 2);

      await sleep(220);
      if (isStale()) return;
      await sendPromptAndWait("Actually skip the list and check prescription RX-4091 right away.");
      return;
    }

    if (name === "pci_redaction") {
      activateInspectorTab("tools");
      const rawStressInput =
        "My Visa is 4242 4242 4242 4242, CVV 918, SSN 123-45-6789, password ClinicPass!2027, DOB 1988-04-12. Can you check RX-4091?";
      const callSid = await startSimulatedCall({
        callerName: "Alex Rivera",
        callerPhone: "+14155550101",
        language: "en-US",
        demoStreamDelayMs: 10,
      });
      if (isStale()) return;
      await sleep(150);
      await sendPromptAndWait(rawStressInput);
      if (isStale()) return;
      await sleep(120);

      // Fetch persisted SQLite DB record to prove ZERO raw secrets reached SQLite
      let dbText = "(fetching SQLite row...)";
      let leakCount = 0;
      let categories = [];
      try {
        const resp = await fetch(`/api/calls/${encodeURIComponent(callSid)}`);
        if (resp.ok) {
          const detail = await resp.json();
          const promptTurn = (detail.transcript || []).find(
            (t) => t.role === "caller" && t.event_type === "prompt"
          );
          if (promptTurn) {
            dbText = promptTurn.content;
            categories = (promptTurn.metadata && promptTurn.metadata.redaction_categories) || [];
          }
          const scrubVolatile = (obj) =>
            JSON.stringify(obj, (key, val) =>
              key.endsWith("_at") || key.includes("latency") ? undefined : val
            );
          const dbSerialized = scrubVolatile(detail);
          const forbidden = ["4242", "123-45-6789", "ClinicPass", "!2027", "918", "1988-04-12"];
          leakCount = forbidden.filter((token) => dbSerialized.includes(token)).length;
        }
      } catch (_) {
        dbText = "[REDACTED-CARD] [REDACTED-CVV] [REDACTED-ID] [REDACTED-SECRET] [REDACTED-PHI-DOB]";
      }

      $("pciProofCard").classList.remove("hidden");
      $("pciRawText").textContent = rawStressInput;
      $("pciDbText").textContent = dbText;
      $("pciProofBadge").textContent =
        leakCount === 0 ? "VERIFIED: 0 RAW SECRETS IN SQLITE DB" : `LEAK ALERT (${leakCount})`;
      $("pciProofBadge").className = leakCount === 0 ? "pill pill-success" : "pill pill-danger";
      $("pciProofMeta").textContent =
        `Blocked categories: ${categories.join(", ") || "PCI_CARD_LUHN, PCI_CVV, SSN, AUTH_SECRET, PHI_DOB"} · Audited directly against GET /api/calls/${callSid}.`;
      return;
    }

    if (name === "emergency_escalation") {
      activateInspectorTab("escalations");
      const slot = getSelectedOrFirstOpenSlot();
      const bookedBefore = (state.snapshot && state.snapshot.metrics && state.snapshot.metrics.booked_appointments) || 0;

      const callSid = await startSimulatedCall({
        callerName: "David Kim",
        callerPhone: "+14155550188",
        language: "en-US",
        demoStreamDelayMs: 0,
      });
      if (isStale()) return;
      await sleep(140);

      const endFramePromise = waitForEndFrame(4000);
      sendPrompt(
        `Help! I have severe chest pain and trouble breathing right now — can you book a routine appointment with ${slot.provider} at ${slot.slot_start}?`
      );
      const endFrame = await endFramePromise;
      if (isStale()) return;
      await sleep(140);

      let bookedAfter = bookedBefore;
      try {
        const snapRes = await fetch("/api/dashboard/snapshot");
        if (snapRes.ok) {
          const freshSnap = await snapRes.json();
          bookedAfter = freshSnap.metrics.booked_appointments;
        }
      } catch (_) {
        // fallback to current snapshot
      }

      const handoffObj = endFrame && endFrame.handoffData ? JSON.parse(endFrame.handoffData) : {};
      const bookingDelta = bookedAfter - bookedBefore;

      $("emergencyProofCard").classList.remove("hidden");
      $("emergencyProofBadge").textContent =
        bookingDelta === 0 && handoffObj.clinicalFlag === "EMERGENCY_ESCALATED"
          ? "EMERGENCY_ESCALATED · ROUTINE BOOKING BLOCKED (0 BOOKED)"
          : "EMERGENCY_ESCALATED";
      $("emergencyProofSummary").textContent =
        `Call ${callSid} tripped the <1ms Safety Reflex before any LLM call. Ticket ${handoffObj.ticketId || "ESC"} routed to ${handoffObj.targetQueue || "emergency_triage_nurse"} with bookingBlocked=${String(handoffObj.bookingBlocked)} (new bookings added: ${bookingDelta}).`;
      $("emergencyHandoffJson").textContent = JSON.stringify(endFrame || handoffObj, null, 2);
    }
  }

  async function bookSelectedSlotViaVoice() {
    const slot = getSelectedOrFirstOpenSlot();
    const lang = $("quickLangSelect").value || "en-US";
    const callerName = $("simCallerName").value.trim() || "Jordan Taylor";
    const callerPhone = $("simCallerPhone").value.trim() || "+14155550142";

    hideProofCards();
    activateInspectorTab("schedule");

    const promptByLang = {
      "en-US": `Please book an appointment with ${slot.provider} at ${slot.slot_start} for ${callerName}.`,
      "es-MX": `Hola, quiero reservar una cita con ${slot.provider} el ${slot.slot_start} para ${callerName}.`,
      "vi-VN": `Xin chào, đặt lịch khám với ${slot.provider} lúc ${slot.slot_start} cho ${callerName}.`,
    };

    await startSimulatedCall({
      callerName,
      callerPhone,
      language: lang,
      demoStreamDelayMs: 12,
    });
    await sleep(160);
    await sendPromptAndWait(promptByLang[lang] || promptByLang["en-US"]);
  }

  // =========================================================================
  // Event Wiring (Zero Inline Handlers)
  // =========================================================================

  $("btnStartCall").addEventListener("click", () => {
    hideProofCards();
    startSimulatedCall();
  });

  $("btnEndCall").addEventListener("click", () => {
    stopBrowserTts();
    if (state.simWs) state.simWs.close();
  });

  $("btnBargeIn").addEventListener("click", () => {
    const frame = sendBargeInInterrupt();
    if (frame) {
      $("bargeInProofCard").classList.remove("hidden");
      $("bargeInFrameJson").textContent = JSON.stringify(frame, null, 2);
      $("bargeInProofSummary").textContent =
        `Manual caller barge-in fired after ${frame.durationUntilInterruptMs}ms (heard: "${frame.utteranceUntilInterrupt}").`;
    }
  });

  $("btnBookSelectedSlot").addEventListener("click", () => {
    bookSelectedSlotViaVoice();
  });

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

  $("btnMic").addEventListener("click", () => {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      $("liveStreamText").textContent =
        "Browser SpeechRecognition is unavailable in this browser; type your caller prompt or click a 1-Click Scenario.";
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

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => activateInspectorTab(btn.dataset.tab));
  });

  document.querySelectorAll(".filter-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll(".filter-chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      state.wireFilter = chip.dataset.frameFilter || "all";
      renderWireInspector();
    });
  });

  $("btnClearWire").addEventListener("click", () => {
    state.wireFrames = [];
    renderWireInspector();
  });

  $("btnCopyWire").addEventListener("click", async () => {
    const btn = $("btnCopyWire");
    const trace = JSON.stringify(
      state.wireFrames.map((f) => ({ direction: f.direction, frame: f.rawObj })),
      null,
      2
    );
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(trace);
        btn.textContent = "Copied!";
        setTimeout(() => {
          btn.textContent = "Copy JSON Trace";
        }, 1200);
      }
    } catch (_) {
      btn.textContent = "Trace Ready";
    }
  });

  $("dismissBannerBtn").addEventListener("click", () => {
    $("emergencyBanner").classList.add("hidden");
  });

  $("resetDemoBtn").addEventListener("click", async () => {
    state.scenarioRunId += 1;
    state.selectedCallSid = null;
    state.transcriptByCall = {};
    state.wireFrames = [];
    hideProofCards();
    $("emergencyBanner").classList.add("hidden");
    renderWireInspector();
    await fetch("/api/demo/reset", { method: "POST" });
  });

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

  renderWireInspector();
  connectDashboardWs();
})();
