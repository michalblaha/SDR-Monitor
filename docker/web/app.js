"use strict";
const $ = (id) => document.getElementById(id);
const names = {
  ism433: "433 MHz",
  ism868: "868 MHz",
  vhf: "30–1 000 MHz",
  wifi24: "2,4 GHz",
  wifi5: "5 GHz",
  wide: "1–6 000 MHz",
  history: "25–1 000 MHz",
};
const levels = { normal: "Běžný stav", notice: "K ověření", high: "Významná", critical: "Kritická" };
const kinds = {
  manual: "Ruční analýza",
  question: "Vlastní dotaz",
  hourly: "Hodinová analýza",
  event: "Mimořádná analýza",
  review: "Kontrola přeměření",
};
const statuses = { ready: "Připravena", busy: "Analyzuje", login: "Přihlásit", offline: "Nedostupná" };
let statusData,
  band = "ism868",
  lo,
  hi,
  live = null,
  rows = [],
  historyStep = 1,
  historyAt = 0,
  plotBusy = false;
let cursor = null,
  drag = null,
  chosen = null,
  tab = "monitor",
  notificationKey = "",
  lastJobKey = "",
  toastTimer;
const fmt = (x, n = 1) =>
  Number(x).toLocaleString("cs-CZ", { minimumFractionDigits: n, maximumFractionDigits: n });
const clock = (s, details = false) =>
  s
    ? new Date(s * 1000).toLocaleString("cs-CZ", {
        timeZone: statusData?.timezone || "Europe/Prague",
        ...(details ? { day: "2-digit", month: "2-digit", year: "numeric" } : {}),
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      })
    : "—";
function period(start, end) {
  const date = (s) =>
    new Date(s * 1000).toLocaleDateString("cs-CZ", { timeZone: statusData?.timezone || "Europe/Prague" });
  return clock(start, true) + " – " + clock(end, date(start) !== date(end));
}
const text = (tag, content, cls) => {
  const e = document.createElement(tag);
  e.textContent = content;
  if (cls) e.className = cls;
  return e;
};
const empty = (message) => text("p", message, "empty");
const button = (caption, action, cls) => {
  const b = text("button", caption, cls);
  b.onclick = action;
  return b;
};
const row = (...els) => {
  const el = text("div", "", "row");
  el.append(...els);
  return el;
};
const pill = (severity) => text("span", levels[severity], "pill " + severity);
const db = (x) => fmt(x) + " dB";
const getBand = () => statusData?.bands.find((b) => b.key === band);
const past = {
  events: { limit: 100, key: "id" },
  alerts: { limit: 100, key: "id" },
  jobs: { limit: 40, key: "seq" },
  threads: { limit: 40, key: "seq" },
};
let onlyAlerts = false,
  onlyThreads = false,
  chatHistory = [];
