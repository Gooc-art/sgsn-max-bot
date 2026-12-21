"use strict";

const get = id => document.getElementById(id);
const dialog = get("detail");
const search = get("search");
const titles = {
  quality: "Знак качества",
  orders: "ЗОС и итоговые проверки",
  builders: "Рейтинг застройщиков",
};
const tones = new Set(["good", "attention", "risk", "neutral"]);
const numbers = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 });
const dateTime = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Asia/Yekaterinburg", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit",
});

let data;
let section;

function set(id, text) {
  get(id).textContent = text;
}

function progress(id, value) {
  get(id).style.width = `${Math.min(100, Math.max(0, value))}%`;
}

function cardTone(name, tone) {
  document.querySelector(`.card[data-section="${name}"]`).dataset.tone = tone;
}

function renderChart(values) {
  const chart = get("quarter-chart");
  const quarters = ["I", "II", "III", "IV"];
  const scale = Math.max(...values, 1);
  chart.setAttribute("aria-label", `Выдано ЗОС по кварталам. ${values.join(", ")}.`);
  chart.replaceChildren(...values.map((count, index) => {
    const group = document.createElement("div");
    const bars = document.createElement("div");
    const bar = document.createElement("span");
    const number = document.createElement("b");
    const label = document.createElement("div");
    bars.className = "bar-pair";
    bar.className = "bar";
    bar.style.setProperty("--height", `${Math.max(1, count / scale * 96)}px`);
    number.textContent = numbers.format(count);
    label.className = "quarter";
    label.textContent = `${quarters[index]} кв.`;
    bar.append(number);
    bars.append(bar);
    group.append(bars, label);
    return group;
  }));
}

function render(snapshot) {
  data = snapshot;
  const { quality, orders, builders } = snapshot;
  set("updated", `Обновлено ${dateTime.format(new Date(snapshot.updated_at))}`);
  set("quality-value", `${quality.awarded} из ${quality.target}`);
  const remaining = Math.max(0, quality.target - quality.awarded);
  set("quality-status", remaining ? `Осталось до цели — ${remaining}` : "Цель выполнена");
  cardTone("quality", remaining ? "attention" : "good");
  progress("quality-progress", quality.awarded / quality.target * 100);

  set("orders-value", numbers.format(orders.issued));
  set("orders-label", "Выдано ЗОС в 2026 году");
  set("orders-status", "Для сравнения нужны данные 2025 года");
  cardTone("orders", "neutral");
  get("orders-progress").parentElement.hidden = true;
  set("average-days", orders.average_days === null ? "—" : `${numbers.format(orders.average_days)} дн.`);
  set("refusals", numbers.format(orders.refusals));
  renderChart(orders.quarters);

  const share = builders.rated ? builders.perfect / builders.rated * 100 : 0;
  set("builders-value", builders.rated ? `${numbers.format(share)}%` : "—");
  set("builders-status", `${builders.perfect} с максимальным баллом`);
  set("builders-total", `${builders.rated} в рейтинге`);
  set("builders-label", builders.conflicts
    ? `Противоречивых оценок в реестре — ${builders.conflicts}`
    : "Доля застройщиков, набравших 100 баллов");
  cardTone("builders", builders.rated ? "good" : "neutral");
  progress("builders-progress", share);

  get("dashboard-status").hidden = true;
  get("dashboard").hidden = false;
}

function renderRecords() {
  const query = search.value.trim().toLocaleLowerCase("ru");
  const rows = data[section].records.filter(row => [row.title, row.description, row.status].join(" ").toLocaleLowerCase("ru").includes(query));
  const items = rows.map(row => {
    const entry = document.createElement("li");
    const label = document.createElement("strong");
    const badge = document.createElement("span");
    const detail = document.createElement("p");
    badge.className = "tag";
    badge.dataset.tone = tones.has(row.tone) ? row.tone : "neutral";
    badge.textContent = row.status;
    label.textContent = row.title;
    detail.textContent = row.description;
    entry.append(badge, document.createElement("br"), label, detail);
    return entry;
  });
  if (!items.length) {
    const empty = document.createElement("li");
    empty.textContent = query ? "По вашему запросу ничего не найдено." : "В реестре пока нет строк.";
    items.push(empty);
  }
  get("records").replaceChildren(...items);
}

