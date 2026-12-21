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
    ["overdue", "Просрочено поручений", "risk"], ["reports", "Просрочено отчётов", "risk"], ["closed", "Закрыто", "done"],
  ];
  const dashboardOrder = ["overdue", "reports"];
  const number = new Intl.NumberFormat("ru");
  const stamp = new Intl.DateTimeFormat("ru", { dateStyle: "short", timeStyle: "short", timeZone: "Asia/Yekaterinburg" });
  const str = value => typeof value === "string" ? value : "";
  const day = value => /^\d{4}-\d{2}-\d{2}$/.test(str(value)) ? value.split("-").reverse().join(".") : "";
  const area = value => str(value).split(" / ", 1)[0].trim();
  const reports = t => Array.isArray(t.reports) ? t.reports.filter(r => r && typeof r === "object") : [];
  const active = t => t.state === "В работе";
  const isReview = t => active(t) && reports(t).some(r => r.review === "На проверке");
  const past = (due,today) => Boolean(day(due)) && due < today;
  const lateTask = (t,today) => active(t) && past(t.due,today);
  const lateReport = (r,today) => past(r.due,today) && (r.review === "На доработке" || (!day(r.submitted) && (!r.review || r.review === "Ожидается")));
  const lateReports = (t,today) => active(t) ? reports(t).filter(r => lateReport(r,today)).length : 0;
  const matches = (t,k,today) => ({
    all: () => true, active: () => active(t), review: () => isReview(t),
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
    const meta=[str(task.unit),str(task.employee),day(task.due)?"до "+day(task.due):""].filter(Boolean).join(" · ");
    if(meta) summary.append(el("span",meta,"exec-row-meta"));
    const tone = lateTask(task,today) ? " exec-risk" : isReview(task) ? " exec-review" : task.state === "Закрыто" ? " exec-done" : "";
    summary.append(el("span",taskStatus(task,today),"exec-state"+tone));
    details.append(summary);
    facts(details, [
      ["Поставлено", day(task.issued)], ["Ожидаемый результат", str(task.expected)], ["Комментарий исполнителя", str(task.comment)],
    ]);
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

  function init() {
    const nav=get("nav"), screen=get("screen"), okr=document.querySelector("main.wrap:not(#exec-screen)");
    if (!nav || !screen || !okr) return;
    okr.before(nav);
    const initData = window.WebApp?.initData;
    if (typeof initData !== "string" || !initData) return;
    const meta=document.querySelector('meta[name="okr-dashboard-function"]');
    if (!meta?.content) return;
    const deep = new URLSearchParams(initData).get("start_param") === "execution";
    const path = new URL(meta.content);
    const request = name => {
      const url = new URL(path);
      url.searchParams.set("view",name);
      return fetch(url.href, {
        method:"POST", headers:{"Content-Type":"text/plain;charset=UTF-8"}, body:initData,
        cache:"no-store", credentials:"omit", redirect:"error", referrerPolicy:"no-referrer",
      });
    };
    let snapshot=null, visible=[], ticket=0, permitted=false;
    const count = (rows, key) => key === "reports" ? rows.reduce((a,t)=>a+lateReports(t,snapshot.today),0)
      : rows.filter(t => matches(t,key,snapshot.today)).length;
    const filter=get("filter"), unit=get("unit"), employee=get("employee"), search=get("search");
    const from=get("from"), to=get("to");
    setOptions(filter,labels.map(([key,label])=>[key,label]));
    function update() {
      if (!snapshot) return;
      const phrase=search.value.trim().toLocaleLowerCase("ru");
      const filtered=snapshot.tasks.filter(t => (!unit.value || area(t.unit) === unit.value)
        && (!employee.value || t.employee === employee.value)
        && (!from.value || (day(t.due) && t.due >= from.value))
        && (!to.value || (day(t.due) && t.due <= to.value))
        && (!phrase || [t.title,t.unit,t.employee].some(v=>str(v).toLocaleLowerCase("ru").includes(phrase))));
      const focused=document.activeElement;
      const metricFocus=focused?.dataset.metric;
      const unitFocus=focused?.dataset.unit;
      get("kpis").replaceChildren(...dashboardOrder.map(metric => labels.find(([key]) => key === metric)).map(([key,title,tone])=>{
        const b=el("button",undefined,"exec-kpi");
        b.type="button"; b.dataset.tone=tone||"neutral"; b.dataset.metric=key;
        b.setAttribute("aria-pressed", String(filter.value === key));
        b.append(el("strong",number.format(count(filtered,key))),el("span",title));
        b.onclick=()=>{setRegister(true);filter.value=filter.value===key?"all":key;update();};
        return b;
      }));
      const comparable=snapshot.areas.map(name => ({
        name, late:count(snapshot.tasks.filter(task=>area(task.unit)===name),"overdue"),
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
      if (data?.type !== "execution" || !Array.isArray(data.tasks) || !Array.isArray(data.units)
        || !day(data.today) || !Number.isFinite(Date.parse(data.updated_at))) throw new Error("Invalid response");
      const tasks=data.tasks.filter(t=>t && typeof t==="object");
      const areas=[...new Set([...data.units.map(area), ...tasks.map(t=>area(t.unit))].filter(Boolean))].sort((a,b)=>a.localeCompare(b,"ru",{numeric:true}));
      snapshot={...data,tasks,areas};
      setOptions(unit,[["","Все"], ...areas.map(name=>[name,name])]);
      setOptions(employee,[["","Все"], ...[...new Set(tasks.map(t=>str(t.employee)).filter(Boolean))].sort((a,b)=>a.localeCompare(b,"ru")).map(name=>[name,name])]);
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
          status.textContent="Запуск устарел. Закройте мини-приложение и откройте его снова в MAX.";
        } else if (response.status===403) {
          clear();
          permitted=false;
          get("open").hidden=true;
          status.textContent="Этот раздел доступен только руководителям с назначенным доступом.";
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
    get("back").onclick=()=>{++ticket;clear();show("okr");if(!permitted)nav.hidden=true;};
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
      const rows = [["Поручение","Подразделение","Исполнитель","Срок поручения","Статус","Результат на проверке","Просрочено отчётов"],
        ...snapshot.tasks.map(t=>[str(t.title),str(t.unit),str(t.employee),day(t.due),taskStatus(t,snapshot.today),isReview(t)?"Да":"",String(lateReports(t,snapshot.today))])];
      const url=URL.createObjectURL(new Blob(["\uFEFF"+rows.map(row=>row.map(quote).join(";")).join("\r\n")],{type:"text/csv;charset=utf-8"}));
      const link=el("a");link.href=url;link.download="Статусы поручений.csv";document.body.append(link);link.click();link.remove();
      window.setTimeout(()=>URL.revokeObjectURL(url),2000);
    };

    if (deep) {
      nav.hidden=false;get("open").hidden=true;open();
    } else {
      request("execution_access").then(async r=>r.ok ? r.json() : null).then(data=>{
        if (data?.allowed===true) {permitted=true;nav.hidden=false;}
      }).catch(()=>{});
    }
  }

  if (document.readyState==="loading") document.addEventListener("DOMContentLoaded",init,{once:true});
  else init();
})();
