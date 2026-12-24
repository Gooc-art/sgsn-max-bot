(() => {
  "use strict";
  const get = id => document.getElementById("exec-" + id);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  const labels = [
    ["all", "Все поручения"], ["active", "В работе"], ["review", "На проверке", "review"],
    ["overdue", "Поручения с просрочкой", "risk"], ["reports", "Отчёты с просрочкой", "risk"], ["closed", "Закрыто", "done"], ["working", "В работе без просрочки и проверки"], ["review_clean", "На проверке без просрочки", "review"],
  ];
  const dashboardOrder = ["overdue", "working", "review_clean", "closed", "reports"];
  const number = new Intl.NumberFormat("ru");
  const stamp = new Intl.DateTimeFormat("ru", { dateStyle: "short", timeStyle: "short", timeZone: "Asia/Yekaterinburg" });
  const str = value => typeof value === "string" ? value : "";
  const day = value => /^\d{4}-\d{2}-\d{2}$/.test(str(value)) ? value.split("-").reverse().join(".") : "";
  const unitPath = value => str(value).split(" / ").map(part=>part.trim()).filter(Boolean).join(" / ");
  const memberships = value => {
    const path=unitPath(value);
    if(!path) return [];
    const levels=path.split(" / ");
    return levels.map((_,i)=>levels.slice(0,i+1).join(" / "));
  };
  const inUnit = (value, wanted) => !wanted || memberships(value).includes(wanted);
  const people = t => Array.isArray(t.participants) && t.participants.length
    ? t.participants.filter(p => p && typeof p==="object")
    : [{name:str(t.employee),unit:str(t.unit)}];
  const reports = t => Array.isArray(t.reports) ? t.reports.filter(r => r && typeof r === "object") : [];
  const active = t => t.state === "В работе";
  const isReview = t => active(t) && (t.progress==="Готово к проверке" || people(t).some(person=>person.status==="Готово к проверке") || reports(t).some(r => r.review === "На проверке"));
  const past = (due,today) => Boolean(day(due)) && due < today;
  const lateTask = (t,today) => active(t) && past(t.due,today);
  const lateReport = (r,today) => past(r.due,today) && (r.review === "На доработке" || (!day(r.submitted) && (!r.review || r.review === "Ожидается")));
  const lateReports = (t,today) => active(t) ? reports(t).filter(r => lateReport(r,today)).length : 0;
  const matches = (t,k,today) => ({
    all: () => true, active: () => active(t), review: () => isReview(t),
    working: () => active(t) && !lateTask(t,today) && !isReview(t), review_clean: () => isReview(t) && !lateTask(t,today),
    overdue: () => lateTask(t,today), reports: () => lateReports(t,today) > 0, closed: () => t.state === "Закрыто",
  })[k]?.() ?? true;
  const taskStatus = (task,today) => lateTask(task,today) ? "Просрочено" : isReview(task) ? "На проверке" : active(task) ? (str(task.progress) || task.state) : str(task.state);
  const setOptions = (select, options) => {
    const old = select.value;
    select.replaceChildren(...options.map(([value, name]) => {
      const o = el("option", name);
      o.value = value;
      return o;
    }));
    if (options.some(([value]) => value === old)) select.value = old;
  };
  const facts = (node,pairs) => {
    const list = el("dl", undefined, "exec-facts");
    for (const [label,value] of pairs) {
      if (!value) continue;
      const row = el("div");
      row.append(el("dt",label),el("dd",value));
      list.append(row);
    }
    if (list.childElementCount) node.append(list);
  };
  const makeCard = (task,today) => {
    const details = el("details",undefined,"exec-task");
    const summary = el("summary",undefined,"exec-row");
    summary.append(el("span",str(task.title)||"Поручение","exec-row-title"));
    const meta=[str(task.unit),people(task).length>1 ? "Участников: "+people(task).length : str(task.employee),day(task.due)?"до "+day(task.due):""].filter(Boolean).join(" · ");
    const sourced=task.title_source==="expected" ? "Из поля «Ожидаемый результат»" : "";
    const metaLabel=[meta,sourced].filter(Boolean).join(" · ");
    if(metaLabel) summary.append(el("span",metaLabel,"exec-row-meta"));
    const tone = lateTask(task,today) ? " exec-risk" : isReview(task) ? " exec-review" : task.state === "Закрыто" ? " exec-done" : "";
    summary.append(el("span",taskStatus(task,today),"exec-state"+tone));
    details.append(summary);
    facts(details, [
      ["Поставлено", day(task.issued)], ["Ожидаемый результат", str(task.expected)], ["Комментарий исполнителя", str(task.comment)],
    ]);
    if (people(task).some(person=>str(person.name))) {
      const team=el("section",undefined,"depth-participants");
      team.append(el("h3",["Участники",str(task.mode)].filter(Boolean).join(" · ")));
      const roster=el("ul");
      for (const person of people(task)) {
        if (!str(person.name)) continue;
        const member=el("li");
        member.append(el("strong",[person.name,str(person.role)].filter(Boolean).join(" · ")),
          el("span",[str(person.status),day(person.due)? "до "+day(person.due):""].filter(Boolean).join(" · ")));
        roster.append(member);
      }
      team.append(roster);details.append(team);
    }
    if (!Array.isArray(task.reports)) {
      const note=el("p","История отчётов доступна в чате с ботом.","exec-reports");
      details.append(note);
      return details;
    }
    const history=el("section",undefined,"exec-reports");
    history.append(el("h3","Отчёты и замечания"));
    for (const r of reports(task)) {
      const row=el("article",undefined,"exec-report");
      const heading=el("strong", (str(r.kind)||"Отчёт")+(str(r.review) ? " · "+r.review : ""));
      row.append(heading);
      if (active(task) && lateReport(r,today)) row.append(el("span","Срок отчёта прошёл","exec-state exec-risk"));
      facts(row, [
        ["Срок отчёта",day(r.due)], ["Сдан",day(r.submitted)], ["Результат",str(r.result)],
        ["Проверен",day(r.decided)], ["Замечание",str(r.remark)],
      ]);
      history.append(row);
    }
    if (!reports(task).length) history.append(el("p","Связанных отчётов нет."));
    details.append(history);
    return details;
  };

function assignmentSnapshotUrl(payload) {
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

  function init() {
    const nav=get("nav"), screen=get("screen"), okr=document.querySelector("main.wrap:not(#exec-screen)");
    if (!nav || !screen || !okr) return;
    okr.before(nav);
    const initData = window.WebApp?.initData;
    if (typeof initData !== "string" || !initData) return;
    const token = new URLSearchParams(initData).get("start_param") || "";
    const deep = token.startsWith("assign_");
    let useLegacy=deep;
    const meta=document.querySelector('meta[name="okr-dashboard-function"]');
    if (!meta?.content) return;
    const endpoint=new URL(meta.content);
    const accessEnvelope = d => d?.type==="execution_access" && d?.allowed===true;
    const request = async (view,signal) => {
      if (useLegacy && view==="execution") {
        const url=assignmentSnapshotUrl(token);
        if (!url) return new Response(null,{status:401});
        return fetch(url.href,{cache:"no-store",credentials:"omit",redirect:"error",referrerPolicy:"no-referrer"});
      }
      const url=new URL(endpoint);url.searchParams.set("view",view);
      return fetch(url.href,{method:"POST",headers:{"Content-Type":"text/plain;charset=UTF-8"},body:initData,
        cache:"no-store",credentials:"omit",redirect:"error",referrerPolicy:"no-referrer",signal});
    };
    let snapshot=null, visible=[], ticket=0, permitted=false;
    const count = (rows, key) => key === "reports" ? rows.reduce((a,t)=>a+lateReports(t,snapshot.today),0)
      : rows.filter(t => matches(t,key,snapshot.today)).length;
    const filter=get("filter"), unit=get("unit"), employee=get("employee"), search=get("search");
    const from=get("from"), to=get("to");
    get("total-reset").onclick=()=>{setRegister(true);filter.value="all";update();};
    setOptions(filter,labels.filter(([key])=>key!=="reports").map(([key,label])=>[key,label]));
    function update() {
      if (!snapshot) return;
      const phrase=search.value.trim().toLocaleLowerCase("ru");
      const filtered=snapshot.tasks.filter(t => people(t).some(person=>inUnit(person.unit,unit.value) && (!employee.value || person.name===employee.value))
        && (!from.value || (day(t.due) && t.due >= from.value))
        && (!to.value || (day(t.due) && t.due <= to.value))
        && (!phrase || [t.title,t.unit,...people(t).map(p=>p.name)].some(v=>str(v).toLocaleLowerCase("ru").includes(phrase))));
      const total=filtered.length, closed=count(filtered,"closed"), onControl=count(filtered,"active"), pct=total?Math.round(closed/total*100):0;
      get("total").textContent=number.format(total); get("active").textContent=number.format(onControl);
      get("rate").textContent=total?pct+"%":"—"; get("rate-ring").setAttribute("stroke-dasharray",((total?closed/total:0)*250.07)+" 251"); get("rate-ring").style.visibility=closed>0?"visible":"hidden";
      get("done-caption").textContent=number.format(closed)+" из "+number.format(total)+" закрыто";
      const buckets=[["overdue","#ffb5c5"],["working","#bfbdff"],["review_clean","#ffdf97"],["closed","#9de0c9"]].map(([key,color])=>[count(filtered,key),color]);
      const remainder=total-buckets.reduce((sum,[n])=>sum+n,0);if(remainder>0)buckets.push([remainder,"#9c9fb3"]);
      get("stack").replaceChildren(...buckets.filter(([n])=>n>0).map(([n,color])=>{const b=el("i");b.style.width=100*n/total+"%";b.style.background=color;return b;}));
      const focused=document.activeElement;
      const metricFocus=focused?.dataset.metric;
      const unitFocus=focused?.dataset.unit;
      get("kpis").replaceChildren(...dashboardOrder.map(metric => labels.find(([key]) => key === metric)).map(([key,title,tone])=>{
        const b=el("button",undefined,"exec-kpi");
        b.type="button"; b.dataset.tone=tone||"neutral"; b.dataset.metric=key;
        b.setAttribute("aria-pressed", String(filter.value === key));
        const missing=key==="reports" && !snapshot.hasReports;
        b.disabled=missing;
        b.title=missing?"Сроки отчётов не входят в эту сводку":"";
        b.append(el("strong",missing?"—":number.format(count(filtered,key))),el("span",missing?"Отчёты: нет данных":({all:"Все",overdue:"Просрочено",reports:"Отчёты с просрочкой",working:"В работе",review_clean:"На проверке",closed:"Исполнено"}[key]||title)));
        b.onclick=()=>{setRegister(true);filter.value=filter.value===key?"all":key;update();};
        return b;
      }));
      const comparable=snapshot.areas.map(name => ({
        name, late:count(snapshot.tasks.filter(task=>people(task).some(person=>inUnit(person.unit,name))),"overdue"),
      }));
      const maxLate=Math.max(1,...comparable.map(item=>item.late));
      const unitButtons=comparable.map(({name,late}) => {
        const b=el("button",undefined,"exec-area");
        b.type="button"; b.dataset.unit=name;
        b.setAttribute("aria-pressed",String(unit.value===name));
        const line=el("span",undefined,"exec-area-line");
        line.append(el("span",name),el("strong",number.format(late)));
        const track=el("span",undefined,"exec-track");
        track.setAttribute("aria-hidden","true");
        const fill=el("span"); fill.style.width=(100*late/maxLate)+"%";
        track.append(fill); b.append(line,track);
        b.onclick=()=>{
          unit.value=unit.value===name?"":name;
          setPanel("areas",false);
          update();
          get("list-title").focus();
        };
        return b;
      });
      get("areas").replaceChildren(...unitButtons);
      const replacement=metricFocus ? [...get("kpis").children].find(b=>b.dataset.metric===metricFocus)
        : unitFocus ? unitButtons.find(b=>b.dataset.unit===unitFocus) : null;
      replacement?.focus({preventScroll:true});
      visible = filtered.filter(t => matches(t,filter.value,snapshot.today));
      get("count").textContent=number.format(visible.length);
      get("list").replaceChildren(...visible.map(t => makeCard(t,snapshot.today)));
      renderBrief();
      const scopes=[];
      if(unit.value) scopes.push(unit.value);
      if(employee.value) scopes.push(employee.value);
      if(filter.value!=="all") scopes.push(labels.find(([k])=>k===filter.value)?.[1]||"Статус");
      if(from.value) scopes.push("с "+day(from.value));
      if(to.value) scopes.push("по "+day(to.value));
      if(phrase) scopes.push("Поиск: "+search.value.trim());
      get("applied").hidden=!scopes.length;
      get("scope").textContent=scopes.join(" · ");
      get("empty").textContent=from.value && to.value && from.value>to.value
        ? "Начальная дата позже конечной. Измените период."
        : !snapshot.tasks.length ? "Поручений пока нет." : "По выбранным условиям поручений нет.";
      get("empty").hidden=visible.length!==0;
      get("export").hidden=!snapshot.tasks.length;
    }
    function render(data) {
      if ((data?.type !== (useLegacy?"assignments":"execution")) || !Array.isArray(data.tasks)
        || !day(data.today) || !Number.isFinite(Date.parse(data.updated_at))) throw new Error("Invalid response");
      const tasks=data.tasks.filter(t=>t && typeof t==="object");
      const areas=[...new Set([...(Array.isArray(data.units)?data.units.flatMap(memberships):[]),...tasks.flatMap(t=>people(t).flatMap(person=>memberships(person.unit)))].filter(Boolean))].sort((a,b)=>a.localeCompare(b,"ru",{numeric:true}));
      snapshot={...data,tasks,areas,hasReports:tasks.length>0&&tasks.every(t=>Array.isArray(t.reports))};
      setOptions(filter,labels.filter(([key])=>key!=="reports" || snapshot.hasReports).map(([key,label])=>[key,label]));
      setOptions(unit,[["","Все подразделения"], ...areas.map(name=>[name,name])]);
      setOptions(employee,[["","Все"], ...[...new Set(tasks.flatMap(t=>people(t).map(person=>str(person.name))).filter(Boolean))].sort((a,b)=>a.localeCompare(b,"ru")).map(name=>[name,name])]);
      get("fresh").textContent="Обновлено: "+stamp.format(new Date(data.updated_at))+" (ЯНАО)";
      get("status").textContent=""; get("content").hidden=false;
      update();
    }
    function clear() {
      snapshot=null; visible=[];
      setRegister(true);
      setPanel("areas",false); setPanel("search",false);
      screen.querySelector(".exec-more").open=false;
      get("list").replaceChildren();
      get("brief-rows").replaceChildren();
      get("areas").replaceChildren();
      get("kpis").replaceChildren();
      unit.replaceChildren();employee.replaceChildren();search.value="";from.value="";to.value="";
      get("count").textContent="";get("fresh").textContent="";
      get("content").hidden=true;get("export").hidden=true;
    }
    function show(section) {
      const controls=section==="execution";
      okr.hidden=controls;screen.hidden=!controls;
      get("back").setAttribute("aria-current",controls?"false":"page");
      get("open").setAttribute("aria-current",controls?"page":"false");
      if (controls) get("title").focus({preventScroll:true});
    }
    async function open({refresh=false}={}) {
      if (!refresh) show("execution");
      const id=++ticket;
      if (!refresh) clear();
      const status=get("status");
      status.textContent="Загружаю поручения…";
      get("refresh").disabled=true;
      try {
        const response=await request("execution");
        if (id!==ticket) return;
        if (response.status===401) {
          clear();
          status.textContent="Запуск устарел. Закройте и снова откройте мини-приложение.";
        } else if (response.status===403 || response.status===404) {
          clear();
          permitted=false;
          get("open").hidden=true;
          status.textContent=useLegacy?"Ссылка истекла. Откройте свежую через бота.":"Для этого MAX ID нет доступа к дашборду поручений.";
        } else if (response.ok) {
          const data=await response.json();
          if (id!==ticket) return;
          render(data);
          permitted=true; get("open").hidden=false;
        } else {
          status.textContent=snapshot ? "Не удалось обновить. Показаны данные на указанное время." : "Не удалось получить поручения из ДИТейбла. Попробуйте обновить позже.";
        }
      } catch {
        if(id===ticket) status.textContent=snapshot ? "Не удалось обновить. Показаны данные на указанное время." : "Не удалось загрузить поручения. Попробуйте обновить позже.";
      } finally {
        if(id===ticket) get("refresh").disabled=false;
      }
    }
    get("back").onclick=()=>{++ticket;clear();show("okr");if(deep) load();};
    get("open").onclick=()=>open();
    get("refresh").onclick=()=>open({refresh:true});
    [filter,unit,employee,from,to].forEach(input=>input.addEventListener("change",update));
    search.addEventListener("input", update);
    const more=screen.querySelector(".exec-more");
    document.addEventListener("click",event=>{
      if(more.open && !more.contains(event.target)) more.open=false;
    });
    screen.addEventListener("keydown",event=>{
      if(event.key==="Escape" && more.open){
        more.open=false; more.querySelector("summary").focus();
      }
    });

    function renderBrief(){
      const today=snapshot.today;
      const candidates=visible.flatMap((task,index)=>{
        if(!active(task)) return [];
        const taskLate=lateTask(task,today);
        const firstReport=reports(task).filter(r=>lateReport(r,today)).map(r=>r.due).sort()[0];
        if(!taskLate && !firstReport && !day(task.due)) return [];
        const relevant=[taskLate ? task.due : "",firstReport].filter(Boolean).sort()[0]||task.due;
        const reason=taskLate && firstReport ? "Поручение и отчёт просрочены" : taskLate ? "Поручение просрочено" : firstReport ? "Отчёт просрочен" : "Ближайший срок";
        return [{task,index,relevant,reason,late:taskLate||Boolean(firstReport)}];
      }).sort((a,b)=>a.relevant.localeCompare(b.relevant)||a.index-b.index).slice(0,2);
      const buttons=candidates.map(({task,index,relevant,reason,late})=>{
        const b=el("button",undefined,"exec-brief-row");b.type="button";
        const text=el("span",undefined,"exec-brief-copy");
        text.append(el("small",reason,late?"exec-brief-risk":""));
        text.append(el("strong",str(task.title)||"Поручение"));
        text.append(el("span",[str(task.unit), day(relevant)?"срок "+day(relevant):""].filter(Boolean).join(" · ")));
        const arrow=el("span","›","exec-brief-arrow");arrow.setAttribute("aria-hidden","true");b.append(text,arrow);
        b.onclick=()=>{
          setRegister(true);
          const card=get("list").children[index];
          if(card){card.open=true;card.querySelector("summary").focus();}
        };
        return b;
      });
      get("brief-rows").replaceChildren(...(buttons.length?buttons:[el("p","В выбранном списке нет открытых поручений со сроком.")]));
    }
    get("brief-all").onclick=()=>{setRegister(true);get("register-toggle").focus();};
    function setRegister(open){
      get("register").hidden=!open;
      get("brief").hidden=open;
      get("register-toggle").setAttribute("aria-expanded",String(open));
    }
    get("register-toggle").onclick=()=>setRegister(get("register").hidden);
    function setPanel(key,open){
      get(key+"-panel").hidden=!open;
      get(key+"-toggle").setAttribute("aria-expanded",String(open));
    }
    get("areas-toggle").onclick=()=>{const open=get("register").hidden||get("areas-panel").hidden;setRegister(true);setPanel("areas",open);};
    get("search-toggle").onclick=()=>{
      const open=get("register").hidden||get("search-panel").hidden;
      setRegister(true);
      setPanel("search",open);
      if(open) search.focus();
    };
    get("reset").onclick=()=>{
      unit.value=employee.value=search.value=from.value=to.value="";
      filter.value="all";
      update();
      if(get("search-panel").hidden) get("list-title").focus(); else search.focus();
    };
    get("export").onclick=()=>{
      if (!snapshot) return;
      const quote = value => {
        let v = str(value).replace(/\u0000/g,"");
        if (/^[\s\uFEFF]*[=+@-]|^[\t\r\n]/u.test(v)) v="'"+v;
        return '"'+v.replace(/"/g,'""')+'"';
      };
      const rows = [["Поручение","Подразделение","Исполнитель","Срок поручения","Статус","Результат на проверке","Отчёты с просрочкой"],
        ...snapshot.tasks.map(t=>[str(t.title),str(t.unit),people(t).map(person=>str(person.name)).filter(Boolean).join(", "),day(t.due),taskStatus(t,snapshot.today),isReview(t)?"Да":"",snapshot.hasReports?String(lateReports(t,snapshot.today)):"Нет данных"])];
      const url=URL.createObjectURL(new Blob(["\uFEFF"+rows.map(row=>row.map(quote).join(";")).join("\r\n")],{type:"text/csv;charset=utf-8"}));
      const link=el("a");link.href=url;link.download="Статусы поручений.csv";document.body.append(link);link.click();link.remove();
      window.setTimeout(()=>URL.revokeObjectURL(url),2000);
    };

    if(deep) {
      // A manager opening the chat shortcut sees the same protected directory
      // and snapshot. Other existing users still use the original signed view.
      const controller=new AbortController();
      const timer=window.setTimeout(()=>controller.abort(),3500);
      request("execution_access",controller.signal).then(async response=>{
        if(response.ok && accessEnvelope(await response.json())) useLegacy=false;
      }).catch(()=>{}).finally(()=>{
        window.clearTimeout(timer);
        permitted=!useLegacy;
        nav.hidden=false;
        void open();
      });
    }
    else {
      let checking=false, okrReady=false, attempted=false;
      const notice=get("access-notice"), retry=get("access-retry");
      async function loadAccess() {
        if(checking || permitted) return;
        checking=true;
        attempted=true;
        notice.hidden=true;
        for(const delay of [0,650,1800]) {
          if(delay) await new Promise(resolve=>window.setTimeout(resolve,delay));
          const controller=new AbortController();
          const timer=window.setTimeout(()=>controller.abort(),5500);
          try {
            const response=await request("execution_access",controller.signal);
            if(response.status===403 || response.status===401 || response.status===404) {
              checking=false;
              return;
            }
            if(response.ok) {
              if(accessEnvelope(await response.json())) {
                permitted=true;
                nav.hidden=false;
                checking=false;
                return;
              }
            }
          } catch {
            // A transient connection failure must not permanently hide an authorized section.
          } finally {
            window.clearTimeout(timer);
          }
        }
        checking=false;
        if(okrReady) notice.hidden=false;
      }
      document.addEventListener("sgsn-okr-ready",()=>{
        okrReady=true;
        if(!attempted) void loadAccess();
      },{once:true});
      retry.addEventListener("click",()=>void loadAccess());
      // The assignment dashboard does not depend on working OKR data.
      window.setTimeout(()=>{if(!attempted) void loadAccess();},850);
    }

  }

  if (document.readyState==="loading") document.addEventListener("DOMContentLoaded",init,{once:true});
  else init();
})();