document.querySelectorAll("[data-section]").forEach(button => {
  button.addEventListener("click", () => {
    section = button.dataset.section;
    set("detail-title", titles[section]);
    search.value = "";
    renderRecords();
    dialog.showModal();
    dialog.querySelector(".close").focus();
  });
});
search.addEventListener("input", renderRecords);
dialog.addEventListener("keydown", event => {
  if (event.key === "Escape") {
    event.preventDefault();
    dialog.close();
  }
});

function snapshotUrl(payload) {
  if (!/^[A-Za-z0-9_-]{1,512}$/.test(payload)) return null;
  const assignments = payload.startsWith("assign_");
  const encoded = assignments ? payload.slice("assign_".length) : payload;
  if (encoded.length % 4 === 1) return null;
  const decoded = atob(encoded.replaceAll("-", "+").replaceAll("_", "/"));
  const [location, query, extra] = decoded.split("?");
  if (extra !== undefined || !query) return null;
  const validLocation = assignments ? /^[a-f0-9]{20}$/ : /^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$/;
  if (!validLocation.test(location)) return null;
  const path = assignments ? `sgsnsudservice-data/assignments/${location}.json` : `${location}/okr-snapshot.json`;
  const url = new URL(`https://storage.yandexcloud.net/${path}?${query}`);
  if (url.searchParams.get("X-Amz-Algorithm") !== "AWS4-HMAC-SHA256"
      || !/^[a-f0-9]{64}$/.test(url.searchParams.get("X-Amz-Signature") ?? "")) return null;
  return url;
}

function renderAssignments(snapshot) {
  if (snapshot?.type !== "assignments" || !Array.isArray(snapshot.tasks)) throw new Error("Invalid assignments dashboard");
  const tasks = snapshot.tasks;
  const people = task => Array.isArray(task.participants) && task.participants.length > 0
    ? task.participants
    : [{ name: task.employee, unit: task.unit }];
  const personValue = (person, field) => field === "employee" ? person.name : person.unit;
  const field = name => get(`assignments-${name}`);
  const formFields = ["unit", "employee", "filter", "from", "to"];
  set("assignments-updated", `Обновлено ${dateTime.format(new Date(snapshot.updated_at))}`);
  for (const name of ["unit", "employee"]) {
    const values = [...new Set(tasks.flatMap(task => people(task).map(person => personValue(person, name)))
      .filter(Boolean))].sort((a, b) => a.localeCompare(b, "ru"));
    for (const value of values) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value;
      field(name).append(option);
    }
  }
  const predicates = {
    active: task => task.state === "В работе",
    overdue: task => task.state === "В работе" && Boolean(task.due) && task.due < snapshot.today,
    ready: task => task.state === "В работе" && task.progress === "Готово к проверке",
    closed: task => task.state === "Закрыто",
    cancelled: task => task.state === "Отменено",
  };
  const day = value => value ? value.split("-").reverse().join(".") : "Не указан";
  function card(task) {
    const details = document.createElement("details");
    details.className = "panel";
    const summary = document.createElement("summary");
    summary.textContent = task.title;
    const badge = document.createElement("span");
    badge.className = "tag";
    badge.dataset.tone = predicates.overdue(task) ? "risk" : predicates.ready(task) ? "attention" : predicates.closed(task) ? "good" : "neutral";
    badge.textContent = predicates.overdue(task) ? "Просрочено" : predicates.active(task) ? task.progress : task.state;
    summary.append(badge);
    details.append(summary);
    const facts = [
      ["Подразделение", task.unit], ["Срок", day(task.due)], ["Порядок сдачи", task.mode],
      ["Поставлено", task.issued && day(task.issued)], ["Ожидаемый результат", task.expected], ["Комментарий", task.comment],
    ];
    for (const [label, value] of facts) {
      if (!value) continue;
      const row = document.createElement("p");
      const caption = document.createElement("strong");
      caption.textContent = `${label}  `;
      row.append(caption, value);
      details.append(row);
    }
    for (const person of people(task)) {
      if (!person.name) continue;
      const row = document.createElement("p");
      row.textContent = [person.name, person.role, person.status, person.due && day(person.due)].filter(Boolean).join(" · ");
      details.append(row);
    }
    return details;
  }
  function update() {
    const [unit, employee, state, from, to] = formFields.map(name => field(name).value);
    const selected = tasks.filter(task => people(task).some(person => (!unit || person.unit === unit)
      && (!employee || person.name === employee)) && (!from || (task.due && task.due >= from))
      && (!to || (task.due && task.due <= to)));
    for (const name of ["active", "overdue", "ready", "closed"]) {
      set(`assignments-${name}`, numbers.format(selected.filter(predicates[name]).length));
    }
    const results = state ? selected.filter(predicates[state]) : selected;
    const list = get("assignment-list");
    list.replaceChildren();
    for (const task of results) list.append(card(task));
    field("empty").hidden = results.length > 0;
  }
  for (const name of formFields) field(name).addEventListener("change", update);
  update();
  field("status").hidden = true;
  field("dashboard").hidden = false;
}

