"use strict";

/* ---------- Theme toggle ----------
   The saved choice is applied by a tiny script in <head> before paint.
   Without a saved choice the page follows the operating system setting. */
function currentTheme() {
  const saved = document.documentElement.dataset.theme;
  if (saved) return saved;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function labelThemeToggle(button) {
  const next = currentTheme() === "dark" ? "light" : "dark";
  button.setAttribute("aria-label", `Switch to ${next} theme`);
  button.title = `Switch to ${next} theme`;
}

document.querySelectorAll("[data-theme-toggle]").forEach((button) => {
  labelThemeToggle(button);
  button.addEventListener("click", () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("theme", next); } catch { /* storage may be blocked */ }
    labelThemeToggle(button);
  });
});

/* ---------- Copy buttons (API key page and code samples) ---------- */
function showCopyStatus(message) {
  const status = document.querySelector("[data-copy-status]");
  if (status) status.textContent = message;
}

async function copyText(value) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(value);
    return;
  }
  const temporary = document.createElement("textarea");
  temporary.value = value;
  temporary.setAttribute("readonly", "");
  temporary.style.position = "fixed";
  temporary.style.opacity = "0";
  document.body.appendChild(temporary);
  temporary.select();
  const copied = document.execCommand("copy");
  temporary.remove();
  if (!copied) throw new Error("Copy is not available in this browser.");
}

document.addEventListener("click", async (event) => {
  const copyButton = event.target.closest("[data-copy-target]");
  if (copyButton) {
    const target = document.getElementById(copyButton.dataset.copyTarget);
    if (!target) return;
    try {
      await copyText(target.value);
      showCopyStatus("API key copied to clipboard.");
    } catch {
      showCopyStatus("Copy failed. Select and copy the key manually.");
    }
    return;
  }

  const codeButton = event.target.closest("[data-copy-code]");
  if (codeButton) {
    const code = codeButton.parentElement.querySelector("code");
    if (!code) return;
    const original = codeButton.textContent;
    try {
      await copyText(code.textContent);
      codeButton.textContent = "Copied";
    } catch {
      codeButton.textContent = "Copy failed";
    }
    window.setTimeout(() => { codeButton.textContent = original; }, 1800);
  }
});

/* ---------- Forms: confirmation and loading state ---------- */
document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement)) return;
  const confirmation = form.dataset.confirm;
  if (confirmation && !window.confirm(confirmation)) {
    event.preventDefault();
    return;
  }
  // Signing out also forgets this device's recent tracking IDs.
  if (form.matches("[data-clear-recent]")) writeRecent([]);
  if (!form.matches("[data-loading-form]")) return;
  const submitter = event.submitter;
  if (!(submitter instanceof HTMLButtonElement)) return;
  submitter.disabled = true;
  const label = submitter.querySelector(".button-label");
  const loading = submitter.querySelector(".button-loading");
  if (label) label.hidden = true;
  if (loading) loading.hidden = false;
});

/* ---------- Admin tabs (keyboard: arrows, Home, End) ---------- */
document.querySelectorAll('[role="tablist"] [role="tab"]').forEach((tab) => {
  tab.addEventListener("click", () => selectTab(tab));
  tab.addEventListener("keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const tabs = Array.from(tab.parentElement.querySelectorAll('[role="tab"]'));
    const currentIndex = tabs.indexOf(tab);
    const nextIndex = event.key === "Home" ? 0
      : event.key === "End" ? tabs.length - 1
      : (currentIndex + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
    selectTab(tabs[nextIndex]);
    tabs[nextIndex].focus();
  });
});

// /admin#email opens the "Email imports" tab, e.g. after pasting an email.
if (location.hash.length > 1) {
  const hashTab = document.querySelector(
    `[role="tab"][aria-controls="panel-${CSS.escape(location.hash.slice(1))}"]`
  );
  if (hashTab) selectTab(hashTab);
}

function selectTab(selectedTab) {
  const tablist = selectedTab.parentElement;
  tablist.querySelectorAll('[role="tab"]').forEach((tab) => {
    const isSelected = tab === selectedTab;
    tab.setAttribute("aria-selected", String(isSelected));
    tab.tabIndex = isSelected ? 0 : -1;
    const panel = document.getElementById(tab.getAttribute("aria-controls"));
    if (panel) panel.hidden = !isSelected;
  });
}

/* ---------- Recent parcels ----------
   The last few tracking IDs found are kept in this browser's localStorage
   (nothing is sent to the server). Storage can be blocked, so every access
   is wrapped and the page works without it. */
const RECENT_KEY = "recentParcels";
const RECENT_MAX = 5;

