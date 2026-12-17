const url = window.JADOOYE_SUPABASE_URL || '';
const key = window.JADOOYE_SUPABASE_ANON_KEY || '';
const configured = /^https:\/\/[\w-]+\.supabase\.co$/.test(url) && !!key && !key.includes('YOUR_');
const endpoint = configured ? `${url}/functions/v1/jad-api` : '';
const PROFILE_KEY = 'jadouye_profile_v1';
// Admin preview is one-shot and cannot modify the saved profile or send events.
const registrationPreview = (() => {
  try {
    const enabled = sessionStorage.getItem('jad_admin_form_preview_v1') === '1';
    sessionStorage.removeItem('jad_admin_form_preview_v1');
    return enabled;
  } catch { return false; }
})();
const profile = (() => { try { return JSON.parse(localStorage.getItem(PROFILE_KEY) || 'null'); } catch { return null; } })();
const sessionId = crypto.randomUUID();
let currentGame = null;
let closed = false;
let heartbeatTimer;
let profileReady = false;
let flushing = false;
const queueKey = profile?.id ? `jad_event_queue_v1_${profile.id}` : '';
function readQueue() {
  try {
    const items = JSON.parse(localStorage.getItem(queueKey) || '[]');
    return Array.isArray(items) ? items : [];
  } catch { return []; }
}
function saveQueue(items) {
  try { localStorage.setItem(queueKey, JSON.stringify(items)); return true; }
  catch { console.warn('فضای ذخیرهٔ رویداد روی این دستگاه کافی نیست.'); return false; }
}


const byId = id => document.getElementById(id);
const modal = byId('jad-login-modal');
const status = byId('jad-cloud-status');
const idBox = byId('jad-profile-label');

async function sendToSecureApi(action, payload, keepalive = false) {
  if (!configured) return { ok: false, error: 'not_configured' };
  try {
    const response = await fetch(endpoint, {
      method: 'POST', keepalive,
      // A stalled connection must not lock the queue indefinitely.
      ...(globalThis.AbortSignal?.timeout ? { signal: AbortSignal.timeout(10000) } : {}),
      headers: { apikey: key, 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, [action]: payload })
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
      console.warn('درخواست امن ثبت داده ناموفق بود:', result.error || response.status);
      return { ok: false, error: result.error || 'request_failed' };
    }
    return { ok: true, data: result };
  } catch (err) {
    console.warn('اتصال امن به سرور برقرار نشد:', err);
    return { ok: false, error: 'network_error' };
  }
}

async function ensureProfile() {
  if (profileReady) return true;
  const result = await sendToSecureApi('profile', { ...profile, device_info: deviceInfo() });
  if (!result.ok) {
    localStorage.removeItem('jad_profile_uploaded_' + profile.id);
    status.textContent = 'پروفایل آنلاین ثبت نشد؛ تلاش دوباره انجام می‌شود.';
    return false;
  }
  profileReady = true;
  localStorage.setItem('jad_profile_uploaded_' + profile.id, '1');
  status.textContent = 'اتصال امن ثبت داده: فعال';
  return true;
}

async function flushQueue(keepalive = false) {
  if (registrationPreview || flushing || !configured || !profile?.id) return;
  flushing = true;
  try {
    if (!await ensureProfile()) return;
    // Keep failed items for later; continue with newer events if an old item is rejected.
    for (const item of readQueue()) {
      const result = await sendToSecureApi('event', item, keepalive);
      if (result.ok) {
        saveQueue(readQueue().filter(event => event.client_event_id !== item.client_event_id));
      } else if (['network_error', 'rate_limited', 'rate_limiter_unavailable', 'server_not_configured'].includes(result.error)) {
        break;
      }
    }
  } finally { flushing = false; }
}

async function sendEvent(eventType, details = {}, game = currentGame, keepalive = false) {
  if (registrationPreview || !configured || !profile?.id) return;
  const event = {
    client_event_id: crypto.randomUUID(),
    student_id: profile.id,
    session_id: sessionId,
    game_id: game?.id || null,
    event_type: eventType,
    game_name: game?.name || null,
    operation: game?.operation || window.gameState?.operation || null,
    occurred_at: new Date().toISOString(),
    details
  };
  if (!saveQueue([...readQueue(), event])) {
    status.textContent = 'ذخیرهٔ موقت رویداد ممکن نشد؛ فضای دستگاه را بررسی کنید.';
    return;
  }
  await flushQueue(keepalive);
}

