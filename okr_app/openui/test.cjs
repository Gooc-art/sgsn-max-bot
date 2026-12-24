const assert=require("node:assert/strict"),path=require("node:path"),fs=require("node:fs");
const { chromium }=require('playwright');
const {execFileSync}=require('node:child_process');
const root=path.join(__dirname,'.preview');fs.mkdirSync(root,{recursive:true});
execFileSync('python3',[path.join(__dirname,'build.py'),path.join(root,'candidate.html'),'--endpoint','https://functions.yandexcloud.net/testonly']);
const loc=require('node:url').pathToFileURL(path.resolve(root,'candidate.html')).href;
const okr={updated_at:'2026-12-24T08:00:00+05:00',quality:{awarded:13,target:100,records:[{title:'Пример объекта',description:'Демонстрационная запись',status:'Выдан',tone:'good'}]},orders:{issued:37,refusals:4,quarters:[1,2,3,31],records:[{title:'Объект А',description:'Демонстрационная запись',status:'Выдано',tone:'good'}]},builders:{perfect:2,rated:12,records:[]},oversight:{objects:99,prescriptions:21,controlled_persons:65}};
const ass={type:'execution',updated_at:okr.updated_at,today:'2026-12-24',units:['1-ТУ','2-ТУ','3-ТУ','4-ТУ','1-ТУ / Отдел 1','Самостоятельный отдел','Управление / Группа'],tasks:[
 {title:'Проверить комплект документов',unit:'1-ТУ',due:'2026-12-20',state:'В работе',mode:'Каждый за свою часть',participants:[{name:'Исполнитель А',unit:'1-ТУ / Отдел 1',role:'Ответственный',status:'В работе'},{name:'Исполнитель Б',unit:'2-ТУ',role:'Соисполнитель',status:'Готово к проверке'}],reports:[{kind:'Итоговый',due:'2026-12-20',review:'Ожидается'}]},
 {title:'Подготовить сводку к совещанию',title_source:'expected',unit:'Самостоятельный отдел',due:'2026-12-26',state:'В работе',mode:'Один отчёт на всех',employee:'Исполнитель В',reports:[{kind:'Итоговый',due:'2026-12-25',review:'На проверке',submitted:'2026-12-24'}]}]};
