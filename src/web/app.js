/**
 * Store Support Agent - streaming chat client.
 *
 * Chat runs over a WebSocket at /ws/chat so reasoning, tool calls, and answer
 * text render as they happen instead of after the whole turn. Login and memory
 * reset stay on plain HTTP. The UI is served by the same FastAPI app that
 * exposes the API, so everything is same-origin and needs no CORS config.
 */

const TOKEN_KEY = "support.token";
const EMAIL_KEY = "support.email";
const THINKING_KEY = "support.showThinking";
const MAX_INPUT_HEIGHT = 168;

/** Matches WS_UNAUTHORIZED in src/api/routers/ws_router.py. */
const WS_UNAUTHORIZED = 4401;
const RECONNECT_BASE_MS = 1000;
const RECONNECT_MAX_MS = 10000;
const STICK_THRESHOLD_PX = 120;

const state = {
  token: null,
  email: null,
  busy: false,
  stick: true,
};

/** The agent turn currently being streamed, or null between turns. */
let active = null;

const socket = {
  ws: null,
  attempts: 0,
  retryTimer: null,
  closing: false,
};

const dom = {
  body: document.body,
  account: document.getElementById("account"),
  thinkingToggle: document.getElementById("thinking-toggle"),
  statusPill: document.getElementById("status-pill"),
  clearChatBtn: document.getElementById("clear-chat-btn"),
  logoutBtn: document.getElementById("logout-btn"),
  loginView: document.getElementById("login-view"),
  loginForm: document.getElementById("login-form"),
  loginBtn: document.getElementById("login-btn"),
  loginError: document.getElementById("login-error"),
  email: document.getElementById("email"),
  chatView: document.getElementById("chat-view"),
  messages: document.getElementById("messages"),
  emptyState: document.getElementById("empty-state"),
  composer: document.getElementById("composer"),
  prompt: document.getElementById("prompt"),
  sendBtn: document.getElementById("send-btn"),
};

/* ------------------------------------------------------------------ utils */

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function escapeHtml(value) {
  return String(value).replace(
    /[&<>"']/g,
    (char) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char],
  );
}

function renderInline(text) {
  return text
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])\*([^*\n]+)\*/g, "$1<em>$2</em>")
    .replace(
      /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>',
    );
}

/**
 * Minimal Markdown subset (bold, italics, code, lists, headings, links).
 * Input is HTML-escaped up front, so model and tool output can never inject markup.
 */