async function loadAssignments(payload) {
  get("okr-main").hidden = true;
  get("assignments-main").hidden = false;
  document.title = "Поручения · СГСН ЯНАО";
  const stale = "Откройте свежий дашборд через «Поручения» в чате с ботом.";
  try {
    const url = snapshotUrl(payload);
    if (!url) {
      set("assignments-status", stale);
      return;
    }
    const response = await fetch(url, {cache: "no-store", credentials: "omit", redirect: "error", referrerPolicy: "no-referrer"});
    if (response.status === 403 || response.status === 404) {
      set("assignments-status", stale);
    } else if (response.ok) {
      renderAssignments(await response.json());
    } else {
      set("assignments-status", "ДИТейбл временно недоступен. Попробуйте позже.");
    }
  } catch {
    set("assignments-status", "Не удалось загрузить поручения. Попробуйте открыть дашборд заново.");
  }
}

async function load() {
  const launch = window.WebApp?.initData;
  if (!launch) {
    set("updated", "Вход через MAX");
    set("dashboard-status", "Откройте «ОКР службы» из бота СГСН ЯНАО в MAX.");
    return;
  }
  try {
    const token = new URLSearchParams(launch).get("start_param") ?? "";
    const storageMode = document.querySelector('meta[name="okr-object-storage"]') !== null;
    if (storageMode && token.startsWith("assign_")) {
      await loadAssignments(token);
      return;
    }
    const signedUrl = storageMode ? snapshotUrl(token) : null;
    const functionUrl = document.querySelector('meta[name="okr-dashboard-function"]')?.content;
    if (storageMode && !signedUrl && !functionUrl) {
      set("updated", "ОКР службы");
      set("dashboard-status", "Нажмите «ОКР службы» в меню бота, чтобы получить свежую ссылку.");
      return;
    }
    const response = signedUrl
      ? await fetch(signedUrl, { credentials: "omit", redirect: "error", referrerPolicy: "no-referrer" })
      : await fetch(storageMode ? functionUrl : "./api/dashboard", {
          method: "POST",
          headers: { "Content-Type": "text/plain;charset=UTF-8" },
          body: launch,
          cache: "no-store",
          credentials: "omit",
          redirect: "error",
          referrerPolicy: "no-referrer",
        });
    if (response.ok) {
      render(await response.json());
      return;
    }
    if (signedUrl && response.status === 403) {
      set("dashboard-status", "Обновите ссылку через «ОКР службы» в меню бота.");
    } else if (response.status === 401) {
      set("dashboard-status", "Откройте мини-приложение заново, чтобы войти.");
    } else if (response.status === 403) {
      set("dashboard-status", "Доступ к сводке ОКР для вашего MAX ID пока не предоставлен.");
    } else {
      set("dashboard-status", "Данные ДиТейбла пока недоступны.");
    }
  } catch {
    set("dashboard-status", "Не удалось загрузить данные. Попробуйте открыть приложение ещё раз.");
  }
  set("updated", "ОКР службы");
}
document.addEventListener("DOMContentLoaded", load, { once: true });
