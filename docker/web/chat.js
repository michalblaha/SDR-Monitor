"use strict";

function formError(id, message = "") {
  $(id).textContent = message;
  $(id).hidden = !message;
}
function mhz(value) {
  return Number(value).toLocaleString("cs-CZ", { maximumFractionDigits: 6, useGrouping: false });
}
function localMinute(timestamp) {
  const date = new Date(timestamp * 1000);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}
function choosePeriod() {
  const custom = $("period").value === "custom";
  $("custom-period").hidden = !custom;
  for (const id of ["from-time", "to-time"]) {
    const field = $(id);
    field.disabled = !custom;
    if (custom && !field.value) field.value = localMinute(statusData.now - (id === "from-time" ? 3600 : 0));
  }
  $("period-note").textContent =
    "Maximálně 24 hodin · časy podle prohlížeče (" + Intl.DateTimeFormat().resolvedOptions().timeZone + ")";
  formError("request-error");
}
$("period").onchange = choosePeriod;
function frequencyShortcut() {
  const available = $("scope").value === "" || $("scope").value === band;
  const frequency = chosen ?? live?.mhz;
  const shortcut = $("ask-frequency");
  shortcut.hidden = !available || frequency == null;
  if (shortcut.hidden) return;
  const value = mhz(Number(frequency.toFixed(6))) + " MHz";
  shortcut.textContent = "+ " + (chosen != null ? "Vybraná frekvence" : "Maximum v grafu") + " · " + value;
  shortcut.onclick = () => {
    const field = $("question");
    if (field.value.trim()) {
      const insert = " " + value + " ";
      if (field.value.length + insert.length <= field.maxLength) {
        field.setRangeText(insert, field.selectionStart, field.selectionEnd, "end");
      }
    } else {
      field.value = "Jak se změnila aktivita na " + value + " proti předchozímu období?";
    }
    field.focus();
  };
}
for (const b of document.querySelectorAll(".analyze")) {
  b.onclick = () => {
    if (!statusData) return toast("Čekám na připojení ke scanneru.");
    if (!$("question").value) $("scope").value = chosen != null && tab === "monitor" ? band : "";
    choosePeriod();
    frequencyShortcut();
    $("manual").showModal();
  };
}
$("scope").onchange = frequencyShortcut;
$("request").onsubmit = async (e) => {
  e.preventDefault();
  if ($("request-submit").disabled || !statusData) return;
  const fields = new FormData(e.target);
  let end = statusData.now;
  let start = end - Number(fields.get("seconds"));
  if (fields.get("seconds") === "custom") {
    start = new Date($("from-time").value).getTime() / 1000;
    end = new Date($("to-time").value).getTime() / 1000;
    if (!(start < end && end <= statusData.now && end - start <= 86400)) {
      return formError("request-error", "Vyberte období v minulosti o délce nejvýše 24 hodin.");
    }
    if (localMinute(start) !== $("from-time").value || localMinute(end) !== $("to-time").value) {
      return formError("request-error", "Zadaný čas neexistuje kvůli přechodu na letní čas.");
    }
  }
  const question = fields.get("question").trim();
  $("request-submit").disabled = true;
  $("request-submit").textContent = "Načítám měření…";
  formError("request-error");
  try {
    const job = await api("analyze", {
      band: fields.get("band") || null,
      start,
      end,
      question,
    });
    $("question").value = "";
    if ($("manual").open) {
      $("manual").close();
      if (question) openChat(job.id);
      else {
        toast("Scanner přijal požadavek na analýzu.");
        if (onlyThreads) $("only-threads").click();
        location.hash = "analyses";
      }
    }
    refresh();
  } catch (err) {
    if ($("manual").open) formError("request-error", err.message);
    else toast(err.message);
  } finally {
    $("request-submit").disabled = false;
    $("request-submit").textContent = "Zadat analýzu";
  }
};

let activeChat;
const drafts = new Map();