function historyItems(kind, fresh) {
  const p = past[kind];
  if (p.expanded) {
    const keys = new Set(fresh.map((x) => x.id));
    p.items = [...fresh, ...p.items.filter((x) => !keys.has(x.id))];
  } else {
    p.items = fresh.slice();
    p.more = fresh.length === p.limit;
  }
  $("older-" + kind).hidden = !p.more;
  return p.items;
}
for (const kind of Object.keys(past)) {
  const btn = $("older-" + kind);
  btn.onclick = async () => {
    const p = past[kind];
    btn.disabled = true;
    try {
      const before = p.items.at(-1)[p.key];
      const extra = await api("older?kind=" + kind + "&before=" + before);
      p.expanded = true;
      p.more = extra.length === p.limit;
      p.items.push(...extra);
      notificationKey = lastJobKey = "";
      render();
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
    }
  };
}
async function api(url, body) {
  const r = await fetch(
    "/api/" + url,
    body
      ? {
          method: "POST",
          headers: { "X-SDR": "dashboard", "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {},
  );
  const data = await r.json();
  if (!r.ok) throw Error(data.error || "Chyba služby");
  return data;
}
function toast(message) {
  const e = $("toast");
  e.textContent = message;
  e.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (e.hidden = true), 4500);
}
function route() {
  const target = location.hash.slice(1);
  const chatId = target.match(/^chat\/([a-z0-9-]{1,100})$/)?.[1];
  tab = chatId
    ? history.state?.from || "analyses"
    : ["events", "analyses", "signals"].includes(target)
      ? target
      : "monitor";
  if (chatId) showChat(chatId);
  else if ($("chat").open) $("chat").close();
  document.querySelectorAll("main>section").forEach((e) => (e.hidden = e.id !== tab));
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.hash === "#" + tab));
  if (tab === "monitor" && statusData) {
    if (target === "edge433") showEdge433();
    historyAt = 0;
    updatePlot();
    draw();
  }
  if (!chatId) window.scrollTo(0, 0);
  if (tab === "analyses" && onlyThreads) refreshThreads();
}
function changeBand(key) {
  if (!statusData) return;
  band = key;
  $("edge433").hidden = key !== "ism433";
  const b = getBand();
  lo = b.low;
  hi = b.high;
  for (const node of $("bands").children) {
    const selected = node.dataset.key === key;
    node.classList.toggle("selected", selected);
    node.setAttribute("aria-pressed", selected);
  }
  chosen = null;
  cursor = null;
  rangeChanged();
}
function rangeChanged() {
  live = null;
  rows = [];
  historyAt = 0;
  const n = hi - lo < 5 ? 3 : lo % 1 || hi % 1 ? 2 : 0;
  $("extent").textContent = fmt(lo, n) + "–" + fmt(hi, n) + " MHz";
  $("reset").disabled = $("minus").disabled = lo === getBand().low && hi === getBand().high;
  $("plus").disabled = hi - lo <= minWidth();
  refreshReadings();
  draw();
  updatePlot();
}
function minWidth() {
  const step = statusData.summary[band]?.resolution_hz || 0;
  return Math.max(0.02, (step * 4) / 1e6);
}
function zoom(width, center) {
  if (!statusData) return;
  const b = getBand();
  width = Math.min(b.high - b.low, Math.max(minWidth(), width));
  lo = Math.max(b.low, Math.min(b.high - width, center - width / 2));
  hi = Math.min(b.high, lo + width);
  chosen = null;
  cursor = null;
  rangeChanged();
}
function makeBands() {
  $("scope").append(new Option("Všechna pásma", ""));
  for (const b of statusData.bands) {
    const btn = button(names[b.key], () => changeBand(b.key));
    btn.dataset.key = b.key;
    $("bands").append(btn);
    $("scope").append(new Option(names[b.key], b.key));
  }
  changeBand(getBand() ? band : statusData.bands[0].key);
  if (location.hash === "#edge433") showEdge433();
}
function showEdge433() {
  if (!statusData?.bands.some((b) => b.key === "ism433")) return;
  if (band !== "ism433") changeBand("ism433");
  zoom(440.5 - 439.704, (440.5 + 439.704) / 2);
}
$("edge433").onclick = showEdge433;
function lastKnown(x) {
  return statusData.labels.find((l) => Math.abs(l.hz / 1e6 - x) < Math.max(0.0005, (hi - lo) / 400));
}
function refreshReadings() {
  $("peak").replaceChildren(live ? fmt(live.mhz, 4) + " " : "—", text("small", live ? "MHz" : ""));
  $("power").textContent = live ? db(live.max) : "—";
  $("noise").textContent = live ? db(live.noise) : "—";
  $("sweeps").textContent = live ? live.sweeps : "—";
  const v = statusData.summary[band];
  $("coverage").textContent = v
    ? fmt(v.acquisitions, 0) + (v.planned_acquisitions ? " / " + fmt(v.planned_acquisitions, 0) : "")
    : "—";
  $("coverage").classList.toggle("incomplete", v?.valid === false);
  $("coverage").title = v
    ? "Od " + clock(v.start) + " do " + clock(v.end) + (v.valid ? "" : " · neúplné měření")
    : "";
  $("occupancy").textContent = v ? fmt(v.occupied * 100, 2) + " %" : "—";
  $("occupancy").title = v ? "Podíl aktivních bodů v pásmu od " + clock(v.start) + " do " + clock(v.end) : "";
  $("updated").textContent = live
    ? "Aktualizace " +
      clock(live.time) +
      (v ? "  ·  rozlišení " + fmt(v.resolution_hz / 1000, 2) + " kHz" : "")
    : "Čekám na vzorky v tomto pásmu";
}
async function updatePlot() {
  if (!statusData || plotBusy || tab !== "monitor") return;
  plotBusy = true;
  const [key, start, end] = [band, lo, hi],
    g = $("granularity").value;
  const history = g === "detail" || Date.now() - historyAt > 10000;
  try {
    const query = new URLSearchParams({ band: key, lo: start, hi: end, history: history ? g : "off" });
    const plot = await api("plot?" + query);
    if (key !== band || start !== lo || end !== hi || g !== $("granularity").value) return;
    live = plot.live;
    if (history) {
      rows = plot.history;
      historyStep = plot.step;
      historyAt = Date.now();
    }
    refreshReadings();
    draw();
  } catch (e) {
    $("updated").textContent = "Graf není dostupný · " + e.message;
  } finally {
    plotBusy = false;
    if (key !== band || start !== lo || end !== hi || g !== $("granularity").value) updatePlot();
  }
}

