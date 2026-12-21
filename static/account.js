const $ = s => document.querySelector(s);
const h = (tag, props = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) k.startsWith('on') ? e.addEventListener(k.slice(2), v) : e[k] = v;
  e.append(...kids);
  return e;
};
const when = t => new Date(t * 1000).toLocaleString();
let timer = 0;

function say(text, bad) {
  const n = $('#notice');
  n.textContent = text;
  n.className = bad ? 'bad' : 'good';
  clearTimeout(timer);
  timer = setTimeout(() => { n.textContent = ''; }, 6000);
}
async function api(url, body) {
  const r = await fetch(url, { method: body ? 'POST' : 'GET', headers: { 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (r.status === 401) { location = '/login'; throw 0; }
  if (!r.ok) { say(d.error || 'Something went wrong.', true); throw 0; }
  return d;
}
const run = fn => async (...a) => { try { await fn(...a); } catch (e) { if (e) console.error(e); } };

async function load() {
  const d = await api('/api/me');
  $('#who').textContent = `${d.user} (${d.role})`;
  $('#adminlink').hidden = !d.perms.includes('panel.open');
  $('#must').hidden = !d.mustChange;
  $('#home').hidden = d.mustChange;
  $('#sessions').replaceChildren(...d.sessions.map(s => h('tr', {},
    h('td', {}, s.ip), h('td', { title: s.agent }, s.agent.slice(0, 40) || 'unknown'), h('td', {}, when(s.created)), h('td', {}, when(s.seen)),
    h('td', {}, h('button', { onclick: run(async () => {
      await api(`/api/me/sessions/${s.id}/revoke`, {});
      if (s.current) location = '/login'; else { say('Signed out on that device.'); load(); }
    }) }, s.current ? 'Log out here' : 'Sign out')))));
}

$('#save').onclick = run(async () => {
  if ($('#new').value !== $('#again').value) { say('The two new passwords differ.', true); return; }
  const forced = !$('#must').hidden;
  await api('/api/me/password', { current: $('#cur').value, new: $('#new').value });
  for (const id of ['#cur', '#new', '#again']) $(id).value = '';
  say('Password saved. Other devices were signed out.');
  load();
  if (forced) location = '/';
});
$('#others').onclick = run(async () => { await api('/api/me/sign-out-others', {}); say('Other devices are signed out.'); load(); });
$('#logout').onclick = run(async () => { await api('/api/logout', {}); location = '/login'; });
load().catch(() => {});