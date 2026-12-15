import { createClient } from 'https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2/+esm';

const url = window.JADOOYE_SUPABASE_URL || '';
const key = window.JADOOYE_SUPABASE_ANON_KEY || '';
const configured = /^https:\/\/[\w-]+\.supabase\.co$/.test(url) && key && !key.includes('YOUR_');
const supabase = configured ? createClient(url, key, { auth: { persistSession: false } }) : null;
const PROFILE_KEY = 'jadouye_profile_v1';
const profile = (() => { try { return JSON.parse(localStorage.getItem(PROFILE_KEY) || 'null'); } catch { return null; } })();
const sessionId = crypto.randomUUID();
let currentGame = null;
let closed = false;
let heartbeatTimer;

const byId = id => document.getElementById(id);
const modal = byId('jad-login-modal');
const status = byId('jad-cloud-status');
const idBox = byId('jad-profile-label');

async function sendEvent(eventType, details = {}, game = currentGame) {
  if (!supabase || !profile?.id) return;
  try {
    const { error } = await supabase.from('activity_events').insert({
      student_id: profile.id,
      session_id: sessionId,
      game_id: game?.id || null,
      event_type: eventType,
      game_name: game?.name || null,
      operation: game?.operation || window.gameState?.operation || null,
      occurred_at: new Date().toISOString(),
      details
    });
    if (error) console.warn('ثبت رویداد ناموفق بود:', error.message);
  } catch (err) { console.warn('ثبت رویداد ناموفق بود:', err); }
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
  if (!supabase) status.textContent = 'برای ذخیرهٔ آنلاین، تنظیم Supabase در فایل supabase-config.js باید تکمیل شود.';
  else status.textContent = 'با ادامه، مشخصات و رویدادهای بازی برای داشبورد مدیر ذخیره می‌شوند.';
  if (!profile) { modal.hidden = false; return; }
  modal.hidden = true;
  idBox.textContent = `کاربر: ${profile.full_name} · ${profile.class_name}`;
  byId('jad-profile-tools').hidden = false;
  if (supabase) {
    if (!localStorage.getItem('jad_profile_uploaded_' + profile.id)) {
      const { error } = await supabase.from('students').insert({
        id: profile.id, full_name: profile.full_name, school: profile.school,
        class_name: profile.class_name, teacher: profile.teacher, device_info: deviceInfo()
      });
      if (!error || error.code === '23505') localStorage.setItem('jad_profile_uploaded_' + profile.id, '1');
      else console.warn('پروفایل ثبت نشد:', error.message);
    }
    status.textContent = 'اتصال ثبت داده: فعال';
  } else status.textContent = 'تنظیم Supabase کامل نشده؛ اطلاعات فعلاً فقط روی همین دستگاه می‌ماند.';
  await sendEvent('session_start', { device: deviceInfo() }, null);
  heartbeatTimer = setInterval(() => sendEvent('heartbeat', { visible: document.visibilityState === 'visible' }, currentGame), 30000);
}

byId('jad-login-form').addEventListener('submit', async e => {
  e.preventDefault();
  const data = Object.fromEntries(new FormData(e.currentTarget));
  const p = { id: crypto.randomUUID(), full_name: data.full_name.trim(), school: data.school.trim(), class_name: data.class_name.trim(), teacher: data.teacher.trim() };
  localStorage.setItem(PROFILE_KEY, JSON.stringify(p));
  location.reload();
});

byId('jad-change-user').addEventListener('click', async () => {
  if (!confirm('برای این دستگاه کاربر جدید ثبت شود؟ اطلاعات ورود فعلی پاک می‌شود.')) return;
  await endSession('change_user');
  localStorage.removeItem(PROFILE_KEY);
  location.reload();
});

async function endSession(reason = 'page_exit') {
  if (closed || !profile || !supabase) return;
  closed = true;
  clearInterval(heartbeatTimer);
  const payload = {
    student_id: profile.id, session_id: sessionId, game_id: currentGame?.id || null,
    game_name: currentGame?.name || null, event_type: 'session_end',
    operation: currentGame?.operation || null,
    occurred_at: new Date().toISOString(), details: { reason, game_open: !!currentGame }
  };
  const endpoint = `${url}/rest/v1/activity_events`;
  try {
    fetch(endpoint, { method: 'POST', keepalive: true, headers: { apikey: key, Authorization: `Bearer ${key}`, 'Content-Type': 'application/json', Prefer: 'return=minimal' }, body: JSON.stringify(payload) });
  } catch {}
}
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
