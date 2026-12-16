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
async function connect() {
  try {
    const r = await fetch('/api/health');
    if (!r.ok) throw Error();
    const h = await r.json();
    const status = h.mode === 'demo' ? '离线演示 · 仅展示三条线路节选 / Offline samples'
      : h.mode === 'mock' ? '模拟测试 / Mock'
      : !h.llm_configured ? '模型未配置 / Model unavailable'
      : h.sample_routes ? 'AI 问答 · 本地三条示例线路 / Sample routes'
      : h.dify_configured && Object.values(h.datasets_configured).some(Boolean) ? '知识库问答 / Travel assistant'
      : '知识库尚未配置，请使用演示启动脚本 / Knowledge base unavailable';
    $('health').textContent = status;
    ready = h.mode !== 'live' || (h.llm_configured && (h.sample_routes || (h.dify_configured && Object.values(h.datasets_configured).some(Boolean))));
    $('send').disabled = !ready;
  } catch { $('health').textContent = '连接失败，请刷新重试 / Please reload'; }
}
connect();
$('reset').onclick = () => {
  session = uid();
  $('thread').replaceChildren();
  $('intro').hidden = false;
  $('query').value = '';
  window.scrollTo(0,0);
};
document.querySelectorAll('[data-q]').forEach(btn => btn.onclick = () => {
  $('query').value = btn.dataset.q;
  $('query').focus();
});
$('stop').onclick = () => controller?.abort();
$('query').onkeydown = e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    form.requestSubmit();
  }
};
function sources(node, items) {
  node.replaceChildren();
  for (const item of items) {
    const details = add(node,'details');
    const refs = item.citations || [];
    add(details,'summary','[' + item.id + '] ' + (refs[0]?.document || '资料 / Source'));
    add(details,'p',item.content);
    for (const ref of refs) {
      try {
        const url = new URL(ref.url);
        if (!['http:', 'https:'].includes(url.protocol)) continue;
        const a = add(details,'a','查看原文 / Source ↗ ');
        a.href = url.href;
        a.rel = 'noopener noreferrer';
        a.target = '_blank';
      } catch { /* Citation without a public URL. */ }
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
  for (const id of ['answer','sources','progress','completion']) $(id)?.removeAttribute('id');
  const turn = add($('thread'),'section','','turn');
  add(turn,'div',query,'question');
  add(turn,'strong','海上漫游');
  const answer = add(turn,'article'), refs = add(turn,'div');
  const progress = add(turn,'div','处理中 / Processing','state'), note = add(turn,'small');
  answer.id='answer'; refs.id='sources'; progress.id='progress'; note.id='completion';
  let complete = false, failed = false;
  const stages = {classify:'理解问题 / Understanding',retrieve_chinese_queries:'查找资料 / Retrieving',evidence_audit:'核对资料 / Checking',generate_stream:'正在回答 / Answering'};
  window.scrollTo(0,document.body.scrollHeight);
  try {
    const response = await fetch('/api/chat/stream',{method:'POST',signal:controller.signal,
      headers:{'Content-Type':'application/json'},body:JSON.stringify({query,user_id:user,session_id:session,output_language:$('language').value || null})});
    if (!response.ok) throw Error();
    await readStream(response.body,(type,data)=>{
      const follow = document.documentElement.scrollHeight - innerHeight - scrollY < 100;
      if (type==='status') progress.textContent = stages[data.stage] || '正在整理 / Preparing';
      if (type==='paragraph' || (type==='delta' && !data.alias_of)) answer.textContent += data.text;
      if (type==='sources') sources(refs,data.sources);
      if (type==='error' || type==='interrupted') {
        failed = true;
        progress.textContent = data.error?.message || data.message;
      }
      if (type==='final' && !failed) {
        complete = true;
        answer.textContent = data.answer;
        sources(refs,data.sources || []);
        progress.textContent = '完成 / Completed';
      }
      if (follow && answer.offsetHeight < innerHeight * .6) window.scrollTo(0,document.body.scrollHeight);
    });
    if (!complete && !failed) throw Error();
  } catch (err) {
    progress.textContent = err.name==='AbortError' ? '已停止 / Stopped' : '请求失败 / Request failed';
  } finally {
    if (!complete) {
      note.textContent = '未完成 / Incomplete ';
      add(turn,'button','重新编辑 / Edit','copy').onclick=()=>{ $('query').value=query; $('query').focus(); };
    } else {
      const copy = add(turn,'button','复制回答 / Copy','copy');
      copy.onclick=async()=>{try {await navigator.clipboard.writeText(answer.textContent);copy.textContent='已复制 / Copied';}
        catch {copy.textContent='请选中文本复制 / Select text to copy';}};
    }
    controller = null;
    $('send').hidden = $('reset').disabled = false;
    $('stop').hidden = true;
  }
};