function renderMarkdown(source) {
  const fragments = [];
  const stash = (html) => {
    fragments.push(html);
    return `\u0000F${fragments.length - 1}\u0000`;
  };

  let text = escapeHtml(source ?? "")
    .replace(/\r\n/g, "\n")
    .trim();

  text = text.replace(/```[a-zA-Z0-9_+-]*\n?([\s\S]*?)```/g, (_, code) =>
    stash(`<pre class="code-block"><code>${code.replace(/\n$/, "")}</code></pre>`),
  );
  text = text.replace(/`([^`\n]+)`/g, (_, code) => stash(`<code>${code}</code>`));

  const html = [];
  let paragraph = [];
  let list = null;

  const flushParagraph = () => {
    if (paragraph.length) {
      html.push(`<p>${paragraph.join("<br>")}</p>`);
      paragraph = [];
    }
  };
  const flushList = () => {
    if (list) {
      const items = list.items.map((item) => `<li>${item}</li>`).join("");
      html.push(`<${list.tag}>${items}</${list.tag}>`);
      list = null;
    }
  };

  for (const line of text.split("\n")) {
    const trimmed = line.trim();

    if (!trimmed) {
      flushParagraph();
      flushList();
      continue;
    }

    const heading = trimmed.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      flushParagraph();
      flushList();
      const level = Math.min(heading[1].length + 2, 6);
      html.push(`<h${level}>${renderInline(heading[2])}</h${level}>`);
      continue;
    }

    const bullet = trimmed.match(/^[-*\u2022]\s+(.*)$/);
    const numbered = trimmed.match(/^\d+[.)]\s+(.*)$/);
    if (bullet || numbered) {
      flushParagraph();
      const tag = bullet ? "ul" : "ol";
      if (!list || list.tag !== tag) {
        flushList();
        list = { tag, items: [] };
      }
      list.items.push(renderInline((bullet || numbered)[1]));
      continue;
    }

    flushList();
    paragraph.push(renderInline(trimmed));
  }

  flushParagraph();
  flushList();

  return html
    .join("")
    .replace(/\u0000F(\d+)\u0000/g, (_, index) => fragments[Number(index)]);
}

function prettyJson(value) {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

/** Tool output is opaque text; pretty-print it when it happens to be JSON. */
function prettyOutput(text) {
  const value = (text ?? "").trim();
  if (!value) return "(empty)";
  if (!/^[[{]/.test(value)) return value;
  try {
    return JSON.stringify(JSON.parse(value), null, 2);
  } catch {
    return value;
  }
}

/* -------------------------------------------------------------------- api */

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

function messageFromPayload(payload, response) {
  const detail = payload?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => item?.msg ?? "Invalid input").join(", ");
  }
  return `Request failed (HTTP ${response.status}).`;
}

async function request(path, { method = "GET", body, token } = {}) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: {
        ...(body ? { "Content-Type": "application/json" } : {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError("Cannot reach the API. Is the server running?", 0);
  }

  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    throw new ApiError(messageFromPayload(payload, response), response.status);
  }
  return payload;
}

const api = {
  login: (email) => request("/auth/login", { method: "POST", body: { email } }),
  clearConversation: () =>
    request("/conversation", { method: "DELETE", token: state.token }),
};

/* ------------------------------------------------------------- rendering */

function autoScroll() {
  if (state.stick) dom.messages.scrollTop = dom.messages.scrollHeight;
}

const emptyStateTemplate = dom.emptyState.cloneNode(true);

function resetConversation() {
  dom.emptyState = emptyStateTemplate.cloneNode(true);
  dom.messages.replaceChildren(dom.emptyState);
}

function addTurn(role) {
  dom.emptyState?.remove();
  dom.emptyState = null;
  const turn = el("div", `turn turn-${role}`);
  dom.messages.append(turn);
  return turn;
}

function appendUserMessage(text) {
  const bubble = el("div", "bubble bubble-user", text);
  addTurn("user").append(bubble);
  state.stick = true;
  autoScroll();
}

function appendErrorMessage(text) {
  const bubble = el("div", "bubble bubble-error", text);
  addTurn("agent").append(bubble);
  autoScroll();
}

/** Animated dots, optionally captioned with what the agent is doing. */
function showWorking(bubble, label) {
  bubble.replaceChildren();
  bubble.classList.remove("streaming");
  const dots = el("div", "dots");
  dots.append(el("span"), el("span"), el("span"));
  bubble.append(dots);
  if (label) bubble.append(el("span", "working-label", label));
}

function createThinkingPanel() {
  const root = el("div", "thinking");
  root.dataset.open = "true";

  const head = el("button", "thinking-head");
  head.type = "button";
  head.append(el("span", "chevron", "\u25B6"));
  head.append(el("span", "thinking-title", "Thinking process"));

  const meta = el("span", "thinking-meta", "working\u2026");
  head.append(meta);
  head.addEventListener("click", () => {
    root.dataset.open = root.dataset.open === "true" ? "false" : "true";
  });

  const body = el("div", "thinking-body");
  root.append(head, body);
  return { root, body, meta, count: 0 };
}

function buildReasoningStep(index, text) {
  const node = el("div", "step");
  const head = el("div", "step-head");
  head.append(el("span", "step-index", String(index)));
  head.append(el("span", "step-kind", "Reasoning"));
  node.append(head, el("div", "step-text", text));
  return node;
}

function buildToolStep(index, { name, input, output, durationMs, running }) {
  const node = el("div", "step");
  const head = el("div", "step-head");
  head.append(el("span", "step-index", String(index)));
  head.append(el("span", "step-kind tool", "Tool call"));
  head.append(el("span", "tool-name", name));
  head.append(
    running
      ? el("span", "step-duration running", "running\u2026")
      : el("span", "step-duration", `${durationMs} ms`),
  );
  node.append(head);

  const inputBlock = el("div", "io");
  inputBlock.append(el("div", "io-label", "Input"));
  inputBlock.append(el("pre", "io-value", prettyJson(input ?? {})));
  node.append(inputBlock);

  if (!running) {
    const outputBlock = el("div", "io");
    outputBlock.append(el("div", "io-label", "Output"));
    outputBlock.append(el("pre", "io-value", prettyOutput(output)));
    node.append(outputBlock);
  }

  return node;
}

function addStep(panel, node) {
  panel.count += 1;
  panel.body.append(node);
  autoScroll();
  return panel.count;
}

function beginAgentTurn() {
  const turn = addTurn("agent");
  const panel = createThinkingPanel();
  const bubble = el("div", "bubble bubble-agent");
  showWorking(bubble);
  turn.append(panel.root, bubble);
  autoScroll();

  return {
    turn,
    panel,
    bubble,
    streamed: "",
    toolCount: 0,
    availableTools: [],
    pendingTools: [],
  };
}

function finishAgentTurn(data) {
  if (!active) return;

  active.bubble.classList.remove("streaming");
  active.bubble.innerHTML = renderMarkdown(
    data.answer || "The agent returned an empty answer.",
  );

  if (!active.panel.count) {
    active.panel.body.append(
      el(
        "div",
        "thinking-empty",
        "The agent answered directly from the model, without calling any tools.",
      ),
    );
  }

  const tools = data.available_tools?.length ? data.available_tools : active.availableTools;
  if (tools.length) {
    const chips = el("div", "tool-chips");
    chips.append(el("div", "tool-chips-label", "Tools available to the agent"));
    tools.forEach((name) => chips.append(el("span", "chip", name)));
    active.panel.body.append(chips);
  }

  active.panel.meta.textContent = [
    `${active.toolCount} tool ${active.toolCount === 1 ? "call" : "calls"}`,
    data.model,
    typeof data.elapsed_ms === "number" ? `${data.elapsed_ms} ms` : null,
  ]
    .filter(Boolean)
    .join("  \u00B7  ");

  active = null;
  setBusy(false);
  autoScroll();
}

/** Turn the in-flight agent turn into an error bubble. */
function failAgentTurn(message) {
  if (!active) {
    if (state.busy) setBusy(false);
    return;
  }
  active.turn.replaceChildren(el("div", "bubble bubble-error", message));
  active = null;
  setBusy(false);
  autoScroll();
}

/* ----------------------------------------------------------- ws handling */

function handleEvent(event) {
  if (event.kind === "ready") {
    socket.attempts = 0;
    setStatus("online");
    dom.statusPill.title = `Model: ${event.model}`;
    syncSendButton();
    return;
  }

  if (event.kind === "error") {
    failAgentTurn(event.message ?? "The agent failed.");
    return;
  }

  if (!active) return;

  switch (event.kind) {
    case "tools_resolved":
      active.availableTools = event.tools ?? [];
      break;

    case "answer_delta":
      active.streamed += event.text;
      active.bubble.classList.add("streaming");
      active.bubble.textContent = active.streamed;
      autoScroll();
      break;

    case "reasoning":
      addStep(active.panel, buildReasoningStep(active.panel.count + 1, event.text));
      break;

    case "turn_completed":
      // Text streamed during a tool turn was thinking-out-loud, not the answer.
      if (event.used_tools) {
        active.streamed = "";
        showWorking(active.bubble, "Looking things up\u2026");
        autoScroll();
      }
      break;

    case "tool_started": {
      const index = active.panel.count + 1;
      const node = buildToolStep(index, {
        name: event.name,
        input: event.input,
        running: true,
      });
      addStep(active.panel, node);
      active.pendingTools.push({ name: event.name, index, node });
      showWorking(active.bubble, `Running ${event.name}\u2026`);
      break;
    }

    case "tool_call": {
      active.toolCount += 1;
      const pendingIndex = active.pendingTools.findIndex((t) => t.name === event.name);
      const completed = buildToolStep(
        pendingIndex >= 0 ? active.pendingTools[pendingIndex].index : active.panel.count,
        {
          name: event.name,
          input: event.input,
          output: event.output,
          durationMs: event.duration_ms,
          running: false,
        },
      );
      if (pendingIndex >= 0) {
        active.pendingTools[pendingIndex].node.replaceWith(completed);
        active.pendingTools.splice(pendingIndex, 1);
      } else {
        addStep(active.panel, completed);
      }
      autoScroll();
      break;
    }

    case "completed":
      finishAgentTurn(event);
      break;
  }
}

function socketUrl() {
  const scheme = location.protocol === "https:" ? "wss:" : "ws:";
  return `${scheme}//${location.host}/ws/chat`;
}