function readRecent() {
  try {
    const saved = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]");
    if (!Array.isArray(saved)) return [];
    return saved.filter((id) => typeof id === "string" && id.length <= 80).slice(0, RECENT_MAX);
  } catch {
    return [];
  }
}

function writeRecent(ids) {
  try { localStorage.setItem(RECENT_KEY, JSON.stringify(ids)); } catch { /* storage blocked */ }
}

function renderRecent() {
  const section = document.querySelector("[data-recent-parcels]");
  const list = document.querySelector("[data-recent-list]");
  if (!section || !list) return;
  const current = document.querySelector("[data-assistant-form]")?.dataset.trackingId;
  const ids = readRecent();
  list.replaceChildren(...ids.map((id) => {
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.className = "tracking-code";
    link.href = `/?tracking_id=${encodeURIComponent(id)}`;
    link.textContent = id;
    if (id === current) link.setAttribute("aria-current", "true");
    item.appendChild(link);
    return item;
  }));
  section.hidden = ids.length === 0;
}

function rememberParcel(id) {
  if (!id) return;
  writeRecent([id, ...readRecent().filter((saved) => saved !== id)].slice(0, RECENT_MAX));
  renderRecent();
}

document.querySelector("[data-recent-clear]")?.addEventListener("click", () => {
  writeRecent([]);
  renderRecent();
});
// A parcel shown on page load (search or link) counts as found.
rememberParcel(document.querySelector("[data-assistant-form]")?.dataset.trackingId);
renderRecent();

/* ---------- Chat ----------
   The browser keeps the conversation and sends the last few turns with
   each question, so the server stays stateless. All text from the user
   and the assistant is inserted with textContent, never as HTML. */
const MAX_HISTORY_TURNS = 10;

function timeLabel(date) {
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function setTime(element, date) {
  element.dateTime = date.toISOString();
  element.textContent = timeLabel(date);
}

document.querySelectorAll("[data-time-now]").forEach((element) => setTime(element, new Date()));

function scrollToEnd(log) {
  // Scroll only the message list, never the whole page.
  log.scrollTop = log.scrollHeight;
}

function appendMessage(log, text, role, isError = false) {
  const message = document.createElement("div");
  message.className = `msg msg-${role}${isError ? " msg-error" : ""}`;
  const bubble = document.createElement("p");
  bubble.className = "bubble";
  bubble.textContent = text;
  const time = document.createElement("time");
  time.className = "msg-time";
  setTime(time, new Date());
  message.append(bubble, time);
  log.appendChild(message);
  scrollToEnd(log);
  return message;
}

function appendTyping(log) {
  const message = document.createElement("div");
  message.className = "msg msg-assistant msg-typing";
  const bubble = document.createElement("p");
  bubble.className = "bubble";
  const label = document.createElement("span");
  label.className = "sr-only";
  label.textContent = "Assistant is checking the tracking records";
  bubble.appendChild(label);
  for (let i = 0; i < 3; i += 1) {
    const dot = document.createElement("span");
    dot.className = "typing-dot";
    dot.setAttribute("aria-hidden", "true");
    bubble.appendChild(dot);
  }
  message.appendChild(bubble);
  log.appendChild(message);
  scrollToEnd(log);
  return message;
}

function autoGrow(textarea) {
  textarea.style.height = "auto";
  textarea.style.height = `${Math.min(textarea.scrollHeight, 160)}px`;
}

document.querySelectorAll("[data-assistant-form]").forEach((form) => {
  const log = document.querySelector("[data-chat-log]");
  const status = document.querySelector("[data-assistant-status]");
  const panel = document.querySelector("[data-parcel-panel]");
  const input = form.querySelector("textarea[name='question']");
  const button = form.querySelector("button[type='submit']");
  const history = [];
  if (!log || !input || !button) return;

  input.addEventListener("input", () => autoGrow(input));
  // Enter sends; Shift+Enter adds a new line.
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });

  // Suggestion chips ask about the parcel on screen. "{id}" in a chip is
  // replaced by it; with no parcel shown, the chip's own demo ID is used.
  const chips = document.querySelectorAll("[data-question]");
  function chipQuestion(chip) {
    const id = form.dataset.trackingId || chip.dataset.defaultId || "";
    return chip.dataset.question.replace("{id}", id);
  }
  function refreshChips() {
    chips.forEach((chip) => {
      if (chip.hasAttribute("data-chip-label")) chip.textContent = chipQuestion(chip);
    });
  }
  refreshChips();
  chips.forEach((chip) => {
    chip.addEventListener("click", () => {
      if (button.disabled) return;
      input.value = chipQuestion(chip);
      form.requestSubmit();
    });
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (!question || button.disabled) return;
    if (status) status.textContent = "";
    appendMessage(log, question, "user");
    input.value = "";
    autoGrow(input);
    button.disabled = true;
    const typing = appendTyping(log);
    try {
      const response = await fetch("/ui/assistant", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify({
          tracking_id: form.dataset.trackingId || null,
          question,
          history: history.slice(-MAX_HISTORY_TURNS),
        }),
      });
      const result = await response.json();
      typing.remove();
      if (!response.ok || !result.success) {
        appendMessage(log, result.error?.message || "The assistant is unavailable. Please try again.", "assistant", true);
        return;
      }
      const data = result.data;
      appendMessage(log, data.answer, "assistant");
      history.push({ role: "user", text: question }, { role: "assistant", text: data.answer });
      // Keep the side panel on the parcel the conversation is about. The panel
      // HTML is rendered and escaped by the server's template.
      if (data.tracking_id && data.tracking_id !== form.dataset.trackingId) {
        form.dataset.trackingId = data.tracking_id;
        refreshChips();
        if (panel && data.panel_html) panel.innerHTML = data.panel_html;
        const searchInput = document.getElementById("tracking_id");
        if (searchInput) searchInput.value = data.tracking_id;
        window.history.replaceState(null, "", `/?tracking_id=${encodeURIComponent(data.tracking_id)}`);
        if (status) status.textContent = `Showing details for ${data.tracking_id}.`;
        rememberParcel(data.tracking_id);
      }
    } catch {
      typing.remove();
      appendMessage(log, "We couldn’t reach the assistant. Check your connection and try again.", "assistant", true);
    } finally {
      button.disabled = false;
      input.focus({ preventScroll: true });
    }
  });
});