function deviceInfo() {
  return {
    userAgent: navigator.userAgent || '',
    platform: navigator.userAgentData?.platform || navigator.platform || 'unknown',
    mobile: navigator.userAgentData?.mobile ?? /Android|iPhone|iPad|Mobile/i.test(navigator.userAgent),
    language: navigator.language || '',
    screen: `${screen.width}x${screen.height}`,
    touchPoints: navigator.maxTouchPoints || 0
  };
}

async function startSession() {
  if (!configured) status.textContent = 'برای ذخیرهٔ آنلاین، باید تنظیمات Supabase و تابع امن سرور تکمیل شود.';
  else status.textContent = 'با ادامه، مشخصات و رویدادهای بازی برای داشبورد مدیر ذخیره می‌شوند.';
  if (registrationPreview) { byId('jad-test-notice').hidden = false; modal.hidden = false; return; }
  if (!profile) { modal.hidden = false; return; }
  modal.hidden = true;
  idBox.textContent = `کاربر: ${profile.full_name} · ${profile.class_name}`;
  byId('jad-profile-tools').hidden = false;
  if (configured) await ensureProfile();
  else status.textContent = 'تنظیم Supabase کامل نشده؛ اطلاعات فقط روی همین دستگاه می‌ماند.';
  await sendEvent('session_start', { device: deviceInfo() }, null);
  heartbeatTimer = setInterval(() => sendEvent('heartbeat', { visible: document.visibilityState === 'visible' }, currentGame), 30000);
}

byId('jad-login-form').addEventListener('submit', async e => {
  e.preventDefault();
  const data = Object.fromEntries(new FormData(e.currentTarget));
  const errorBox = byId('jad-form-error');
  clearTimeout(window.jadFormErrorTimer);
  const values = Object.values(data).map(value => String(value || '').trim());
  const invalidName = String(data.full_name || '').trim().length < 2;
  if (values.some(value => !value) || invalidName) {
    errorBox.textContent = invalidName && values.every(Boolean)
      ? 'نام و نام خانوادگی باید دست‌کم دو حرف داشته باشد.'
      : 'لطفاً همهٔ جاهای خالی را با اطلاعات درست پر کن.';
    errorBox.hidden = false;
    errorBox.style.animation = 'none'; void errorBox.offsetHeight; errorBox.style.animation = '';
    window.jadFormErrorTimer = setTimeout(() => { errorBox.hidden = true; }, 2000);
    [...e.currentTarget.querySelectorAll('input[required]')].find(input => !input.value.trim())?.focus();
    return;
  }
  errorBox.hidden = true;
  if (registrationPreview) { modal.hidden = true; return; }
  const p = { id: crypto.randomUUID(), full_name: data.full_name.trim(), school: data.school.trim(), class_name: data.class_name.trim(), teacher: data.teacher.trim() };
  localStorage.setItem(PROFILE_KEY, JSON.stringify(p));
  location.reload();
});

async function endSession(reason = 'page_exit') {
  if (registrationPreview || closed || !profile || !configured) return;
  closed = true;
  clearInterval(heartbeatTimer);
  await sendEvent('session_end', { reason, game_open: !!currentGame }, currentGame, true);
}
window.addEventListener('online', () => flushQueue());
window.addEventListener('pagehide', () => endSession('pagehide'));
window.addEventListener('beforeunload', () => endSession('beforeunload'));

globalThis.JadooTracker = {
  startGame(name, operation) {
    if (currentGame) this.endGame('replaced');
    currentGame = { id: crypto.randomUUID(), name, operation };
    sendEvent('game_start', { started_at: new Date().toISOString() }, currentGame);
  },
  endGame(reason = 'completed', summary = {}) {
    if (!currentGame) return;
    sendEvent('game_end', { ended_at: new Date().toISOString(), reason, ...summary }, currentGame);
    currentGame = null;
  },
  wrong({ question, submitted, correct, operation } = {}) {
    sendEvent('wrong_answer', { question: question || null, submitted: submitted ?? null, correct: correct ?? null }, { ...currentGame, operation: operation || currentGame?.operation });
  }
};

startSession();
