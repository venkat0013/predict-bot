const $ = s => document.querySelector(s);
const h = (tag, props = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) k.startsWith('on') ? e.addEventListener(k.slice(2), v) : e[k] = v;
  e.append(...kids);
  return e;
};
const when = t => t ? new Date(t * 1000).toLocaleString() : 'never';
let me = { perms: [], assignable: [] }, timer = 0;
const can = p => me.perms.includes(p);  // only decides what is shown; the server checks every request again

function say(text, bad) {
  const n = $('#notice');
  n.textContent = text;
  n.className = bad ? 'bad' : 'good';
  clearTimeout(timer);
  timer = setTimeout(() => { n.textContent = ''; }, 6000);
}
async function api(url, method = 'GET', body) {
  const r = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (r.status === 401) { location = '/login'; throw 0; }
  if (r.status === 403 && d.mustChange) { location = '/account'; throw 0; }
  if (!r.ok) { say(d.error || 'Something went wrong.', true); throw 0; }
  return d;
}
const run = fn => async (...a) => { try { await fn(...a); } catch (e) { if (e) console.error(e); } };

function showSecret(name, password, why) {
  const box = $('#secret');
  box.replaceChildren(
    h('p', {}, `Temporary password for ${name}: `, h('code', {}, password)),
    h('p', { className: 'dim' }, `${why} Shown once. ${name} must choose a new password at the next login.`),
    h('button', { onclick: () => { navigator.clipboard?.writeText(password); say('Copied.'); } }, 'Copy'), ' ',
    h('button', { onclick: () => { box.hidden = true; box.replaceChildren(); } }, 'Done'));
  box.hidden = false;
  box.scrollIntoView({ block: 'nearest' });
}

// ---------- users ----------
async function loadUsers() {
  const d = await api('/api/admin/users');
  $('#users').replaceChildren(...d.users.map(userRow));
}
const userRow = u => {
  const roleCell = h('td', {});
  if (u.manageable && can('users.set_role')) {
    roleCell.append(h('select', { onchange: run(async e => {
      await api(`/api/admin/users/${u.id}/role`, 'POST', { role: e.target.value });
      say(`${u.name} is now ${e.target.value}.`); loadUsers();
    }) }, ...[...new Set([...me.assignable, u.role])].map(r => h('option', { value: r, textContent: r, selected: r === u.role }))));
  } else roleCell.append(h('span', { className: 'badge ' + (u.role === 'owner' || u.role === 'admin' ? 'admin' : '') }, u.role));
  const status = h('td', {}, u.disabled ? h('span', { className: 'badge off' }, 'disabled')
    : u.mustChange ? h('span', { className: 'badge warn' }, 'new password due') : h('span', { className: 'badge' }, 'active'));
  const act = h('td', { className: 'actions' });
  if (!u.manageable) act.append(h('small', {}, u.name === me.user ? 'You' : ''));
  else {
    if (can('users.disable')) act.append(h('button', { onclick: run(async () => {
      await api(`/api/admin/users/${u.id}/disable`, 'POST', { disabled: !u.disabled });
      say(u.disabled ? `${u.name} can log in again.` : `${u.name} is disabled and signed out.`); loadUsers();
    }) }, u.disabled ? 'Enable' : 'Disable'));
    if (can('users.reset_password')) act.append(h('button', { onclick: run(async () => {
      if (!confirm(`Reset the password for ${u.name}? They are signed out everywhere.`)) return;
      const d = await api(`/api/admin/users/${u.id}/reset-password`, 'POST', {});
      showSecret(u.name, d.password, 'Password reset.'); loadUsers();
    }) }, 'Reset password'));
    if (can('users.sign_out')) act.append(h('button', { onclick: run(async () => {
      await api(`/api/admin/users/${u.id}/sign-out`, 'POST', {}); say(`${u.name} is signed out everywhere.`); loadUsers();
    }) }, 'Sign out'));
    if (can('users.delete')) act.append(h('button', { className: 'danger', onclick: run(async () => {
      const t = prompt(`This deletes ${u.name} with all trades and history. Type the username to confirm.`);
      if (t === null) return;
      await api(`/api/admin/users/${u.id}`, 'DELETE', { confirm: t });
      say(`${u.name} was deleted.`); loadUsers();
    }) }, 'Delete'));
  }
  return h('tr', {}, h('td', {}, u.name), roleCell, status, h('td', {}, String(u.sessions)), act);
};
$('#new-go').onclick = run(async () => {
  const d = await api('/api/admin/users', 'POST', { username: $('#new-name').value, role: $('#new-role').value });
  $('#new-name').value = '';
  showSecret(d.user.name, d.password, 'Account created.'); loadUsers();
});

// ---------- sessions, audit, roles ----------
async function loadSessions() {
  const d = await api('/api/admin/sessions');
  $('#sessions').replaceChildren(...d.sessions.map(s => h('tr', {},
    h('td', {}, `${s.user} (${s.role})`), h('td', {}, s.ip), h('td', { title: s.agent }, s.agent.slice(0, 40) || 'unknown'),
    h('td', {}, when(s.created)), h('td', {}, when(s.seen)),
    h('td', {}, s.current ? h('small', {}, 'This session')
      : (s.manageable && can('sessions.revoke')) ? h('button', { onclick: run(async () => {
        await api(`/api/admin/sessions/${s.id}/revoke`, 'POST', {}); say('Session ended.'); loadSessions();
      }) }, 'End session') : ''))));
}
async function loadAudit() {
  const d = await api('/api/admin/audit');
  $('#audit').replaceChildren(...d.events.map(e => h('tr', {},
    ...[e.time, e.actor, e.action.replaceAll('_', ' '), e.target, e.ip, e.detail].map(v => h('td', {}, v || '')))));
}
async function loadRoles() {
  const d = await api('/api/admin/roles');
  $('#matrix').replaceChildren(
    h('thead', {}, h('tr', {}, h('th', {}, 'Permission'), ...d.roles.map(r => h('th', {}, r.label)))),
    h('tbody', {}, ...Object.entries(d.permissions).map(([p, text]) => h('tr', {},
      h('td', { title: p }, text), ...d.roles.map(r => h('td', {}, r.perms.includes(p) ? '✓' : ''))))));
}

// ---------- tabs ----------
const tabs = { users: [loadUsers, 'users.view'], sessions: [loadSessions, 'sessions.view'], audit: [loadAudit, 'audit.view'], roles: [loadRoles, 'panel.open'] };
function open(name) {
  for (const k in tabs) {
    $('#p-' + k).hidden = k !== name;
    $('#t-' + k).setAttribute('aria-selected', k === name);
  }
  run(tabs[name][0])();
}
(async () => {
  try { me = { ...(await api('/api/me')) }; } catch { return; }
  $('#who').textContent = `${me.user} (${me.role})`;
  for (const k in tabs) { $('#t-' + k).hidden = !can(tabs[k][1]); $('#t-' + k).onclick = () => open(k); }
  $('#add').hidden = !can('users.create');
  me.assignable.forEach(r => $('#new-role').append(h('option', { value: r, textContent: r })));
  $('#new-role').value = me.assignable.includes('trader') ? 'trader' : me.assignable[0];
  open(Object.keys(tabs).find(k => can(tabs[k][1])));
})();