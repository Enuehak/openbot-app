import {startShader} from '/shader.js';

/* ─────────────── state ─────────────── */
const S = {
  view: 'home',
  model: 'openrouter/free',
  modelName: '무료 자동 선택',
  level: 1,
  mode: null,              // null | 'video'
  seconds: 10,
  resolution: '1080p60',
  messages: [],            // {role, content, thinking}
  busy: false,
  jobId: null,
  sessionId: null,
  sessions: [],
  quota: null,
};
const $ = (id) => document.getElementById(id);
const el = (tag, cls, html) => { const n = document.createElement(tag); if (cls) n.className = cls; if (html != null) n.innerHTML = html; return n; };
const ESC = (s) => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

const DURATIONS = [5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60];
const RESOLUTIONS = [
  {id: '720p60', short: 'HD', label: '720p60'},
  {id: '1080p60', short: 'FHD', label: '1080p60'},
  {id: '1440p60', short: '2K', label: '1440p60'},
  {id: '2160p60', short: '4K', label: '2160p60'},
];
const FACTOR = {'720p60': 1.5, '1080p60': 2.3, '1440p60': 4.0, '2160p60': 8.2};
const STAGES = [
  {key: 'prompt', label: '프롬프트 분석'},
  {key: 'render', label: '장면 렌더'},
  {key: 'compose', label: '합성·업스케일'},
  {key: 'encode', label: 'MP4 인코딩'},
];

/* ─────────────── boot ─────────────── */
startShader($('bg'));
const saved = JSON.parse(localStorage.getItem('ob.sessions') || '[]');
S.sessions = Array.isArray(saved) ? saved : [];
renderRecent();
ping();
setInterval(ping, 45000);

/* ─────────────── health ─────────────── */
async function ping() {
  const pill = $('statusPill'), chip = $('connChip');
  try {
    const r = await fetch('/api/free/models', {cache: 'no-store'});
    if (!r.ok) throw new Error(r.status);
    const j = await r.json();
    setModels(j.models || []);
    const n = (j.models || []).length;
    pill.classList.add('is-ok'); pill.classList.remove('is-bad');
    pill.querySelector('span').textContent = `실서버 연결 · 모델 ${n}`;
    chip.classList.add('is-ok'); chip.classList.remove('is-bad');
    $('connText').textContent = `연결됨 · 모델 ${n}`;
  } catch {
    pill.classList.remove('is-ok'); pill.classList.add('is-bad');
    pill.querySelector('span').textContent = '서버 응답 없음';
    chip.classList.remove('is-ok'); chip.classList.add('is-bad');
    $('connText').textContent = '오프라인';
  }
}

/* ─────────────── views ─────────────── */
const TITLES = {home: '새 작업', chat: '대화', jake: '디자인·코딩 봇', video: '동영상', study: '기말정복 AI', campaigns: '체험단', library: '라이브러리', diagnostics: '풀 상태 점검'};

function setView(v, opts = {}) {
  S.view = v;
  $('app').dataset.view = v;
  document.querySelectorAll('.view').forEach(n => n.classList.toggle('is-active', n.id === 'view-' + v));
  document.querySelectorAll('.nav-item').forEach(n => n.classList.toggle('is-active', n.dataset.view === v));
  $('crumb').textContent = TITLES[v] || '새 작업';
  if (v === 'study') {
    const f = $('frame');
    if (!f.src || f.src === 'about:blank') f.src = 'https://jakeha2024-jung2-final-study.static.hf.space/';
  }
  if (v === 'library') renderLibrary();
  if (v === 'jake') jakeEnter();
  if (v === 'video') { syncChips(); loadQuota(); setTimeout(() => $('videoPrompt').focus(), 120); }
  if (v === 'diagnostics') openDiag();
  if (opts.closeSide !== false) closeSidebar();
  if (v === 'chat') requestAnimationFrame(scrollDown);
}
document.querySelectorAll('.nav-item').forEach(btn => btn.addEventListener('click', () => {
  const v = btn.dataset.view;
  if (v === 'video') { setView('video'); return; }
  if (v === 'campaigns') { startCampaignPrompt(); return; }
  if (v === 'diagnostics') { openDiag(); return; }
  setView(v);
}));
document.querySelectorAll('[data-view]:not(#app)').forEach(n => {
  if (n.classList.contains('nav-item')) return;
  n.addEventListener('click', () => {
    const v = n.dataset.view;
    if (v === 'diagnostics') { openDiag(); return; }
    setView(v);
  });
});

