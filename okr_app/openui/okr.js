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
  const pct=Math.min(100,Math.max(0,value)); get(id).style.width = pct+"%"; get(id).parentElement.style.setProperty("--score",pct+"%"); get(id).parentElement.dataset.percent=numbers.format(pct)+"%";
}

function cardTone(name, tone) {
  document.querySelector(`.card[data-section="${name}"]`).dataset.tone = tone;
}

function renderChart(values) {
  const chart = get("quarter-chart");
  const readout = get("quarter-readout");
  if (!Array.isArray(values) || values.length !== 4 || !values.every(v => Number.isSafeInteger(v) && v >= 0)) {
    chart.replaceChildren(); readout.textContent = "Нет данных"; return;
  }
  const quarters = ["I", "II", "III", "IV"];
  const max = Math.max(...values, 1);
  let selection = -1;
  const svgNS="http://www.w3.org/2000/svg";
  const svg=document.createElementNS(svgNS,"svg"); svg.setAttribute("class","luminous-plot"); svg.setAttribute("viewBox","0 0 400 150");svg.setAttribute("preserveAspectRatio","none");svg.setAttribute("aria-hidden","true");
  const plot=(tag,attrs,parent=svg)=>{const n=document.createElementNS(svgNS,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,String(v));parent.append(n);return n;};
  const points=values.map((v,i)=>[50+i*100,132-v/max*112]);
  const defs=plot("defs",{}); const grad=plot("linearGradient",{id:"plot-fill",x1:"0",y1:"0",x2:"0",y2:"1"},defs);plot("stop",{offset:"0%","stop-color":"#b0aaff","stop-opacity":".29"},grad);plot("stop",{offset:"100%","stop-color":"#b0aaff","stop-opacity":"0"},grad);
  for(const y of [20,57,95,132])plot("line",{x1:0,x2:400,y1:y,y2:y,stroke:"#a6bfeb","stroke-opacity":".13","stroke-width":".7","stroke-dasharray":"3 5"});
  const d=points.reduce((d,[x,y],i)=>{if(!i)return "M"+x+" "+y;const [px,py]=points[i-1],m=(px+x)/2;return d+" C"+m+" "+py+" "+m+" "+y+" "+x+" "+y;},"");
  plot("path",{d:d+" L350 145 L50 145 Z",fill:"url(#plot-fill)"});
  plot("path",{d,fill:"none",stroke:"#aba5ff","stroke-width":"8","stroke-linecap":"round","stroke-linejoin":"round",opacity:".12"});
  plot("path",{d,fill:"none",stroke:"#c6c7ff","stroke-width":"2.2","stroke-linecap":"round","stroke-linejoin":"round","vector-effect":"non-scaling-stroke"});
  points.forEach(([x,y])=>plot("circle",{cx:x,cy:y,r:3.1,fill:"#c2dfff",stroke:"#263653","stroke-width":"1.3"}));
  const indicator=plot("line",{x1:50,x2:50,y1:4,y2:145,stroke:"#c8bcff","stroke-opacity":".65","stroke-width":"1.2"});
  const halo=plot("circle",{cx:50,cy:132,r:10,fill:"#afa2ff","fill-opacity":".19"});
  const marker=plot("circle",{cx:50,cy:132,r:5,fill:"#e7f6ff",stroke:"#c0b9ff","stroke-width":"2"});
  let dragging = null;
  chart.setAttribute("aria-label", "Выдано ЗОС по кварталам");
  const buttons = values.map((value, i) => {
    const button = document.createElement("button");
    button.type = "button"; button.className = "quarter-button";
    button.setAttribute("aria-label", quarters[i] + " квартал: " + numbers.format(value));
    const number = document.createElement("span"); number.className = "quarter-value"; number.textContent = numbers.format(value);
    const track = document.createElement("span"); track.className = "bar-pair"; track.setAttribute("aria-hidden", "true");
    const bar = document.createElement("span"); bar.className = "bar";
    bar.style.setProperty("--height", (value/max*96) + "px"); track.append(bar);
    const label = document.createElement("span"); label.className = "quarter"; label.textContent = quarters[i] + " кв.";
    button.append(number, track, label);
    button.onclick = () => select(i);
    button.onkeydown = event => {
      if (!["ArrowLeft","ArrowRight","Home","End"].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === "Home" ? 0 : event.key === "End" ? 3 : Math.max(0, Math.min(3, i + (event.key === "ArrowRight" ? 1 : -1)));
      select(next); buttons[next].focus();
    };
    return button;
  });
  function select(index, announce=true) {
    selection=index;
    const [x,y]=points[index];indicator.setAttribute("x1",x);indicator.setAttribute("x2",x);for(const n of [halo,marker]){n.setAttribute("cx",x);n.setAttribute("cy",y);}
    buttons.forEach((b,i)=>b.setAttribute("aria-pressed", String(i===index)));
    const label=document.createElement("small");
    label.textContent=quarters[index]+" квартал · ЗОС";
    readout.setAttribute("aria-live",announce?"polite":"off");
    readout.replaceChildren(document.createTextNode(numbers.format(values[index])),label);
  }
  function at(x) {
    return buttons.reduce((best,b,i)=>{
      const r=b.getBoundingClientRect();const d=Math.abs(x-(r.left+r.right)/2);
      return d<best.d?{i,d}:best;
    },{i:0,d:Infinity}).i;
  }
  chart.replaceChildren(svg,...buttons);
  chart.onpointerdown = e => {
    if (!e.isPrimary || e.button !== 0) return;
    dragging={id:e.pointerId,x:e.clientX,y:e.clientY,initial:selection,active:false};
  };
  chart.onpointermove = e => {
    if (!dragging || dragging.id!==e.pointerId) return;
    if (!dragging.active && Math.abs(e.clientX-dragging.x)>8 && Math.abs(e.clientX-dragging.x)>Math.abs(e.clientY-dragging.y)) {
      dragging.active=true;chart.setPointerCapture(e.pointerId);
    }
    if (dragging.active) select(at(e.clientX),false);
  };
  chart.onpointerup = e => {
    if (!dragging || dragging.id!==e.pointerId) return;
    if (dragging.active) select(at(e.clientX));
    dragging=null;
  };
  chart.onpointercancel = () => {if(dragging){select(dragging.initial);dragging=null;}};
  let last=0; values.forEach((v,i)=>{if(v>0)last=i;});select(last);
}

function renderOversight(oversight) {
  const panel = get("oversight");
  const isCount = value => Number.isSafeInteger(value) && value >= 0;
  if (!oversight || typeof oversight !== "object" || Array.isArray(oversight)) {
    panel.hidden = true;
    return;
  }
  const { objects, controlled_persons, prescriptions } = oversight;
  if (![objects, controlled_persons, prescriptions].some(isCount)) {
    panel.hidden = true;
    return;
  }
  for (const [id, value] of [
    ["oversight-objects", objects],
    ["oversight-controlled-persons", controlled_persons],
    ["oversight-prescriptions", prescriptions],
  ]) set(id, isCount(value) ? numbers.format(value) : "—");
  panel.hidden = false;
}

function render(snapshot) {
  data = snapshot;
  const { quality, orders, builders } = snapshot;
  const updatedAt = new Date(snapshot.updated_at);
  set("updated", typeof snapshot.updated_at === "string" && Number.isFinite(updatedAt.getTime())
    ? `Последнее обновление: ${dateTime.format(updatedAt)} · Салехард`
    : "Время последнего обновления недоступно");
  set("quality-value", `${quality.awarded} / ${quality.target}`);
  const remaining = Math.max(0, quality.target - quality.awarded);
  set("quality-status", remaining ? `Осталось до цели — ${remaining}` : "Цель выполнена");
  cardTone("quality", remaining ? "attention" : "good");
  progress("quality-progress", quality.awarded / quality.target * 100);

  set("orders-value", numbers.format(orders.issued));
  set("orders-label", "Выдано ЗОС");
  set("orders-status", "Для сравнения нужны данные 2025 года");
  cardTone("orders", "neutral");
  get("orders-progress").parentElement.hidden = true;
  set("refusals", numbers.format(orders.refusals));
  const validOrders=Number.isSafeInteger(orders.issued)&&orders.issued>=0&&Number.isSafeInteger(orders.refusals)&&orders.refusals>=0;
  const ordersSum=validOrders?orders.issued+orders.refusals:0;
  set("orders-ratio",ordersSum?Math.round(orders.issued/ordersSum*100)+"%":"—");
  renderChart(orders.quarters);

  const share = builders.rated ? builders.perfect / builders.rated * 100 : 0;
  set("builders-value", builders.rated ? `${numbers.format(builders.perfect)} / ${numbers.format(builders.rated)}` : "—");
  set("builders-status", builders.rated ? `${numbers.format(share)}% набрали 100 баллов` : "Нет подтверждённых оценок");
  set("builders-total", "");
  set("builders-label", "Набрали 100 баллов");
  cardTone("builders", builders.rated ? "good" : "neutral");
  progress("builders-progress", share);

  renderOversight(snapshot.oversight);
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
    get("orders-breakdown").hidden = true;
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
  if (!/^[A-Za-z0-9_-]{1,512}$/.test(payload) || payload.length % 4 === 1) return null;
  const decoded = atob(payload.replaceAll("-", "+").replaceAll("_", "/"));
  const [bucket, query, extra] = decoded.split("?");
  if (extra !== undefined || !/^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$/.test(bucket) || !query) return null;
  const url = new URL(`https://storage.yandexcloud.net/${bucket}/okr-snapshot.json?${query}`);
  if (url.searchParams.get("X-Amz-Algorithm") !== "AWS4-HMAC-SHA256"
      || !/^[a-f0-9]{64}$/.test(url.searchParams.get("X-Amz-Signature") ?? "")) return null;
  return url;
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
      document.dispatchEvent(new Event("sgsn-okr-ready"));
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
document.addEventListener("DOMContentLoaded", () => {
  const token = new URLSearchParams(window.WebApp?.initData ?? "").get("start_param") ?? "";
  if (!token.startsWith("assign_")) load();
}, { once:true });