const stub='auth_date=1&hash=MOCK_TEST';
(async()=>{
 const executablePath=process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined;
 const b=await chromium.launch({executablePath,args:['--disable-dev-shm-usage']});
 try{
 for(const [w,mode,motion] of [[320,'manager','reduce'],[390,'manager','no-preference'],[768,'manager','reduce'],[1280,'manager','no-preference'],[390,'member','reduce'],[390,'transient','reduce']]){
  const p=await b.newPage({viewport:{width:w,height:850},deviceScaleFactor:1,reducedMotion:motion,hasTouch:w<=390});p.setDefaultTimeout(8000);
  const hits=[],errors=[];p.on('pageerror',e=>errors.push(String(e)));
  await p.route('https://st.max.ru/js/max-web-app.js',r=>r.fulfill({body:'window.WebApp={initData:'+JSON.stringify(stub)+'}',contentType:'application/javascript'}));
  await p.route(/https:\/\/(storage\.yandexcloud\.net|functions\.yandexcloud\.net)\//,r=>{
   const url=new URL(r.request().url()),view=url.searchParams.get('view');hits.push({view,method:r.request().method(),body:r.request().postData()});
   return r.fulfill({status:mode==='member'&&view?403:mode==='transient'&&view==='execution_access'&&hits.filter(x=>x.view===view).length===1?503:200,headers:{'access-control-allow-origin':'*'},contentType:'application/json',body:JSON.stringify(view==='execution'?ass:view==='execution_access'?{type:'execution_access',allowed:true}:okr)});
  });
  await p.route('**/*',r=>/^https?:/.test(r.request().url())&&!/^https:\/\/(storage\.yandexcloud\.net|functions\.yandexcloud\.net|st\.max\.ru)\//.test(r.request().url())?r.abort():r.fallback());
  await p.goto(loc);await p.locator('#dashboard').waitFor();
  assert.equal(await p.locator('#signal-okr-heading').textContent(),'OKR');assert.equal(await p.locator('#orders-ratio').textContent(),'90%');assert.equal(await p.locator('#orders-value').textContent(),'37');assert.equal(await p.locator('#refusals').textContent(),'4');
  await p.locator('.quarter-button').nth(1).click();assert.match(await p.locator('#quarter-readout').textContent(),/^2II/);
  await p.locator('.quarter-button').nth(1).press('ArrowRight');assert.match(await p.locator('#quarter-readout').textContent(),/^3III/);
  await p.locator('.quarter-button').nth(3).click();
  const a=await p.locator('.quarter-button').nth(0).boundingBox(),z=await p.locator('.quarter-button').nth(3).boundingBox();
  await p.mouse.move(a.x+a.width/2,a.y+a.height/2);await p.mouse.down();await p.mouse.move(z.x+z.width/2,z.y+z.height/2,{steps:10});await p.mouse.up();assert.match(await p.locator('#quarter-readout').textContent(),/^31IV/);
  if(w===390&&mode==='manager')await p.screenshot({path:path.join(root,'okr-mobile.png'),fullPage:true});
  if(w===1280)await p.screenshot({path:path.join(root,'okr-desktop.png'),fullPage:true});
  await p.locator('[data-section=orders]').click();assert(await p.locator('#detail').isVisible());await p.locator('#detail .close').press('Enter');assert(await p.locator('#detail').isHidden());
  if(mode==='member'){await p.waitForTimeout(500);assert(await p.locator('#exec-nav').isHidden());assert(!hits.some(x=>x.view==='execution'))}
  else{
   await p.locator('#exec-nav').waitFor();await p.locator('#exec-open').click();await p.locator('#exec-list details').first().waitFor();
   assert.equal(await p.locator('#exec-kpis button[data-metric=overdue] strong').textContent(),'1');
   assert.equal(await p.locator('#exec-kpis button[data-metric=reports] strong').textContent(),'1');
   assert.equal(await p.locator('#exec-total').textContent(),'2');assert.equal(await p.locator('#exec-active').textContent(),'2');assert.equal(await p.locator('#exec-rate').textContent(),'0%');assert.equal(await p.locator('#exec-list details').count(),2);
   if(w===390&&mode==='manager')await p.screenshot({path:path.join(root,'exec-mobile.png'),fullPage:true});
   if(w===1280)await p.screenshot({path:path.join(root,'exec-desktop.png'),fullPage:true});
   await p.locator('.exec-more > summary').click();await p.locator('.filter-sheet').waitFor();
   assert(await p.locator('.filter-sheet').evaluate(e=>e.matches(':modal')));
   const options=await p.locator('#exec-unit option').allTextContents();assert(options.includes('4-ТУ')&&options.includes('Самостоятельный отдел')&&options.includes('Управление / Группа'));
   await p.locator('#exec-unit').selectOption('Самостоятельный отдел');assert.equal(await p.locator('#exec-list details').count(),1);
   if(w===390&&mode==='manager'){await p.waitForTimeout(300);await p.screenshot({path:path.join(root,'filter-mobile.png'),fullPage:false});}
   assert.equal(await p.locator('#exec-total').textContent(),'1');await p.locator('.sheet-apply').click();assert(await p.locator('.filter-sheet').isHidden());
   await p.locator('#exec-reset').click();assert.equal(await p.locator('#exec-list details').count(),2);
   await p.locator('#exec-list details').first().locator('summary').press('Enter');assert.equal(await p.locator('#exec-list details').first().locator('.depth-participants li').count(),2);
   await p.locator('#exec-register-toggle').click();assert(await p.locator('#exec-brief').isVisible());
   await p.locator('#exec-register-toggle').click();await p.locator('#exec-back').click();assert(await p.locator('#dashboard').isVisible());
   assert(hits.some(h=>h.method==='POST'&&h.view==='execution'&&h.body===stub));
  }
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'horizontal overflow '+w);
  assert.deepEqual(errors,[]);console.log('PASS',w,mode,motion);await p.close();
 }
 }finally{await b.close()}
})().catch(err=>{console.error(err);process.exit(1)});
