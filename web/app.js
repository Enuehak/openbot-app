import {startShader} from '/shader.js';

/* ─────────────── state ─────────────── */
const S = {
  view: 'home',
  model: 'openrouter/free',
  modelName: '무료 자동 선택',
  level: 1,
  mode: null,              // null | 'video'
  videoSeconds: 10,
  messages: [],            // {role, content}
  sources: [],
  busy: false,
  abort: null,
  jobId: null,
  sessionId: null,
  sessions: [],
};
const $ = (id) => document.getElementById(id);
const el = (tag, cls, html) => { const n = document.createElement(tag); if (cls) n.className = cls; if (html != null) n.innerHTML = html; return n; };

/* ─────────────── boot ─────────────── */
startShader($('bg'));
const saved = JSON.parse(localStorage.getItem('ob.sessions') || '[]');
S.sessions = Array.isArray(saved) ? saved : [];
renderRecent();
ping();
setInterval(ping, 45000);

/* ─────────────── health ─────────────── */
async function ping() {
  const pill = $('statusPill'), btn = $('diagBtn');
  try {
    const r = await fetch('/api/free/models', {cache: 'no-store'});
    if (!r.ok) throw new Error(r.status);
    const j = await r.json();
    setModels(j.models || []);
    pill.classList.add('is-ok'); pill.classList.remove('is-bad');
    pill.querySelector('span').textContent = `실서버 연결됨 · 모델 ${(j.models || []).length}`;
    btn.classList.add('is-ok');
  } catch {
    pill.classList.remove('is-ok'); pill.classList.add('is-bad');
    pill.querySelector('span').textContent = '서버 응답 없음';
    btn.classList.remove('is-ok'); btn.classList.add('is-bad');
  }
}

/* ─────────────── views ─────────────── */
function setView(v, opts = {}) {
  S.view = v;
  document.querySelectorAll('.view').forEach(n => n.classList.toggle('is-active', n.id === 'view-' + v));
  document.querySelectorAll('.nav-item').forEach(n => n.classList.toggle('is-active', n.dataset.view === v));
  const titles = {home: '새 작업', chat: '대화', video: '동영상', study: '기말정복 AI', campaigns: '체험단', library: '라이브러리', diagnostics: '풀 상태 점검'};
  $('crumb').textContent = titles[v] || '새 작업';
  if (v === 'study') {
    const f = $('frame');
    if (!f.src || f.src === 'about:blank') f.src = 'https://jakeha2024-jung2-final-study.static.hf.space/';
  }
  if (v === 'library') renderLibrary();
  if (v === 'diagnostics') openDiag();
  if (opts.closeSide !== false) closeSidebar();
  if (v === 'chat') requestAnimationFrame(scrollDown);
}
document.querySelectorAll('.nav-item').forEach(btn => btn.addEventListener('click', () => {
  const v = btn.dataset.view;
  if (v === 'video') { enableVideo(); setView('home'); $('input').focus(); return; }
  if (v === 'campaigns') { startCampaignPrompt(); return; }
  if (v === 'diagnostics') { setView('home', {closeSide: false}); openDiag(); return; }
  setView(v);
}));
document.querySelectorAll('[data-view]').forEach(n => {
  if (n.classList.contains('nav-item')) return;
  n.addEventListener('click', () => setView(n.dataset.view));
});

/* ─────────────── sidebar ─────────────── */
function openSidebar() { $('sidebar').classList.add('open'); }
function closeSidebar() { $('sidebar').classList.remove('open'); }
$('menuBtn').addEventListener('click', openSidebar);
$('sideClose').addEventListener('click', closeSidebar);
$('scrim').addEventListener('click', closeSidebar);
$('newTask').addEventListener('click', () => newSession());
$('settingsBtn').addEventListener('click', () => toast('설정은 준비 중입니다'));
$('diagBtn').addEventListener('click', openDiag);
$('attachBtn').addEventListener('click', () => toast('첨부는 다음 업데이트에서 열립니다'));
$('frameOpen').addEventListener('click', () => {});
window.addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); newSession(); }
  if (e.key === 'Escape') { closeSheets(); $('diagModal').hidden = true; closeSidebar(); }
});