function openChat(id) {
  if ($("detail").open) $("detail").close();
  history.pushState({ from: tab }, "", "#chat/" + id);
  route();
}
function showChat(id) {
  if (activeChat?.id === id && $("chat").open) return;
  if (activeChat) clearTimeout(activeChat.timer);
  activeChat = { id, replies: new Map(), busy: false, generation: 0 };
  $("chat-kind").textContent = "ANALÝZA AI";
  $("chat-scope").textContent = "";
  $("chat-original").replaceChildren(empty("Načítám analýzu…"));
  $("chat-replies").replaceChildren();
  $("older-replies").hidden = $("starters").hidden = true;
  $("followup").value = drafts.get(id) || "";
  formError("chat-error");
  updateComposer();
  if (!$("chat").open) $("chat").showModal();
  loadChat(activeChat);
}
$("chat").onclose = () => {
  if (activeChat) {
    clearTimeout(activeChat.timer);
    if ($("followup").value) drafts.set(activeChat.id, $("followup").value);
    else drafts.delete(activeChat.id);
    activeChat = null;
  }
  if (location.hash.startsWith("#chat/")) {
    if (history.state?.from) history.back();
    else location.replace("#analyses");
  }
};

function measurementDetails(frequencies) {
  const view = document.createElement("details");
  view.className = "measured";
  view.append(text("summary", "Naměřené hodnoty"));
  for (const f of frequencies) {
    const label = mhz(f.from_mhz) + (f.from_mhz === f.to_mhz ? "" : "–" + mhz(f.to_mhz)) + " MHz";
    view.append(
      text("strong", label + (f.resolution_hz ? " · krok " + fmt(f.resolution_hz / 1000, 2) + " kHz" : "")),
    );
    if (!f.current && !f.previous) {
      view.append(text("p", "Pro tuto frekvenci a období nejsou dostupná měření ve vybraných pásmech."));
      continue;
    }
    const table = document.createElement("table");
    table.setAttribute("aria-label", "Porovnání měření na " + label);
    const header = table.createTHead().insertRow();
    header.append(text("th", "Měření"), text("th", "Zvolené období"), text("th", "Předchozí období"));
    const body = table.createTBody();
    for (const [title, value] of [
      ["Maximum", (d) => db(d.peak_db)],
      ["Frekvence maxima", (d) => mhz(d.peak_mhz) + " MHz"],
      ["Okno s maximem od", (d) => clock(Date.parse(d.peak_window_local) / 1000, true)],
      ["Obsazenost", (d) => fmt(d.occupied * 100, 4) + " %"],
      ["Medián", (d) => db(d.median_db)],
      ["Průchody", (d) => fmt(d.sweeps, 0)],
      ["Platná okna", (d) => d.valid_windows + " / " + d.archived_windows],
    ]) {
      const row = body.insertRow();
      const label = text("th", title);
      label.scope = "row";
      row.append(label);
      for (const data of [f.current, f.previous]) row.append(text("td", data ? value(data) : "—"));
    }
    view.append(table);
  }
  return view;
}
function chatTurn(item, original) {
  const container = text("div", "", "turn");
  if (item.question) {
    const prompt = text("div", "", "user-message");
    prompt.append(text("time", "Dotaz · " + clock(item.created, true)), text("p", item.question));
    container.append(prompt);
  }
  const reply = text("div", "", "answer-message");
  const title =
    original && !item.question ? "Původní analýza" : item.backend === "fixture" ? "Simulace" : "Codex";
  if (item.result) {
    reply.append(
      row(text("strong", title), text("time", clock(item.finished, true))),
      text("p", item.result.summary, "text"),
    );
  } else {
    let state = item.state === "running" ? "AI zpracovává otázku…" : "Čekám ve frontě na AI…";
    if (item.state === "queued" && item.error) state = item.error + " · další pokus v " + clock(item.due);
    else if (statusData && !statusData.ai.authenticated)
      state = "AI není připojená. Dotaz je uložený ve frontě.";
    const status = text("p", state, "waiting");
    status.setAttribute("role", "status");
    reply.append(status);
  }
  if (item.frequency_data.length) reply.append(measurementDetails(item.frequency_data));
  if (item.result) reply.append(resultDetails(item));
  for (const detail of reply.querySelectorAll("details")) {
    detail.dataset.key = item.id + (detail.classList.contains("measured") ? "-values" : "-evidence");
  }
  container.append(reply);
  return container;
}
function renderChat(chat, data, older) {
  const log = $("chat-log");
  const height = log.scrollHeight;
  const atEnd = height - log.scrollTop - log.clientHeight < 70;
  const initial = !chat.last;
  const old = chat.last;
  if (initial) {
    $("chat-kind").textContent = kinds[data.kind].toUpperCase();
    const n = data.bands.length;
    const scope = n === 1 ? names[data.bands[0]] : n + (n > 1 && n <= 4 ? " pásma" : " pásem");
    $("chat-scope").textContent = scope + " · " + period(data.start, data.end);
  }
  if (initial || older) $("older-replies").hidden = !data.has_older;
  if (!older) chat.last = data.replies.at(-1) || data.original;
  const changed =
    initial ||
    older ||
    old.id !== chat.last.id ||
    old.state !== chat.last.state ||
    old.attempt !== chat.last.attempt ||
    chat.ai !== statusData?.ai.status;
  if (!changed) return;
  chat.ai = statusData?.ai.status;
  const expanded = new Set([...log.querySelectorAll("details[open]")].map((el) => el.dataset.key));
  if (!older) $("chat-original").replaceChildren(chatTurn(data.original, true));
  for (const r of data.replies) chat.replies.set(r.seq, r);
  const replies = [...chat.replies.values()].sort((a, b) => a.seq - b.seq);
  $("chat-replies").replaceChildren(...replies.map((r) => chatTurn(r, false)));
  log.querySelectorAll("details").forEach((el) => (el.open = expanded.has(el.dataset.key)));
  $("starters").hidden = replies.length > 0 || !chat.last.result;
  updateComposer();
  if (older) log.scrollTop += log.scrollHeight - height;
  else if (initial || atEnd || old.id !== chat.last.id) {
    const last = $("chat-replies").lastElementChild || $("chat-original").firstElementChild;
    log.scrollTop = Math.min(log.scrollHeight - log.clientHeight, last.offsetTop - 8);
  }
}
async function loadChat(chat, older = false) {
  if (activeChat !== chat || chat.busy) return;
  clearTimeout(chat.timer);
  const generation = ++chat.generation;
  $("older-replies").disabled = true;
  try {
    const params = new URLSearchParams({ id: chat.id });
    if (older) params.set("before", Math.min(...chat.replies.keys()));
    const data = await api("chat?" + params);
    if (activeChat !== chat || generation !== chat.generation) return;
    if (chat.offline) formError("chat-error");
    chat.offline = false;
    renderChat(chat, data, older);
  } catch (err) {
    if (activeChat !== chat || generation !== chat.generation) return;
    chat.offline = true;
    formError("chat-error", err.message);
  } finally {
    if (activeChat === chat && generation === chat.generation) {
      $("older-replies").disabled = false;
      chat.timer = setTimeout(() => loadChat(chat), chat.last?.result ? 6000 : 1600);
    }
  }
}
$("older-replies").onclick = () => loadChat(activeChat, true);
function updateComposer() {
  const field = $("followup");
  field.readOnly = !!activeChat?.busy;
  $("chat-send").disabled = !activeChat?.last?.result || activeChat.busy || !field.value.trim();
  $("question-length").textContent = field.value.length + " / " + field.maxLength;
}
for (const b of $("starters").children)
  b.onclick = () => {
    $("followup").value = b.textContent;
    $("followup").focus();
    updateComposer();
  };
$("followup").oninput = () => {
  formError("chat-error");
  updateComposer();
};
$("followup").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!$("chat-send").disabled) $("chat-form").requestSubmit();
  }
};
$("chat-form").onsubmit = async (e) => {
  e.preventDefault();
  const chat = activeChat;
  if (!chat || $("chat-send").disabled) return;
  chat.busy = true;
  chat.generation++;
  clearTimeout(chat.timer);
  updateComposer();
  formError("chat-error");
  try {
    await api("chat", { id: chat.id, previous_id: chat.last.id, question: $("followup").value.trim() });
    drafts.delete(chat.id);
    if (activeChat === chat) $("followup").value = "";
    refresh();
  } catch (err) {
    if (activeChat === chat) formError("chat-error", err.message);
  } finally {
    chat.busy = false;
    if (activeChat === chat) {
      await loadChat(chat);
      if (activeChat === chat) {
        updateComposer();
        $("followup").focus({ preventScroll: true });
      }
    }
  }
};