function isConnected() {
  return socket.ws?.readyState === WebSocket.OPEN;
}

function scheduleReconnect() {
  const delay = Math.min(
    RECONNECT_BASE_MS * 2 ** socket.attempts,
    RECONNECT_MAX_MS,
  );
  socket.attempts += 1;
  clearTimeout(socket.retryTimer);
  socket.retryTimer = setTimeout(connectSocket, delay);
}

function connectSocket() {
  if (!state.token || isConnected()) return;

  clearTimeout(socket.retryTimer);
  socket.closing = false;
  setStatus(socket.attempts ? "connecting" : "checking");

  const ws = new WebSocket(socketUrl());
  socket.ws = ws;

  ws.addEventListener("open", () => {
    ws.send(JSON.stringify({ token: state.token }));
  });

  ws.addEventListener("message", (message) => {
    let payload;
    try {
      payload = JSON.parse(message.data);
    } catch {
      return;
    }
    handleEvent(payload);
  });

  ws.addEventListener("close", (closeEvent) => {
    socket.ws = null;
    syncSendButton();

    if (socket.closing) return;

    if (closeEvent.code === WS_UNAUTHORIZED) {
      showLoggedOut("Your session expired. Please sign in again.");
      return;
    }

    failAgentTurn("Lost connection to the agent. Reconnecting\u2026");
    setStatus("connecting");
    scheduleReconnect();
  });
}

