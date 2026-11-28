/*!
 * Foxwel AI Appointment Booking Widget
 * -------------------------------------------------------------
 * Drop-in, framework-agnostic booking assistant.
 *
 *   <script src="https://your-host/widget.js"
 *           data-clinic="clinic_demo"></script>
 *
 * Works with plain HTML, React, WordPress, Shopify, Webflow, etc.
 * Exposes window.FoxwelBooking = { open, close, toggle, send }.
 *
 * Features
 *  - Real-time WebSocket chat + typing indicator
 *  - Smart slot picker with queue-intelligence badges
 *  - DPDP consent banner, OTP verification, Razorpay payment card
 *  - Emergency guardrail + human handoff
 *  - Voice-first multilingual (Web Speech + Whisper/TTS fallback)
 *  - Interactive SVG symptom selector -> service routing
 *  - Booking confirmation with .ics download + live queue status
 */
(function () {
  "use strict";
  if (window.__FOXWEL_LOADED__) return;
  window.__FOXWEL_LOADED__ = true;

  // ── configuration ────────────────────────────────────────────────────────
  var script = document.currentScript || document.querySelector("script[data-clinic]");
  var SCRIPT_SRC = (script && script.src) || window.location.href;
  var API_BASE = (script && script.dataset.api) ||
    (function () { try { return new URL(SCRIPT_SRC).origin; } catch (e) { return ""; } })();
  var CFG = {
    clinic: (script && script.dataset.clinic) || "clinic_demo",
    api: API_BASE.replace(/\/$/, ""),
    position: (script && script.dataset.position) || "right",
    autostart: script && script.dataset.autostart === "true",
    prefill: null,
    title: (script && script.dataset.title) || "Book an appointment"
  };
  try { CFG.prefill = script && script.dataset.prefill ? JSON.parse(script.dataset.prefill) : null; } catch (e) {}

  var LANG = {
    en: { label: "EN", speech: "en-IN", greeting: "Hi! How can I help you book an appointment?" },
    hi: { label: "हिं", speech: "hi-IN", greeting: "Namaste! Main aapki appointment book kar sakti hoon." },
    kn: { label: "ಕ", speech: "kn-IN", greeting: "Namaskara! Naanu nimma appointment book maadabahudu." }
  };

  // ── state ────────────────────────────────────────────────────────────────
  var state = {
    open: false,
    connected: false,
    busy: false,
    language: "en",
    voiceOutput: false,
    voiceInput: false,
    sessionId: null,
    config: null,
    ttsAvailable: false,
    lastBotText: ""
  };

  var els = {};
  var ws = null;
  var reconnectTimer = null;

  // ── tiny helpers ─────────────────────────────────────────────────────────
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function money(n) { return "₹" + Number(n || 0).toLocaleString("en-IN"); }
  function maskPhone(p) {
    if (!p) return "";
    var s = String(p).trim();
    if (s.length <= 4) return "****";
    var prefix = s.startsWith("+") && s.length > 7 ? s.slice(0, 3) : "";
    return prefix + "****" + s.slice(-4);
  }
  function el(tag, cls, html) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (html != null) e.innerHTML = html;
    return e;
  }
  function $(sel) { return els.root ? els.root.querySelector(sel) : null; }

  // ── styles ───────────────────────────────────────────────────────────────
  function injectStyles() {
    if (document.getElementById("foxwel-styles")) return;
    var css = `
    .fx-root{--fx-brand:#0ea5e9;--fx-brand-dark:#0369a1;--fx-ink:#0f172a;--fx-muted:#64748b;
      --fx-line:#e2e8f0;--fx-bg:#ffffff;position:fixed;z-index:2147483000;
      font-family:system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
      color:var(--fx-ink);line-height:1.45;-webkit-font-smoothing:antialiased}
    .fx-root *{box-sizing:border-box}
    .fx-root button{font-family:inherit;cursor:pointer;border:0;background:none}
    .fx-launcher{position:fixed;bottom:22px;width:62px;height:62px;border-radius:50%;
      background:linear-gradient(135deg,var(--fx-brand),var(--fx-brand-dark));color:#fff;
      display:flex;align-items:center;justify-content:center;box-shadow:0 12px 30px rgba(3,105,161,.45);
      transition:transform .18s ease,box-shadow .18s ease;animation:fx-pop .35s ease}
    .fx-launcher:hover{transform:scale(1.07)}
    .fx-launcher svg{width:28px;height:28px}
    .fx-launcher .fx-dot{position:absolute;top:6px;right:6px;width:12px;height:12px;border-radius:50%;
      background:#22c55e;border:2px solid #fff}
    .fx-right .fx-launcher{right:22px}.fx-left .fx-launcher{left:22px}
    .fx-panel{position:fixed;bottom:96px;width:400px;max-width:calc(100vw - 32px);
      height:640px;max-height:calc(100vh - 120px);background:var(--fx-bg);border-radius:22px;
      box-shadow:0 30px 80px rgba(2,32,71,.35);display:flex;flex-direction:column;overflow:hidden;
      transform:translateY(24px) scale(.97);opacity:0;pointer-events:none;transition:all .22s cubic-bezier(.2,.8,.2,1)}
    .fx-panel.fx-open{transform:none;opacity:1;pointer-events:auto}
    .fx-right .fx-panel{right:22px}.fx-left .fx-panel{left:22px}
    .fx-head{background:linear-gradient(135deg,var(--fx-brand),var(--fx-brand-dark));color:#fff;
      padding:16px 18px;display:flex;align-items:center;gap:12px;flex:0 0 auto}
    .fx-avatar{width:42px;height:42px;border-radius:13px;background:rgba(255,255,255,.2);
      display:flex;align-items:center;justify-content:center;font-weight:800;font-size:18px;overflow:hidden}
    .fx-avatar img{width:100%;height:100%;object-fit:cover}
    .fx-head-txt{flex:1;min-width:0}
    .fx-head-txt h4{margin:0;font-size:15px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .fx-head-txt p{margin:2px 0 0;font-size:12px;opacity:.85;display:flex;align-items:center;gap:6px}
    .fx-live{width:7px;height:7px;border-radius:50%;background:#4ade80;display:inline-block}
    .fx-head-actions{display:flex;gap:6px;align-items:center}
    .fx-icon-btn{width:34px;height:34px;border-radius:10px;color:#fff;display:flex;align-items:center;
      justify-content:center;background:rgba(255,255,255,.14);transition:background .15s}
    .fx-icon-btn:hover{background:rgba(255,255,255,.28)}
    .fx-icon-btn svg{width:17px;height:17px}
    .fx-langs{display:flex;gap:2px;background:rgba(255,255,255,.14);border-radius:10px;padding:2px}
    .fx-lang{padding:4px 7px;border-radius:8px;font-size:11px;font-weight:700;color:#fff;opacity:.7}
    .fx-lang.fx-active{background:#fff;color:var(--fx-brand-dark);opacity:1}
    .fx-body{flex:1;overflow-y:auto;padding:18px 16px 8px;background:
      radial-gradient(circle at 100% 0,rgba(14,165,233,.06),transparent 40%),#f8fafc}
    .fx-body::-webkit-scrollbar{width:7px}
    .fx-body::-webkit-scrollbar-thumb{background:#cbd5e1;border-radius:9px}
    .fx-msg{display:flex;margin-bottom:12px;gap:8px;align-items:flex-end;animation:fx-rise .25s ease}
    .fx-msg.fx-user{justify-content:flex-end}
    .fx-bubble{max-width:82%;padding:11px 14px;border-radius:16px;font-size:14px;
      background:#fff;border:1px solid var(--fx-line);box-shadow:0 1px 2px rgba(15,23,42,.04);
      white-space:pre-wrap;word-wrap:break-word}
    .fx-user .fx-bubble{background:linear-gradient(135deg,var(--fx-brand),var(--fx-brand-dark));
      color:#fff;border:0;border-bottom-right-radius:5px}
    .fx-bot .fx-bubble{border-bottom-left-radius:5px}
    .fx-mini{width:26px;height:26px;border-radius:8px;background:linear-gradient(135deg,var(--fx-brand),var(--fx-brand-dark));
      color:#fff;display:flex;align-items:center;justify-content:center;font-size:11px;font-weight:800;flex:0 0 auto}
    .fx-card{background:#fff;border:1px solid var(--fx-line);border-radius:16px;padding:14px;
      margin:0 0 12px;box-shadow:0 4px 14px rgba(15,23,42,.05);animation:fx-rise .25s ease}
    .fx-card h5{margin:0 0 4px;font-size:14px;font-weight:700}
    .fx-card .fx-sub{font-size:12px;color:var(--fx-muted);margin:0 0 10px}
    .fx-slots{display:flex;flex-direction:column;gap:8px;margin-top:4px}
    .fx-slot{display:flex;align-items:center;gap:10px;padding:10px 12px;border:1.5px solid var(--fx-line);
      border-radius:12px;background:#fff;transition:all .15s;text-align:left;width:100%}
    .fx-slot:hover{border-color:var(--fx-brand);box-shadow:0 4px 14px rgba(14,165,233,.15);transform:translateY(-1px)}
    .fx-slot:disabled{opacity:.55;cursor:not-allowed;transform:none;box-shadow:none}
    .fx-slot-main{flex:1;min-width:0}
    .fx-slot-time{font-weight:700;font-size:14px}
    .fx-slot-meta{font-size:11.5px;color:var(--fx-muted);margin-top:2px}
    .fx-slot-tip{font-size:11px;color:#0f766e;margin-top:3px}
    .fx-badge{display:inline-flex;align-items:center;gap:4px;font-size:10.5px;font-weight:700;
      padding:3px 8px;border-radius:999px;white-space:nowrap}
    .fx-badge i{width:6px;height:6px;border-radius:50%;display:inline-block}
    .fx-green{background:#dcfce7;color:#166534}.fx-green i{background:#22c55e}
    .fx-yellow{background:#fef9c3;color:#854d0e}.fx-yellow i{background:#eab308}
    .fx-red{background:#fee2e2;color:#991b1b}.fx-red i{background:#ef4444}
    .fx-score{font-size:10px;color:#94a3b8;margin-left:6px}
    .fx-consent{font-size:12.5px;color:#334155;background:#f0f9ff;border:1px solid #bae6fd;
      border-radius:12px;padding:12px;margin-bottom:10px}
    .fx-consent label{display:flex;gap:8px;align-items:flex-start;font-size:12.5px;cursor:pointer}
    .fx-consent input{margin-top:2px;accent-color:var(--fx-brand)}
    .fx-btn{display:inline-flex;align-items:center;justify-content:center;gap:7px;padding:10px 16px;
      border-radius:11px;font-size:13.5px;font-weight:700;background:linear-gradient(135deg,var(--fx-brand),var(--fx-brand-dark));
      color:#fff;transition:transform .12s,box-shadow .12s;width:100%}
    .fx-btn:hover{transform:translateY(-1px);box-shadow:0 8px 20px rgba(3,105,161,.28)}
    .fx-btn:disabled{opacity:.5;cursor:not-allowed;transform:none;box-shadow:none}
    .fx-btn.ghost{background:#fff;color:var(--fx-brand-dark);border:1.5px solid var(--fx-line)}
    .fx-btn.ghost:hover{box-shadow:none;border-color:var(--fx-brand)}
    .fx-btn.danger{background:linear-gradient(135deg,#ef4444,#b91c1c)}
    .fx-row{display:flex;gap:8px}
    .fx-row .fx-btn{flex:1}
    .fx-input{width:100%;padding:11px 13px;border:1.5px solid var(--fx-line);border-radius:11px;
      font-size:14px;font-family:inherit;outline:none;transition:border .15s}
    .fx-input:focus{border-color:var(--fx-brand)}
    .fx-otp{letter-spacing:10px;text-align:center;font-size:22px;font-weight:700;padding-left:18px}
    .fx-link{color:var(--fx-brand-dark);font-size:12px;font-weight:600;background:none;text-decoration:underline}
    .fx-pay{background:linear-gradient(135deg,#f0f9ff,#e0f2fe);border:1px solid #bae6fd}
    .fx-pay .fx-amount{font-size:26px;font-weight:800;color:var(--fx-brand-dark);margin:6px 0 2px}
    .fx-pay .fx-line{display:flex;justify-content:space-between;font-size:12.5px;color:#334155;padding:3px 0}
    .fx-pay .fx-line b{font-weight:700}
    .fx-secure{display:flex;align-items:center;gap:6px;font-size:11px;color:#0f766e;margin:8px 0 12px}
    .fx-emergency{background:#fef2f2;border:1.5px solid #fecaca;border-radius:16px;padding:16px;
      animation:fx-rise .25s ease}
    .fx-emergency h5{color:#991b1b;margin:0 0 6px;font-size:15px;display:flex;align-items:center;gap:8px}
    .fx-emergency p{font-size:13px;color:#7f1d1d;margin:0 0 12px}
    .fx-handoff{background:#fffbeb;border:1px solid #fde68a;border-radius:16px;padding:14px}
    .fx-handoff h5{color:#92400e;margin:0 0 4px;font-size:14px}
    .fx-confirm{background:linear-gradient(135deg,#ecfdf5,#f0fdf4);border:1.5px solid #bbf7d0}
    .fx-confirm .fx-tick{width:46px;height:46px;border-radius:50%;background:#22c55e;color:#fff;
      display:flex;align-items:center;justify-content:center;font-size:24px;margin:0 auto 10px}
    .fx-confirm h5{text-align:center;font-size:16px;margin:0 0 2px}
    .fx-confirm .fx-sub{text-align:center}
    .fx-ref{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-weight:800;letter-spacing:1px;
      background:#fff;border:1px dashed #86efac;border-radius:10px;padding:8px;text-align:center;
      font-size:15px;color:#166534;margin:10px 0}
    .fx-kv{display:flex;justify-content:space-between;font-size:12.5px;padding:4px 0;border-bottom:1px dashed #d1fae5}
    .fx-kv:last-child{border:0}
    .fx-queue{background:#eef2ff;border:1px solid #c7d2fe;border-radius:14px;padding:12px;font-size:13px;color:#3730a3}
    .fx-typing{display:flex;gap:4px;padding:12px 14px;background:#fff;border:1px solid var(--fx-line);
      border-radius:16px;border-bottom-left-radius:5px;width:fit-content}
    .fx-typing span{width:7px;height:7px;border-radius:50%;background:#94a3b8;animation:fx-blink 1.2s infinite}
    .fx-typing span:nth-child(2){animation-delay:.2s}.fx-typing span:nth-child(3){animation-delay:.4s}
    .fx-foot{flex:0 0 auto;padding:10px 12px 12px;border-top:1px solid var(--fx-line);background:#fff}
    .fx-compose{display:flex;gap:8px;align-items:flex-end}
    .fx-compose textarea{flex:1;resize:none;border:1.5px solid var(--fx-line);border-radius:14px;
      padding:11px 13px;font-size:14px;font-family:inherit;outline:none;max-height:110px;min-height:44px;
      transition:border .15s;line-height:1.35}
    .fx-compose textarea:focus{border-color:var(--fx-brand)}
    .fx-round{width:44px;height:44px;border-radius:50%;background:linear-gradient(135deg,var(--fx-brand),var(--fx-brand-dark));
      color:#fff;display:flex;align-items:center;justify-content:center;flex:0 0 auto;transition:transform .12s}
    .fx-round:hover{transform:scale(1.06)}
    .fx-round svg{width:19px;height:19px}
    .fx-round.rec{background:linear-gradient(135deg,#ef4444,#b91c1c);animation:fx-pulse 1.1s infinite}
    .fx-tools{display:flex;gap:6px;margin-bottom:8px;align-items:center;flex-wrap:wrap}
    .fx-chip{display:inline-flex;align-items:center;gap:5px;font-size:11.5px;font-weight:600;
      padding:6px 10px;border-radius:999px;background:#f1f5f9;color:#475569;border:1px solid var(--fx-line)}
    .fx-chip:hover{background:#e0f2fe;color:#0369a1;border-color:#bae6fd}
    .fx-chip svg{width:13px;height:13px}
    .fx-voice-on{background:#dcfce7;color:#166534;border-color:#bbf7d0}
    .fx-sym{position:absolute;inset:0;background:rgba(15,23,42,.55);z-index:5;display:flex;
      align-items:flex-end;border-radius:22px;animation:fx-fade .2s ease}
    .fx-sym-inner{background:#fff;width:100%;border-radius:20px 20px 0 0;padding:16px;max-height:88%;
      overflow-y:auto;animation:fx-sheet .25s ease}
    .fx-sym h5{margin:0 0 2px;font-size:15px}
    .fx-sym p{margin:0 0 10px;font-size:12px;color:var(--fx-muted)}
    .fx-sym svg{width:100%;height:auto;display:block;margin-bottom:8px}
    .fx-tooth{cursor:pointer;transition:all .12s}
    .fx-tooth:hover{filter:brightness(1.08)}
    .fx-sym-close{position:absolute;top:10px;right:14px;font-size:22px;color:#64748b;z-index:6}
    .fx-sym-actions{display:flex;gap:8px;margin-top:6px}
    .fx-sym-actions .fx-btn{font-size:12.5px;padding:9px}
    .fx-body-card{padding:14px;border:1.5px solid #bae6fd;background:#ffffff;border-radius:16px;box-shadow:0 6px 20px rgba(14,165,233,.08);margin:0 0 12px}
    .fx-body-part{cursor:pointer;transition:all .15s ease}
    .fx-body-part:hover{fill:#bae6fd!important;stroke:#0284c7!important;stroke-width:2px;filter:drop-shadow(0 2px 5px rgba(14,165,233,.35))}
    .fx-body-part.fx-part-selected{fill:#38bdf8!important;stroke:#0369a1!important;stroke-width:2.5px;filter:drop-shadow(0 0 8px rgba(14,165,233,.7))}
    .fx-vtab{padding:3px 9px;border-radius:6px;font-size:11px;font-weight:700;color:#64748b;background:#f1f5f9;border:1px solid #cbd5e1;cursor:pointer;transition:all .12s}
    .fx-vtab.fx-active{background:#0284c7;color:#fff;border-color:#0284c7}
    @keyframes fx-pop{from{transform:scale(.4);opacity:0}to{transform:scale(1);opacity:1}}
    @keyframes fx-rise{from{transform:translateY(8px);opacity:0}to{transform:none;opacity:1}}
    @keyframes fx-fade{from{opacity:0}to{opacity:1}}
    @keyframes fx-sheet{from{transform:translateY(40px)}to{transform:none}}
    @keyframes fx-blink{0%,80%,100%{opacity:.3}40%{opacity:1}}
    @keyframes fx-pulse{0%,100%{box-shadow:0 0 0 0 rgba(239,68,68,.5)}50%{box-shadow:0 0 0 10px rgba(239,68,68,0)}}
    @media(max-width:520px){
      .fx-panel{right:8px!important;left:8px!important;bottom:88px;width:auto;height:calc(100vh - 110px);max-height:none}
      .fx-launcher{right:16px!important;left:auto!important}
    }`;
    var s = document.createElement("style");
    s.id = "foxwel-styles";
    s.textContent = css;
    document.head.appendChild(s);
  }

  // ── build DOM ────────────────────────────────────────────────────────────
  function buildUI() {
    var root = el("div", "fx-root fx-" + (CFG.position === "left" ? "left" : "right"));
    root.setAttribute("data-foxwel", "root");

    var launcher = el("button", "fx-launcher");
    launcher.setAttribute("aria-label", "Open booking assistant");
    launcher.innerHTML =
      '<span class="fx-dot"></span>' +
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
      '<path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/></svg>';

    var panel = el("div", "fx-panel");
    panel.innerHTML = `
      <div class="fx-head">
        <div class="fx-avatar" id="fx-avatar">F</div>
        <div class="fx-head-txt">
          <h4 id="fx-title">${esc(CFG.title)}</h4>
          <p><span class="fx-live"></span> <span id="fx-status">Online · replies instantly</span></p>
        </div>
        <div class="fx-head-actions">
          <div class="fx-langs" id="fx-langs">
            <button class="fx-lang fx-active" data-lang="en">EN</button>
            <button class="fx-lang" data-lang="hi">हिं</button>
            <button class="fx-lang" data-lang="kn">ಕ</button>
          </div>
          <button class="fx-icon-btn" id="fx-close" aria-label="Close">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M18 6 6 18M6 6l12 12"/></svg>
          </button>
        </div>
      </div>
      <div class="fx-body" id="fx-body"></div>
      <div class="fx-foot">
        <div class="fx-tools">
          <button class="fx-chip" id="fx-symptom-btn" title="Visual symptom selector">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5.5c-2-2-5-1.5-6 .5s0 4 1 6 1 5 3 5 2-3 2-3 .5-1.5 1-1.5 1 1.5 1 1.5 0 3 2 3 2-3 3-5 2-4 1-6-4-2.5-6-.5z"/></svg>
            Symptom check
          </button>
          <button class="fx-chip" id="fx-voice-toggle" title="Toggle voice replies">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M11 5 6 9H2v6h4l5 4V5z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/></svg>
            Voice off
          </button>
        </div>
        <div class="fx-compose">
          <textarea id="fx-input" rows="1" placeholder="Type your message…"></textarea>
          <button class="fx-round" id="fx-mic" title="Speak" aria-label="Speak">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10a7 7 0 0 0 14 0M12 19v3"/></svg>
          </button>
          <button class="fx-round" id="fx-send" title="Send" aria-label="Send">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/></svg>
          </button>
        </div>
      </div>`;

    root.appendChild(launcher);
    root.appendChild(panel);
    document.body.appendChild(root);

    els.root = root;
    els.launcher = launcher;
    els.panel = panel;
    els.body = panel.querySelector("#fx-body");
    els.input = panel.querySelector("#fx-input");
    els.send = panel.querySelector("#fx-send");
    els.mic = panel.querySelector("#fx-mic");
    els.title = panel.querySelector("#fx-title");
    els.status = panel.querySelector("#fx-status");
    els.avatar = panel.querySelector("#fx-avatar");

    launcher.addEventListener("click", toggle);
    panel.querySelector("#fx-close").addEventListener("click", close);
    els.send.addEventListener("click", function () { sendText(els.input.value); });
    els.input.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendText(els.input.value); }
    });
    els.input.addEventListener("input", function () {
      els.input.style.height = "auto";
      els.input.style.height = Math.min(els.input.scrollHeight, 110) + "px";
    });
    els.mic.addEventListener("click", toggleVoiceInput);
    panel.querySelector("#fx-voice-toggle").addEventListener("click", toggleVoiceOutput);
    panel.querySelector("#fx-symptom-btn").addEventListener("click", openSymptomSelector);
    panel.querySelectorAll(".fx-lang").forEach(function (b) {
      b.addEventListener("click", function () { setLanguage(b.dataset.lang); });
    });
  }

  // ── open / close ─────────────────────────────────────────────────────────
  function open() {
    if (!els.panel) return;
    state.open = true;
    els.panel.classList.add("fx-open");
    if (!state.connected) connect();
    setTimeout(function () { els.input && els.input.focus(); }, 250);
  }
  function close() {
    state.open = false;
    els.panel.classList.remove("fx-open");
  }
  function toggle() { state.open ? close() : open(); }

  // ── networking ───────────────────────────────────────────────────────────
  function wsUrl() {
    var base = CFG.api || (location.protocol + "//" + location.host);
    return base.replace(/^http/, "ws") + "/ws/chat/" + encodeURIComponent(CFG.clinic);
  }

  function connect() {
    if (ws && (ws.readyState === 0 || ws.readyState === 1)) return;
    setStatus("Connecting…", false);
    try { ws = new WebSocket(wsUrl()); } catch (e) { setStatus("Offline", false); return; }
    ws.onopen = function () { state.connected = true; setStatus("Online · replies instantly", true); };
    ws.onmessage = function (ev) {
      var data;
      try { data = JSON.parse(ev.data); } catch (e) { return; }
      handleFrame(data);
    };
    ws.onclose = function () {
      state.connected = false;
      setStatus("Reconnecting…", false);
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (state.open) reconnectTimer = setTimeout(connect, 2500);
    };
    ws.onerror = function () { setStatus("Connection issue", false); };
  }

  function send(obj) {
    if (!ws || ws.readyState !== 1) {
      connect();
      setTimeout(function () { send(obj); }, 700);
      return false;
    }
    ws.send(JSON.stringify(obj));
    return true;
  }

  function setStatus(text, live) {
    if (!els.status) return;
    els.status.textContent = text;
    var dot = els.panel.querySelector(".fx-live");
    if (dot) dot.style.background = live ? "#4ade80" : "#fbbf24";
  }

  // ── chat rendering ───────────────────────────────────────────────────────
  function scrollDown() {
    if (els.body) els.body.scrollTop = els.body.scrollHeight;
  }

  function addUser(text) {
    var row = el("div", "fx-msg fx-user");
    row.appendChild(el("div", "fx-bubble", esc(text)));
    els.body.appendChild(row);
    scrollDown();
  }

  function addBot(text, opts) {
    opts = opts || {};
    var row = el("div", "fx-msg fx-bot");
    row.appendChild(el("div", "fx-mini", "A"));
    var bubble = el("div", "fx-bubble");
    bubble.innerHTML = opts.html ? text : esc(text);
    row.appendChild(bubble);
    els.body.appendChild(row);
    scrollDown();
    state.lastBotText = text.replace(/<[^>]+>/g, " ");
    if (state.voiceOutput) speak(state.lastBotText);
    return bubble;
  }

  function addCard(html, cls) {
    var card = el("div", "fx-card " + (cls || ""), html);
    els.body.appendChild(card);
    scrollDown();
    return card;
  }

  function showTyping() {
    if (!els.body || $("#fx-typing")) return;
    var row = el("div", "fx-msg fx-bot");
    row.id = "fx-typing";
    row.appendChild(el("div", "fx-mini", "A"));
    row.appendChild(el("div", "fx-typing", "<span></span><span></span><span></span>"));
    els.body.appendChild(row);
    scrollDown();
  }
  function hideTyping() {
    var t = $("#fx-typing");
    if (t) t.remove();
  }

  // ── frame handling ───────────────────────────────────────────────────────
  function handleFrame(d) {
    hideTyping();
    switch (d.type) {
      case "connected":
        state.sessionId = d.session_id;
        if (d.clinic) {
          if (d.clinic.primary_color) {
            els.root.style.setProperty("--fx-brand", d.clinic.primary_color);
            els.root.style.setProperty("--fx-brand-dark", shade(d.clinic.primary_color, -22));
          }
          if (d.clinic.name) {
            els.title.textContent = d.clinic.name;
            if (d.clinic.logo_url) els.avatar.innerHTML = '<img src="' + esc(d.clinic.logo_url) + '" alt="">';
            else els.avatar.textContent = d.clinic.name.charAt(0);
          }
        }
        renderInitialMenu(d);
        maybeAutostart();
        break;
      case "initial_menu":
        renderInitialMenu(d);
        break;
      case "cancel_reference_prompt":
        renderCancelReferencePrompt(d);
        break;
      case "cancel_auth_prompt":
        renderCancelAuthPrompt(d);
        break;
      case "cancel_confirm_prompt":
        renderCancelConfirmPrompt(d);
        break;
      case "cancellation_complete":
        renderCancellationComplete(d);
        break;
      case "bot_message":
        addBot(d.text || "");
        if (d.show_menu) {
          renderInitialMenu({ greeting: "Please choose an option:" });
        }
        break;
      // ── New booking-flow frames ──────────────────────────────────────────
      case "service_options":
        renderServiceOptions(d.services || [], d.text);
        break;
      case "date_prompt":
        renderDatePrompt(d.text, d.min_date);
        break;
      case "doctor_options":
        renderDoctorOptions(d.doctors || [], d.text);
        break;
      case "patient_details_required":
        renderPatientDetailsForm(d.text, d.patient_name, d.phone);
        break;
      case "otp_verification_failed":
        handleOtpVerificationFailed(d);
        break;
      // ── Existing frames (preserved) ──────────────────────────────────────
      case "slot_options":
        if (d.text) addBot(d.text);
        renderSlots(d.slots || []);
        break;
      case "consent_required":
        addBot(d.text || "Please accept the privacy consent to continue.");
        renderConsent();
        break;
      case "otp_required":
        if (d.sent === false) {
          addBot(d.message || "Unable to send verification code. Please check your mobile number and try again.");
          renderPatientDetailsForm("Please verify or correct your mobile number:", null, state.patientPhone || "");
        } else {
          addBot(d.message || ("A 6-digit code was sent to " + (d.phone || "your phone") + "."));
          renderOTP(d);
        }
        break;
      case "payment_required":
        renderPayment(d.payment || {});
        break;
      case "booking_confirmed":
        renderConfirmation(d.booking || {});
        break;
      case "emergency_detected":
        renderEmergency(d.message || "This sounds like an emergency. Please call 112.");
        break;
      case "handoff":
        renderHandoff(d.message || "Connecting you to the clinic team.");
        break;
      case "queue_update":
        renderQueue(d);
        break;
      case "error":
        addBot(d.message || "Something went wrong. Please try again.");
        break;
      case "pong":
        break;
      default:
        if (d.text) addBot(d.text);
    }
  }

  function maybeAutostart() {
    if (!CFG.prefill) return;
    var p = CFG.prefill;
    var text = p.doctor_name ? ("book appointment with " + p.doctor_name) : "book appointment";
    setTimeout(function () { sendText(text, true); }, 500);
    CFG.prefill = null;
  }

  // ── initial menu ──────────────────────────────────────────────────────────
  function renderInitialMenu(d) {
    var greeting = d.greeting || d.text || (LANG[state.language] && LANG[state.language].greeting) || "Hi! How can I help you today?";
    addBot(greeting);
    var card = addCard(
      '<div class="fx-initial-menu" style="display:flex;flex-direction:column;gap:10px;margin-top:4px">' +
        '<button class="fx-btn fx-menu-choice" data-action="book" style="display:flex;align-items:center;justify-content:center;gap:8px;font-size:14px;padding:12px 16px;font-weight:700;border-radius:12px;background:linear-gradient(135deg,var(--fx-brand),var(--fx-brand-dark));box-shadow:0 4px 12px rgba(14,165,233,.25)">' +
          '<span>📅</span> Book an Appointment' +
        '</button>' +
        '<button class="fx-btn ghost fx-menu-choice" data-action="cancel" style="display:flex;align-items:center;justify-content:center;gap:8px;font-size:14px;padding:12px 16px;font-weight:700;border-radius:12px;border:1.5px solid #cbd5e1;background:#fff;color:#334155">' +
          '<span>❌</span> Cancel an Appointment' +
        '</button>' +
      '</div>'
    );
    card.querySelectorAll(".fx-menu-choice").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var act = btn.getAttribute("data-action");
        card.querySelectorAll(".fx-menu-choice").forEach(function (b) { b.disabled = true; });
        if (act === "book") {
          addUser("Book an Appointment");
          showTyping();
          send({ type: "select_initial_option", option: "book" });
        } else if (act === "cancel") {
          addUser("Cancel an Appointment");
          showTyping();
          send({ type: "select_initial_option", option: "cancel" });
        }
      });
    });
  }

  // ── cancellation flow ─────────────────────────────────────────────────────
  function renderCancelReferencePrompt(d) {
    if (d.text) addBot(d.text);
    var card = addCard(
      '<div class="fx-cancel-box" style="display:flex;flex-direction:column;gap:10px">' +
        '<div style="font-weight:600;font-size:13px;color:#334155">Enter your Booking Reference:</div>' +
        '<input type="text" id="fx-cancel-ref-input" placeholder="e.g. BK12345678" style="padding:10px 12px;border:1.5px solid var(--fx-line);border-radius:10px;font-size:14px;outline:none;text-transform:uppercase" />' +
        '<div style="display:flex;gap:8px">' +
          '<button class="fx-btn" id="fx-cancel-ref-btn" style="flex:1;font-weight:700">Find Appointment</button>' +
          '<button class="fx-btn ghost" id="fx-cancel-back-btn" style="flex:0 0 auto">Back</button>' +
        '</div>' +
      '</div>'
    );
    var input = card.querySelector("#fx-cancel-ref-input");
    var btn = card.querySelector("#fx-cancel-ref-btn");
    var backBtn = card.querySelector("#fx-cancel-back-btn");

    btn.addEventListener("click", function () {
      var val = (input.value || "").trim().toUpperCase();
      if (val.length < 4) { input.style.borderColor = "#ef4444"; input.focus(); return; }
      btn.disabled = true;
      addUser(val);
      showTyping();
      send({ type: "submit_cancel_reference", reference: val });
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { e.preventDefault(); btn.click(); }
    });
    backBtn.addEventListener("click", function () {
      btn.disabled = true;
      addUser("Main Menu");
      showTyping();
      send({ type: "show_initial_menu" });
    });
    setTimeout(function () { input.focus(); }, 150);
  }

  function renderCancelAuthPrompt(d) {
    if (d.text) addBot(d.text);
    var card = addCard(
      '<div class="fx-cancel-box" style="display:flex;flex-direction:column;gap:10px">' +
        '<div style="font-weight:600;font-size:13px;color:#334155">Verify Identity (Registered Mobile):</div>' +
        '<input type="tel" id="fx-cancel-phone-input" placeholder="e.g. 9876543210" style="padding:10px 12px;border:1.5px solid var(--fx-line);border-radius:10px;font-size:14px;outline:none" />' +
        '<div style="display:flex;gap:8px">' +
          '<button class="fx-btn" id="fx-cancel-phone-btn" style="flex:1;font-weight:700">Verify & Continue</button>' +
          '<button class="fx-btn ghost" id="fx-cancel-phone-back" style="flex:0 0 auto">Back</button>' +
        '</div>' +
      '</div>'
    );
    var input = card.querySelector("#fx-cancel-phone-input");
    var btn = card.querySelector("#fx-cancel-phone-btn");
    var backBtn = card.querySelector("#fx-cancel-phone-back");

    btn.addEventListener("click", function () {
      var val = (input.value || "").trim();
      if (val.length < 8) { input.style.borderColor = "#ef4444"; input.focus(); return; }
      btn.disabled = true;
      addUser(val.replace(/\d(?=\d{4})/g, "*"));
      showTyping();
      send({ type: "submit_cancel_auth", phone: val });
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { e.preventDefault(); btn.click(); }
    });
    backBtn.addEventListener("click", function () {
      btn.disabled = true;
      addUser("Main Menu");
      showTyping();
      send({ type: "show_initial_menu" });
    });
    setTimeout(function () { input.focus(); }, 150);
  }

  function renderCancelConfirmPrompt(d) {
    var card = addCard(
      '<div class="fx-confirm" style="border:1.5px solid #fecaca;background:#fff5f5;padding:14px;border-radius:14px">' +
        '<h5 style="margin:0 0 8px;color:#991b1b;font-size:16px">⚠️ Confirm Cancellation</h5>' +
        '<div class="fx-ref" style="background:#fee2e2;color:#991b1b">' + esc(d.reference) + '</div>' +
        '<div class="fx-kv"><span>Doctor</span><b>' + esc(d.doctor) + '</b></div>' +
        '<div class="fx-kv"><span>Service</span><b>' + esc(d.service) + '</b></div>' +
        '<div class="fx-kv"><span>When</span><b>' + esc(d.appointment_time) + '</b></div>' +
        '<div class="fx-kv"><span>Paid</span><b>' + money(d.amount_paid) + '</b></div>' +
        '<div style="margin-top:10px;padding:8px 10px;background:#fff;border:1px solid #fca5a5;border-radius:8px;font-size:12px;color:#7f1d1d">' +
          '<b>Refund Policy:</b> ' + esc(d.policy_summary || "") + '<br/>' +
          '<b>Eligible Refund:</b> ' + money(d.refund_amount) + ' (' + esc(d.refund_percent) + '%)' +
        '</div>' +
      '</div>' +
      '<div class="fx-row" style="margin-top:12px;gap:8px">' +
        '<button class="fx-btn danger" id="fx-cancel-confirm-btn" style="flex:1;background:#dc2626;color:#fff;font-weight:700">❌ Confirm Cancellation</button>' +
        '<button class="fx-btn ghost" id="fx-cancel-abort-btn" style="flex:1;font-weight:700">✓ Keep Appointment</button>' +
      '</div>'
    );
    var confBtn = card.querySelector("#fx-cancel-confirm-btn");
    var abortBtn = card.querySelector("#fx-cancel-abort-btn");

    confBtn.addEventListener("click", function () {
      confBtn.disabled = true;
      abortBtn.disabled = true;
      addUser("Confirm Cancellation");
      showTyping();
      send({ type: "confirm_cancellation", confirmed: true });
    });
    abortBtn.addEventListener("click", function () {
      confBtn.disabled = true;
      abortBtn.disabled = true;
      addUser("Keep Appointment");
      showTyping();
      send({ type: "confirm_cancellation", confirmed: false });
    });
  }

  function renderCancellationComplete(d) {
    var card = addCard(
      '<div class="fx-confirm" style="border:1.5px solid #bbf7d0;background:#f0fdf4;padding:14px;border-radius:14px">' +
        '<div class="fx-tick" style="background:#16a34a">✓</div>' +
        '<h5 style="color:#166534">Appointment Cancelled</h5>' +
        '<div class="fx-ref" style="background:#dcfce7;color:#166534">' + esc(d.reference) + '</div>' +
        '<div style="font-size:13px;color:#1e293b;margin-top:8px;line-height:1.5">' +
          '<b>Refund Status:</b> Eligible refund of ' + money(d.refund_amount) + ' (' + esc(d.refund_percent) + '%) has been processed to your original payment method.<br/><br/>' +
          '<b>Slot Released:</b> The reserved slot has been released back to clinic availability.' +
        '</div>' +
      '</div>' +
      '<div class="fx-row" style="margin-top:12px">' +
        '<button class="fx-btn" id="fx-rebook-btn" style="width:100%;font-weight:700">📅 Book an Appointment</button>' +
      '</div>'
    );
    card.querySelector("#fx-rebook-btn").addEventListener("click", function () {
      addUser("Book an Appointment");
      showTyping();
      send({ type: "select_initial_option", option: "book" });
    });
  }

  // ── slot picker ──────────────────────────────────────────────────────────
  function renderSlots(slots) {
    if (!slots.length) return;
    var card = addCard(
      '<h5>Pick a time that works</h5>' +
      '<p class="fx-sub">Badges predict real waiting-room delays from past visits.</p>' +
      '<div class="fx-slots" id="fx-slot-list"></div>'
    );
    var list = card.querySelector("#fx-slot-list");
    slots.forEach(function (s) {
      var btn = el("button", "fx-slot");
      var badge = s.badge || "green";
      var wait = s.predicted_wait_minutes != null ? ("~" + Math.round(s.predicted_wait_minutes) + " min wait") : "";
      btn.innerHTML =
        '<div class="fx-slot-main">' +
          '<div class="fx-slot-time">' + esc(s.label || s.start) + '</div>' +
          '<div class="fx-slot-meta">' + esc(s.doctor_name || "") + (wait ? " · " + esc(wait) : "") +
            '<span class="fx-score">match ' + Math.round(s.recommendation_score || 0) + '</span></div>' +
          (s.smart_tip ? '<div class="fx-slot-tip">💡 ' + esc(s.smart_tip) + '</div>' : '') +
        '</div>' +
        '<span class="fx-badge fx-' + badge + '"><i></i>' + esc(s.badge_text || "Available") + '</span>';
      btn.addEventListener("click", function () {
        list.querySelectorAll(".fx-slot").forEach(function (b) { b.disabled = true; });
        addUser((s.label || s.start) + (s.doctor_name ? " · " + s.doctor_name : ""));
        showTyping();
        send({ type: "select_slot", slot_id: s.id });
      });
      list.appendChild(btn);
    });
  }

  // ── consent ──────────────────────────────────────────────────────────────
  function renderConsent() {
    var card = addCard(
      '<div class="fx-consent">' +
        '<label><input type="checkbox" id="fx-consent-check">' +
        '<span>I consent to Foxwel Dental collecting my name and phone number ' +
        'to book and manage my appointment, in line with the DPDP Act. ' +
        'My data is used only for this booking and is never sold.</span></label>' +
      '</div>' +
      '<button class="fx-btn" id="fx-consent-btn" disabled>Accept &amp; continue</button>'
    );
    var check = card.querySelector("#fx-consent-check");
    var btn = card.querySelector("#fx-consent-btn");
    check.addEventListener("change", function () { btn.disabled = !check.checked; });
    btn.addEventListener("click", function () {
      btn.disabled = true;
      addUser("I accept the privacy consent.");
      showTyping();
      send({ type: "consent_given", consent: true });
    });
  }

  // ── body area / symptom selector (interactive SVG overlay) ───────────────
  function buildBodySvg() {
    return (
      '<svg id="fx-body-svg" viewBox="0 0 320 320" width="100%" height="auto" xmlns="http://www.w3.org/2000/svg" class="fx-body-svg" style="display:block;margin:0 auto;user-select:none;aspect-ratio:320/320;max-height:260px">' +
        '<defs>' +
          '<filter id="fx-glow" x="-20%" y="-20%" width="140%" height="140%">' +
            '<feGaussianBlur stdDeviation="2.5" result="blur"/>' +
            '<feComposite in="SourceGraphic" in2="blur" operator="over"/>' +
          '</filter>' +
        '</defs>' +
        '<line x1="160" y1="10" x2="160" y2="310" stroke="#cbd5e1" stroke-dasharray="3,3" stroke-width="1.2"/>' +
        '<text id="fx-lbl-front" x="78" y="15" text-anchor="middle" font-size="10.5" font-weight="700" fill="#64748b" letter-spacing="1">FRONT</text>' +
        '<text id="fx-lbl-back" x="242" y="15" text-anchor="middle" font-size="10.5" font-weight="700" fill="#64748b" letter-spacing="1">BACK</text>' +
        // ── FRONT VIEW ──
        '<g id="fx-view-front">' +
          '<ellipse data-part="front-head" data-name="Head & Face" data-dept="General" cx="78" cy="36" rx="18" ry="22" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<rect data-part="front-eyes" data-name="Eyes & Vision" data-dept="Eye care" x="68" y="30" width="20" height="6" rx="3" fill="#bae6fd" stroke="#0284c7" stroke-width="1.2" class="fx-body-part"/>' +
          '<rect data-part="front-mouth" data-name="Mouth, Teeth & Jaw" data-dept="Dental" x="69" y="41" width="18" height="6" rx="3" fill="#fed7aa" stroke="#ea580c" stroke-width="1.2" class="fx-body-part"/>' +
          '<rect data-part="front-throat" data-name="Neck & Throat" data-dept="General" x="71" y="58" width="14" height="12" rx="3" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="front-chest" data-name="Chest & Heart" data-dept="General" d="M54 72 Q78 70 102 72 L97 118 Q78 122 59 118 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="front-stomach" data-name="Abdomen & Stomach" data-dept="General" d="M59 120 Q78 123 97 120 L95 156 Q78 159 61 156 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="front-pelvis" data-name="Pelvis & Hips" data-dept="General" d="M60 158 Q78 160 96 158 L101 182 L78 190 L55 182 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="front-arm-l" data-name="Left Arm & Shoulder" data-dept="General" d="M51 74 L36 80 L28 125 L36 125 L43 85 L49 78 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="front-hand-l" data-name="Left Forearm & Hand" data-dept="General" d="M28 127 L22 170 Q21 176 25 178 Q29 178 32 173 L36 127 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="front-arm-r" data-name="Right Arm & Shoulder" data-dept="General" d="M105 74 L120 80 L128 125 L120 125 L113 85 L107 78 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="front-hand-r" data-name="Right Forearm & Hand" data-dept="General" d="M128 127 L134 170 Q135 176 131 178 Q127 178 124 173 L120 127 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="front-thigh-l" data-name="Left Thigh & Knee" data-dept="General" d="M56 184 L76 190 L73 246 L57 246 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="front-thigh-r" data-name="Right Thigh & Knee" data-dept="General" d="M80 190 L100 184 L99 246 L83 246 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="front-leg-l" data-name="Left Shin & Foot" data-dept="General" d="M57 248 L73 248 L71 292 L53 298 Q50 300 50 294 L57 290 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="front-leg-r" data-name="Right Shin & Foot" data-dept="General" d="M83 248 L99 248 L99 290 L106 294 Q106 300 103 298 L85 292 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
        '</g>' +
        // ── BACK VIEW ──
        '<g id="fx-view-back">' +
          '<ellipse data-part="back-head" data-name="Back of Head" data-dept="General" cx="242" cy="36" rx="18" ry="22" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<rect data-part="back-neck" data-name="Neck & Upper Spine" data-dept="General" x="235" y="58" width="14" height="12" rx="3" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="back-upper" data-name="Upper Back & Shoulders" data-dept="General" d="M218 72 Q242 70 266 72 L261 112 Q242 115 223 112 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="back-lower" data-name="Lower Back & Spine" data-dept="General" d="M223 114 Q242 116 261 114 L259 156 Q242 159 225 156 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="back-glutes" data-name="Glutes & Pelvis" data-dept="General" d="M224 158 Q242 160 260 158 L265 186 L242 192 L219 186 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="back-arm-l" data-name="Left Back Arm" data-dept="General" d="M215 74 L200 80 L192 125 L200 125 L207 85 L213 78 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="back-hand-l" data-name="Left Back Forearm & Hand" data-dept="General" d="M192 127 L186 170 Q185 176 189 178 Q193 178 196 173 L200 127 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="back-arm-r" data-name="Right Back Arm" data-dept="General" d="M269 74 L284 80 L292 125 L284 125 L277 85 L271 78 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="back-hand-r" data-name="Right Back Forearm & Hand" data-dept="General" d="M292 127 L298 170 Q299 176 295 178 Q291 178 288 173 L284 127 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="back-thigh-l" data-name="Left Hamstring & Knee" data-dept="General" d="M220 186 L240 192 L237 246 L221 246 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="back-thigh-r" data-name="Right Hamstring & Knee" data-dept="General" d="M244 192 L264 186 L263 246 L247 246 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="back-leg-l" data-name="Left Calf & Heel" data-dept="General" d="M221 248 L237 248 L235 292 L217 298 Q214 300 214 294 L221 290 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
          '<path data-part="back-leg-r" data-name="Right Calf & Heel" data-dept="General" d="M247 248 L263 248 L263 290 L270 294 Q270 300 267 298 L249 292 Z" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1.5" class="fx-body-part"/>' +
        '</g>' +
      '</svg>'
    );
  }

  function renderServiceOptions(services, text) {
    state.lastServices = services || [];
    renderBodyAreaSelector(services, text);
  }

  function renderBodyAreaSelector(services, text) {
    var promptMsg = text || "Where are you experiencing discomfort or symptoms? Please select the affected body area on the diagram below:";
    addBot(promptMsg);

    var card = addCard(
      '<div class="fx-body-card">' +
        '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">' +
          '<h5 style="margin:0;font-size:14px;color:#0f172a;display:flex;align-items:center;gap:6px">' +
            '<span>🩺</span> Symptom / Body Area' +
          '</h5>' +
          '<div class="fx-view-toggle" style="display:flex;gap:4px">' +
            '<button class="fx-vtab fx-active" data-view="both">All</button>' +
            '<button class="fx-vtab" data-view="front">Front</button>' +
            '<button class="fx-vtab" data-view="back">Back</button>' +
          '</div>' +
        '</div>' +
        '<p class="fx-sub" style="margin:0 0 8px;font-size:11.5px;color:#64748b">' +
          'Click directly on the human body image to select where you feel discomfort:' +
        '</p>' +
        '<div class="fx-body-svg-container" style="background:linear-gradient(180deg,#f8fafc,#f1f5f9);border-radius:14px;padding:6px 2px;border:1px solid #e2e8f0;display:flex;justify-content:center">' +
          buildBodySvg() +
        '</div>' +
        '<div class="fx-selected-badge-box" style="margin-top:10px;padding:9px 12px;background:#f0f9ff;border:1px solid #bae6fd;border-radius:10px">' +
          '<div style="font-size:10.5px;color:#0369a1;font-weight:700;text-transform:uppercase;letter-spacing:0.5px">Selected Body Area</div>' +
          '<div id="fx-chosen-area-name" style="font-size:14px;font-weight:700;color:#0f172a;margin-top:2px">' +
            'None selected <span style="font-weight:normal;color:#64748b;font-size:12px">(tap on body image)</span>' +
          '</div>' +
          '<div id="fx-suggested-dept-box" style="font-size:11.5px;color:#059669;margin-top:3px;display:none">' +
            'Suggested Department: <b id="fx-suggested-dept-name">General</b>' +
          '</div>' +
        '</div>' +
        '<div class="fx-row" style="margin-top:10px;gap:8px">' +
          '<button class="fx-btn" id="fx-body-continue-btn" disabled style="flex:2">Continue</button>' +
          '<button class="fx-btn ghost" id="fx-body-change-btn" style="flex:1;display:none">Change</button>' +
        '</div>' +
        '<div style="text-align:center;margin-top:8px">' +
          '<button class="fx-link" id="fx-body-skip-btn" style="font-size:11px;color:#64748b">Or select hospital department directly →</button>' +
        '</div>' +
        '<div class="fx-slots" id="fx-direct-svc-list" style="display:none;margin-top:10px"></div>' +
      '</div>'
    );

    scrollDown();
    var svg = card.querySelector("#fx-body-svg");
    var chosenNameEl = card.querySelector("#fx-chosen-area-name");
    var deptBoxEl = card.querySelector("#fx-suggested-dept-box");
    var deptNameEl = card.querySelector("#fx-suggested-dept-name");
    var continueBtn = card.querySelector("#fx-body-continue-btn");
    var changeBtn = card.querySelector("#fx-body-change-btn");
    var skipBtn = card.querySelector("#fx-body-skip-btn");
    var directList = card.querySelector("#fx-direct-svc-list");

    var selectedPart = null;

    // View tabs (All / Front / Back zoom)
    card.querySelectorAll(".fx-vtab").forEach(function (tab) {
      tab.addEventListener("click", function () {
        card.querySelectorAll(".fx-vtab").forEach(function (t) { t.classList.remove("fx-active"); });
        tab.classList.add("fx-active");
        var view = tab.getAttribute("data-view");
        if (view === "front") {
          svg.setAttribute("viewBox", "0 0 160 320");
        } else if (view === "back") {
          svg.setAttribute("viewBox", "160 0 160 320");
        } else {
          svg.setAttribute("viewBox", "0 0 320 320");
        }
      });
    });

    // Body part click handler
    card.querySelectorAll(".fx-body-part").forEach(function (node) {
      node.addEventListener("click", function () {
        card.querySelectorAll(".fx-body-part").forEach(function (p) {
          p.classList.remove("fx-part-selected");
        });
        node.classList.add("fx-part-selected");
        selectedPart = {
          id: node.getAttribute("data-part") || "general",
          name: node.getAttribute("data-name") || "General",
          dept: node.getAttribute("data-dept") || "General"
        };
        chosenNameEl.textContent = selectedPart.name;
        deptNameEl.textContent = selectedPart.dept;
        deptBoxEl.style.display = "block";
        continueBtn.disabled = false;
        changeBtn.style.display = "inline-flex";
      });
    });

    // Change selection button
    changeBtn.addEventListener("click", function () {
      selectedPart = null;
      card.querySelectorAll(".fx-body-part").forEach(function (p) {
        p.classList.remove("fx-part-selected");
      });
      chosenNameEl.innerHTML = 'None selected <span style="font-weight:normal;color:#64748b;font-size:12px">(tap on body image)</span>';
      deptBoxEl.style.display = "none";
      continueBtn.disabled = true;
      changeBtn.style.display = "none";
    });

    // Direct department selection fallback list
    if (services && services.length) {
      services.forEach(function (s) {
        var btn = document.createElement("button");
        btn.className = "fx-slot";
        btn.innerHTML =
          '<div class="fx-slot-main">' +
            '<div class="fx-slot-time">' + esc(s.name) + '</div>' +
            '<div class="fx-slot-meta">' +
              (s.duration_minutes ? esc(s.duration_minutes) + ' min' : '') +
              (s.fee ? ' · ₹' + esc(String(s.fee)) : '') +
            '</div>' +
          '</div>';
        btn.addEventListener("click", function () {
          continueBtn.disabled = true;
          changeBtn.disabled = true;
          addUser(s.name);
          showTyping();
          send({ type: "select_service", service_id: s.id });
        });
        directList.appendChild(btn);
      });
    }

    skipBtn.addEventListener("click", function () {
      directList.style.display = directList.style.display === "none" ? "flex" : "none";
      skipBtn.textContent = directList.style.display === "none" ? "Or select hospital department directly →" : "Hide departments list ↑";
    });

    // Continue button
    continueBtn.addEventListener("click", function () {
      if (!selectedPart) return;
      continueBtn.disabled = true;
      changeBtn.disabled = true;
      addUser("Discomfort in " + selectedPart.name);
      state.selectedBodyArea = selectedPart.name;

      // Find matching service from services list
      var targetService = null;
      if (services && services.length) {
        var deptLower = (selectedPart.dept || "").toLowerCase();
        targetService = services.find(function (s) {
          var sname = (s.name || "").toLowerCase();
          return sname.indexOf(deptLower) !== -1 || deptLower.indexOf(sname) !== -1;
        });
        if (!targetService) {
          targetService = services.find(function (s) {
            return (s.name || "").toLowerCase().indexOf("general") !== -1;
          }) || services[0];
        }
      }

      showTyping();
      send({
        type: "select_service",
        service_id: targetService ? targetService.id : "test-svc-001",
        body_region: selectedPart.id,
        description: "Discomfort in " + selectedPart.name
      });
    });
  }

  // ── date prompt ──────────────────────────────────────────────────────────
  function renderDatePrompt(text, minDate) {
    if (text) addBot(text);
    var card = addCard(
      '<h5>Choose a date</h5>' +
      '<input class="fx-input" id="fx-date" type="date" min="' + esc(minDate || new Date().toISOString().slice(0, 10)) + '">' +
      '<div class="fx-row" style="margin-top:10px">' +
        '<button class="fx-btn" id="fx-date-btn">Confirm date</button>' +
      '</div>'
    );
    var input = card.querySelector("#fx-date");
    input.value = minDate || new Date().toISOString().slice(0, 10);
    input.focus();
    card.querySelector("#fx-date-btn").addEventListener("click", function () {
      var val = input.value;
      if (!val) { input.style.borderColor = "#ef4444"; return; }
      card.querySelector("#fx-date-btn").disabled = true;
      addUser(val);
      showTyping();
      send({ type: "select_date", date: val });
    });
  }

  // ── doctor picker ────────────────────────────────────────────────────────
  function renderDoctorOptions(doctors, text) {
    if (text) addBot(text);
    var card = addCard(
      '<h5>Choose a doctor</h5>' +
      '<div class="fx-slots" id="fx-doc-list"></div>'
    );
    var list = card.querySelector("#fx-doc-list");
    doctors.forEach(function (d) {
      var btn = document.createElement("button");
      btn.className = "fx-slot";
      var slotsLabel = d.available_slots_count != null
        ? d.available_slots_count + ' slot' + (d.available_slots_count !== 1 ? 's' : '') + ' available'
        : '';
      btn.innerHTML =
        '<div class="fx-slot-main">' +
          '<div class="fx-slot-time">' + esc(d.name) + '</div>' +
          '<div class="fx-slot-meta">' +
            esc(d.specialization || '') +
            (d.consultation_fee ? ' · ₹' + esc(String(d.consultation_fee)) : '') +
            (slotsLabel ? ' · ' + esc(slotsLabel) : '') +
          '</div>' +
        '</div>' +
        (slotsLabel ? '<span class="fx-badge fx-green"><i></i>' + esc(slotsLabel) + '</span>' : '');
      btn.addEventListener("click", function () {
        list.querySelectorAll(".fx-slot").forEach(function (b) { b.disabled = true; });
        addUser(d.name);
        showTyping();
        send({ type: "select_doctor", doctor_id: d.id });
      });
      list.appendChild(btn);
    });
  }

  // ── patient details form ─────────────────────────────────────────────────
  function renderPatientDetailsForm(text, prefillName, prefillPhone) {
    if (text) addBot(text);
    var card = addCard(
      '<h5>Your details</h5>' +
      '<input class="fx-input" id="fx-pat-name" type="text" placeholder="Full name" autocomplete="name" value="' + esc(prefillName || '') + '">' +
      '<input class="fx-input" id="fx-pat-phone" type="tel" placeholder="Mobile number (e.g. 9876543210)" autocomplete="tel" style="margin-top:8px" value="' + esc(prefillPhone || '') + '">' +
      '<div class="fx-consent" style="margin-top:10px">' +
        '<label><input type="checkbox" id="fx-pat-consent">' +
        '<span>I consent to Foxwel collecting my name and phone number to book my appointment, as per the DPDP Act. My data is used only for this booking and is never sold.</span>' +
        '</label>' +
      '</div>' +
      '<button class="fx-btn" id="fx-pat-btn" disabled style="margin-top:10px">Send OTP</button>'
    );
    var nameEl = card.querySelector("#fx-pat-name");
    var phoneEl = card.querySelector("#fx-pat-phone");
    var consentEl = card.querySelector("#fx-pat-consent");
    var btn = card.querySelector("#fx-pat-btn");
    consentEl.addEventListener("change", function () { btn.disabled = !consentEl.checked; });
    btn.addEventListener("click", function () {
      var name = nameEl.value.trim();
      var phone = phoneEl.value.trim();
      if (name.length < 2) { nameEl.style.borderColor = "#ef4444"; nameEl.focus(); return; }
      var digits = phone.replace(/\D/g, "");
      if (digits.length < 10 || (digits.length === 10 && !/^[6-9]/.test(digits))) {
        phoneEl.style.borderColor = "#ef4444";
        phoneEl.focus();
        addBot("Please enter a valid 10-digit mobile number (e.g. 9876543210 or +919876543210).");
        return;
      }
      btn.disabled = true;
      state.patientPhone = phone;
      addUser(name + " · " + maskPhone(phone));
      showTyping();
      send({ type: "submit_patient_details", name: name, phone: phone, consent: true });
    });
    nameEl.focus();
  }

  // ── OTP ──────────────────────────────────────────────────────────────────
  function renderOTP(data) {
    // data may be a string (phone) for backward-compat, or an object from otp_required frame
    var phone = typeof data === "string" ? data : (data && data.phone);
    var retryAfter = (data && typeof data === "object") ? (data.retry_after || 0) : 0;
    var expirySeconds = (data && typeof data === "object") ? (data.expiry_seconds || 300) : 300;

    var card = addCard(
      '<h5>Verify your phone</h5>' +
      '<p class="fx-sub">Enter the 6-digit code sent to <b>' + esc(phone || "your phone") + '</b>.</p>' +
      '<p class="fx-sub" id="fx-otp-expiry" style="color:#f59e0b;font-size:11px"></p>' +
      '<input class="fx-input fx-otp" id="fx-otp" inputmode="numeric" maxlength="6" placeholder="••••••" autocomplete="one-time-code">' +
      '<div class="fx-row" style="margin-top:10px">' +
        '<button class="fx-btn" id="fx-otp-btn">Verify</button>' +
      '</div>' +
      '<div style="text-align:center;margin-top:10px">' +
        '<button class="fx-link" id="fx-resend">Resend code</button>' +
        '<span id="fx-resend-cd" style="font-size:11px;color:#94a3b8;margin-left:8px"></span>' +
      '</div>'
    );
    var input = card.querySelector("#fx-otp");
    var expiryEl = card.querySelector("#fx-otp-expiry");
    var resendBtn = card.querySelector("#fx-resend");
    var resendCd = card.querySelector("#fx-resend-cd");
    input.focus();

    // Expiry countdown
    var expiryLeft = expirySeconds;
    var expiryTimer = setInterval(function () {
      expiryLeft--;
      if (expiryLeft <= 0) {
        clearInterval(expiryTimer);
        expiryEl.textContent = "Code expired. Please request a new one.";
        card.querySelector("#fx-otp-btn").disabled = true;
      } else {
        var m = Math.floor(expiryLeft / 60), s = expiryLeft % 60;
        expiryEl.textContent = "Expires in " + m + ":" + (s < 10 ? "0" : "") + s;
      }
    }, 1000);

    // Resend cooldown
    function startResendCooldown(seconds) {
      resendBtn.disabled = true;
      var left = seconds;
      var cd = setInterval(function () {
        left--;
        if (left <= 0) {
          clearInterval(cd);
          resendBtn.disabled = false;
          resendCd.textContent = "";
        } else {
          resendCd.textContent = "(" + left + "s)";
        }
      }, 1000);
    }
    if (retryAfter > 0) startResendCooldown(retryAfter);

    function submit() {
      var val = input.value.replace(/\D/g, "");
      if (val.length !== 6) { input.style.borderColor = "#ef4444"; return; }
      card.querySelector("#fx-otp-btn").disabled = true;
      clearInterval(expiryTimer);
      showTyping();
      send({ type: "verify_otp", otp: val });
    }
    card.querySelector("#fx-otp-btn").addEventListener("click", submit);
    input.addEventListener("keydown", function (e) { if (e.key === "Enter") submit(); });
    resendBtn.addEventListener("click", function () {
      resendBtn.disabled = true;
      showTyping();
      send({ type: "resend_otp" });
    });

    // Store card ref so otp_verification_failed can re-enable the button
    state._otpCard = card;
    state._otpExpiryTimer = expiryTimer;
  }

  function handleOtpVerificationFailed(d) {
    addBot(d.message || "Incorrect code. Please try again.");
    var card = state._otpCard;
    if (!card) return;
    var btn = card.querySelector("#fx-otp-btn");
    var input = card.querySelector("#fx-otp");
    var remaining = d.attempts_remaining;
    if (remaining != null && remaining <= 0) {
      if (btn) btn.disabled = true;
      if (input) input.disabled = true;
      addBot("Too many incorrect attempts. Please restart the booking.");
    } else {
      if (btn) btn.disabled = false;
      if (input) { input.value = ""; input.style.borderColor = ""; input.focus(); }
      if (remaining != null) {
        addBot(remaining + " attempt" + (remaining !== 1 ? "s" : "") + " remaining.");
      }
    }
  }

  // ── payment ──────────────────────────────────────────────────────────────
  function renderPayment(p) {
    var card = addCard(
      '<div class="fx-pay" style="border-radius:12px;padding:12px;margin-bottom:10px">' +
        '<div style="font-size:12px;color:#0369a1;font-weight:700">AMOUNT DUE</div>' +
        '<div class="fx-amount">' + money(p.amount) + '</div>' +
        '<div class="fx-line"><span>Service</span><b>' + esc(p.service || "Consultation") + '</b></div>' +
        '<div class="fx-line"><span>Doctor</span><b>' + esc(p.doctor || "Doctor") + '</b></div>' +
        '<div class="fx-line"><span>Gateway</span><b>' + esc(p.gateway || "Razorpay") + '</b></div>' +
      '</div>' +
      '<div class="fx-secure">🔒 Secured payment · refundable up to 24h before</div>' +
      '<button class="fx-btn" id="fx-pay-btn">Pay ' + money(p.amount) + '</button>' +
      '<button class="fx-btn ghost" id="fx-pay-cancel" style="margin-top:8px">Cancel</button>'
    );
    card.querySelector("#fx-pay-cancel").addEventListener("click", function () {
      showTyping(); send({ type: "payment_cancelled" });
    });
    card.querySelector("#fx-pay-btn").addEventListener("click", function () {
      var btn = card.querySelector("#fx-pay-btn");
      btn.disabled = true;
      if (p.mock || !p.gateway_key) {
        btn.textContent = "Processing…";
        setTimeout(function () {
          showTyping();
          send({
            type: "payment_success",
            payment_id: "pay_mock_" + Math.random().toString(36).slice(2, 12),
            order_id: p.order_id || ("order_mock_" + Math.random().toString(36).slice(2, 10)),
            signature: ""
          });
        }, 900);
      } else {
        startRazorpay(p, btn);
      }
    });
  }

  function startRazorpay(p, btn) {
    loadScript("https://checkout.razorpay.com/v1/checkout.js", function () {
      if (!window.Razorpay) { btn.disabled = false; btn.textContent = "Payment unavailable"; return; }
      var rzp = new window.Razorpay({
        key: p.gateway_key,
        amount: Math.round(Number(p.amount) * 100),
        currency: "INR",
        name: (state.config && state.config.name) || "Foxwel Dental",
        description: p.service,
        order_id: p.order_id || undefined,
        prefill: { contact: p.phone || "" },
        theme: { color: (state.config && state.config.primary_color) || "#0ea5e9" },
        handler: function (resp) {
          showTyping();
          send({
            type: "payment_success",
            payment_id: resp.razorpay_payment_id,
            order_id: resp.razorpay_order_id || p.order_id,
            signature: resp.razorpay_signature || ""
          });
        },
        modal: { ondismiss: function () { btn.disabled = false; } }
      });
      rzp.open();
    });
  }

  function loadScript(src, cb) {
    if (document.querySelector('script[src="' + src + '"]')) { cb(); return; }
    var s = document.createElement("script");
    s.src = src; s.onload = cb; document.head.appendChild(s);
  }

  // ── confirmation ─────────────────────────────────────────────────────────
  function renderConfirmation(b) {
    var phone = state.patientPhone || "";
    var receiptUrl = b.receipt_url || (b.reference && phone ? ("/api/v1/receipts/" + encodeURIComponent(b.reference) + "/download?phone=" + encodeURIComponent(phone)) : "");
    var receiptBtn = receiptUrl
      ? '<button class="fx-btn" id="fx-receipt-btn" style="display:inline-flex;align-items:center;justify-content:center;font-weight:600">📄 Download Receipt</button>'
      : '';
    var card = addCard(
      '<div class="fx-confirm" style="border:0;background:transparent;padding:0">' +
        '<div class="fx-tick">✓</div>' +
        '<h5>Appointment confirmed</h5>' +
        '<p class="fx-sub">A confirmation SMS is on its way.</p>' +
        '<div class="fx-ref">' + esc(b.reference) + '</div>' +
        (b.receipt_number ? '<div class="fx-kv"><span>Receipt #</span><b>' + esc(b.receipt_number) + '</b></div>' : '') +
        '<div class="fx-kv"><span>Doctor</span><b>' + esc(b.doctor) + '</b></div>' +
        '<div class="fx-kv"><span>Service</span><b>' + esc(b.service) + '</b></div>' +
        '<div class="fx-kv"><span>When</span><b>' + esc(b.date) + ' · ' + esc(b.time) + '</b></div>' +
        '<div class="fx-kv"><span>Paid</span><b style="color:#16a34a">' + money(b.amount) + ' · Paid</b></div>' +
        '<div class="fx-kv"><span>Location</span><b style="max-width:60%;text-align:right">' + esc(b.location || "") + '</b></div>' +
        '<div style="margin-top:10px;padding:8px 10px;background:#f0fdf4;border:1px solid #bbf7d0;border-radius:6px;font-size:12px;color:#166534">' +
          '<b>Payment Verified</b> · Status: <span style="font-weight:bold;color:#15803d">Paid</span>' +
          (receiptUrl ? '<div style="margin-top:4px"><a href="' + esc(receiptUrl) + '" target="_blank" download style="color:#15803d;font-weight:bold;text-decoration:underline">Download Official Receipt (PDF)</a></div>' : '') +
        '</div>' +
      '</div>' +
      '<div class="fx-row" style="margin-top:12px;gap:6px;flex-wrap:wrap">' +
        receiptBtn +
        '<button class="fx-btn ghost" id="fx-ics">Add to calendar</button>' +
        '<button class="fx-btn ghost" id="fx-queue">Queue status</button>' +
      '</div>'
    );
    if (receiptUrl && card.querySelector("#fx-receipt-btn")) {
      card.querySelector("#fx-receipt-btn").addEventListener("click", function () {
        window.open(receiptUrl, "_blank");
      });
    }
    card.querySelector("#fx-ics").addEventListener("click", function () { downloadICS(b); });
    card.querySelector("#fx-queue").addEventListener("click", function () {
      showTyping(); send({ type: "queue_update", reference: b.reference });
    });
    if (state.voiceOutput) speak("Your appointment is confirmed. Reference " + b.reference);
  }

  function downloadICS(b) {
    function fmt(iso) {
      try { return new Date(iso).toISOString().replace(/[-:]/g, "").split(".")[0] + "Z"; }
      catch (e) { return ""; }
    }
    var ics = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Foxwel//Booking//EN\r\nBEGIN:VEVENT\r\n" +
      "UID:" + b.reference + "@foxwel\r\n" +
      "DTSTART:" + fmt(b.start_iso) + "\r\nDTEND:" + fmt(b.end_iso) + "\r\n" +
      "SUMMARY:Appointment with " + b.doctor + "\r\n" +
      "DESCRIPTION:Ref " + b.reference + " | " + b.service + "\r\n" +
      "LOCATION:" + (b.location || "Clinic") + "\r\nSTATUS:CONFIRMED\r\nEND:VEVENT\r\nEND:VCALENDAR";
    var blob = new Blob([ics], { type: "text/calendar" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "appointment-" + b.reference + ".ics";
    a.click();
  }

  function renderQueue(q) {
    addCard(
      '<div class="fx-queue"><b>Live queue status</b><br>' + esc(q.message) +
      '<div style="margin-top:6px;font-size:12px;opacity:.8">Queue position: #' +
      esc(q.queue_position) + ' · Delay: ' + esc(q.delay_minutes) + ' min</div></div>'
    );
  }

  // ── emergency / handoff ──────────────────────────────────────────────────
  function renderEmergency(msg) {
    addCard(
      '<div class="fx-emergency">' +
        '<h5>⚠️ This may be an emergency</h5>' +
        '<p>' + esc(msg) + '</p>' +
        '<a class="fx-btn danger" href="tel:112" style="text-decoration:none">📞 Call emergency (112)</a>' +
      '</div>'
    );
    if (state.voiceOutput) speak("This may be an emergency. Please call 112 immediately.");
  }

  function renderHandoff(msg) {
    addCard(
      '<div class="fx-handoff"><h5>Connecting you to our team</h5>' +
      '<p style="margin:0;font-size:12.5px;color:#92400e">' + esc(msg) + '</p></div>'
    );
  }

  // ── symptom selector (interactive SVG) ───────────────────────────────────
  function openSymptomSelector() {
    renderBodyAreaSelector(
      state.lastServices || [
        { id: "test-svc-001", name: "General" },
        { id: "svc_dental", name: "Dental" },
        { id: "svc_eyecare", name: "Eye care" }
      ],
      "Where are you experiencing discomfort? Please tap the affected body area on the diagram below:"
    );
  }

  function chooseRegion(region) {
    var label = region.replace(/-/g, " ");
    addUser("I have discomfort in the " + label + " area.");
    showTyping();
    send({ type: "symptom_selection", region: region, description: "" });
  }

  function buildToothChart() {
    var upper = ["#7dd3fc", "#7dd3fc", "#38bdf8", "#38bdf8", "#38bdf8", "#38bdf8", "#38bdf8", "#38bdf8", "#7dd3fc", "#7dd3fc"];
    var lower = upper.slice();
    var svg = '<svg viewBox="0 0 320 240" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Dental chart">';
    // gums
    svg += '<rect data-region="upper-gums" class="fx-tooth" x="30" y="52" width="260" height="16" rx="8" fill="#fca5a5" opacity=".75"/>';
    svg += '<rect data-region="lower-gums" class="fx-tooth" x="30" y="172" width="260" height="16" rx="8" fill="#fca5a5" opacity=".75"/>';
    // upper teeth
    for (var i = 0; i < 10; i++) {
      var x = 34 + i * 25.5;
      var region = i < 4 ? "upper-right-molar" : (i > 5 ? "upper-left-molar" : "upper-front");
      var h = i < 4 || i > 5 ? 30 : 34;
      svg += '<rect data-region="' + region + '" class="fx-tooth" x="' + x + '" y="' + (68 - (h - 30)) +
        '" width="20" height="' + h + '" rx="6" fill="' + upper[i] + '" stroke="#0284c7" stroke-width="1"/>';
    }
    // lower teeth
    for (var j = 0; j < 10; j++) {
      var x2 = 34 + j * 25.5;
      var region2 = j < 4 ? "lower-right-molar" : (j > 5 ? "lower-left-molar" : "lower-front");
      var h2 = j < 4 || j > 5 ? 30 : 34;
      svg += '<rect data-region="' + region2 + '" class="fx-tooth" x="' + x2 + '" y="' + (172 - (h2 - 30)) +
        '" width="20" height="' + h2 + '" rx="6" fill="' + lower[j] + '" stroke="#0284c7" stroke-width="1"/>';
    }
    // jaw arc
    svg += '<path data-region="jaw" class="fx-tooth" d="M30 120 Q160 210 290 120" fill="none" stroke="#cbd5e1" stroke-width="10" stroke-linecap="round"/>';
    svg += '<text x="160" y="16" text-anchor="middle" font-size="11" fill="#64748b">Upper arch</text>';
    svg += '<text x="160" y="232" text-anchor="middle" font-size="11" fill="#64748b">Lower arch</text>';
    svg += '</svg>';
    return svg;
  }

  // ── language ─────────────────────────────────────────────────────────────
  function setLanguage(lang) {
    if (!LANG[lang]) return;
    state.language = lang;
    els.panel.querySelectorAll(".fx-lang").forEach(function (b) {
      b.classList.toggle("fx-active", b.dataset.lang === lang);
    });
    send({ type: "set_language", language: lang });
    addBot(LANG[lang].greeting);
  }

  // ── voice ────────────────────────────────────────────────────────────────
  function toggleVoiceOutput() {
    state.voiceOutput = !state.voiceOutput;
    var btn = els.panel.querySelector("#fx-voice-toggle");
    btn.classList.toggle("fx-voice-on", state.voiceOutput);
    btn.innerHTML = state.voiceOutput
      ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M11 5 6 9H2v6h4l5 4V5z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/></svg> Voice on'
      : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M11 5 6 9H2v6h4l5 4V5z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/></svg> Voice off';
    if (state.voiceOutput) speak("Voice replies are on.");
  }

  function speak(text) {
    if (!text) return;
    var clean = String(text).replace(/\s+/g, " ").slice(0, 400);
    var lang = LANG[state.language].speech;
    // Prefer server-side neural TTS when configured; fall back to browser.
    if (state.ttsAvailable) {
      fetch(CFG.api + "/api/v1/voice/synthesize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: clean, language: state.language })
      }).then(function (r) { return r.ok ? r.blob() : null; })
        .then(function (blob) {
          if (blob) { new Audio(URL.createObjectURL(blob)).play().catch(browserSpeak); }
          else browserSpeak();
        }).catch(browserSpeak);
    } else {
      browserSpeak();
    }
    function browserSpeak() {
      if (!("speechSynthesis" in window)) return;
      try {
        window.speechSynthesis.cancel();
        var u = new SpeechSynthesisUtterance(clean);
        u.lang = lang; u.rate = 1; u.pitch = 1;
        window.speechSynthesis.speak(u);
      } catch (e) {}
    }
  }

  var recognition = null, mediaRecorder = null, audioChunks = [];

  function toggleVoiceInput() {
    if (state.voiceInput) { stopVoiceInput(); return; }
    var SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (SR) {
      try {
        recognition = new SR();
        recognition.lang = LANG[state.language].speech;
        recognition.interimResults = false;
        recognition.maxAlternatives = 1;
        recognition.onstart = function () { setRecording(true); };
        recognition.onresult = function (e) {
          var text = e.results[0][0].transcript;
          setRecording(false);
          if (text) { els.input.value = text; sendText(text); }
        };
        recognition.onerror = function () { setRecording(false); };
        recognition.onend = function () { setRecording(false); };
        recognition.start();
        state.voiceInput = true;
      } catch (e) { startMediaRecorder(); }
    } else {
      startMediaRecorder();
    }
  }

  function startMediaRecorder() {
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      addBot("Voice input isn't supported in this browser. Please type your message.");
      return;
    }
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      mediaRecorder = new MediaRecorder(stream);
      audioChunks = [];
      mediaRecorder.ondataavailable = function (e) { if (e.data.size) audioChunks.push(e.data); };
      mediaRecorder.onstop = function () {
        stream.getTracks().forEach(function (t) { t.stop(); });
        setRecording(false);
        var blob = new Blob(audioChunks, { type: "audio/webm" });
        var fd = new FormData();
        fd.append("file", blob, "voice.webm");
        fd.append("language", state.language);
        showTyping();
        fetch(CFG.api + "/api/v1/voice/transcribe", { method: "POST", body: fd })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            hideTyping();
            if (d.text) { els.input.value = d.text; sendText(d.text); }
            else addBot("Sorry, I couldn't hear that. Please type your message.");
          })
          .catch(function () { hideTyping(); addBot("Voice service unavailable. Please type."); });
      };
      mediaRecorder.start();
      state.voiceInput = true;
      setRecording(true);
    }).catch(function () { addBot("Microphone permission denied."); });
  }

  function stopVoiceInput() {
    if (recognition) { try { recognition.stop(); } catch (e) {} }
    if (mediaRecorder && mediaRecorder.state === "recording") { try { mediaRecorder.stop(); } catch (e) {} }
    state.voiceInput = false;
    setRecording(false);
  }

  function setRecording(on) {
    state.voiceInput = on;
    if (!els.mic) return;
    els.mic.classList.toggle("rec", on);
    els.mic.title = on ? "Stop recording" : "Speak";
  }

  // ── send text ────────────────────────────────────────────────────────────
  function sendText(text, silent) {
    text = (text || "").trim();
    if (!text) return;
    if (!silent) addUser(text);
    els.input.value = "";
    els.input.style.height = "auto";
    showTyping();
    send({ type: "user_message", text: text });
  }

  // ── colour helper ────────────────────────────────────────────────────────
  function shade(hex, percent) {
    try {
      hex = hex.replace("#", "");
      if (hex.length === 3) hex = hex.split("").map(function (c) { return c + c; }).join("");
      var num = parseInt(hex, 16);
      var r = Math.max(0, Math.min(255, (num >> 16) + percent));
      var g = Math.max(0, Math.min(255, ((num >> 8) & 0xff) + percent));
      var b = Math.max(0, Math.min(255, (num & 0xff) + percent));
      return "#" + ((1 << 24) + (r << 16) + (g << 8) + b).toString(16).slice(1);
    } catch (e) { return hex; }
  }

  // ── init ─────────────────────────────────────────────────────────────────
  function init() {
    injectStyles();
    buildUI();
    // Load clinic config (branding, symptom regions) + voice capability.
    fetch(CFG.api + "/api/v1/clinic/" + encodeURIComponent(CFG.clinic) + "/config")
      .then(function (r) { return r.json(); })
      .then(function (cfg) {
        state.config = cfg;
        if (cfg.primary_color) {
          els.root.style.setProperty("--fx-brand", cfg.primary_color);
          els.root.style.setProperty("--fx-brand-dark", shade(cfg.primary_color, -22));
        }
        if (cfg.name) {
          els.title.textContent = cfg.name;
          if (cfg.logo_url) els.avatar.innerHTML = '<img src="' + esc(cfg.logo_url) + '" alt="">';
          else els.avatar.textContent = cfg.name.charAt(0);
        }
      }).catch(function () {});
    fetch(CFG.api + "/api/v1/voice/status")
      .then(function (r) { return r.json(); })
      .then(function (s) { state.ttsAvailable = !!s.tts_available; })
      .catch(function () {});

    if (CFG.autostart) setTimeout(open, 400);
  }

  window.FoxwelBooking = {
    open: open,
    close: close,
    toggle: toggle,
    send: function (text) { sendText(text); },
    config: CFG,
    _state: state
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
