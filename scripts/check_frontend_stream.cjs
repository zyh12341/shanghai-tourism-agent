// Isolated headless browser software test; never uses the user's browser profile.
const fs=require('node:fs');
const path=require('node:path');
const childProcess=require('node:child_process');
const root=path.resolve(__dirname,'..');
const folder=path.join(root,'reports','performance');
const profile=path.join(folder,'headless_test_profile');
const chrome='C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
let browser,socket,sequence=0;
const pending=new Map();
const abortAfterFirst=process.argv.includes('--abort-after-first');
async function main(){
 fs.mkdirSync(profile,{recursive:true});
 const portFile=path.join(profile,'DevToolsActivePort');
 if(fs.existsSync(portFile))fs.unlinkSync(portFile);
 browser=childProcess.spawn(chrome,['--headless=new','--remote-debugging-port=0','--user-data-dir='+profile,
  '--no-first-run','--no-default-browser-check','--disable-extensions','--disable-background-networking','about:blank'],
  {windowsHide:true,stdio:'ignore'});
 for(let n=0;n<200&&!fs.existsSync(portFile);n++)await delay(50);
 const port=fs.readFileSync(portFile,'utf8').split(/\r?\n/)[0];
 const pages=await(await fetch('http://127.0.0.1:'+port+'/json/list')).json();
 socket=new WebSocket(pages.find(page=>page.type==='page').webSocketDebuggerUrl);
 await new Promise((resolve,reject)=>{socket.onopen=resolve;socket.onerror=reject;});
 socket.onmessage=event=>{const data=JSON.parse(event.data);if(data.id&&pending.has(data.id)){const {resolve,reject}=pending.get(data.id);pending.delete(data.id);data.error?reject(Error(data.error.message)):resolve(data.result);}};
 const send=(method,params={})=>new Promise((resolve,reject)=>{const id=++sequence;pending.set(id,{resolve,reject});socket.send(JSON.stringify({id,method,params}));});
 const evaluate=async expression=>(await send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true})).result.value;
 if(process.argv.includes('--demo')){
  const assert=require('node:assert/strict');
  await send('Emulation.setDeviceMetricsOverride',{width:1200,height:860,deviceScaleFactor:1,mobile:false});
  await send('Page.navigate',{url:process.env.DEMO_URL || 'http://127.0.0.1:8001/'});
  for(let n=0;n<100;n++){
   if(await evaluate("document.getElementById('send')?.disabled===false")) break;
   await delay(70);
  }
  assert.ok(await evaluate("document.querySelector('#health').dataset.mode==='offline'"));
  const capture=async name=>fs.writeFileSync(path.join(root,'docs',name+'.png'),Buffer.from((await send('Page.captureScreenshot',{format:'png'})).data,'base64'));
  if(await evaluate("document.documentElement.lang==='en'")) await evaluate("document.getElementById('locale').click()");
  assert.ok(await evaluate("document.title.includes('上海漫游')"));
  await capture('home');
  await evaluate("document.getElementById('locale').click()");
  assert.ok(await evaluate("document.documentElement.lang==='en' && document.title.includes('Shanghai Guide')"));
  await capture('english');
  await send('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});
  assert.ok(await evaluate("document.documentElement.scrollWidth<=innerWidth"));
  await capture('mobile');
  for (const i of [0,2]){
   await evaluate("document.getElementById('locale').click()");
   await evaluate("document.querySelectorAll('nav button')["+i+"].click();document.querySelector('#send').click()");
   for(let n=0;n<100;n++){
    if(await evaluate("document.querySelector('#progress')?.dataset.en==='Completed'")) break;
    await delay(50);
   }
   await evaluate("document.querySelector('#sources summary').click()");
   assert.ok(await evaluate("document.querySelector('#sources details').open"));
   if(i===0) assert.ok(await evaluate("document.querySelector('#answer').textContent.includes('复兴岛')"));
   assert.ok(await evaluate("document.querySelector('#sources a')?.href.startsWith('https://www.shanghai.gov.cn/')"));
  }
  assert.ok(await evaluate("document.querySelectorAll('.turn').length===2 && document.querySelector('#answer').textContent.includes('8 km')"));
  await evaluate("document.querySelector('#reset').click()");
  assert.ok(await evaluate("!document.querySelector('.turn')"));
  console.log('Demo desktop/mobile, two turns, English, citations and reset passed');
  await send('Browser.close').catch(()=>{});
  return;
 }
 await send('Page.navigate',{url:'http://127.0.0.1:8017/'});
 for(let n=0;n<200;n++){
  if(await evaluate("!document.getElementById('send')?.disabled && document.readyState==='complete' && Boolean(document.getElementById('send'))"))break;
  await delay(50);
 }
 await evaluate("if(document.documentElement.lang!=='en')document.getElementById('locale').click();document.getElementById('send').click(); true");
 const start=performance.now(),samples=[];let aborted=false;
 for(let n=0;n<1000;n++){
  const state=await evaluate("({length:document.getElementById('answer').textContent.length,progress:document.getElementById('progress').textContent,completion:document.getElementById('completion').textContent,sources:document.getElementById('sources').children.length,answer:document.getElementById('answer').textContent})");
  samples.push({at:(performance.now()-start)/1000,...state});
  if(abortAfterFirst&&!aborted&&state.length>0&&!state.progress.includes('Completed')){await evaluate("document.getElementById('stop').click(); true");aborted=true;}
  if(state.progress.includes('Completed')||state.completion.includes('Incomplete')||state.progress.includes('failed'))break;
  await delay(100);
 }
 const final=samples[samples.length-1];
 const earlier=samples.filter(s=>s.length>0&&!s.progress.includes('Completed'));
 const record={browser:'isolated_headless_chrome',real_llm:true,real_dify:false,knowledge:'fictional_fixture',intent_parser:'fixed_fixture_for_ui_isolation',samples,
  completed:final.progress.includes('Completed'),visible_before_complete:earlier.length>0,
  no_internal_task_markers:!final.answer.includes('task_'),source_cards:final.sources,
  source_cards_deduplicated:final.sources===3,final_answer:final.answer};
 record.client_aborted=aborted;record.partial_preserved=final.length>0;record.incomplete_notice=final.completion.includes('Incomplete');
 const suffix=abortAfterFirst?'_INTERRUPTED':'';
 fs.writeFileSync(path.join(folder,'FRONTEND_STREAM_CHECK'+suffix+'.json'),JSON.stringify(record,null,2),'utf8');
 const screenshot=await send('Page.captureScreenshot',{format:'png',captureBeyondViewport:true});
 fs.writeFileSync(path.join(folder,'FRONTEND_STREAMING'+suffix+'.png'),Buffer.from(screenshot.data,'base64'));
 console.log(JSON.stringify({completed:record.completed,visible_before_complete:record.visible_before_complete,source_cards:record.source_cards,no_internal_task_markers:record.no_internal_task_markers,client_aborted:aborted,incomplete_notice:record.incomplete_notice,samples:samples.length,total_time:final.at}));
 await send('Browser.close').catch(()=>{});
}
main().catch(error=>{console.error(error.message);process.exitCode=1;}).finally(()=>{
 if(socket)socket.close();
 if(browser&&!browser.killed)browser.kill();
});