/* ─────────────── sidebar ─────────────── */
function openSidebar() { $('sidebar').classList.add('open'); }
function closeSidebar() { $('sidebar').classList.remove('open'); }
$('menuBtn').addEventListener('click', openSidebar);
$('sideClose').addEventListener('click', closeSidebar);
$('scrim').addEventListener('click', closeSidebar);
$('newTask').addEventListener('click', newSession);
$('settingsBtn').addEventListener('click', () => toast('설정은 준비 중입니다'));
$('diagBtn').addEventListener('click', openDiag);
$('attachBtn').addEventListener('click', () => toast('파일 첨부는 다음 업데이트에서 열립니다'));
$('clearRecent').addEventListener('click', () => {
  S.sessions = [];
  localStorage.removeItem('ob.sessions');
  renderRecent();
  toast('최근 작업을 지웠습니다');
});
window.addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); newSession(); }
  if (e.key === 'Escape') { closeSheets(); $('diagModal').hidden = true; closeSidebar(); }
});

/* ─────────────── sessions ─────────────── */
function newSession() {
  S.messages = []; S.jobId = null; S.sessionId = null;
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
  const entry = {id: S.sessionId, title: first.content.slice(0, 46), at: Date.now(), messages: S.messages.slice(-40)};
  S.sessions = [entry, ...S.sessions.filter(s => s.id !== entry.id)].slice(0, 24);
  localStorage.setItem('ob.sessions', JSON.stringify(S.sessions));
  renderRecent();
}
function renderRecent() {
  const box = $('recentList');
  box.innerHTML = '';
  if (!S.sessions.length) { box.appendChild(el('div', 'recent-empty', '아직 작업이 없습니다.\n첫 작업을 시작해 보세요.')); return; }
  S.sessions.slice(0, 14).forEach(s => {
    const b = el('button', 'recent-item', `<i></i><span>${ESC(s.title)}</span>`);
    b.title = s.title;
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
  if (!S.sessions.length) { g.appendChild(el('div', 'lib-empty', '아직 저장된 작업이 없습니다. 대화를 시작하면 여기에 쌓입니다.')); return; }
  S.sessions.forEach(s => {
    const c = el('button', 'lib-card', `<b>${ESC(s.title)}</b><span>${new Date(s.at).toLocaleString('ko-KR')} · 메시지 ${s.messages.length}</span>`);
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
  if (/영상/.test(c.dataset.fill)) enableVideo();
  input.value = c.dataset.fill; autoGrow(); input.focus();
}));
$('videoBtn').addEventListener('click', () => { S.mode === 'video' ? disableVideo() : enableVideo(); input.focus(); });

/* ─────────────── model / level pickers ─────────────── */
function setModels(list) {
  const box = $('modelList');
  if (!list.length) return;
  S.models = list;
  box.innerHTML = '';
  list.slice(0, 40).forEach(m => {
    const on = m.id === S.model;
    const b = el('button', 'opt' + (on ? ' is-on' : ''), `${ESC(m.name || m.id)}${on ? '<span class="tick">✓</span>' : ''}`);
    b.type = 'button';
    b.addEventListener('click', () => {
      S.model = m.id; S.modelName = m.name || m.id;
      $('modelName').textContent = S.modelName;
      closeSheets(); setModels(list);
    });
    box.appendChild(b);
  });
}
const LEVELS = [['즉답', '가장 짧게'], ['빠름', '짧게'], ['보통', '기본'], ['깊게', '추론 많이'], ['최대', '최대 추론']];
function buildLevels() {
  const box = $('levelList');
  box.innerHTML = '';
  LEVELS.forEach(([name, hint], i) => {
    const on = i + 1 === S.level;
    const b = el('button', 'opt' + (on ? ' is-on' : ''), `${name}${on ? '<span class="tick">✓</span>' : `<small>${hint}</small>`}`);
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

/* ─────────────── video options ─────────────── */
function estimate(seconds, resolution) {
  return Math.round(16 + seconds * (FACTOR[resolution] || 2.3));
}
function fmtDuration(sec) {
  if (sec < 60) return `${sec}초`;
  const m = Math.floor(sec / 60), s = sec % 60;
  return s ? `${m}분 ${s}초` : `${m}분`;
}
function buildChips() {
  const dur = (box, small) => {
    box.innerHTML = '';
    DURATIONS.forEach(s => {
      const b = el('button', 'chip' + (s === S.seconds ? ' is-on' : ''), `${s}초`);
      b.type = 'button'; b.dataset.sec = s;
      b.setAttribute('aria-pressed', s === S.seconds ? 'true' : 'false');
      b.addEventListener('click', () => { S.seconds = s; syncChips(); });
      box.appendChild(b);
    });
  };
  const res = (box) => {
    box.innerHTML = '';
    RESOLUTIONS.forEach(r => {
      const b = el('button', 'chip' + (r.id === S.resolution ? ' is-on' : ''), `${r.label}<small>${r.short}</small>`);
      b.type = 'button'; b.dataset.res = r.id;
      b.setAttribute('aria-pressed', r.id === S.resolution ? 'true' : 'false');
      b.addEventListener('click', () => { S.resolution = r.id; syncChips(); });
      box.appendChild(b);
    });
  };
  dur($('durChips')); dur($('modeDurChips'));
  res($('resChips')); res($('modeResChips'));
}
function syncChips() {
  document.querySelectorAll('.chip[data-sec]').forEach(c => {
    const on = Number(c.dataset.sec) === S.seconds;
    c.classList.toggle('is-on', on); c.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
  document.querySelectorAll('.chip[data-res]').forEach(c => {
    const on = c.dataset.res === S.resolution;
    c.classList.toggle('is-on', on); c.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
  $('estText').textContent = `예상 ${fmtDuration(estimate(S.seconds, S.resolution))}`;
}
buildChips(); syncChips();

function enableVideo() {
  S.mode = 'video';
  $('modeBar').hidden = false;
  $('videoBtn').classList.add('is-on');
  input.placeholder = '영상을 설명하세요 — 예: 노을 지는 바다 위를 나는 드론 샷';
  closeSidebar();
  setTimeout(() => input.focus(), 60);
}
function disableVideo(silent) {
  S.mode = null;
  $('modeBar').hidden = true;
  $('videoBtn').classList.remove('is-on');
  input.placeholder = '메시지 쓰기...';
  if (!silent) toast('동영상 모드를 껐습니다');
}
$('modeClear').addEventListener('click', () => disableVideo());

async function loadQuota() {
  try {
    const r = await fetch('/api/video/quota', {cache: 'no-store'});
    if (!r.ok) throw 0;
    const q = await r.json();
    S.quota = q;
    $('quotaText').textContent = `이번 달 ${q.used ?? '–'}/${q.cap ?? '–'}`;
  } catch { $('quotaText').textContent = '한도 확인 불가'; }
}

function pickFallback() {
  const list = (S.models || []).filter(m => m && m.id && m.id !== 'openrouter/free');
  return list.find(m => /^groq\//.test(m.id)) || list.find(m => /^gemini\//.test(m.id)) || list[0] || null;
}

/* ─────────────── chat ─────────────── */
function mdLite(text) {
  let s = ESC(text);
  // 스트리밍 중에는 코드펜스가 아직 닫히지 않았다 — 닫아서 조각이 아니라 코드블록으로 그린다
  if ((s.match(/```/g) || []).length % 2) s += '\n```';
  // 코드블록은 먼저 떼어 두고 자리표시자로 바꾼다(빈 줄에서 문단 분리가 코드를 쪼개던 버그)
  const blocks = [];
  const HOLD = '\u0000B';
  s = s.replace(/```([a-zA-Z0-9+#-]*)\n?([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push(`<pre data-lang="${lang || 'code'}"><code>${code.replace(/^\n/, '')}</code></pre>`);
    return `${HOLD}${blocks.length - 1}\u0000`;
  });
  s = s.replace(/`([^`\n]+)`/g, '<code>$1</code>');
  s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  s = s.replace(/(^|\n)((?:[-•] [^\n]*(?:\n|$))+)/g, (_, br, block) => {
    const items = block.trim().split('\n').map(l => `<li>${l.replace(/^[-•] /, '')}</li>`).join('');
    return `${br}<ul>${items}</ul>\n`;
  });
  s = s.replace(/^### (.+)$/gm, '<h3>$1</h3>').replace(/^## (.+)$/gm, '<h2>$1</h2>');
  s = s.split(/\n{2,}/).map(p => {
    const t = p.trim();
    if (!t) return '';
    if (/^<(ul|pre|h\d)/.test(t)) return p;
    if (new RegExp(`^${HOLD}\\d+\\u0000$`).test(t)) return t;  // 코드블록만 있는 문단
    return `<p>${p.replace(/\n/g, '<br>')}</p>`;
  }).join('');
  s = s.replace(/\u0000B(\d+)\u0000/g, (_, i) => blocks[Number(i)] || '');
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
    th.innerHTML = `<button class="think-btn" type="button"><svg viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg>사고 과정</button>
      <div class="think-body"><div><p></p></div></div>`;
    th.querySelector('p').textContent = opts.thinking;
    th.querySelector('.think-btn').addEventListener('click', () => th.classList.toggle('open'));
    wrap.appendChild(th);
  }
  wrap.appendChild(el('div', 'bubble', role === 'user' ? ESC(text).replace(/\n/g, '<br>') : mdLite(text)));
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
  if (S.mode === 'video') { input.value = ''; autoGrow(); return startVideo(text, {inChat: true}); }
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
    const ask = (model) => fetch('/api/free/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({model, messages: S.messages.slice(-40), level: S.level, stream: true}),
    });
    let res = await ask(S.model);
    // the free auto-router can fail upstream; fall back to a concrete model once
    if (!res.ok && res.status >= 500 && S.model === 'openrouter/free') {
      const fb = pickFallback();
      if (fb) {
        const retry = await ask(fb.id);
        if (retry.ok) { res = retry; toast(`${fb.name}(으)로 전환해 답변합니다`); }
      }
    }
    if (!res.ok || !res.body) {
      const d = await res.json().catch(() => ({}));
      throw new Error(d.detail || String(res.status));
    }

    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    answer = '';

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
        if (ev.sources) sources = ev.sources;
        if (ev.thinking) {
          thinking.text += ev.thinking;
          if (!thinking.node) {
            thinking.node = el('div', 'think');
            thinking.node.innerHTML = `<button class="think-btn" type="button"><svg viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg><span>생각하는 중…</span></button>
              <div class="think-body"><div><p></p></div></div>`;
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
        const a = el('a', 'source', `<i></i><span>${ESC(s.title)}</span>`);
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
  $('videoGo').disabled = v;
}

/* ─────────────── 디자인·코딩 봇 (@Geminiforjake_bot) ─────────────── */
const JKEY = 'ob.jake';
const JK = {mode: 'auto', messages: [], busy: false, ready: false, checkedAt: 0};
const JMODES = {auto: '자동', design: '디자인', code: '코딩', debug: '디버깅'};
const JSTART = [
  {t: 'openbot.ink 디자인 개선', d: '홈·사이드바를 더 정교하게', q: 'openbot.ink 홈 화면을 더 정교하게 다듬고 싶어. 지금 구조(히어로 + 2×2 퀵카드 + 다크 글래스)를 유지하면서 여백 리듬과 타이포 위계를 개선하는 CSS diff를 줘.'},
  {t: '버그 원인 찾기', d: '증상 → 가설 → 수정', q: '방금 겪은 버그의 원인을 찾는 순서를 짜줘. 먼저 무엇을 확인하면 제일 싸게 판별할 수 있는지 알려줘.'},
  {t: '컴포넌트 만들기', d: '복붙 가능한 HTML+CSS', q: 'openbot.ink 톤(다크 글래스 · Pretendard · 라운드 22px)에 맞는 채팅 카드 컴포넌트를 HTML+CSS로 만들어줘. 모바일 393px에서도 안 깨져야 해.'},
  {t: '배포 체크리스트', d: '빌드·롤아웃·검증', q: 'openbot.ink 프런트(openbot-web2)를 수정했을 때 배포 전 확인해야 할 체크리스트를 순서대로 만들어줘.'},
];

function jakeLoad() {
  if (JK.ready) return;
  JK.ready = true;
  try {
    const raw = JSON.parse(localStorage.getItem(JKEY) || 'null');
    if (raw && Array.isArray(raw.messages)) JK.messages = raw.messages.slice(-60);
    if (raw && JMODES[raw.mode]) jakeMode(raw.mode, true);
  } catch { /* 저장이 깨졌으면 새 대화로 */ }
}
function jakeSave() {
  try { localStorage.setItem(JKEY, JSON.stringify({at: Date.now(), mode: JK.mode, messages: JK.messages.slice(-60)})); } catch { /* private mode */ }
}
function jakeGrow() {
  const b = $('jakeInput');
  b.style.height = 'auto';
  b.style.height = Math.min(b.scrollHeight, window.innerHeight * .3) + 'px';
}
function jakeScroll() { const l = $('jakeLog'); l.scrollTop = l.scrollHeight; }
function jakeThread() {
  const log = $('jakeLog');
  let t = log.querySelector('.jthread');
  if (!t) { log.innerHTML = ''; t = el('div', 'jthread'); log.appendChild(t); }
  return t;
}
function decorateCode(root) {
  root.querySelectorAll('pre').forEach(pre => {
    if (pre.querySelector('.code-copy')) return;
    const b = el('button', 'code-copy', '복사');
    b.type = 'button';
    b.addEventListener('click', e => {
      e.preventDefault();
      navigator.clipboard?.writeText(pre.querySelector('code')?.textContent || pre.textContent);
      toast('코드를 복사했습니다');
    });
    pre.appendChild(b);
  });
}
function jakeBubble(role, text, opts = {}) {
  const wrap = el('div', 'msg ' + (role === 'user' ? 'user' : 'ai'));
  if (opts.thinking) {
    const th = el('div', 'think');
    th.innerHTML = `<button class="think-btn" type="button"><svg viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg>사고 과정</button>
      <div class="think-body"><div><p></p></div></div>`;
    th.querySelector('p').textContent = opts.thinking;
    th.querySelector('.think-btn').addEventListener('click', () => th.classList.toggle('open'));
    wrap.appendChild(th);
  }
  const bubble = el('div', 'bubble');
  if (role === 'user') bubble.innerHTML = ESC(text).replace(/\n/g, '<br>');
  else { bubble.innerHTML = mdLite(text); decorateCode(bubble); }
  wrap.appendChild(bubble);
  if (role === 'ai') {
    const acts = el('div', 'msg-actions');
    const copy = el('button', 'mini-btn', '복사');
    copy.type = 'button';
    copy.addEventListener('click', () => { navigator.clipboard?.writeText(text); toast('복사했습니다'); });
    acts.appendChild(copy);
    if (opts.provider) acts.appendChild(el('span', 'jake-meta', `<i></i>${ESC(opts.provider)}`));
    wrap.appendChild(acts);
  }
  return wrap;
}
function jakeEmpty() {
  const box = el('div', 'jake-empty');
  box.innerHTML = `<div class="je-eyebrow"><span class="eyebrow-dot"></span>DESIGN · CODE BOT</div>
    <h2>디자인·코드 작업을 맡기세요</h2>
    <p>openbot.ink 디자인 시스템과 프로젝트 현황을 이미 알고 있습니다. 코드·CSS·diff로 바로 답합니다.</p>
    <div class="jake-starters"></div>`;
  const grid = box.querySelector('.jake-starters');
  JSTART.forEach(s => {
    const b = el('button', 'jake-starter', `<b>${ESC(s.t)}</b><span>${ESC(s.d)}</span>`);
    b.type = 'button';
    b.addEventListener('click', () => { $('jakeInput').value = s.q; jakeGrow(); $('jakeInput').focus(); });
    grid.appendChild(b);
  });
  return box;
}
function jakeRender() {
  const log = $('jakeLog');
  log.innerHTML = '';
  if (!JK.messages.length) { log.appendChild(jakeEmpty()); return; }
  const t = el('div', 'jthread');
  JK.messages.forEach(m => t.appendChild(jakeBubble(m.role === 'user' ? 'user' : 'ai', m.content, {thinking: m.thinking, provider: m.provider})));
  log.appendChild(t);
  jakeScroll();
}
function jakeMode(mode, silent) {
  if (!JMODES[mode]) return;
  JK.mode = mode;
  document.querySelectorAll('#jakeModes .jchip').forEach(c => c.classList.toggle('is-on', c.dataset.mode === mode));
  if (!silent) { $('jakeHint').textContent = `${JMODES[mode]} 모드 · 무료 풀 자동 라우팅`; jakeSave(); }
}
async function jakeStatus(force) {
  if (!force && Date.now() - JK.checkedAt < 30000) return;
  JK.checkedAt = Date.now();
  const live = $('jakeLive');
  try {
    const r = await fetch('/api/jake/status', {cache: 'no-store'});
    if (!r.ok) throw new Error(r.status);
    const d = await r.json();
    const p = d.pool || {};
    $('jakePool').textContent = p.reachable ? `${p.alive}/${p.total} 연결` : '연결 안 됨';
    live.classList.toggle('is-ok', !!p.reachable);
    live.classList.toggle('is-bad', !p.reachable);
    live.title = p.reachable ? `무료 API 풀 ${p.alive}곳 사용 가능` : '무료 API 풀에 연결하지 못했습니다';
    if (d.links?.code_server) $('jakeCode').href = d.links.code_server;
    if (d.links?.preview) $('jakePrev').href = d.links.preview;
  } catch {
    $('jakePool').textContent = '확인 불가';
    live.classList.remove('is-ok'); live.classList.add('is-bad');
  }
}
function jakeEnter() {
  jakeLoad();
  if (!$('jakeLog').childElementCount) jakeRender();
  jakeStatus(false);
  setTimeout(() => { if (window.innerWidth > 980) $('jakeInput').focus(); }, 120);
}
async function jakeSend() {
  const box = $('jakeInput');
  const text = box.value.trim();
  if (!text || JK.busy) return;
  box.value = ''; jakeGrow();
  JK.messages.push({role: 'user', content: text});
  const t = jakeThread();
  t.appendChild(jakeBubble('user', text));
  const ai = el('div', 'msg ai');
  const bubble = el('div', 'bubble', '<span class="typing"><i></i><i></i><i></i></span>');
  ai.appendChild(bubble);
  t.appendChild(ai);
  jakeScroll();
  JK.busy = true;
  $('jakeSend').disabled = true;
  $('jakeInput').disabled = true;

  const thinking = {text: '', node: null};
  let answer = '', provider = '', failed = '';
  try {
    const res = await fetch('/api/jake/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({messages: JK.messages.slice(-24).map(m => ({role: m.role, content: m.content})), mode: JK.mode, stream: true}),
    });
    if (!res.ok || !res.body) {
      const d = await res.json().catch(() => ({}));
      throw new Error(d.detail || String(res.status));
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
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
        if (ev.provider) { provider = ev.provider; $('jakeRoute').textContent = provider; }
        if (ev.fallback) toast('풀 라우터 대신 사이트 무료 풀로 답했습니다');
        if (ev.thinking) {
          thinking.text += ev.thinking;
          if (!thinking.node) {
            thinking.node = el('div', 'think');
            thinking.node.innerHTML = `<button class="think-btn" type="button"><svg viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg><span>생각하는 중…</span></button>
              <div class="think-body"><div><p></p></div></div>`;
            thinking.node.querySelector('.think-btn').addEventListener('click', () => thinking.node.classList.toggle('open'));
            ai.insertBefore(thinking.node, bubble);
          }
          thinking.node.querySelector('.think-body p').textContent = thinking.text;
        }
        if (ev.text) {
          answer += ev.text;
          bubble.innerHTML = mdLite(answer);
          decorateCode(bubble);
          jakeScroll();
        }
        if (ev.error) throw new Error(ev.error);
      }
    }
    if (!answer) throw new Error('empty_reply');
    if (thinking.node) {
      thinking.node.querySelector('.think-btn span').textContent = '사고 과정';
      thinking.node.classList.remove('open');
    }
    bubble.innerHTML = mdLite(answer);
    decorateCode(bubble);
    const acts = el('div', 'msg-actions');
    const copy = el('button', 'mini-btn', '복사');
    copy.type = 'button';
    copy.addEventListener('click', () => { navigator.clipboard?.writeText(answer); toast('복사했습니다'); });
    acts.appendChild(copy);
    if (provider) acts.appendChild(el('span', 'jake-meta', `<i></i>${ESC(provider)}`));
    ai.appendChild(acts);
    if (provider) $('jakeRoute').textContent = provider;
    JK.messages.push({role: 'assistant', content: answer, thinking: thinking.text || undefined, provider: provider || undefined});
    jakeSave();
  } catch (err) {
    const msg = String(err.message || err);
    const map = {
      pool_unavailable: '무료 API 풀이 지금 모두 응답하지 않습니다. 잠시 뒤 다시 보내 주세요.',
      upstream: '모델 응답이 중간에 끊겼습니다. 다시 보내 주세요.',
      empty_reply: '모델이 빈 응답을 보냈습니다. 다시 시도해 주세요.',
      timeout: '응답이 오래 걸려 끊겼습니다. 다시 보내 주세요.',
      busy: '지금 요청이 몰리고 있습니다. 잠시 뒤 다시 보내 주세요.',
    };
    failed = msg;
    bubble.innerHTML = mdLite(map[msg] || '응답을 받지 못했습니다. 잠시 뒤 다시 시도해 주세요.');
    bubble.classList.add('jake-err');
    if (JK.messages.length && JK.messages[JK.messages.length - 1].role === 'user') JK.messages.pop();
  } finally {
    JK.busy = false;
    $('jakeSend').disabled = false;
    $('jakeInput').disabled = false;
    $('jakeInput').focus();
    jakeScroll();
    if (failed) jakeStatus(true);
  }
}
jakeLoad();
$('jakeForm').addEventListener('submit', e => { e.preventDefault(); jakeSend(); });
$('jakeSend').addEventListener('click', e => { e.preventDefault(); jakeSend(); });
$('jakeInput').addEventListener('input', jakeGrow);
$('jakeInput').addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); jakeSend(); }
});
$('jakeModes').addEventListener('click', e => {
  const b = e.target.closest('.jchip');
  if (b) jakeMode(b.dataset.mode);
});
$('jakeReset').addEventListener('click', () => {
  JK.messages = [];
  jakeSave();
  jakeRender();
  toast('이 봇의 대화를 지웠습니다');
  $('jakeInput').focus();
});

/* ─────────────── video pipeline ─────────────── */
function looksLikeCampaign(t) { return /(체험단|리뷰노트|클라우드리뷰|모단)/.test(t) && /(찾|신청|스캔|모아|골라)/.test(t); }

async function postVideo(prompt) {
  const bodies = [
    {prompt, seconds: S.seconds, duration: S.seconds, resolution: S.resolution},
    {prompt, seconds: S.seconds, resolution: S.resolution},
    {prompt},
  ];
  let last = null;
  for (const body of bodies) {
    const r = await fetch('/api/video', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const j = await r.json().catch(() => ({}));
    if (r.ok) return j;
    last = {status: r.status, detail: j.detail || j.error || String(r.status)};
    if (r.status !== 422 && r.status !== 400) break;
  }
  const err = new Error(last?.detail || 'invalid_request'); err.status = last?.status; throw err;
}

function buildVideoCard(prompt) {
  const card = el('div', 'card');
  card.innerHTML = `
    <div class="card-head"><i class="dot"></i>영상 생성 중<span class="spacer"></span><b class="pct">0%</b></div>
    <div class="stages">${STAGES.map((st, i) => `<div class="stage-step${i === 0 ? ' on' : ''}" data-stage="${st.key}"><span class="sd"></span><span>${st.label}</span>${i < STAGES.length - 1 ? '<i class="line"></i>' : ''}</div>`).join('')}</div>
    <div class="progress"><i style="width:4%"></i></div>
    <div class="card-note">요청 · ${S.seconds}초 · ${S.resolution}</div>
    <div class="card-meta"><span>경과 <b class="elapsed">0:00</b></span><span>남은 시간 <b class="eta">–</b></span><span class="q"></span></div>`;
  return card;
}

function stageIndex(stage) {
  if (!stage) return -1;
  const s = String(stage).toLowerCase();
  if (/story|prompt|plan|queue/.test(s)) return 0;
  if (/render|scene|video|i2v|frame/.test(s)) return 1;
  if (/upscale|compose|audio|mix|concat/.test(s)) return 2;
  if (/encode|mp4|finish|done/.test(s)) return 3;
  return -1;
}

async function startVideo(prompt, opts = {}) {
  const inChat = !!opts.inChat;
  if (!prompt.trim()) { toast('영상을 설명해 주세요'); return; }
  let card;
  if (inChat) {
    addBubble('user', prompt);
    card = buildVideoCard(prompt);
    thread().appendChild(card);
    scrollDown();
  } else {
    card = buildVideoCard(prompt);
    $('videoStage').innerHTML = '';
    $('videoStage').appendChild(card);
    card.scrollIntoView({block: 'nearest', behavior: 'smooth'});
  }
  setBusy(true);
  const started = Date.now();

  const bar = card.querySelector('.progress i');
  const note = card.querySelector('.card-note');
  const pct = card.querySelector('.pct');
  const elapsedEl = card.querySelector('.elapsed');
  const etaEl = card.querySelector('.eta');
  const qEl = card.querySelector('.q');
  let stageNow = -1;

  const totalEst = estimate(S.seconds, S.resolution);
  const tick = setInterval(() => {
    const sec = Math.floor((Date.now() - started) / 1000);
    elapsedEl.textContent = `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')}`;
    const left = Math.max(0, totalEst - sec);
    etaEl.textContent = left ? `약 ${fmtDuration(left)}` : '마무리 중';
    const p = Math.min(96, Math.max(4, sec / totalEst * 100));
    if (p > parseFloat(bar.style.width || '0')) { bar.style.width = p + '%'; pct.textContent = Math.round(p) + '%'; }
    if (!card.dataset.stage) {
      const idx = Math.min(3, Math.floor(p / 26));
      if (idx !== stageNow) {
        stageNow = idx;
        card.querySelectorAll('.stage-step').forEach((n, i) => n.classList.toggle('on', i <= idx));
      }
    }
  }, 1000);

  try {
    const j = await postVideo(prompt);
    if (!j.id) throw new Error(j.detail || 'invalid_request');
    pollVideo(j.id, card, {started, tick, totalEst, prompt});
  } catch (e) {
    clearInterval(tick);
    const d = String(e.message || e);
    const map = {
      not_configured: '영상 엔진이 아직 연결되지 않았습니다.',
      monthly_cap: '이번 달 영상 한도를 다 썼습니다.',
      busy: '다른 영상이 생성 중입니다. 잠시 뒤 다시 시도해 주세요.',
      invalid_request: '요청 형식이 맞지 않습니다. 잠시 뒤 다시 시도해 주세요.',
      unauthorized: '영상 엔진 인증에 실패했습니다. 관리자 패치가 필요합니다.',
      bad_pass: '영상 엔진이 아직 잠겨 있습니다(소유자 인증).',
    };
    note.textContent = map[d] || `영상 요청을 시작하지 못했습니다 (${d}).`;
    card.querySelector('.progress i').style.width = '0%';
    pct.textContent = '–';
    setBusy(false);
  }
}

async function pollVideo(id, card, ctx) {
  const {started, tick, totalEst, prompt} = ctx;
  const bar = card.querySelector('.progress i');
  const note = card.querySelector('.card-note');
  const pct = card.querySelector('.pct');
  const etaEl = card.querySelector('.eta');
  const deadline = Date.now() + 20 * 60 * 1000;

  while (Date.now() < deadline) {
    await new Promise(r => setTimeout(r, 2500));
    try {
      const r = await fetch(`/api/video/${id}`, {cache: 'no-store'});
      const j = await r.json();
      if (j.state === 'error' || j.error) {
        clearInterval(tick);
        note.textContent = '생성에 실패했습니다: ' + (j.error || '알 수 없는 오류');
        pct.textContent = '실패';
        setBusy(false); return;
      }
      if (j.state === 'done' || j.state === 'ready' || j.video_url) {
        clearInterval(tick);
        bar.style.width = '100%'; pct.textContent = '100%';
        card.querySelectorAll('.stage-step').forEach(n => n.classList.add('on'));
        const url = j.video_url || `/api/video/${id}.mp4`;
        renderVideoDone(card, j.download_url || url, {prompt, id, j});
        setBusy(false); return;
      }

      // real progress if the backend reports it, otherwise the time estimate
      let p = 0;
      if (typeof j.progress === 'number') p = j.progress <= 1 ? j.progress * 100 : j.progress;
      const elapsed = (Date.now() - started) / 1000;
      p = Math.max(p, Math.min(94, elapsed / totalEst * 100));
      if (p > 0) { bar.style.width = p + '%'; pct.textContent = Math.round(p) + '%'; }

      const idx = stageIndex(j.stage);
      if (idx >= 0) {
        card.dataset.stage = '1';
        card.querySelectorAll('.stage-step').forEach((n, i) => n.classList.toggle('on', i <= idx));
      }
      if (j.eta_sec || j.eta_seconds) etaEl.textContent = `약 ${fmtDuration(Math.round(j.eta_sec || j.eta_seconds))}`;
      if (j.stage_label) note.textContent = j.stage_label;
      else if (j.stage) note.textContent = `단계 · ${j.stage}`;
      else note.textContent = `요청 · ${S.seconds}초 · ${S.resolution}`;
    } catch { /* keep polling */ }
  }
  clearInterval(tick);
  note.textContent = '시간이 오래 걸리고 있습니다. 잠시 뒤 다시 확인해 주세요.';
  setBusy(false);
}

function renderVideoDone(card, url, {prompt, id, j}) {
  const wrap = el('div', 'vid-wrap');
  const v = document.createElement('video');
  v.controls = true; v.playsInline = true; v.preload = 'metadata'; v.src = url;
  wrap.appendChild(v);

  const meta = [];
  meta.push(`<span>요청 ${S.seconds}초 · ${S.resolution}</span>`);
  if (j?.duration) meta.push(`<span>실제 ${Number(j.duration).toFixed(1)}초</span>`);
  if (j?.resolution) meta.push(`<span>${j.resolution}</span>`);
  if (j?.bytes) meta.push(`<span>${(j.bytes / 1048576).toFixed(1)}MB</span>`);

  card.innerHTML = `<div class="card-head"><i class="dot" style="background:var(--ok)"></i>영상 완성<span class="spacer"></span><small style="color:var(--faint);font-weight:450">${ESC(prompt).slice(0, 38)}</small></div>
    <div class="vc-meta" style="margin:0 0 10px"></div>
    <div class="card-actions"><a class="btn-mini" download href="${url}">MP4 다운로드</a><button class="btn-mini" type="button" data-again>다시 만들기</button></div>`;
  card.querySelector('.vc-meta').innerHTML = meta.join('');
  card.insertBefore(wrap, card.querySelector('.card-actions'));

  v.addEventListener('loadedmetadata', () => {
    const dur = Math.round(v.duration * 10) / 10;
    const m = `<span>${v.videoWidth}×${v.videoHeight}</span><span>${dur}초</span>`;
    card.querySelector('.vc-meta').innerHTML += m;
    if (S.seconds >= 5 && dur < S.seconds - 1.5) {
      const warn = el('div', 'card-note', `요청한 ${S.seconds}초보다 짧은 ${dur}초로 만들어졌습니다. 영상 엔진 수리가 진행 중입니다.`);
      warn.style.marginTop = '8px'; warn.style.color = 'var(--warn)';
      card.appendChild(warn);
    }
  });
  card.querySelector('[data-again]')?.addEventListener('click', () => {
    $('videoPrompt').value = prompt;
    setView('video');
    $('videoGo').click();
  });
  if (S.view === 'video') card.scrollIntoView({block: 'nearest', behavior: 'smooth'});
  else scrollDown();
}

$('videoGo').addEventListener('click', () => {
  const prompt = $('videoPrompt').value.trim();
  if (!prompt) { $('videoPrompt').focus(); toast('프롬프트를 먼저 적어 주세요'); return; }
  startVideo(prompt, {inChat: false});
});
$('videoPrompt').addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); $('videoGo').click(); }
});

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
  } catch {
    card.querySelector('.card-note').textContent = '스캔을 마치지 못했습니다. 잠시 뒤 다시 시도해 주세요.';
  }
}
function renderCampaign(card, d) {
  const items = (d.items || []).slice(0, 6);
  card.innerHTML = `<div class="card-head"><i class="dot" style="background:var(--ok)"></i>체험단 ${d.items?.length || 0}건</div>
    ${items.map(it => `<div style="padding:8px 0;border-top:1px solid var(--line-2)"><div style="font-size:13px">${ESC(it.title || '제목 없음')}</div><div class="card-note">${ESC(it.site || '')}${it.value ? ' · ' + ESC(String(it.value)) : ''}</div></div>`).join('')}
    <div class="card-note" style="margin-top:9px">${ESC(d.summary || '신청은 대화로 이어서 지시해 주세요.')}</div>`;
  scrollDown();
}

/* ─────────────── diagnostics ─────────────── */
const CHECKS = [
  ['server', '서버·파드'], ['models', '모델 풀'], ['chat', '채팅 경로'],
  ['video', '영상 파이프라인'], ['gateway', '분산 게이트웨이'], ['storage', '스토리지·백업'],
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
  $('diagSub').textContent = '서버 · 모델 · 영상 · 게이트웨이를 지금 상태로 확인합니다.';
  CHECKS.forEach(([k, n]) => diagRow(k, n, 'run', '확인 중…', 0));

  try {
    const heal = $('diagHeal').checked;
    const r = heal
      ? await fetch('/api/diagnostics/run', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({heal: true})})
      : await fetch('/api/diagnostics/full', {cache: 'no-store'});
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
  } catch {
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

window.__openbot = {setView, openDiag, runDiag, addBubble, S, JK, jakeSend, jakeStatus, jakeRender};
if (location.hash === '#status') setTimeout(openDiag, 400);
