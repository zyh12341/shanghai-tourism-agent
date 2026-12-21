const $ = id => document.getElementById(id);
const form = document.querySelector('form');
const uid = () => Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
const user = uid();
let session = uid(), controller, ready = false;
function add(parent, tag, text = '', cls = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = cls;
  parent.append(node);
  return node;
}
let en = false, statusKey = 'connecting';
const t = (zh, english) => en ? english : zh;
const statuses = {
  waiting_dify:['知识库正在连接，连接后即可提问…','Connecting to the travel database…'],
  starting_agent:['旅行助手正在启动，稍后即可提问…','Starting the travel assistant…'],
  connecting:['正在连接服务…','Connecting…'], offline:['离线演示 · 三条示例线路','Offline demo · Three routes'],
  mock:['模拟测试','Mock mode'], model:['模型未配置','Model unavailable'],
  sample:['AI 问答 · 三条示例线路','AI assistant · Three sample routes'],
  live:['上海文旅知识库','Shanghai travel knowledge base'],
  missing:['知识库未配置','Knowledge base unavailable'], error:['连接失败，请刷新重试','Connection failed. Please reload.']
};
const routes = [
  ['杨浦','Yangpu','复兴岛出发，玩两天','Two days from Fuxing Island','Plan two days in Yangpu including Fuxing Island and the chocolate theatre.'],
  ['金山','Jinshan','带娃去郊野撒欢','A family day in the countryside','Where can I take my kids in Jinshan?'],
  ['浦东','Pudong','串起四座公园的漫步','A walk through four parks','Plan a park walk in Pudong. How far is it?']
];
const topics = [
  ['景点','Sights','豫园在哪里？','Where is Yu Garden?'],
  ['非遗','Heritage','上海绒绣是什么非遗项目？','What is Shanghai woolen embroidery?'],
  ['餐饮','Food','打浦桥附近有哪些本帮菜餐厅？','Where can I try local cuisine near Dapuqiao?'],
  ['住宿','Hotels','外滩附近有哪些酒店？','Which hotels are near the Bund?'],
  ['交通','Transit','上海公交867路经过哪些站？','Which stops does Shanghai bus 867 serve?']
];
function fill(q) {
  $('query').value = q;
  $('query').focus();
}
function render() {
  document.documentElement.lang = en ? 'en' : 'zh-CN';
  document.title = t('上海漫游 · 上海文旅助手','Shanghai Guide · Travel assistant');
  $('locale').textContent = t('English','中文');
  $('locale').lang = t('en','zh-CN');
  document.querySelector('header strong').lastChild.textContent = t(' 上海漫游',' Shanghai Guide');
  document.querySelector('header small').hidden = en;
  $('reset').textContent = t('＋ 新对话','＋ New chat');
  document.querySelector('h1').textContent = t('上海，怎么逛？','Explore Shanghai');
  document.querySelector('.poster p').textContent = t('从一条路线，开始你的上海之旅。','Plan a trip at your own pace.');
  document.querySelector('h2').textContent = t('灵感路线','Trip ideas');
  document.querySelectorAll('nav button').forEach((btn,i)=>{
    const r = routes[i];
    btn.replaceChildren();
    add(btn,'i','0'+(i+1)+' / '+t(r[0],r[1])+'　↗');
    btn.append(t(r[2],r[3]));
    btn.onclick = () => fill(t(btn.dataset.q,r[4]));
  });
  $('topics').replaceChildren();
  for (const [zh,english,qZh,qEn] of topics) {
    const btn = add($('topics'),'button',t(zh,english));
    btn.onclick = () => fill(t(qZh,qEn));
  }
  $('topics').hidden = statusKey !== 'live';
  $('health').textContent = t(...statuses[statusKey]);
  $('health').dataset.mode = statusKey;
  $('thread').ariaLabel = t('对话记录','Conversation');
  $('query').ariaLabel = t('旅行问题','Travel question');
  $('query').placeholder = t('想去哪里？告诉我天数、同行人和偏好…','Where would you like to go? Tell me about your plans…');
  $('language').ariaLabel = document.querySelector('label').textContent = t('回答语言','Reply in');
  $('language').options[0].textContent = t('跟随提问','Auto');
  $('stop').textContent = t('停止','Stop');
  $('send').textContent = t('发送 ↑','Send ↑');
  document.querySelector('aside').textContent = t('开放时间、票价及预约要求请以官方最新公告为准','Check official notices for opening hours, prices and reservations.');
  for (const el of document.querySelectorAll('[data-zh]')) el.textContent=t(el.dataset.zh,el.dataset.en);
}
function label(el,zh,english) {
  Object.assign(el.dataset,{zh,en:english});
  el.textContent=t(zh,english);
}
try { en = localStorage.getItem('ui-language')==='en'; } catch {}
$('locale').onclick = () => {
  en = !en;
  try { localStorage.setItem('ui-language',en?'en':'zh'); } catch {}
  render();
};
render();
async function connect() {
  try {
    const r = await fetch('/api/health',{headers:{'ngrok-skip-browser-warning':'1'}});
    const h = await r.json();
    if (!r.ok) {
      statusKey = ['waiting_dify','starting_agent'].includes(h.status) ? h.status : 'error';
      ready=false;
      $('send').disabled=true;
      render();
      setTimeout(connect, 10000);
      return;
    }
    statusKey = h.mode === 'demo' ? 'offline' : h.mode === 'mock' ? 'mock'
      : !h.llm_configured ? 'model' : h.sample_routes ? 'sample'
      : h.dify_configured && Object.values(h.datasets_configured).some(Boolean) ? 'live' : 'missing';
    ready = ['offline','mock','sample','live'].includes(statusKey);
    $('send').disabled = !ready;
  } catch { statusKey='error'; setTimeout(connect, 15000); }
  render();
}
connect();
$('reset').onclick = () => {
  session = uid();
  $('thread').replaceChildren();
  $('intro').hidden = false;
  $('query').value = '';
  window.scrollTo(0,0);
};
$('stop').onclick = () => controller?.abort();
$('query').onkeydown = e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    form.requestSubmit();
  }
};
// Rebuild from accumulated text so a marker split between SSE chunks never flashes.
function renderAnswer(node, raw) {
  const prose = raw.replace(/[ \t]*[\[【]\s*S\d+\s*[\]】]/gi,'')
    .replace(/[\[【]\s*(?:S\d*)?$/i,'').replace(/\*\*/g,'');
  node.replaceChildren();
  for (const [i,line] of prose.split('\n').entries()) {
    if (i) node.append('\n');
    if (/^(第\s*\d+\s*天|Day\s+\d+\b)/i.test(line)) {
      add(node,'b',line,'day');
    } else {
      const prefix = line.match(/^(?:吃|用餐|住|住宿|Food|Eat|Stay)[:：]/i);
      if (prefix) add(node,'b',prefix[0],'tip');
      node.append(line.slice(prefix?.[0].length || 0));
    }
  }
}
async function readStream(stream, receive) {
  const reader = stream.pipeThrough(new TextDecoderStream()).getReader();
  let buf = '';
  try {
    while (true) {
      const {done,value} = await reader.read();
      if (done) return;
      buf += value;
      const frames = buf.split(/\r?\n\r?\n/);
      buf = frames.pop();
      for (const frame of frames) {
        const type = frame.match(/^event: *(.*)$/m)?.[1];
        const raw = frame.match(/^data: *(.*)$/m)?.[1];
        if (raw) receive(type, JSON.parse(raw));
      }
    }
  } finally { reader.releaseLock(); }
}
form.onsubmit = async e => {
  e.preventDefault();
  const query = $('query').value.trim();
  if (!query || controller || !ready) return;
  controller = new AbortController();
  $('send').hidden = $('reset').disabled = $('intro').hidden = true;
  $('stop').hidden = false;
  $('query').value = '';
  for (const id of ['answer','progress','completion']) $(id)?.removeAttribute('id');
  const turn = add($('thread'),'section','','turn');
  add(turn,'div',query,'question');
  label(add(turn,'strong'),'上海漫游','Shanghai Guide');
  const answer = add(turn,'article');
  let raw = '';
  const progress = add(turn,'div','','state'), note = add(turn,'small');
  answer.id='answer'; progress.id='progress'; note.id='completion';
  let complete = false, failed = false;
  label(progress,'处理中','Processing');
  const stages = {classify:'理解问题 / Understanding',retrieve_chinese_queries:'查找资料 / Retrieving',evidence_audit:'核对资料 / Checking',generate_stream:'正在回答 / Answering'};
  window.scrollTo(0,document.body.scrollHeight);
  try {
    const response = await fetch('/api/chat/stream?reader=true',{method:'POST',signal:controller.signal,
      headers:{'Content-Type':'application/json'},body:JSON.stringify({query,user_id:user,session_id:session,output_language:$('language').value || null})});
    if (response.status===503) {
      ready=false;
      connect();
      throw Error('waiting');
    }
    if (!response.ok) throw Error(response.status===429?'busy':'http');
    await readStream(response.body,(type,data)=>{
      const follow = document.documentElement.scrollHeight - innerHeight - scrollY < 100;
      if (type==='status') label(progress,...(stages[data.stage] || '正在整理 / Preparing').split(' / '));
      if (type==='paragraph' || (type==='delta' && !data.alias_of)) renderAnswer(answer, raw += data.text);
      if (type==='error' || type==='interrupted') {
        failed = true;
        if (data.error?.code?.startsWith('dify_')) {
          label(progress,'知识库暂时不可用，请稍后重试。','The travel database is unavailable. Please try again later.');
        } else {
          label(progress,'回答中断，请重试','Response interrupted. Please retry.');
        }
      }
      if (type==='final' && !failed) {
        complete = true;
        renderAnswer(answer,data.answer);
        label(progress,'完成','Completed');
      }
      if (follow && answer.offsetHeight < innerHeight * .6) window.scrollTo(0,document.body.scrollHeight);
    });
    if (!complete && !failed) throw Error();
  } catch (err) {
    if (err.name==='AbortError') label(progress,'已停止','Stopped');
    else if (err.message==='busy') label(progress,'当前访问较多或已达到体验次数，请稍后再试。','The service is busy or the request limit was reached. Please try later.');
    else label(progress,'请求失败','Request failed');
  } finally {
    if (!complete) {
      label(note,'未完成 ','Incomplete ');
      const edit = add(turn,'button','','copy');
      label(edit,'重新编辑','Edit');
      edit.onclick=()=>{ $('query').value=query; $('query').focus(); };
    } else {
      const copy = add(turn,'button','','copy');
      label(copy,'复制回答','Copy');
      copy.onclick=async()=>{try {await navigator.clipboard.writeText(answer.textContent);label(copy,'已复制','Copied');}
        catch {label(copy,'请选中文本复制','Select text to copy');}};
    }
    controller = null;
    $('send').hidden = $('reset').disabled = false;
    $('send').disabled = !ready;
    $('stop').hidden = true;
  }
};