/* ─────────────── sessions ─────────────── */
function newSession() {
  S.messages = []; S.sources = []; S.jobId = null; S.sessionId = null;
  $('timeline').innerHTML = '';
  disableVideo(true);
  setView('home');
  $('input').value = ''; autoGrow();
  $('input').focus();
}
function saveSession() {
  if (!S.messages.length) return;
  const first = S.messages.find(m => m.role === 'user');
  if (!first) return;
  if (!S.sessionId) S.sessionId = 'c' + Date.now();
  const entry = {id: S.sessionId, title: first.content.slice(0, 40), at: Date.now(), messages: S.messages.slice(-40)};
  S.sessions = [entry, ...S.sessions.filter(s => s.id !== entry.id)].slice(0, 24);
  localStorage.setItem('ob.sessions', JSON.stringify(S.sessions));
  renderRecent();
}
function renderRecent() {
  const box = $('recentList');
  box.innerHTML = '';
  if (!S.sessions.length) { box.appendChild(el('div', 'recent-empty', '아직 대화가 없습니다')); return; }
  S.sessions.slice(0, 12).forEach(s => {
    const b = el('button', 'recent-item', `<span>${escapeHtml(s.title)}</span>`);
    b.addEventListener('click', () => loadSession(s.id));
    box.appendChild(b);
  });
}
function loadSession(id) {
  const s = S.sessions.find(x => x.id === id);
  if (!s) return;
  S.sessionId = s.id; S.messages = s.messages.slice(); S.jobId = null;
  $('timeline').innerHTML = '';
  S.messages.forEach(m => addBubble(m.role, m.content, m.role === 'ai' ? {skipScroll: true, thinking: m.thinking} : {}));
  setView('chat');
}
function renderLibrary() {
  const g = $('libGrid');
  g.innerHTML = '';
  if (!S.sessions.length) { g.appendChild(el('div', 'lib-card', '<b>비어 있음</b><span>대화를 시작하면 여기에 쌓입니다.</span>')); return; }
  S.sessions.forEach(s => {
    const c = el('div', 'lib-card', `<b>${escapeHtml(s.title)}</b><span>${new Date(s.at).toLocaleString('ko-KR')} · 메시지 ${s.messages.length}</span>`);
    c.style.cursor = 'pointer';
    c.addEventListener('click', () => loadSession(s.id));
    g.appendChild(c);
  });
}

/* ─────────────── composer ─────────────── */
const input = $('input');
function autoGrow() { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, window.innerHeight * .38) + 'px'; }
input.addEventListener('input', autoGrow);
input.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
});
$('send').addEventListener('click', (e) => { e.preventDefault(); send(); });
$('composer').addEventListener('submit', (e) => { e.preventDefault(); send(); });
document.querySelectorAll('[data-fill]').forEach(c => c.addEventListener('click', () => {
  if (c.dataset.fill.includes('영상')) enableVideo();
  input.value = c.dataset.fill; autoGrow(); input.focus();
}));

/* ─────────────── model / level pickers ─────────────── */
const FALLBACK_MODELS = [
  {id: 'openrouter/free', name: '무료 자동 선택'},
  {name: 'Gemini 3.5 Flash-Lite · 초고속', id: 'gemini/gemini-3.5-flash-lite:free'},
  {name: 'GPT-OSS 120B · Groq', id: 'groq/gpt-oss-120b:free'},
];
function setModels(list) {
  const box = $('modelList');
  if (!list.length) return;
  box.innerHTML = '';
  const models = list.slice(0, 40);
  models.forEach(m => {
    const b = el('button', 'opt', `${escapeHtml(m.name || m.id)}${m.id === S.model ? '<span class="tick">✓</span>' : ''}`);
    b.type = 'button';
    b.addEventListener('click', () => {
      S.model = m.id; S.modelName = m.name || m.id;
      $('modelName').textContent = S.modelName;
      closeSheets();
      setModels(list);
    });
    box.appendChild(b);
  });
}
const LEVELS = ['즉답', '빠름', '보통', '깊게', '최대'];
function buildLevels() {
  const box = $('levelList');
  box.innerHTML = '';
  LEVELS.forEach((name, i) => {
    const b = el('button', 'opt', `${name}<small>${['가장 짧게', '짧게', '기본', '추론 많이', '최대 추론'][i]}</small>${i + 1 === S.level ? '<span class="tick">✓</span>' : ''}`);
    b.type = 'button';
    b.addEventListener('click', () => { S.level = i + 1; $('levelName').textContent = name; closeSheets(); buildLevels(); });
    box.appendChild(b);
  });
}
buildLevels();
$('modelBtn').addEventListener('click', () => { $('levelSheet').hidden = true; $('modelSheet').hidden = false; });
$('levelBtn').addEventListener('click', () => { $('modelSheet').hidden = true; $('levelSheet').hidden = false; });
document.querySelectorAll('[data-close-sheet]').forEach(b => b.addEventListener('click', closeSheets));
function closeSheets() { $('modelSheet').hidden = true; $('levelSheet').hidden = true; }
[$('modelSheet'), $('levelSheet')].forEach(s => s.addEventListener('click', e => { if (e.target === s) closeSheets(); }));

