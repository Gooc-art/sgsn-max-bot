"use strict";
const assert=require("node:assert/strict"), fs=require("node:fs/promises"), path=require("node:path");
const { chromium }=require(process.env.PLAYWRIGHT_MODULE||"playwright");
const file=async name=>fs.readFile(path.join(__dirname,name),"utf8");
async function main() {
  const pageHtml=await file("../okr-candidate.html");
  const pageUrl="https://sgsnsudservice.storage.yandexcloud.net/okr.html";
  const data={type:"execution",updated_at:"2026-12-20T11:00:00Z",today:"2026-12-20",
    units:["1-ТУ","2-ТУ","3-ТУ","4-ТУ"],
    tasks:[
      {id:"test-1",title:'=задание <img src=x>',unit:"1-ТУ / Отдел",employee:"Тестовый сотрудник",state:"В работе",progress:"Готово к проверке",due:"2026-12-25",expected:"Готовый результат",
        reports:[{kind:"Промежуточный",review:"Ожидается",due:"2026-12-18"},{kind:"Итоговый",review:"На доработке",due:"2026-12-19",submitted:"2026-12-18",remark:"Уточнить число"}]},
      {id:"test-2",title:"Второй пример",unit:"2-ТУ",employee:"Второй сотрудник",state:"Закрыто",due:"2026-12-15",
        reports:[{kind:"Итоговый",review:"Принят",due:"2026-12-15",submitted:"2026-12-15"}]},
    ]};
  const b=await chromium.launch({executablePath:process.env.CHROMIUM||"/usr/bin/chromium",args:["--no-sandbox"]});
  try {
    async function open(cfg) {
      const p=await b.newPage({viewport:{width:375,height:720},acceptDownloads:true});
      const requests=[];
      await p.route("**/*",route=>{
        const req=route.request(), url=new URL(req.url());
        if (url.href===pageUrl) return route.fulfill({contentType:"text/html; charset=utf-8",body:pageHtml});
        if(url.hostname==="st.max.ru") return route.fulfill({contentType:"application/javascript",body:cfg.launch?"window.WebApp={initData:"+JSON.stringify(cfg.launch)+"};":""});
        if(url.hostname==="functions.yandexcloud.net") {
          const view=url.searchParams.get("view");
          requests.push({view,body:req.postData(),method:req.method()});
          return route.fulfill({contentType:"application/json",status:view?(cfg.status||200):403,headers:{"access-control-allow-origin":new URL(pageUrl).origin},
            body:JSON.stringify(view==="execution_access"?{allowed:true}:data)});
        }
        return route.abort();
      });
      const errors=[];p.on("pageerror",error=>errors.push(String(error)));
      await p.goto(pageUrl);
      return {p,requests,errors};
    }
    const a=await open({launch:"auth_date=1797764400&user=test&hash=example"});
    await a.p.locator("#exec-open").waitFor();
    assert.equal(a.requests.filter(x=>x.view==="execution").length,0,"no private rows accessed from OKR until selection");
    assert.equal(a.requests.find(x=>x.view==="execution_access").method,"POST");
    await a.p.locator("#exec-open").click();
    await a.p.locator("#exec-list details").first().waitFor();
    assert.equal(await a.p.locator("#exec-areas button").count(),4,"all configured TUs including zeroes");
    assert.equal(await a.p.locator(".exec-kpi").filter({hasText:"Просрочено поручений"}).locator("strong").textContent(),"0");
    assert.equal(await a.p.locator(".exec-kpi").filter({hasText:"Просрочено отчётов"}).locator("strong").textContent(),"2");
    await a.p.locator(".exec-more > summary").click();
    await a.p.locator(".exec-filter-toggle summary").click();
    await a.p.locator("#exec-from").fill("2026-12-20");
    assert.equal(await a.p.locator("#exec-list details").count(),1,"date range filters inclusive due date");
    await a.p.locator("#exec-from").fill("");
    await a.p.locator(".exec-more > summary").click();
    const metric=a.p.locator(".exec-kpi").filter({hasText:"Просрочено отчётов"});
    await metric.press("Enter");
    assert.equal(await metric.evaluate(x=>x===document.activeElement),true,"retains keyboard focus");
    assert.equal(await a.p.locator("#exec-areas .exec-area-line strong").allTextContents().then(x=>x.join(",")),"0,0,0,0");
    await a.p.locator(".exec-more > summary").click();
    await a.p.locator("#exec-refresh").click();
    await a.p.locator("#exec-refresh:enabled").waitFor();
    await a.p.locator(".exec-more > summary").click();
    assert.equal(await a.p.locator("#exec-filter").inputValue(),"reports","refresh retains selection");
    assert.equal(await a.p.locator("#exec-list details").count(),1);
    await a.p.locator("#exec-list summary").first().click();
    assert.equal(await a.p.getByText("Уточнить число").isVisible(),true);
    assert.equal(await a.p.locator("#exec-list img").count(),0);
    await a.p.locator(".exec-more > summary").click();
    const dl=a.p.waitForEvent("download");
    await a.p.locator("#exec-export").click();
    const d=await dl;
    const csv=await fs.readFile(await d.path(),"utf8");
    assert(csv.includes('"\'=задание <img src=x>"')&&csv.includes("Второй пример"),"CSV sanitizes formula and includes all, regardless of filter");
    await a.p.locator(".exec-more > summary").click();
    await a.p.locator("#exec-back").click();
    assert(await a.p.locator("main.wrap:not(#exec-screen)").isVisible());
    assert.equal(await a.p.locator("#exec-list details").count(),0,"on return sensitive rows removed");
    assert.equal(a.errors.length,0);
    await a.p.close();
    const no=await open({launch:"auth_date=1797764400&user=test&hash=example",status:403});
    assert(!(await no.p.locator("#exec-nav").isVisible()));
    assert.equal(no.requests.filter(x=>x.view==="execution").length,0);
    await no.p.close();
    const deep=await open({launch:"auth_date=1797764400&start_param=execution&user=test&hash=example",status:403});
    await deep.p.getByText("Этот раздел доступен только руководителям с назначенным доступом.").waitFor();
    assert(!(await deep.p.locator("#exec-list").isVisible()));
    assert(!(await deep.p.locator("main.wrap:not(#exec-screen)").isVisible()));
    await deep.p.close();
    const yes=await open({launch:"auth_date=1797764400&start_param=execution&user=test&hash=example"});
    await yes.p.locator("#exec-list details").first().waitFor();
    assert.equal(yes.requests.find(x=>x.view==="execution").body,"auth_date=1797764400&start_param=execution&user=test&hash=example");
    const dimensions=await yes.p.evaluate(()=>({w:document.documentElement.clientWidth,scroll:document.documentElement.scrollWidth}));
    assert.equal(dimensions.w,dimensions.scroll);
    assert.equal(yes.errors.length,0);
    if(process.env.EXEC_PREVIEW) await yes.p.screenshot({path:process.env.EXEC_PREVIEW,fullPage:true});
    await yes.p.close();
    const anonymous=await open({});
    assert.equal(anonymous.requests.length,0);
    assert(!(await anonymous.p.locator("#exec-nav").isVisible()));
    console.log("OK: 5 MAX launch/access cases, zero-TU display, separate overdue counts, details, CSV sanitization, 375px layout");
  } finally {await b.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
