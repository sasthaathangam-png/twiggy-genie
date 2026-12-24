/* Twiggy Genie web client — SSE streaming chat, tool trace, live cart, and order tracking. */

const state = {
  token: localStorage.getItem("twiggy_token") || "",
  user: null,
  cart: null,
  pendingConfirmation: null,
  orderStreams: {},
  ttsEnabled: false,
  sending: false,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (state.token) {
    headers.Authorization = `Bearer ${state.token}`;
  }
  const res = await fetch(path, { ...opts, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.message || data.detail || `Request failed (${res.status})`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

function getCheckedValues(containerId) {
  return Array.from($(containerId).querySelectorAll("input[type='checkbox']:checked")).map((c) => c.value);
}

function setCheckedValues(containerId, values) {
  const set = new Set((values || []).map((v) => v.toLowerCase()));
  Array.from($(containerId).querySelectorAll("input[type='checkbox']")).forEach((c) => {
    c.checked = set.has(c.value.toLowerCase());
  });
}

function setTimeGreeting() {
  const h = new Date().getHours();
  let label = "Dinner time? Let Genie handle it.";
  if (h >= 5 && h < 11) label = "Good morning — craving breakfast?";
  else if (h >= 11 && h < 16) label = "Lunch time — fast, safe picks ready.";
  else if (h >= 16 && h < 19) label = "Evening chai or snack time?";
  $("greeting-sub").textContent = label;
}

function renderProfilePills() {
  const u = state.user;
  if (!u) return;
  const pills = [];
  pills.push(`<span class="pill green">${escapeHtml(u.diet.toUpperCase())}</span>`);
  (u.allergens || []).forEach((a) => {
    pills.push(`<span class="pill red">No ${escapeHtml(a)}</span>`);
  });
  pills.push(`<span class="pill">${escapeHtml(u.city)}</span>`);
  pills.push(`<span class="pill">₹${escapeHtml(u.default_budget)}</span>`);
  $("profile-pills").innerHTML = pills.join("");
}

function showAuthModal(show) {
  $("auth-modal").classList.toggle("hidden", !show);
}

async function bootSession() {
  setTimeGreeting();
  if (!state.token) {
    showAuthModal(true);
    return;
  }
  try {
    const me = await api("/api/auth/me");
    state.user = me.user;
    showAuthModal(false);
    renderProfilePills();
    await Promise.all([loadHistory(), loadCart(), loadOrders()]);
  } catch {
    state.token = "";
    localStorage.removeItem("twiggy_token");
    showAuthModal(true);
  }
}

/* ---------------- Auth & Profile ---------------- */

document.querySelectorAll("[data-auth-tab]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const tab = btn.dataset.authTab;
    document.querySelectorAll("[data-auth-tab]").forEach((b) => b.classList.toggle("active", b === btn));
    $("login-form").classList.toggle("hidden", tab !== "login");
    $("signup-form").classList.toggle("hidden", tab !== "signup");
  });
});

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("login-error").classList.add("hidden");
  try {
    const res = await api("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({
        email: $("login-email").value.trim(),
        password: $("login-password").value,
      }),
    });
    state.token = res.token;
    state.user = res.user;
    localStorage.setItem("twiggy_token", res.token);
    await bootSession();
  } catch (err) {
    $("login-error").textContent = err.message;
    $("login-error").classList.remove("hidden");
  }
});

$("signup-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("signup-error").classList.add("hidden");
  try {
    const res = await api("/api/auth/signup", {
      method: "POST",
      body: JSON.stringify({
        name: $("su-name").value.trim(),
        city: $("su-city").value,
        email: $("su-email").value.trim(),
        password: $("su-password").value,
        diet: $("su-diet").value,
        default_budget: Number($("su-budget").value) || 500,
        address: $("su-address").value.trim() || null,
        allergens: getCheckedValues("su-allergens"),
      }),
    });
    state.token = res.token;
    state.user = res.user;
    localStorage.setItem("twiggy_token", res.token);
    await bootSession();
  } catch (err) {
    $("signup-error").textContent = err.message;
    $("signup-error").classList.remove("hidden");
  }
});