function verificationDetails(verification, source) {
  const result =
    verification.status === "decoded"
      ? Object.entries(verification.models)
          .map(([model, count]) => model + " × " + count)
          .join(", ")
      : verification.status === "no_match"
        ? "žádná rozpoznaná zpráva"
        : "ověření se nezdařilo";
  return text("p", "rtl_433 · " + source + " · " + result, "caption");
}

function makeCard(event) {
  const card = text("article", "", event.notify && !event.seen ? "unseen" : "");
  const kind = { system: "Provoz", signal: "Detektor", ai: "Analýza AI" }[event.type];
  card.append(
    row(pill(event.severity), text("strong", kind), text("time", clock(event.time, true))),
    text("p", event.message, "text"),
  );
  const v = event.details;
  if (v.frequency_mhz && v.band) {
    const go = button(
      "Ukázat frekvenci",
      () => {
        changeBand(v.band);
        zoom(Math.max(0.35, (v.width_khz || 0) / 100), v.frequency_mhz);
        chosen = v.frequency_mhz;
        location.hash = "monitor";
      },
      "link",
    );
    card.append(
      row(
        text(
          "p",
          names[v.band] + " · maximum " + db(v.peak_db) + " · obsazenost " + fmt(v.activity * 100, 1) + " %",
          "caption",
        ),
        go,
      ),
    );
  }
  if (event.iq && event.iq.expires > statusData.now) {
    if (event.iq.rtl_433) card.append(verificationDetails(event.iq.rtl_433, "následný příjem"));
    card.append(
      row(
        button("Analyzovat IQ", () => askIQ(event), "chat-link"),
        text("span", "IQ nejdéle do " + clock(event.iq.expires, true), "caption"),
      ),
      rawLinks(event.iq),
    );
  }
  if (v.job) {
    card.append(
      button(
        "Otevřít analýzu →",
        async () => {
          try {
            const job = await api("job?id=" + encodeURIComponent(v.job));
            $("detail-card").replaceChildren(makeJob(job));
            $("detail-card").firstChild.removeAttribute("id");
            $("detail").showModal();
          } catch (err) {
            toast(err.message);
          }
        },
        "link",
      ),
    );
  }
  return card;
}
function makeJob(job) {
  const card = text("article", "");
  card.id = "job-" + job.id;
  const r = job.result;
  const tag = r ? pill(r.severity) : text("span", job.state === "running" ? "Probíhá" : "Ve frontě", "pill");
  card.append(row(tag, text("strong", kinds[job.kind]), text("time", period(job.start, job.end))));
  if (job.question) card.append(text("p", job.question, "question-preview"));
  card.append(text("p", r?.summary || job.error || "Čekám na výsledek…", "text"));
  const actions = text("div", "", "job-actions");
  if (r) actions.append(resultDetails(job));
  if (r || job.kind === "question" || job.replies) {
    const count = (job.replies || 0) + Number(job.kind === "question");
    actions.append(
      button(count ? "Otevřít chat · " + count : "Zeptat se AI", () => openChat(job.id), "chat-link"),
    );
    card.append(actions);
  }
  return card;
}
function resultDetails(job) {
  const r = job.result;
  const more = document.createElement("details");
  const list = document.createElement("ul");
  for (const item of r.evidence) list.append(text("li", item));
  more.append(
    text("summary", "Podklady a doporučení"),
    list,
    text("p", r.uncertainty),
    text("p", r.recommendation),
    text(
      "div",
      (job.backend === "fixture" ? "Simulace" : "Codex") +
        " · " +
        fmt(job.elapsed) +
        " s · " +
        clock(job.finished, true),
      "caption",
    ),
  );
  return more;
}
function renderJobs() {
  const list = onlyThreads ? chatHistory : statusData.jobs;
  const kind = onlyThreads ? "threads" : "jobs";
  const key = kind + list.map((j) => j.id + j.state + j.attempt + "-" + j.replies).join();
  if (key === lastJobKey && $("jobs").children.length) return;
  lastJobKey = key;
  const opened = [...$("jobs").querySelectorAll("details[open]")].map((e) => e.closest("article").id);
  $("older-jobs").hidden = $("older-threads").hidden = true;
  $("jobs").replaceChildren(...historyItems(kind, list).map(makeJob));
  if (!list.length)
    $("jobs").append(
      empty(
        onlyThreads
          ? "Zatím žádné chaty. Položte otázku při nové analýze nebo otevřete některou z dokončených."
          : "První pravidelná analýza se spustí v " + clock(statusData.next) + ".",
      ),
    );
  for (const id of opened) {
    const el = $(id)?.querySelector("details");
    if (el) el.open = true;
  }
}
async function refreshThreads() {
  try {
    chatHistory = await api("older?kind=threads");
    if (onlyThreads && statusData) renderJobs();
  } catch (e) {
    toast(e.message);
  }
}
$("only-threads").onclick = () => {
  onlyThreads = !onlyThreads;
  $("only-threads").setAttribute("aria-pressed", String(onlyThreads));
  $("only-threads").textContent = onlyThreads ? "Všechny analýzy" : "Jen chaty";
  if (onlyThreads) refreshThreads();
  else if (statusData) renderJobs();
};
function updateNotification() {
  let on = false;
  try {
    on =
      "Notification" in window && Notification.permission === "granted" && localStorage.sdrNotify === "true";
  } catch {
    $("notify").disabled = true;
  }
  $("notify").classList.toggle("on", on);
  $("notify").querySelector("span").textContent = on ? "Oznámení zapnuta" : "Oznámení";
  $("notify").title = on ? "Vypnout oznámení" : "Zapnout oznámení pro otevřený dashboard";
  return on;
}
function render() {
  const d = statusData;
  const rx = d.receiver,
    ok = rx.last && d.now - rx.last < 45 && !rx.error;
  $("warning").hidden = true;
  const issues = [];
  if (rx.error) issues.push(rx.error);
  if (d.ai.status === "login") issues.push("AI čeká na přihlášení. Na Macu spusťte ./sdr login.");
  if (d.ai.status === "offline") issues.push("Služba AI je nedostupná.");
  if (d.retrying) issues.push("Opakování analýz po chybě · " + d.retrying + " ve frontě");
  if (d.detector.status !== "ok") issues.push("Detektor není připravený.");
  if (d.source === "demo") issues.push("Simulovaná data · test bez rádia a bez volání AI");
  if (d.source === "replay") issues.push("Přehrávání historického záznamu");
  if (issues.length) {
    $("warning").textContent = issues.join("   ·   ");
    $("warning").hidden = false;
  }
  $("led").classList.toggle("ok", !!ok);
  $("device").textContent = rx.ended ? "Konec záznamu" : ok ? "Příjem aktivní" : "Čekám na data";
  $("source").textContent =
    d.source === "usb" ? "HACKRF ONE  /  RX" : d.source === "demo" ? "SIMULACE" : "ZÁZNAM";
  $("clock").textContent = clock(d.now);
  $("ai-status").textContent =
    d.retrying && d.ai.status === "ready" ? "Čeká na opakování" : statuses[d.ai.status] || "Neznámý stav";
  $("ai-status").className = "pill " + (d.ai.authenticated && !d.retrying ? "normal" : "high");
  const finished = d.jobs.find((j) => j.result && j.kind !== "question");
  $("ask-latest").hidden = !finished;
  $("ask-latest").onclick = () => openChat(finished.id);
  $("verdict").textContent = finished?.result.summary || "Zatím není k dispozici žádná analýza.";
  $("next").textContent = "Další analýza v " + clock(d.next) + " · ve frontě " + d.pending;
  $("usage").textContent = "V Dockeru volno " + fmt(d.free / 2 ** 30, 0) + " GiB · " + d.timezone;
  $("health").textContent =
    (d.detector.status === "ok" ? "Detektor aktivní" : "Detektor nedostupný") +
    "  ·  " +
    fmt(d.measurements, 0) +
    " uzavřených měření" +
    (d.summary[band]?.training ? "  ·  Učení profilu" : "");
  $("badge").hidden = !d.unseen;
  $("badge").textContent = d.unseen;
  $("ack").disabled = !d.unseen;
  $("iq-status").textContent =
    d.iq?.buffer_bytes || d.iq?.events
      ? "Události s IQ · " +
        d.iq.events +
        " · disk " +
        fmt(d.iq.bytes / 2 ** 20, 2) +
        " / " +
        fmt(d.iq.limit_bytes / 2 ** 20, 0) +
        " MiB · nejvýše " +
        d.iq.max_hours +
        " h"
      : "";
  if (!d.unseen) {
    past.alerts.expanded = false;
    onlyAlerts = false;
  }
  const newKey =
    d.events[0]?.id +
    "-" +
    d.unseen +
    "-" +
    onlyAlerts +
    "-" +
    (onlyAlerts ? d.alerts : d.events)
      .filter((e) => e.iq)
      .map((e) => e.id + ":" + e.iq.bytes + ":" + e.iq.rtl_433?.status)
      .join();
  if (newKey !== notificationKey) {
    notificationKey = newKey;
    const recent = d.alerts.length
      ? [d.alerts[0], ...d.events.filter((e) => e.id !== d.alerts[0].id)]
      : d.events;
    $("recent").replaceChildren(
      ...recent.slice(0, 2).map((e) => {
        const el = text("div", "");
        el.append(
          text("time", clock(e.time) + (e.notify && !e.seen ? "  ·  Nepřečteno" : "")),
          document.createTextNode(e.message),
        );
        return el;
      }),
    );
    $("only-alerts").disabled = !d.unseen;
    $("only-alerts").setAttribute("aria-pressed", String(onlyAlerts));
    $("only-alerts").textContent = onlyAlerts
      ? "Zobrazit všechny události"
      : "Jen nepřečtená upozornění" + (d.unseen ? " (" + d.unseen + ")" : "");
    $("older-events").hidden = $("older-alerts").hidden = true;
    const events = onlyAlerts ? historyItems("alerts", d.alerts) : historyItems("events", d.events);
    if (!d.unseen) for (const e of events) if (e.notify) e.seen = 1;
    $("events-list").replaceChildren(...events.map(makeCard));
    if (!d.events.length) {
      $("recent").append(empty("Bez zaznamenaných událostí."));
      $("events-list").append(empty("Zatím nejsou žádné události."));
    }
  }
  if (updateNotification() && d.alerts.length) {
    const newest = d.alerts[0].id;
    const pending = d.alerts.filter((a) => a.id > Number(localStorage.lastNotified || 0));
    if (pending.length) {
      try {
        const a = pending.find((v) => v.severity === "critical") || pending[0];
        const prefix = pending.length > 1 ? "Nová upozornění (" + pending.length + ") · " : "";
        const n = new Notification(d.source === "usb" ? "Spektrum · HackRF" : "Spektrum · test", {
          body: prefix + a.message,
          tag: "sdr-" + newest,
        });
        n.onclick = () => {
          window.focus();
          onlyAlerts = true;
          location.hash = "events";
          render();
          n.close();
        };
        localStorage.lastNotified = String(newest);
      } catch {
        toast("Prohlížeč nemůže zobrazit oznámení.");
      }
    }
  }
  renderJobs();
  $("queue").textContent =
    "Ve frontě " +
    d.pending +
    " · další pravidelná analýza v " +
    clock(d.next) +
    (d.last_ai ? " · poslední dokončena " + clock(d.last_ai, true) : "");
  $("labels").replaceChildren(
    ...d.labels.map((l) => {
      const card = text("article", "");
      const remove = button("Odstranit", async () => {
        try {
          await api("labels", { mhz: l.hz / 1e6, name: "" });
          await refresh();
        } catch (e) {
          toast(e.message);
        }
      });
      card.append(row(text("strong", l.name), text("span", fmt(l.hz / 1e6, 5) + " MHz", "caption"), remove));
      return card;
    }),
  );
  if (!d.labels.length) $("labels").append(empty("Přidejte známou frekvenci ručně nebo ji vyberte v grafu."));
}
let fetching = false;
async function refresh() {
  if (fetching) return;
  fetching = true;
  try {
    const first = !statusData;
    statusData = await api("status");
    if (first) makeBands();
    render();
    if (tab === "analyses" && onlyThreads) refreshThreads();
  } catch (e) {
    $("led").classList.remove("ok");
    $("device").textContent = "Bez spojení";
    $("warning").textContent = "Dashboard není připojený · " + e.message;
    $("warning").hidden = false;
  } finally {
    fetching = false;
  }
}