/* ─────────────── video mode ─────────────── */
function enableVideo(seconds = 10) {
  S.mode = 'video'; S.videoSeconds = seconds;
  $('modeBar').hidden = false;
  $('modeHint').textContent = `길이 ${seconds}초`;
  input.placeholder = '영상을 설명하세요... (예: 노을 지는 바다 위를 나는 드론 샷)';
  closeSidebar();
}
function disableVideo(silent) {
  S.mode = null;
  $('modeBar').hidden = true;
  input.placeholder = '메시지 쓰기...';
  if (!silent) toast('동영상 모드를 껐습니다');
}
$('modeClear').addEventListener('click', () => disableVideo());
$('modeChip').addEventListener('click', (e) => {
  if (e.target.id === 'modeClear') return;
  const opts = [5, 10, 15, 30, 60];
  const next = opts[(opts.indexOf(S.videoSeconds) + 1) % opts.length];
  S.videoSeconds = next;
  $('modeHint').textContent = `길이 ${next}초`;
});

/* ─────────────── chat ─────────────── */
function escapeHtml(s) { return String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39'}[c])); }

function mdLite(text) {
  let s = escapeHtml(text);
  s = s.replace(/```([\s\S]*?)```/g, (_, code) => `<pre><code>${code.replace(/^\n/, '')}</code></pre>`);
  s = s.replace(/`([^`\n]+)`/g, '<code>$1</code>');
  s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  s = s.replace(/(^|\n)(?:[-•] )(.+)/g, (_, br, line) => `${br}<li>${line}</li>`);
  s = s.replace(/(<li>[\s\S]*?<\/li>)(?!\s*<li>)/g, m => `<ul>${m}</ul>`);
  s = s.split(/\n{2,}/).map(p => /^<(ul|pre|h\d)/.test(p.trim()) ? p : `<p>${p.replace(/\n/g, '<br>')}</p>`).join('');
  return s;
}

function scrollDown() { const t = $('timeline'); t.scrollTop = t.scrollHeight; }

function thread() {
  let t = $('timeline').querySelector('.thread');
  if (!t) { t = el('div', 'thread'); $('timeline').appendChild(t); }
  return t;
}

function addBubble(role, text, opts = {}) {
  if (S.view !== 'chat') setView('chat', {closeSide: false});
  const wrap = el('div', 'msg ' + (role === 'user' ? 'user' : 'ai'));
  if (opts.thinking) {
    const th = el('div', 'think');
    th.innerHTML = `<button class="think-btn" type="button"><svg viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg>사고 과정</button><div class="think-body"><div><p>${escapeHtml(opts.thinking)}</p></div></div>`;
    th.querySelector('.think-btn').addEventListener('click', () => th.classList.toggle('open'));
    wrap.appendChild(th);
  }
  wrap.appendChild(el('div', 'bubble', role === 'user' ? escapeHtml(text).replace(/\n/g, '<br>') : mdLite(text)));
  if (role === 'ai') {
    const acts = el('div', 'msg-actions');
    const copy = el('button', 'mini-btn', '복사');
    copy.addEventListener('click', () => { navigator.clipboard?.writeText(text); toast('복사했습니다'); });
    acts.appendChild(copy);
    wrap.appendChild(acts);
  }
  thread().appendChild(wrap);
  if (!opts.skipScroll) scrollDown();
  return wrap;
}

async function send() {
  const text = input.value.trim();
  if (!text || S.busy) return;
  if (S.mode === 'video') { input.value = ''; autoGrow(); return startVideo(text); }
  if (looksLikeCampaign(text)) { input.value = ''; autoGrow(); return startCampaign(text); }

  input.value = ''; autoGrow();
  addBubble('user', text);
  S.messages.push({role: 'user', content: text});

  const aiWrap = addBubble('ai', '');
  const bubble = aiWrap.querySelector('.bubble');
  bubble.innerHTML = '<span class="typing"><i></i><i></i><i></i></span>';
  setBusy(true);

  const thinking = {text: '', node: null};
  let answer = '', sources = [];

  try {
    const res = await fetch('/api/free/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({model: S.model, messages: S.messages.slice(-40), level: S.level, stream: true}),
    });
    if (!res.ok || !res.body) throw new Error((await res.json().catch(() => ({}))).detail || res.status);

    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    answer = '';
    bubble.innerHTML = '<span class="typing"><i></i><i></i><i></i></span>';

    while (true) {
      const {value, done} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      const parts = buf.split('\n\n');
      buf = parts.pop();
      for (const part of parts) {
        const line = part.split('\n').find(l => l.startsWith('data:'));
        if (!line) continue;
        let ev; try { ev = JSON.parse(line.slice(5).trim()); } catch { continue; }
        if (ev.job) S.jobId = ev.job;
        if (ev.sources) { sources = ev.sources; }
        if (ev.thinking) {
          thinking.text += ev.thinking;
          if (!thinking.node) {
            thinking.node = el('div', 'think');
            thinking.node.innerHTML = `<button class="think-btn" type="button"><svg viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg><span>사고 중…</span></button><div class="think-body"><div><p></p></div></div>`;
            thinking.node.querySelector('.think-btn').addEventListener('click', () => thinking.node.classList.toggle('open'));
            aiWrap.insertBefore(thinking.node, aiWrap.firstChild);
          }
          thinking.node.querySelector('.think-body p').textContent = thinking.text;
        }
        if (ev.text) {
          answer += ev.text;
          bubble.innerHTML = mdLite(answer);
          scrollDown();
        }
        if (ev.error) throw new Error(ev.error);
      }
    }
    if (!answer) throw new Error('empty');
    if (thinking.node) {
      thinking.node.querySelector('.think-btn span').textContent = '사고 과정';
      thinking.node.classList.remove('open');
    }
    bubble.innerHTML = mdLite(answer);
    if (sources.length) {
      const src = el('div', 'sources');
      sources.forEach(s => {
        const a = el('a', 'source', `<i></i>${escapeHtml(s.title)}`);
        a.href = s.url; a.target = '_blank'; a.rel = 'noopener';
        src.appendChild(a);
      });
      aiWrap.insertBefore(src, bubble.nextSibling);
    }
    S.messages.push({role: 'assistant', content: answer, thinking: thinking.text || undefined});
    saveSession();
  } catch (err) {
    const msg = String(err.message || err);
    const map = {
      timeout: '응답이 지연되어 끊겼습니다. 다시 보내 주세요.',
      invalid_reply: '모델이 빈 응답을 보냈습니다. 다시 시도해 주세요.',
      busy: '지금 요청이 몰리고 있습니다. 잠시 뒤 다시 보내 주세요.',
      daily_limit: '무료 한도를 다 썼습니다. 내일 09시(한국)에 다시 열립니다.',
      model_removed: '선택한 모델이 목록에서 빠졌습니다. 다른 모델을 골라 주세요.',
    };
    bubble.innerHTML = mdLite(map[msg] || '응답을 받지 못했습니다. 잠시 뒤 다시 시도해 주세요.');
    bubble.style.color = 'var(--muted)';
  } finally {
    setBusy(false);
    scrollDown();
  }
}

function setBusy(v) {
  S.busy = v;
  $('send').disabled = v;
  $('send').classList.toggle('busy', v);
}

/* ─────────────── video ─────────────── */
function looksLikeCampaign(t) { return /(체험단|리뷰노트|클라우드리뷰|모단)/.test(t) && /(찾|신청|스캔|모아|골라)/.test(t); }

async function startVideo(prompt) {
  addBubble('user', prompt);
  const card = el('div', 'card');
  card.innerHTML = `<div class="card-head"><i class="dot"></i>영상 생성 중 · ${S.videoSeconds}초</div>
    <div class="progress"><i style="width:6%"></i></div>
    <div class="card-note">장면을 영어 프롬프트로 다듬고 있습니다…</div>`;
  thread().appendChild(card);
  scrollDown();
  setBusy(true);
  try {
    const r = await fetch('/api/video', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({prompt}),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || r.status);
    pollVideo(j.id, card);
  } catch (e) {
    const d = String(e.message || e);
    const msg = d === 'not_configured' ? '영상 엔진이 아직 연결되지 않았습니다.' : d === 'monthly_cap' ? '이번 달 영상 한도를 다 썼습니다.' : d === 'busy' ? '다른 영상이 생성 중입니다. 잠시 뒤 다시 시도해 주세요.' : '영상 요청을 시작하지 못했습니다.';
    card.querySelector('.card-note').textContent = msg;
    card.querySelector('.progress i').style.width = '0%';
    setBusy(false);
  }
}

async function pollVideo(id, card) {
  const bar = card.querySelector('.progress i');
  const note = card.querySelector('.card-note');
  let p = 8;
  const tick = setInterval(() => { p = Math.min(92, p + (p < 40 ? 4 : p < 70 ? 2 : .8)); bar.style.width = p + '%'; }, 1400);
  const started = Date.now();
  while (Date.now() - started < 12 * 60 * 1000) {
    await new Promise(r => setTimeout(r, 2500));
    try {
      const r = await fetch(`/api/video/${id}`, {cache: 'no-store'});
      const j = await r.json();
      if (j.state === 'done' || j.state === 'ready' || j.video_url) {
        clearInterval(tick); bar.style.width = '100%';
        card.innerHTML = `<div class="card-head"><i class="dot" style="background:var(--ok)"></i>영상 완성</div>
          <video controls playsinline src="${j.video_url || `/api/video/${id}.mp4`}"></video>
          <div class="card-actions"><a class="btn-mini" download href="${j.video_url || `/api/video/${id}.mp4`}">다운로드</a></div>`;
        setBusy(false); scrollDown(); return;
      }
      if (j.state === 'error' || j.error) { clearInterval(tick); note.textContent = '생성에 실패했습니다: ' + (j.error || '알 수 없는 오류'); setBusy(false); return; }
      if (j.state) note.textContent = `상태: ${j.state} · 보통 1~3분 걸립니다`;
    } catch {}
  }
  clearInterval(tick);
  note.textContent = '시간이 오래 걸리고 있습니다. 잠시 뒤 확인해 주세요.';
  setBusy(false);
}

/* ─────────────── campaigns ─────────────── */
function startCampaignPrompt() {
  setView('home');
  input.value = '카카오 선물하기와 리뷰 사이트 체험단, 조건 맞는 것만 골라서 전수 신청해줘';
  autoGrow(); input.focus(); closeSidebar();
}
async function startCampaign(text) {
  addBubble('user', text);
  const card = el('div', 'card');
  card.innerHTML = `<div class="card-head"><i class="dot"></i>체험단 스캔</div><div class="card-note">리뷰노트 · 클라우드리뷰 · 모단을 읽는 중…</div>`;
  thread().appendChild(card);
  scrollDown();
  try {
    const r = await fetch('/api/campaigns/scan', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({})});
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || r.status);
    for (let i = 0; i < 60; i++) {
      await new Promise(res => setTimeout(res, 2000));
      const q = await fetch(`/api/campaigns/${j.id}`, {cache: 'no-store'});
      const d = await q.json();
      if (d.state === 'done' || d.items?.length) { renderCampaign(card, d); return; }
      if (d.state === 'error') throw new Error(d.error || 'scan_failed');
      card.querySelector('.card-note').textContent = (d.sites || []).map(s => `${s.name} ${s.state}${s.count ? ' ' + s.count : ''}`).join(' · ') || '읽는 중…';
    }
  } catch (e) {
    card.querySelector('.card-note').textContent = '스캔을 마치지 못했습니다. 잠시 뒤 다시 시도해 주세요.';
  }
}
function renderCampaign(card, d) {
  const items = (d.items || []).slice(0, 6);
  card.innerHTML = `<div class="card-head"><i class="dot" style="background:var(--ok)"></i>체험단 ${d.items?.length || 0}건</div>
    ${items.map(it => `<div style="padding:7px 0;border-top:1px solid var(--line-soft)"><div style="font-size:13px">${escapeHtml(it.title || '제목 없음')}</div><div class="card-note">${escapeHtml(it.site || '')} ${it.value ? '· ' + escapeHtml(String(it.value)) : ''}</div></div>`).join('')}
    <div class="card-note" style="margin-top:8px">${escapeHtml(d.summary || '신청은 대화로 이어서 지시해 주세요.')}</div>`;
  scrollDown();
}

/* ─────────────── diagnostics ─────────────── */
const CHECKS = [
  ['server', '서버·파드'],
  ['models', '모델 풀'],
  ['chat', '채팅 경로'],
  ['video', '영상 파이프라인'],
  ['gateway', '분산 게이트웨이'],
  ['storage', '스토리지·백업'],
];
function openDiag() { $('diagModal').hidden = false; }
$('diagClose').addEventListener('click', () => { $('diagModal').hidden = true; });
$('diagModal').addEventListener('click', e => { if (e.target === $('diagModal')) $('diagModal').hidden = true; });
$('diagRun').addEventListener('click', runDiag);

function diagRow(key, name, state, detail, ms) {
  let row = document.querySelector(`.diag-row[data-key="${key}"]`);
  if (!row) {
    row = el('div', 'diag-row');
    row.dataset.key = key;
    row.innerHTML = `<span class="st"></span><span class="diag-name">${name}</span><span class="diag-detail"></span><span class="diag-ms"></span>`;
    $('diagList').appendChild(row);
  }
  row.className = 'diag-row ' + state;
  row.querySelector('.diag-detail').textContent = detail || '';
  row.querySelector('.diag-ms').textContent = ms ? ms + 'ms' : '';
}

async function runDiag() {
  const btn = $('diagRun');
  btn.disabled = true; btn.textContent = '점검 중…';
  $('diagList').innerHTML = '';
  $('diagRing').style.setProperty('--p', 0);
  $('diagRing').querySelector('span').textContent = '…';
  $('diagTitle').textContent = '실측 점검 중';
  $('diagSub').textContent = '서버·모델·영상·게이트웨이를 지금 상태로 확인합니다.';
  CHECKS.forEach(([k, n]) => diagRow(k, n, 'run', '확인 중…', 0));

  try {
    const r = await fetch('/api/diagnostics/full', {cache: 'no-store'});
    if (!r.ok) throw new Error(r.status);
    const d = await r.json();
    (d.checks || []).forEach(c => diagRow(c.key, c.name || c.key, c.state, c.detail, c.ms));
    const total = (d.checks || []).length || 1;
    const ok = (d.checks || []).filter(c => c.state === 'ok').length;
    const bad = (d.checks || []).filter(c => c.state === 'bad').length;
    const warn = (d.checks || []).filter(c => c.state === 'warn').length;
    const pct = Math.round(ok / total * 100);
    $('diagRing').style.setProperty('--p', pct);
    $('diagRing').querySelector('span').textContent = pct + '%';
    $('diagTitle').textContent = bad ? `${bad}개 오류 · ${warn}개 경고` : warn ? `${warn}개 경고` : '모두 정상';
    $('diagSub').textContent = `점검 ${total}개 · 정상 ${ok} · ${new Date(d.at || Date.now()).toLocaleTimeString('ko-KR')} 기준`;
    if (d.healed?.length) toast('자동 복구: ' + d.healed.join(', '));
  } catch (e) {
    (d => d)(null);
    CHECKS.forEach(([k, n]) => diagRow(k, n, 'bad', '점검 서버에 연결하지 못했습니다', 0));
    $('diagTitle').textContent = '점검 서버 연결 실패';
    $('diagSub').textContent = '진단 API(/api/diagnostics/full)가 응답하지 않습니다.';
    $('diagRing').querySelector('span').textContent = '–';
  } finally {
    btn.disabled = false; btn.textContent = '다시 점검';
  }
}

/* ─────────────── toast ─────────────── */
let toastTimer;
function toast(msg) {
  const t = $('toast');
  t.textContent = msg; t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 2600);
}

/* expose for our own diagnostics deep-link */
window.__openbot = {setView, openDiag, runDiag};
if (location.hash === '#status') { setTimeout(() => { openDiag(); }, 400); }