$("demo-btn").addEventListener("click", async () => {
  try {
    const res = await api("/api/eval/token", {
      method: "POST",
      body: JSON.stringify({
        diet: "veg",
        allergens: ["peanut"],
        city: "Bengaluru",
        budget: 500,
      }),
    });
    state.token = res.token;
    state.user = res.user;
    localStorage.setItem("twiggy_token", res.token);
    await bootSession();
  } catch (err) {
    alert(`Could not create guest session: ${err.message}`);
  }
});

$("open-profile").addEventListener("click", () => {
  if (!state.user) return;
  $("pf-name").value = state.user.name;
  $("pf-city").value = state.user.city;
  $("pf-address").value = state.user.address;
  $("pf-diet").value = state.user.diet;
  $("pf-budget").value = state.user.default_budget;
  setCheckedValues("pf-allergens", state.user.allergens);
  $("pf-token").textContent = state.token;
  $("profile-modal").classList.remove("hidden");
});

$("close-profile").addEventListener("click", () => $("profile-modal").classList.add("hidden"));

$("copy-token").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(state.token);
    $("copy-token").textContent = "Copied!";
    setTimeout(() => ($("copy-token").textContent = "Copy"), 1500);
  } catch {
    prompt("Copy your MCP bearer token:", state.token);
  }
});

$("profile-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await api("/api/profile", {
      method: "PATCH",
      body: JSON.stringify({
        name: $("pf-name").value.trim(),
        city: $("pf-city").value,
        address: $("pf-address").value.trim(),
        diet: $("pf-diet").value,
        default_budget: Number($("pf-budget").value) || 500,
        allergens: getCheckedValues("pf-allergens"),
      }),
    });
    state.user = res.user;
    renderProfilePills();
    $("profile-modal").classList.add("hidden");
    await loadCart();
  } catch (err) {
    alert(err.message);
  }
});

$("logout-btn").addEventListener("click", () => {
  Object.values(state.orderStreams).forEach((es) => es.close());
  state.orderStreams = {};
  state.token = "";
  state.user = null;
  localStorage.removeItem("twiggy_token");
  $("profile-modal").classList.add("hidden");
  showAuthModal(true);
});

/* ---------------- Chat & Streaming Tool Trace ---------------- */

function scrollChatBottom() {
  const el = $("chat-messages");
  el.scrollTop = el.scrollHeight;
}

function appendMessage(role, content, toolCalls = []) {
  $("empty-state")?.classList.add("hidden");
  const wrap = document.createElement("div");
  wrap.className = `msg ${role}`;

  let traceContainer = null;
  if (role === "assistant") {
    traceContainer = document.createElement("div");
    traceContainer.className = "trace-list";
    (toolCalls || []).forEach((tc) => traceContainer.appendChild(makeTraceEl(tc)));
    wrap.appendChild(traceContainer);
  }

  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = content || "";
  wrap.appendChild(bubble);

  $("chat-messages").appendChild(wrap);
  scrollChatBottom();
  return { wrap, bubble, traceContainer };
}

function makeTraceEl(tc) {
  const details = document.createElement("details");
  const cls = tc.pending ? "pending" : tc.ok === false ? "err" : "";
  details.className = `trace-item ${cls}`;
  const label = tc.pending ? `Running ${tc.name}…` : `${tc.name} — ${tc.summary || (tc.ok ? "done" : "blocked")}`;
  details.innerHTML = `
    <summary><span class="trace-dot"></span><span>${escapeHtml(label)}</span></summary>
    <pre class="trace-code">${escapeHtml(JSON.stringify(tc.args || {}, null, 2))}</pre>
  `;
  return details;
}