/* ---------- Voice input (browser Web Speech API) ----------
   Speech is turned into text by the browser; this script only puts the
   text in the message box. The user still presses Send. Browsers without
   the API (e.g. Firefox) never see the mic button. */
(function setUpVoiceInput() {
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const micButton = document.querySelector("[data-voice-button]");
  const langSelect = document.querySelector("[data-voice-lang]");
  const input = document.getElementById("assistant-question");
  const status = document.querySelector("[data-assistant-status]");
  if (!SpeechRecognition || !micButton || !langSelect || !input) return;

  // Speech gives "demo parcel 001" and "1234 5678 9012"; tracking IDs need
  // "DEMO-PARCEL-001" and "123456789012". Only the spoken text is changed.
  function normalizeSpokenText(text) {
    return text
      .replace(/\bdemo[\s-]*parcels?[\s-]*(\d(?:[\s-]?\d){0,2})(?!\d)/gi,
        (match, digits) => `DEMO-PARCEL-${digits.replace(/\D/g, "").padStart(3, "0")}`)
      // Digit groups split by spaces join up when they make 8+ digits (AWB numbers).
      .replace(/(?<![\w-])\d+(?: \d+)+(?![\w-])/g,
        (match) => (match.replace(/ /g, "").length >= 8 ? match.replace(/ /g, "") : match));
  }

  micButton.hidden = false;
  langSelect.hidden = false;
  let recognition = null;

  function setListening(listening) {
    micButton.classList.toggle("is-listening", listening);
    micButton.setAttribute("aria-pressed", String(listening));
    const label = listening ? "Stop voice input" : "Start voice input";
    micButton.setAttribute("aria-label", label);
    micButton.title = label;
    if (status) status.textContent = listening ? "Listening… speak now, then press Send." : status.textContent;
  }

  micButton.addEventListener("click", () => {
    if (recognition) { recognition.stop(); return; }
    recognition = new SpeechRecognition();
    recognition.lang = langSelect.value;
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;
    const startText = input.value.trim();

    recognition.onresult = (event) => {
      let spoken = "";
      for (let i = 0; i < event.results.length; i += 1) spoken += event.results[i][0].transcript;
      spoken = normalizeSpokenText(spoken.trim());
      input.value = startText ? `${startText} ${spoken}` : spoken;
      input.dispatchEvent(new Event("input")); // resize the box
    };
    recognition.onerror = (event) => {
      if (!status) return;
      status.textContent = event.error === "not-allowed" || event.error === "service-not-allowed"
        ? "Microphone access was blocked. Allow it in your browser to use voice input."
        : event.error === "no-speech" ? "No speech heard. Try again."
        : "Voice input stopped. Please try again or type your message.";
    };
    recognition.onend = () => {
      recognition = null;
      setListening(false);
      if (status && status.textContent.startsWith("Listening")) status.textContent = "";
      input.focus({ preventScroll: true });
    };

    try {
      recognition.start();
      setListening(true);
    } catch {
      recognition = null;
      if (status) status.textContent = "Voice input could not start. Please type your message.";
    }
  });
})();