function disconnectSocket() {
  socket.closing = true;
  clearTimeout(socket.retryTimer);
  socket.attempts = 0;
  socket.ws?.close();
  socket.ws = null;
}

/* ----------------------------------------------------------------- state */

function setBusy(busy) {
  state.busy = busy;
  dom.prompt.disabled = busy;
  syncSendButton();
  if (!busy && !dom.chatView.hidden) dom.prompt.focus();
}

function syncSendButton() {
  dom.sendBtn.disabled = state.busy || !dom.prompt.value.trim() || !isConnected();
}

function showLoggedIn(email) {
  state.email = email;
  dom.account.textContent = email;
  dom.account.hidden = false;
  dom.clearChatBtn.hidden = false;
  dom.logoutBtn.hidden = false;
  dom.loginView.hidden = true;
  dom.chatView.hidden = false;
  dom.prompt.focus();
  connectSocket();
}

function showLoggedOut(message) {
  disconnectSocket();
  state.token = null;
  state.email = null;
  active = null;
  setBusy(false);
  sessionStorage.removeItem(TOKEN_KEY);
  sessionStorage.removeItem(EMAIL_KEY);
  dom.account.hidden = true;
  dom.clearChatBtn.hidden = true;
  dom.logoutBtn.hidden = true;
  dom.chatView.hidden = true;
  dom.loginView.hidden = false;
  resetConversation();
  setStatus("offline");
  setLoginError(message ?? "");
  dom.email.focus();
}

async function clearServerConversation() {
  if (!state.token) return;
  try {
    await api.clearConversation();
  } catch {
    // Best-effort: the UI still clears locally even if the API is unreachable.
  }
}