const palette = [
  [13, 25, 48],
  [34, 67, 120],
  [36, 136, 167],
  [98, 233, 196],
  [255, 223, 129],
  [255, 137, 95],
];
const colors = Array.from({ length: 256 }, (_, i) => {
  const t = (i / 255) * 5,
    j = Math.min(4, Math.floor(t)),
    p = t - j;
  return palette[j].map((v, k) => Math.round(v + (palette[j + 1][k] - v) * p));
});
const clamp = (x, low, high) => Math.min(high, Math.max(low, x));
const left = 53,
  right = 10;
function canvas(id) {
  const el = $(id),
    r = el.getBoundingClientRect(),
    ctx = el.getContext("2d");
  const d = window.devicePixelRatio || 1;
  el.width = Math.round(r.width * d);
  el.height = Math.round(r.height * d);
  ctx.setTransform(d, 0, 0, d, 0, 0);
  ctx.font = "10.5px ui-monospace,Menlo,monospace";
  return { ctx, w: r.width - left - right, h: r.height - 26 };
}
function line(ctx, x1, y1, x2, y2, stroke) {
  ctx.strokeStyle = stroke;
  ctx.beginPath();
  ctx.moveTo(x1, y1);
  ctx.lineTo(x2, y2);
  ctx.stroke();
}
function grid(ctx, w, h, top, bottom) {
  const steps = Math.max(2, Math.floor(w / 105));
  ctx.fillStyle = "#91a5ba";
  for (let i = 0; i <= steps; i++) {
    const x = left + (i * w) / steps;
    line(ctx, x, 6, x, h, "#253446");
    ctx.textAlign = i === steps ? "right" : i === 0 ? "left" : "center";
    ctx.fillText(
      fmt(lo + ((hi - lo) * i) / steps, hi - lo > 100 ? 0 : hi - lo > 2 ? 2 : 3) +
        (i === steps ? " MHz" : ""),
      x,
      h + 18,
    );
  }
  ctx.textAlign = "right";
  for (let i = 0; i <= 5; i++) {
    const y = 6 + ((h - 6) * i) / 5;
    line(ctx, left, y, left + w, y, "#253446");
    ctx.fillText(String(Math.round(top + ((bottom - top) * i) / 5)), left - 9, y + 3);
  }
  ctx.textAlign = "left";
  ctx.fillText("dB", 2, h + 18);
}
function position(value, w) {
  return left + ((value - lo) * w) / (hi - lo);
}
function drawChart() {
  const { ctx, w, h } = canvas("chart");
  if (w < 5) return;
  const bottom = Math.floor(((live?.noise ?? -75) - 20) / 10) * 10;
  const top = Math.ceil(Math.max((live?.max ?? -35) + 6, bottom + 50) / 10) * 10;
  const y = (v) => 6 + ((top - v) / (top - bottom)) * (h - 6);
  grid(ctx, w, h, top, bottom);
  if (!live) {
    ctx.fillStyle = "#94a7ba";
    ctx.textAlign = "center";
    ctx.fillText("Čekám na měření", left + w / 2, h / 2);
    return;
  }
  const shade = ctx.createLinearGradient(0, 0, 0, h);
  shade.addColorStop(0, "#62eac559");
  shade.addColorStop(1, "#62eac502");
  ctx.save();
  ctx.beginPath();
  ctx.rect(left, 6, w, h - 6);
  ctx.clip();
  const curve = (values, color, fill) => {
    ctx.beginPath();
    ctx.moveTo(left, y(values[0]));
    values.forEach((v, i) => ctx.lineTo(left + (w * (i + 0.5)) / values.length, y(v)));
    ctx.lineTo(left + w, y(values[values.length - 1]));
    ctx.lineWidth = 1.3;
    ctx.strokeStyle = color;
    ctx.stroke();
    if (fill) {
      ctx.lineTo(left + w, h);
      ctx.lineTo(left, h);
      ctx.closePath();
      ctx.fillStyle = shade;
      ctx.fill();
    }
  };
  curve(live.peak, "#78efcf", true);
  curve(live.median, "#85abff", false);
  for (const l of statusData.labels) {
    const x = position(l.hz / 1e6, w);
    if (x < left || x > left + w) continue;
    ctx.setLineDash([3, 5]);
    line(ctx, x, 8, x, h, "#ffc37c");
    ctx.setLineDash([]);
    ctx.fillStyle = "#ffc37c";
    ctx.fillText(l.name, x + 4, 18, 115);
  }
  const x = position(live.mhz, w);
  ctx.fillStyle = "#bcffee";
  ctx.beginPath();
  ctx.arc(x, y(live.max), 3.2, 0, 2 * Math.PI);
  ctx.fill();
  if (drag != null && cursor != null) {
    ctx.fillStyle = "#9fceff30";
    ctx.fillRect(position(drag, w), 6, position(cursor, w) - position(drag, w), h - 6);
  }
  const focus = cursor ?? chosen;
  if (focus != null && focus >= lo && focus <= hi) {
    const i = clamp(Math.floor(((focus - lo) * live.peak.length) / (hi - lo)), 0, live.peak.length - 1);
    line(ctx, position(focus, w), 6, position(focus, w), h, "#ffcf94");
    $("cursor").textContent =
      fmt(focus, 4) + " MHz · " + db(live.peak[i]) + (lastKnown(focus) ? " · " + lastKnown(focus).name : "");
  } else $("cursor").textContent = w < 500 ? "Výběr v grafu" : "Kliknutím vybrat · tažením přiblížit";
  ctx.restore();
}
function drawWater() {
  const { ctx, w, h } = canvas("water");
  if (w < 5) return;
  const low = Math.floor(((live?.noise ?? -80) + 2) / 5) * 5,
    high = low + 33;
  $("bottom").textContent = low + " dB";
  $("top").textContent = high + " dB";
  const list = rows.slice();
  const padded = [];
  for (const item of list) {
    if (padded.length && padded.at(-1) && padded.at(-1)[0] - item[0] > historyStep * 1.9) padded.push(null);
    padded.push(item);
  }
  ctx.fillStyle = "#0d1724";
  ctx.fillRect(left, 0, w, h);
  if (!list.length) {
    ctx.fillStyle = "#9baec0";
    ctx.textAlign = "center";
    ctx.fillText("Čekám na historii", left + w / 2, h / 2);
    $("water-caption").textContent = "Zatím bez uzavřených měření";
    return;
  }
  const cols = Math.floor(w),
    pixels = ctx.createImageData(cols, padded.length);
  padded.forEach((item, j) => {
    for (let i = 0; i < cols; i++) {
      const values = item?.[1];
      const color = item
        ? colors[
            clamp(
              Math.round(((values[Math.floor((i * values.length) / cols)] - low) * 255) / (high - low)),
              0,
              255,
            )
          ]
        : [11, 17, 25];
      const offset = 4 * (j * cols + i);
      pixels.data[offset] = color[0];
      pixels.data[offset + 1] = color[1];
      pixels.data[offset + 2] = color[2];
      pixels.data[offset + 3] = 255;
    }
  });
  const image = document.createElement("canvas");
  image.width = cols;
  image.height = padded.length;
  image.getContext("2d").putImageData(pixels, 0, 0);
  ctx.imageSmoothingEnabled = false;
  ctx.drawImage(image, left, 0, w, h);
  ctx.font = "9px ui-monospace,Menlo,monospace";
  ctx.fillStyle = "#97adc4";
  ctx.textAlign = "right";
  let prev = -30;
  for (let j = 0; j < padded.length; j++) {
    const y = clamp(((j + 0.5) / padded.length) * h, 9, h - 3);
    if (!padded[j] || y - prev < 33) continue;
    const label = clock(padded[j][0]);
    ctx.fillText(historyStep === 3600 ? label.slice(0, 5) : label, left - 5, y);
    prev = y;
  }
  if (cursor != null) line(ctx, position(cursor, w), 0, position(cursor, w), h, "#ffde9e");
  ctx.fillStyle = "#91a5ba";
  ctx.font = "10.5px ui-monospace,Menlo,monospace";
  ctx.fillText(fmt(hi, hi - lo > 2 ? 2 : 3) + " MHz", left + w, h + 18);
  ctx.textAlign = "left";
  ctx.fillText(fmt(lo, hi - lo > 2 ? 2 : 3), left, h + 18);
  $("water-caption").textContent =
    "Nejnovější nahoře · " +
    list.length +
    " řádků" +
    (padded.length !== list.length ? " · tmavě mezery" : "");
}
function draw() {
  if (statusData && tab === "monitor") {
    drawChart();
    drawWater();
  }
}
for (const id of ["chart", "water"]) {
  const el = $(id);
  const at = (e) => {
    const r = el.getBoundingClientRect();
    return lo + (hi - lo) * clamp((e.clientX - r.left - left) / (r.width - left - right), 0, 1);
  };
  el.onpointermove = (e) => {
    if (!statusData) return;
    cursor = at(e);
    drawChart();
    if (id === "water") drawWater();
  };
  el.onpointerleave = () => {
    cursor = null;
    draw();
  };
  el.onpointercancel = () => {
    drag = cursor = null;
    draw();
  };
  el.onpointerdown = (e) => {
    if (!statusData) return;
    el.setPointerCapture(e.pointerId);
    drag = cursor = at(e);
  };
  el.onpointerup = (e) => {
    if (drag == null) return;
    const a = drag,
      b = at(e);
    drag = null;
    if (Math.abs(b - a) > (hi - lo) * 0.02) zoom(Math.abs(b - a), (a + b) / 2);
    else {
      chosen = b;
      draw();
    }
  };
  el.ondblclick = () => {
    if (statusData) changeBand(band);
  };
}
$("plus").onclick = () => zoom((hi - lo) / 2, chosen ?? (hi + lo) / 2);
$("minus").onclick = () => zoom((hi - lo) * 2, chosen ?? (hi + lo) / 2);
$("reset").onclick = () => changeBand(band);
$("granularity").onchange = () => {
  historyAt = 0;
  rows = [];
  updatePlot();
};
$("only-alerts").onclick = () => {
  if (statusData) {
    onlyAlerts = !onlyAlerts;
    render();
  }
};
$("ack").onclick = async () => {
  try {
    await api("ack", { id: statusData.alerts[0].id });
    await refresh();
  } catch (e) {
    toast(e.message);
  }
};
$("notify").onclick = async () => {
  if (!window.isSecureContext) {
    toast(
      "Pro systémová oznámení otevřete na Macu http://127.0.0.1:" +
        location.port +
        "/ nebo použijte HTTPS. Upozornění najdete i v Událostech.",
    );
    return;
  }
  if (!("Notification" in window)) {
    toast("Tento prohlížeč oznámení nepodporuje.");
    return;
  }
  if (updateNotification()) localStorage.sdrNotify = "false";
  else {
    const permission = await Notification.requestPermission();
    if (permission !== "granted") {
      toast("Oznámení jsou v prohlížeči zakázaná.");
      return;
    }
    localStorage.sdrNotify = "true";
    toast("Oznámení jsou aktivní, dokud je dashboard otevřený.");
  }
  updateNotification();
};
for (const b of document.querySelectorAll(".cancel")) b.onclick = () => b.closest("dialog").close();
function labelDialog(frequency) {
  $("save").reset();
  $("frequency").value = frequency ? frequency.toFixed(6) : "";
  $("label").showModal();
}
$("remember").onclick = () => labelDialog(chosen ?? live?.mhz);
$("add-label").onclick = () => labelDialog(null);
$("save").onsubmit = async (e) => {
  e.preventDefault();
  try {
    const fields = new FormData(e.target);
    await api("labels", { mhz: Number(fields.get("mhz")), name: fields.get("name") });
    $("label").close();
    await refresh();
    draw();
    toast("Signál uložen.");
  } catch (err) {
    $("label").close();
    toast(err.message);
  }
};
window.addEventListener("resize", draw);
window.addEventListener("hashchange", route);
window.addEventListener("DOMContentLoaded", () => {
  route();
  refresh();
  setInterval(refresh, 3500);
  setInterval(updatePlot, 2000);
});