async function loadHistory() {
  const container = $("chat-messages");
  Array.from(container.querySelectorAll(".msg")).forEach((n) => n.remove());
  const res = await api("/api/chat/history");
  if (!res.messages.length) {
    $("empty-state")?.classList.remove("hidden");
    return;
  }
  $("empty-state")?.classList.add("hidden");
  res.messages.forEach((m) => appendMessage(m.role, m.content, m.tool_calls));
}

$("clear-chat").addEventListener("click", async () => {
  await api("/api/chat/history", { method: "DELETE" });
  await loadHistory();
});

document.querySelectorAll(".starter-chip").forEach((chip) => {
  chip.addEventListener("click", () => {
    $("chat-input").value = chip.dataset.prompt;
    $("chat-form").dispatchEvent(new Event("submit"));
  });
});

function speak(text) {
  if (!state.ttsEnabled || !("speechSynthesis" in window) || !text) return;
  window.speechSynthesis.cancel();
  const utter = new SpeechSynthesisUtterance(text.slice(0, 350));
  utter.lang = "en-IN";
  window.speechSynthesis.speak(utter);
}

$("chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (state.sending) return;
  const text = $("chat-input").value.trim();
  if (!text) return;

  $("chat-input").value = "";
  state.sending = true;
  $("send-btn").disabled = true;

  appendMessage("user", text);
  const { bubble, traceContainer } = appendMessage("assistant", "");
  const pendingTraces = {};
  let fullReply = "";

  try {
    const res = await fetch("/api/chat/stream", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${state.token}`,
      },
      body: JSON.stringify({ message: text, session_id: "default" }),
    });
    if (!res.ok || !res.body) throw new Error(`Chat failed (${res.status})`);

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";

      for (const chunk of parts) {
        const line = chunk.trim();
        if (!line.startsWith("data:")) continue;
        const event = JSON.parse(line.slice(5).trim());

        if (event.type === "tool_start") {
          const el = makeTraceEl({ name: event.name, args: event.args, pending: true });
          traceContainer.appendChild(el);
          pendingTraces[event.name] = pendingTraces[event.name] || [];
          pendingTraces[event.name].push(el);
          scrollChatBottom();
        } else if (event.type === "tool_end") {
          const q = pendingTraces[event.name] || [];
          const oldEl = q.shift();
          const newEl = makeTraceEl({
            name: event.name,
            args: event.args,
            ok: event.ok,
            summary: event.summary,
          });
          if (oldEl) oldEl.replaceWith(newEl);
          else traceContainer.appendChild(newEl);
          scrollChatBottom();
        } else if (event.type === "token") {
          fullReply += event.text;
          bubble.textContent = fullReply;
          scrollChatBottom();
        } else if (event.type === "cart_update") {
          renderCart(event.cart);
        } else if (event.type === "order_update") {
          await loadOrders();
        } else if (event.type === "error") {
          bubble.textContent = event.message || "Error";
        }
      }
    }
    speak(fullReply);
  } catch (err) {
    bubble.textContent = `Could not reach Genie: ${err.message}`;
  } finally {
    state.sending = false;
    $("send-btn").disabled = false;
  }
});

/* ---------------- Voice Ordering Bonus (Web Speech API) ---------------- */

let recognition = null;
const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
if (SpeechRec) {
  recognition = new SpeechRec();
  recognition.lang = "en-IN";
  recognition.interimResults = false;
  recognition.onresult = (e) => {
    const transcript = e.results[0][0].transcript;
    $("chat-input").value = transcript;
    $("mic-btn").classList.remove("recording");
    $("chat-form").dispatchEvent(new Event("submit"));
  };
  recognition.onerror = () => $("mic-btn").classList.remove("recording");
  recognition.onend = () => $("mic-btn").classList.remove("recording");
}

$("mic-btn").addEventListener("click", () => {
  if (!recognition) {
    alert("Speech recognition is not supported in this browser (try Chrome/Edge).");
    return;
  }
  $("mic-btn").classList.add("recording");
  recognition.start();
});

$("tts-toggle").addEventListener("click", () => {
  state.ttsEnabled = !state.ttsEnabled;
  $("tts-toggle").textContent = state.ttsEnabled ? "🔊" : "🔇";
});

/* ---------------- Live Cart ---------------- */

async function loadCart() {
  const cart = await api("/api/cart");
  renderCart(cart);
}

function renderCart(cart) {
  state.cart = cart;
  $("cart-badge").textContent = `${cart.item_count} item${cart.item_count === 1 ? "" : "s"}`;
  $("confirm-box").classList.add("hidden");
  state.pendingConfirmation = null;

  if (!cart.items.length) {
    $("cart-body").innerHTML = `<p class="muted small">Your cart is empty. Ask Genie to find something delicious.</p>`;
    $("cart-footer").classList.add("hidden");
    return;
  }

  $("cart-body").innerHTML = cart.items
    .map(
      (i) => `
      <div class="cart-item">
        <div>
          <strong>${escapeHtml(i.dish_name)}</strong>
          <div class="cart-item-meta">${escapeHtml(i.restaurant_name)} · ₹${i.unit_price} · ${i.eta_minutes} min</div>
        </div>
        <div class="qty-controls">
          <button type="button" class="qty-btn" data-qty-id="${escapeHtml(i.dish_id)}" data-qty="${i.quantity - 1}">−</button>
          <span class="small">${i.quantity}</span>
          <button type="button" class="qty-btn" data-qty-id="${escapeHtml(i.dish_id)}" data-qty="${i.quantity + 1}">+</button>
        </div>
      </div>
    `
    )
    .join("");

  $("cart-body").querySelectorAll("[data-qty-id]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const updated = await api(`/api/cart/items/${btn.dataset.qtyId}`, {
          method: "PATCH",
          body: JSON.stringify({ quantity: Number(btn.dataset.qty) }),
        });
        renderCart(updated);
      } catch (err) {
        alert(err.message);
      }
    });
  });

  $("cart-subtotal").textContent = `₹${cart.total_amount}`;
  $("cart-eta").textContent = `${cart.eta_minutes} min · ${cart.delivery_address}`;
  const warnEl = $("cart-warning");
  if (cart.above_high_value_threshold) {
    warnEl.textContent = `Above ₹${cart.high_value_threshold}: extra confirmation required before placing.`;
    warnEl.classList.remove("hidden");
  } else if (!cart.within_budget) {
    warnEl.textContent = `Above your default budget of ₹${cart.budget}.`;
    warnEl.classList.remove("hidden");
  } else {
    warnEl.classList.add("hidden");
  }
  $("cart-footer").classList.remove("hidden");
}

$("clear-cart-btn").addEventListener("click", async () => {
  const cart = await api("/api/cart", { method: "DELETE" });
  renderCart(cart);
});

$("preview-btn").addEventListener("click", async () => {
  try {
    const preview = await api("/api/orders/preview", { method: "POST" });
    state.pendingConfirmation = preview;
    $("confirm-text").textContent =
      `Ready to order ₹${preview.cart.total_amount} to ${preview.cart.delivery_address} ` +
      `(ETA ~${preview.cart.eta_minutes} min). Confirmation ID issued.`;
    $("hv-checkbox").checked = false;
    $("hv-confirm-row").classList.toggle("hidden", !preview.requires_extra_confirmation);
    $("confirm-box").classList.remove("hidden");
  } catch (err) {
    alert(err.message);
  }
});

$("cancel-confirm-btn").addEventListener("click", () => {
  $("confirm-box").classList.add("hidden");
  state.pendingConfirmation = null;
});

$("place-order-btn").addEventListener("click", async () => {
  if (!state.pendingConfirmation) return;
  const needHv = state.pendingConfirmation.requires_extra_confirmation;
  const hvChecked = $("hv-checkbox").checked;
  if (needHv && !hvChecked) {
    alert("Please check the extra confirmation box for orders above ₹2,000.");
    return;
  }
  try {
    const order = await api("/api/orders", {
      method: "POST",
      body: JSON.stringify({
        confirmation_id: state.pendingConfirmation.confirmation_id,
        high_value_confirmed: hvChecked,
      }),
    });
    state.pendingConfirmation = null;
    await Promise.all([loadCart(), loadOrders()]);
    appendMessage("assistant", `Order ${order.order_id} placed! Tracking it live in the Orders panel.`);
  } catch (err) {
    alert(err.message);
  }
});

/* ---------------- Orders & Live SSE Tracking (G3) ---------------- */

function renderOrders(orders) {
  const container = $("orders-body");
  if (!orders.length) {
    container.innerHTML = `<p class="muted small">No orders yet.</p>`;
    return;
  }
  container.innerHTML = orders
    .map((o) => {
      const stages = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
      const idx = stages.indexOf(o.status);
      const bar =
        o.status === "CANCELLED"
          ? `<div class="small muted">Cancelled: ${escapeHtml(o.cancel_reason || "by user")}</div>`
          : `<div class="stage-bar">${stages
              .map(
                (_s, sIdx) =>
                  `<div class="stage-seg ${sIdx < idx ? "done" : sIdx === idx ? "current" : ""}"></div>`
              )
              .join("")}</div>`;
      const itemsText = o.items.map((i) => `${i.quantity}× ${i.dish_name}`).join(", ");
      const canCancel = ["PLACED", "ACCEPTED", "PREPARING"].includes(o.status);
      return `
        <div class="order-card" id="order-${escapeHtml(o.order_id)}">
          <div class="order-head">
            <span>${escapeHtml(o.order_id)}</span>
            <span class="status-pill ${escapeHtml(o.status)}">${escapeHtml(o.status)}</span>
          </div>
          ${bar}
          <div class="small muted">${escapeHtml(itemsText)} · ₹${o.total_amount}</div>
          ${
            canCancel
              ? `<div class="cart-actions"><button type="button" class="btn btn-xs btn-ghost" data-cancel-order="${escapeHtml(o.order_id)}">Cancel</button></div>`
              : ""
          }
        </div>
      `;
    })
    .join("");

  container.querySelectorAll("[data-cancel-order]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api(`/api/orders/${btn.dataset.cancelOrder}/cancel`, {
          method: "POST",
          body: JSON.stringify({ reason: "Cancelled from Twiggy Genie web app" }),
        });
        await loadOrders();
      } catch (err) {
        alert(err.message);
      }
    });
  });

  // Subscribe to SSE updates for active orders (G3)
  orders.forEach((o) => {
    if (["DELIVERED", "CANCELLED"].includes(o.status)) {
      if (state.orderStreams[o.order_id]) {
        state.orderStreams[o.order_id].close();
        delete state.orderStreams[o.order_id];
      }
      return;
    }
    if (!state.orderStreams[o.order_id] && state.token) {
      const es = new EventSource(`/api/orders/${o.order_id}/stream?token=${encodeURIComponent(state.token)}`);
      es.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data);
          if (data.order_id) {
            loadOrders();
            if (["DELIVERED", "CANCELLED"].includes(data.status)) {
              es.close();
              delete state.orderStreams[o.order_id];
            }
          }
        } catch {
          // ignore malformed SSE chunk
        }
      };
      es.onerror = () => {
        es.close();
        delete state.orderStreams[o.order_id];
      };
      state.orderStreams[o.order_id] = es;
    }
  });
}

async function loadOrders() {
  const res = await api("/api/orders?limit=8");
  renderOrders(res.orders || []);
}

$("refresh-orders").addEventListener("click", loadOrders);

bootSession();