function setLoginError(message) {
  dom.loginError.textContent = message;
  dom.loginError.hidden = !message;
}

function setThinkingVisible(visible) {
  dom.body.classList.toggle("thinking-visible", visible);
  dom.thinkingToggle.setAttribute("aria-pressed", String(visible));
  dom.thinkingToggle.textContent = visible ? "Hide thinking" : "Show thinking";
  localStorage.setItem(THINKING_KEY, visible ? "1" : "0");
}

function setStatus(status) {
  const labels = {
    online: "Connected",
    offline: "Offline",
    checking: "Connecting",
    connecting: "Reconnecting",
  };
  dom.statusPill.dataset.state = status;
  dom.statusPill.textContent = labels[status];
}

/* ----------------------------------------------------------------- flows */

async function handleLogin(event) {
  event.preventDefault();
  const email = dom.email.value.trim();
  if (!email) {
    setLoginError("Enter your account email.");
    return;
  }

  setLoginError("");
  dom.loginBtn.disabled = true;
  dom.loginBtn.textContent = "Signing in...";

  try {
    const data = await api.login(email);
    state.token = data.access_token;
    sessionStorage.setItem(TOKEN_KEY, data.access_token);
    sessionStorage.setItem(EMAIL_KEY, data.email);
    showLoggedIn(data.email);
  } catch (error) {
    setLoginError(error.message);
  } finally {
    dom.loginBtn.disabled = false;
    dom.loginBtn.textContent = "Continue";
  }
}

function askQuestion(question) {
  if (state.busy) return;
  const text = question.trim();
  if (!text) return;

  if (!isConnected()) {
    appendErrorMessage("Not connected to the agent yet. Reconnecting\u2026");
    connectSocket();
    return;
  }

  appendUserMessage(text);
  dom.prompt.value = "";
  resizeInput();
  setBusy(true);
  active = beginAgentTurn();
  socket.ws.send(JSON.stringify({ question: text }));
}

/* ------------------------------------------------------------------ input */

function resizeInput() {
  dom.prompt.style.height = "auto";
  dom.prompt.style.height = `${Math.min(dom.prompt.scrollHeight, MAX_INPUT_HEIGHT)}px`;
}

/* ------------------------------------------------------------------- init */

dom.loginForm.addEventListener("submit", handleLogin);

dom.clearChatBtn.addEventListener("click", async () => {
  if (state.busy) return;
  await clearServerConversation();
  resetConversation();
  dom.prompt.focus();
});

dom.logoutBtn.addEventListener("click", async () => {
  await clearServerConversation();
  showLoggedOut();
});

dom.thinkingToggle.addEventListener("click", () => {
  setThinkingVisible(!dom.body.classList.contains("thinking-visible"));
});

dom.composer.addEventListener("submit", (event) => {
  event.preventDefault();
  askQuestion(dom.prompt.value);
});

dom.prompt.addEventListener("input", () => {
  resizeInput();
  syncSendButton();
});

dom.prompt.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    askQuestion(dom.prompt.value);
  }
});

dom.messages.addEventListener("click", (event) => {
  const suggestion = event.target.closest(".suggestion");
  if (suggestion) askQuestion(suggestion.textContent);
});

// Only pin to the bottom while the reader is already there, so scrolling back
// through a long answer isn't yanked forward by incoming deltas.
dom.messages.addEventListener("scroll", () => {
  const { scrollTop, scrollHeight, clientHeight } = dom.messages;
  state.stick = scrollHeight - scrollTop - clientHeight < STICK_THRESHOLD_PX;
});

// A backgrounded tab may have had its socket dropped; reconnect on return.
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && state.token && !isConnected()) {
    socket.attempts = 0;
    connectSocket();
  }
});

setThinkingVisible(localStorage.getItem(THINKING_KEY) === "1");

const savedToken = sessionStorage.getItem(TOKEN_KEY);
if (savedToken) {
  state.token = savedToken;
  showLoggedIn(sessionStorage.getItem(EMAIL_KEY) ?? "");
} else {
  showLoggedOut();
}
