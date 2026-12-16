const {chromium}=require('playwright');
const assert=require('assert'),fs=require('fs'),path=require('path');
module.exports=async function regression(base,mode,out){
 const browser=await chromium.launch({channel:'msedge',headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000},serviceWorkers:'block'}),errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base);await page.locator('#authSwitch').click();await page.locator('#displayName').fill('Александр');await page.locator('#username').fill('regression'+Date.now());await page.locator('#password').fill('Testpass123!');await page.locator('#authSubmit').click();await page.locator('#workspace').waitFor({state:'visible'});
  const records=await page.evaluate(async()=>{const headers={'Content-Type':'application/json',Authorization:'Bearer '+localStorage.getItem('taskflow_full_token')};const tasks=[];for(const title of ['Проверить форму задачи','Проверить мобильную навигацию']){const r=await fetch('/api/tasks',{method:'POST',headers,body:JSON.stringify({title})});if(!r.ok)throw new Error(await r.text());tasks.push(await r.json());}return tasks;});
  await page.reload();await page.locator('.task-card').first().waitFor();
  const first=records[0],second=records[1],status=page.locator(`[data-status-task="${first.id}"]`);
  const failurePath=`**/api/tasks/${first.id}/status`;
  await page.route(failurePath,r=>r.fulfill({status:503,json:{detail:'Тестовая недоступность сервера'}}));
  await status.selectOption('В работе');await page.locator('#toast').getByText('Тестовая недоступность сервера').waitFor();
  await page.waitForFunction(()=>!document.querySelector('[data-status-task]')?.disabled);
  const selected=await status.inputValue();
  const persisted=await page.evaluate(async id=>fetch('/api/tasks/'+id,{headers:{Authorization:'Bearer '+localStorage.getItem('taskflow_full_token')}}).then(r=>r.json()),first.id);
  const rollback=selected==='Новая'&&persisted.status==='Новая';
  await page.screenshot({path:path.join(out,mode+'-status.png'),animations:'disabled'});
  if(mode==='after')await page.locator(`[data-task="${first.id}"]`).screenshot({path:path.join(out,'after-status-card.png'),animations:'disabled'});
  await page.unroute(failurePath);await page.reload();await page.locator('.task-card').first().waitFor();
  let release,started,finished;
  const gate=new Promise(r=>release=r),held=new Promise(r=>started=r),done=new Promise(r=>finished=r);
  await page.route(`**/api/tasks/${first.id}`,async route=>{const response=await route.fetch();started();await gate;await route.fulfill({response});finished();});
  await page.getByRole('button',{name:first.title,exact:true}).click();await held;
  await page.getByRole('button',{name:second.title,exact:true}).click();await page.locator('#taskDialog').waitFor({state:'visible'});assert.equal(await page.locator('#taskTitle').inputValue(),second.title);
  const delivered=page.waitForEvent('requestfinished',r=>new URL(r.url()).pathname===`/api/tasks/${first.id}`);
  release();await done;await delivered;
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  const actual=await page.locator('#taskTitle').inputValue(),latest=actual===second.title;
  if(mode==='after'){const dialog=await page.locator('#taskDialog').boundingBox(),field=await page.locator('#taskTitle').boundingBox();await page.screenshot({path:path.join(out,'after-race.png'),clip:{x:dialog.x,y:dialog.y,width:dialog.width,height:field.y+field.height-dialog.y+12},animations:'disabled'});}
  const result={statusRollback:{pass:rollback,displayed:selected,persisted:persisted.status},latestTaskResponse:{pass:latest,expected:second.title,actual},javascriptErrors:errors};
  fs.writeFileSync(path.join(out,mode+'-regression.json'),JSON.stringify(result,null,2));
  console.log(JSON.stringify(result));
  if(mode==='after'){assert(rollback,'Rejected status change must restore saved status');assert(latest,'A late response must not replace the latest task');assert.deepEqual(errors,[]);}
  else{assert(!rollback,'Expected to reproduce the status display bug');assert(!latest,'Expected to reproduce the stale response bug');}
 }finally{await browser.close();}
};
if(require.main===module)module.exports(process.env.TASKFLOW_URL||'http://localhost:3001','after',__dirname).catch(error=>{console.error(error);process.exitCode=1;});
