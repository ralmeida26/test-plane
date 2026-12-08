// Plane "apps": a Google-style app launcher (the 9-dot button in Plane's top bar) plus the
// "Org chart" item in Plane's sidebar, and two things on Plane's Members settings page: the disabled
// role select and row menu (Remove, Leave) of an instance admin, and the "Resend invite" button and the expiry of a pending
// invitation (plus the reason on the page an expired invitation link opens, and on /create-workspace once the installation
// has its one workspace, and on the sign-in and sign-up pages why an address goes no further than the email step). Loaded by the one script tag added to Plane's index.html
// (web/update-index.sh). Each app is one of the custom pages the proxy serves (/org, /clock, ...);
// it opens inside Plane's page area (an iframe in embed mode) with Plane's sidebar and top bar left
// in place. The open app lives in the URL hash (#app=<id>), so Back/Forward and reload keep it, and
// any navigation Plane makes (its router calls history.pushState) closes it.
//
// How it stays out of Plane's way: it clones Plane's own elements (an icon button in the header, the
// Drafts item in the sidebar) so the additions inherit Plane's styling, re-inserts them whenever
// React re-renders, and never touches Plane's own nodes.
(function () {
  const APPS = [
    { id: 'org', label: 'Org chart', hint: 'Who reports to whom, from you up and down', url: '/org', color: '#6250d6',
      icon: '<rect x="5.5" y="1.5" width="5" height="3.5" rx="1"/><rect x="1" y="11" width="5" height="3.5" rx="1"/><rect x="10" y="11" width="5" height="3.5" rx="1"/><path d="M8 5v3M3.5 11V8h9v3"/>' },
    { id: 'tasks', label: 'Tasks', hint: 'Your work, your team\'s queue, claims and tickets', url: '/tasks', color: '#3f76ff',
      icon: '<rect x="2" y="2" width="12" height="12" rx="2"/><path d="M5 6.25l1.25 1.25L8.5 5.25M5 10.5h6M10 6.5h1"/>' },
    { id: 'clock', label: 'Clock in / out', hint: 'Start and end your shift', url: '/clock', color: '#2a78d6',
      icon: '<circle cx="8" cy="8" r="6.25"/><path d="M8 4.5V8l2.5 1.5"/>' },
    { id: 'attendance', label: 'Attendance', hint: 'Who has not clocked in or out for too long', url: '/blank', color: '#0f8b8d',
      icon: '<path d="M2 13.5h12"/><path d="M3.5 11V7M7 11V4M10.5 11V8.5M14 11V5.5"/>' },
    { id: 'leave', label: 'Leave & absence', hint: 'Request time off, see who is away', url: '/leave', color: '#eda100',
      icon: '<rect x="1.75" y="3" width="12.5" height="11" rx="1.5"/><path d="M1.75 6.5h12.5M5 1.5v3M11 1.5v3"/><path d="M5.5 10.5l1.75 1.5L10.5 9"/>' },
    { id: 'approvals', label: 'Approvals', hint: 'Repair awards, estimates and spend waiting on you', url: '/approvals', color: '#1baf7a',
      icon: '<circle cx="8" cy="8" r="6.25"/><path d="M5 8.25l2 2 4-4.5"/>' },
    { id: 'okrs', label: 'OKRs', hint: 'Company, team and personal targets', url: '/okrs', color: '#d03b3b',
      icon: '<circle cx="8" cy="8" r="6.25"/><circle cx="8" cy="8" r="3.5"/><circle cx="8" cy="8" r="0.9" fill="currentColor"/>' },
    { id: 'admin', label: 'Admin', hint: 'Task types, intake templates and settings', url: '/admin', color: '#7a5c3e',
      icon: '<circle cx="8" cy="8" r="2.25"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M3.4 12.6l1.4-1.4M11.2 4.8l1.4-1.4"/>' },
    { id: 'docs', label: 'Technical docs', hint: 'How the apps are built, every feature and the data model', url: '/docs', color: '#52514e',
      icon: '<path d="M3 2.5h8.5a1.5 1.5 0 0 1 1.5 1.5v9.5H4.5A1.5 1.5 0 0 0 3 15z"/><path d="M3 13.5A1.5 1.5 0 0 1 4.5 12H13"/><path d="M6 6h4M6 8.5h4"/>' },
  ];
  const svg = (inner, size) => '<svg viewBox="0 0 16 16" width="' + size + '" height="' + size + '" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + inner + '</svg>';
  const GRID_ICON = svg('<circle cx="3" cy="3" r="1.4" fill="currentColor" stroke="none"/><circle cx="8" cy="3" r="1.4" fill="currentColor" stroke="none"/><circle cx="13" cy="3" r="1.4" fill="currentColor" stroke="none"/>'
    + '<circle cx="3" cy="8" r="1.4" fill="currentColor" stroke="none"/><circle cx="8" cy="8" r="1.4" fill="currentColor" stroke="none"/><circle cx="13" cy="8" r="1.4" fill="currentColor" stroke="none"/>'
    + '<circle cx="3" cy="13" r="1.4" fill="currentColor" stroke="none"/><circle cx="8" cy="13" r="1.4" fill="currentColor" stroke="none"/><circle cx="13" cy="13" r="1.4" fill="currentColor" stroke="none"/>', 16);
  const MARK = 'data-custom-org-chart';      // our sidebar item
  const PANEL = 'data-custom-app-panel';     // the panel holding the app iframe
  const LAUNCH = 'data-custom-app-launcher'; // the 9-dot button
  const POP = 'data-custom-app-popover';     // the launcher popover

  // ---- which workspace, which theme ---------------------------------------------
  // Plane's URLs start with the workspace slug (/<slug>/...). Pass it to the app so a user with
  // several workspaces sees the one they are looking at; non-workspace routes pass nothing.
  // The role (20 = admin) is kept too, when Plane includes it: the Technical docs page uses it to pick its reading view.
  let slugs = null, roles = new Map();
  fetch('/api/users/me/workspaces/', { credentials: 'same-origin' })
    .then((r) => (r.ok ? r.json() : []))
    .then((list) => { const ws = Array.isArray(list) ? list : (list && list.results) || []; slugs = new Set(ws.map((w) => w.slug)); roles = new Map(ws.map((w) => [w.slug, w.role])); })
    .catch(() => { slugs = new Set(); });
  const NOT_WORKSPACES = /^(profile|invitations|create-workspace|onboarding|sign-in|sign-up|accounts|god-mode|spaces|workspace-invitations|m|api|auth)$/;
  function currentSlug() {
    const seg = location.pathname.split('/')[1] || '';
    if (!seg || NOT_WORKSPACES.test(seg)) return null;
    if (slugs && slugs.size && !slugs.has(seg)) return null;
    return seg;
  }
  function theme() {
    const t = document.documentElement.getAttribute('data-theme') || '';
    return /dark/.test(t) ? 'dark' : (/light/.test(t) ? 'light' : '');
  }
  const audienceParam = (app, p) => { const s = currentSlug(); if (app.id === 'docs' && s && roles.get(s) === 20) p.set('audience', 'admin'); };
  function pageUrl(app) {
    const p = new URLSearchParams({ embed: '1' });
    const s = currentSlug(); if (s) p.set('workspace', s);
    const t = theme(); if (t) p.set('theme', t);
    audienceParam(app, p);
    return app.url + '?' + p.toString();
  }
  function standaloneUrl(app) {
    const p = new URLSearchParams(); const s = currentSlug(); if (s) p.set('workspace', s);
    audienceParam(app, p);
    const q = p.toString(); return app.url + (q ? '?' + q : '');
  }

  // ---- the open app: in the URL hash --------------------------------------------
  function appFromHash() {
    if (location.hash === '#org-chart') return APPS[0];  // the hash the first version used
    const m = /^#app=([a-z-]+)$/.exec(location.hash);
    return m ? APPS.find((a) => a.id === m[1]) || null : null;
  }
  const hashFor = (app) => '#app=' + app.id;

  // Plane's layout: <main> holds a column with the top app bar ("desktop-header") and, below it,
  // a flex row that contains the sidebar (#main-sidebar) and, next to it, the page area. The
  // panel goes inside that page area, so the app bar and the sidebar stay visible and usable.
  function contentArea() {
    const sidebar = document.querySelector('#main-sidebar');
    if (sidebar && sidebar.parentElement) {
      const row = sidebar.parentElement;
      const page = [...row.children]
        .filter((c) => c !== sidebar && !c.hasAttribute(PANEL) && !c.contains(sidebar))
        .map((c) => ({ c, r: c.getBoundingClientRect() }))
        .filter((x) => x.r.width > 200 && x.r.height > 100)
        .sort((a, b) => b.r.width * b.r.height - a.r.width * a.r.height)[0];
      if (page) return page.c;
    }
    const main = document.querySelector('main');
    if (!main) return null;
    const col = [...main.children].find((c) => !c.hasAttribute(PANEL));
    if (!col) return null;
    return [...col.children].find((c) => !c.hasAttribute(PANEL) && !/desktop-header/.test(c.className || '') && c.getBoundingClientRect().height > 100) || null;
  }
  let savedTitle = null, shownTitle = null;
  function mount(app) {
    const host = contentArea();
    if (!host) return;
    let panel = host.querySelector(':scope > [' + PANEL + ']');
    if (!panel) {
      document.querySelectorAll('[' + PANEL + ']').forEach((p) => p.remove());  // moved containers
      panel = document.createElement('div');
      panel.setAttribute(PANEL, '1');
      const canvas = getComputedStyle(host).backgroundColor;
      panel.style.cssText = 'position:absolute;inset:0;z-index:30;background:' + (canvas && canvas !== 'rgba(0, 0, 0, 0)' ? canvas : 'var(--color-background-100, #fff)') + ';';
      const frame = document.createElement('iframe');
      frame.style.cssText = 'display:block;width:100%;height:100%;border:0;';
      panel.appendChild(frame);
      if (getComputedStyle(host).position === 'static') host.style.position = 'relative';
      host.appendChild(panel);
    }
    const frame = panel.firstElementChild;
    if (frame.dataset.app !== app.id) { frame.dataset.app = app.id; frame.title = app.label; frame.src = pageUrl(app); }
    if (document.title !== app.label) { if (document.title !== shownTitle) savedTitle = document.title; document.title = app.label; shownTitle = app.label; }
    markActive(app);
  }
  function unmount() {
    const had = document.querySelectorAll('[' + PANEL + ']');
    had.forEach((p) => p.remove());
    if (had.length && document.title === shownTitle && savedTitle) document.title = savedTitle;
    savedTitle = shownTitle = null;
    markActive(null);
  }
  function sync() { const app = appFromHash(); if (app) mount(app); else unmount(); }
  function markActive(app) {
    const on = !!app && app.id === 'org';
    document.querySelectorAll('a[' + MARK + ']').forEach((a) => {
      if (on) { a.setAttribute('aria-current', 'page'); a.style.fontWeight = '600'; }
      else { a.removeAttribute('aria-current'); a.style.fontWeight = ''; }
    });
  }
  function open(app) {
    if (appFromHash() !== app) history.pushState(null, '', location.pathname + location.search + hashFor(app));
    sync();
  }

  // Plane's router navigates with pushState/replaceState; wrap them so the panel follows the address.
  for (const fn of ['pushState', 'replaceState']) {
    const orig = history[fn];
    history[fn] = function () { const r = orig.apply(this, arguments); setTimeout(sync, 0); return r; };
  }
  window.addEventListener('popstate', () => setTimeout(sync, 0));
  window.addEventListener('hashchange', () => setTimeout(sync, 0));

  // ---- the 9-dot launcher in Plane's top bar ----------------------------------------
  function headerActions() {
    const header = document.querySelector('.desktop-header');
    if (!header) return null;
    const blocks = header.querySelectorAll(':scope > .desktop-header-actions');
    return blocks.length ? blocks[blocks.length - 1] : null;  // the right-hand group of icon buttons
  }
  function ensureLauncher() {
    const host = headerActions();
    if (!host) return;
    if (host.querySelector(':scope > [' + LAUNCH + ']')) return;
    document.querySelectorAll('[' + LAUNCH + ']').forEach((b) => b.remove());
    const sample = host.querySelector(':scope > button, :scope > a');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.setAttribute(LAUNCH, '1');
    btn.className = sample ? sample.className : '';
    if (!sample) btn.style.cssText = 'display:inline-flex;align-items:center;justify-content:center;width:28px;height:28px;border-radius:6px;border:0;background:transparent;color:inherit;cursor:pointer;';
    btn.setAttribute('aria-label', 'Apps');
    btn.setAttribute('aria-haspopup', 'menu');
    btn.setAttribute('aria-expanded', 'false');
    btn.title = 'Apps';
    const span = document.createElement('span');
    span.setAttribute('aria-hidden', 'true');
    span.className = sample && sample.firstElementChild && sample.firstElementChild.tagName === 'SPAN' ? sample.firstElementChild.className : 'inline-flex shrink-0 items-center justify-center';
    span.innerHTML = GRID_ICON;
    btn.appendChild(span);
    btn.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); togglePopover(btn); });
    host.insertBefore(btn, host.firstChild);
  }

  let pop = null;
  function onDocClick(e) { if (pop && !pop.contains(e.target) && !e.target.closest('[' + LAUNCH + ']')) closePopover(); }
  function onKey(e) { if (e.key === 'Escape') closePopover(); }
  function closePopover() {
    if (pop) { pop.remove(); pop = null; }
    document.removeEventListener('click', onDocClick, true);
    document.removeEventListener('keydown', onKey, true);
    document.querySelectorAll('[' + LAUNCH + ']').forEach((b) => b.setAttribute('aria-expanded', 'false'));
  }
  function togglePopover(btn) { if (pop) closePopover(); else openPopover(btn); }
  function openPopover(btn) {
    const r = btn.getBoundingClientRect();
    pop = document.createElement('div');
    pop.setAttribute(POP, '1');
    pop.setAttribute('role', 'menu');
    pop.setAttribute('aria-label', 'Apps');
    pop.className = 'rounded-lg border border-subtle bg-surface-1 text-primary shadow-lg';
    pop.style.cssText = 'position:fixed;top:' + Math.round(r.bottom + 6) + 'px;right:' + Math.max(8, Math.round(window.innerWidth - r.right)) + 'px;z-index:60;width:318px;max-width:calc(100vw - 16px);padding:10px;box-sizing:border-box;font-family:inherit;';
    const head = document.createElement('div');
    head.style.cssText = 'display:flex;justify-content:space-between;align-items:baseline;padding:2px 6px 8px;font-size:12px;';
    const title = document.createElement('span'); title.textContent = 'Apps'; title.style.cssText = 'font-weight:600;';
    const sub = document.createElement('span'); sub.textContent = 'Opens inside Plane'; sub.style.cssText = 'opacity:.6;';
    head.append(title, sub);
    pop.appendChild(head);
    const grid = document.createElement('div');
    grid.style.cssText = 'display:grid;grid-template-columns:repeat(3,1fr);gap:4px;';
    const current = appFromHash();
    for (const app of APPS) {
      const a = document.createElement('a');
      a.href = standaloneUrl(app);
      a.setAttribute('role', 'menuitem');
      a.title = app.hint + ' (⌘-click or middle-click for a full page)';
      a.className = 'hover:bg-layer-transparent-hover';
      a.style.cssText = 'display:flex;flex-direction:column;align-items:center;gap:7px;padding:10px 4px 9px;border-radius:8px;text-decoration:none;color:inherit;text-align:center;font-size:12px;line-height:1.2;'
        + (current === app ? 'background:rgba(127,127,127,.14);' : '');
      const badge = document.createElement('span');
      badge.style.cssText = 'display:inline-flex;width:38px;height:38px;border-radius:11px;align-items:center;justify-content:center;background:' + app.color + '1f;color:' + app.color + ';';
      badge.innerHTML = svg(app.icon, 22);
      const label = document.createElement('span'); label.textContent = app.label;
      a.append(badge, label);
      a.addEventListener('click', (e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.button === 1) return;  // let the browser open a full page
        e.preventDefault(); closePopover(); open(app);
      });
      grid.appendChild(a);
    }
    pop.appendChild(grid);
    document.body.appendChild(pop);
    btn.setAttribute('aria-expanded', 'true');
    setTimeout(() => { document.addEventListener('click', onDocClick, true); document.addEventListener('keydown', onKey, true); }, 0);
    const first = grid.querySelector('a'); if (first) first.focus();
  }

  // ---- the "Org chart" sidebar item -----------------------------------------------
  function buildItem(drafts) {
    const item = drafts.cloneNode(true);
    item.setAttribute('href', location.pathname + hashFor(APPS[0]));
    item.setAttribute(MARK, '1');
    item.removeAttribute('aria-current');
    item.title = APPS[0].label;
    const walker = document.createTreeWalker(item, NodeFilter.SHOW_TEXT);
    let node, done = false;
    while ((node = walker.nextNode())) { if (!done && node.nodeValue.trim() === 'Drafts') { node.nodeValue = APPS[0].label; done = true; } }
    if (!done) { const span = item.querySelector('span:not(:has(svg))'); if (span) span.textContent = APPS[0].label; }
    const old = item.querySelector('svg');
    if (old) {
      const tpl = document.createElement('template'); tpl.innerHTML = svg(APPS[0].icon, 16);
      const icon = tpl.content.firstElementChild;
      if (old.getAttribute('class')) icon.setAttribute('class', old.getAttribute('class'));
      if (old.getAttribute('width')) icon.setAttribute('width', old.getAttribute('width'));
      if (old.getAttribute('height')) icon.setAttribute('height', old.getAttribute('height'));
      old.replaceWith(icon);
    }
    item.className = (item.className || '').split(/\s+/).filter((c) => !/active|selected|current/i.test(c)).join(' ');
    item.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); open(APPS[0]); }, true);
    if (appFromHash() === APPS[0]) { item.setAttribute('aria-current', 'page'); item.style.fontWeight = '600'; }
    return item;
  }
  // Plane renders more than one sidebar (narrow and wide); give each one the item, directly
  // before Drafts, and move it back there if React re-renders the list around it.
  function ensureFor(drafts) {
    const wrapper = drafts.parentElement;
    if (!wrapper) return;
    const single = wrapper.children.length === 1 && !!wrapper.parentElement;
    const container = single ? wrapper.parentElement : wrapper;
    const anchor = single ? wrapper : drafts;
    let ours = [...container.children].find((c) => c.hasAttribute(MARK));
    if (!ours) {
      const item = buildItem(drafts);
      if (single) { ours = wrapper.cloneNode(false); ours.setAttribute(MARK, '1'); ours.appendChild(item); }
      else ours = item;
    }
    if (ours.nextElementSibling !== anchor) container.insertBefore(ours, anchor);
  }

  // ---- the instance admin on Plane's Members settings page -----------------------------
  // Nobody else changes the workspace role of an instance admin, an instance admin cannot be removed
  // from a workspace and cannot leave it: org-api refuses the three requests (org/members.py). So
  // that nobody is offered a choice that is then refused, on /<slug>/settings/members/ the role
  // select of such a member is always disabled and the row menu (the three dots Plane shows on
  // hover; its one item is "Remove", or "Leave" on the viewer's own row) is not shown at all. org-api says who they are (GET /org/api/members/protected). A
  // member's row is the <tr> that holds the link to their profile (/<slug>/profile/<user id>); the
  // role select is the element in it with aria-haspopup="listbox", the row menu's button the one
  // with aria-haspopup="menu".
  const MEMBERS_PAGE = /^\/([^/]+)\/settings\/members\/?$/;
  const ROLE_LOCK = 'data-instance-admin-role';
  const ROLE_LOCK_TITLE = "The instance admin's role cannot be changed";
  const MENU_LOCK = 'data-instance-admin-actions';
  let lockedFor = null;             // the workspace slug the list below was read for
  let lockedUsers = [];             // user ids whose role select and row menu are disabled
  let lockedSelects = new Map();    // the controls disabled so far -> the element carrying their tooltip
  function loadLockedUsers(slug) {
    lockedFor = slug;
    fetch('/org/api/members/protected?workspace=' + encodeURIComponent(slug), { credentials: 'same-origin' })
      .then((r) => (r.ok ? r.json() : { members: [] }))
      .then((d) => {
        if (lockedFor !== slug) return;
        lockedUsers = (d.members || []).map((m) => String(m.user_id));
        lockRoles();
      })
      .catch(() => { /* org-api is not reachable: the server still refuses the change */ });
  }
  function lockRoles() {
    const page = MEMBERS_PAGE.exec(location.pathname);
    if (!page) { lockedFor = null; lockedUsers = []; }
    else if (lockedFor !== page[1]) { lockedUsers = []; loadLockedUsers(page[1]); }
    if (!lockedUsers.length && !lockedSelects.size) return;   // nothing to disable, nothing to undo: every other page
    const keep = new Map();                                    // disabled control -> the element that carries its tooltip
    for (const id of lockedUsers) {
      for (const link of document.querySelectorAll('a[href*="/profile/' + id + '"]')) {
        const row = link.closest('tr');
        if (!row) continue;
        // The role select (not on their own row, nor for a viewer who is not an admin: Plane shows plain
        // text there) and the row menu, whose one item is "Remove", or "Leave" on the viewer's own row.
        for (const [control, mark] of [
          [row.querySelector('[aria-haspopup="listbox"]'), ROLE_LOCK],
          [row.querySelector('[aria-haspopup="menu"]') || (link.closest('td') || row).querySelector('button'), MENU_LOCK]]) {
          if (!control) continue;
          const holder = mark === ROLE_LOCK ? control.closest('td') : null;
          keep.set(control, holder);
          if (control.hasAttribute(mark)) continue;
          control.setAttribute(mark, '');
          control.setAttribute('inert', '');
          control.setAttribute('aria-disabled', 'true');
          control.setAttribute('data-disabled', '');
          if ('disabled' in control) control.disabled = true;
          if (holder) holder.title = ROLE_LOCK_TITLE;
          if (mark === MENU_LOCK) control.style.setProperty('display', 'none', 'important');   // nothing appears on hover
        }
      }
    }
    for (const [control, holder] of lockedSelects) {   // no longer an instance admin's control here (the page was left, the row re-rendered)
      if (keep.has(control)) continue;
      if (control.hasAttribute(MENU_LOCK)) control.style.removeProperty('display');
      for (const name of [ROLE_LOCK, MENU_LOCK, 'inert', 'aria-disabled', 'data-disabled']) control.removeAttribute(name);
      if ('disabled' in control) control.disabled = false;
      if (holder && holder.title === ROLE_LOCK_TITLE) holder.removeAttribute('title');
    }
    lockedSelects = keep;
  }

  // ---- Plane's Members settings page: "Resend invite" on a pending invitation ---------------
  // Plane can invite somebody and withdraw an invitation, not send one again. A pending
  // invitation's row is the one holding an <h4> with the invited address (members are in <tr>s,
  // invitations are not) and a role select. The button is added at the end of the row's right-hand
  // group (badge, role, more actions) and shown first in it (order:-1), so React's own children
  // keep their places. A click asks org-api (POST /org/api/invitations/resend), which
  // withdraws the invitation and sends a new one through Plane. Plane's page would still hold the
  // old one (its "Copy link" and "Remove" would point at nothing), so the page is reloaded and the
  // outcome is shown after the reload.
  // Invitations are valid for 7 days (org/invitations.py). Next to the button the row says "Expired"
  // or "Expires in N days", from GET /org/api/invitations, read once per workspace and again when
  // a row shows an address the list does not have (somebody was just invited).
  const RESEND = 'data-resend-invite';
  const RESEND_LABEL = 'Resend invite';
  const RESEND_TITLE = 'Sends the invitation email again, with a new link valid for 7 days. The link in the earlier email stops working.';
  const EXPIRY = 'data-invite-expiry';
  const RESEND_FLASH = 'northwind.resend-invite';
  const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
  let shown = null;                 // the notice on screen; inject() puts it back when React's first render drops it
  function notice(text, ok, stay) {
    if (shown) shown.remove();
    const box = shown = document.createElement('div');
    const close = () => { if (shown === box) shown = null; box.remove(); };
    box.setAttribute('role', ok ? 'status' : 'alert');
    box.setAttribute('data-custom-notice', ok ? 'ok' : 'error');
    box.textContent = text;
    box.title = 'Click to dismiss';
    box.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:1000;max-width:420px;padding:12px 14px;border-radius:8px;cursor:pointer;'
      + 'font:13px/1.45 inherit;color:#fff;background:#1b1f24;box-shadow:0 6px 24px rgba(0,0,0,.28);border-left:4px solid ' + (ok ? '#1baf7a' : '#d03b3b') + ';';
    box.addEventListener('click', close);
    document.body.appendChild(box);
    if (!stay) setTimeout(close, ok ? 8000 : 15000);
  }
  function showFlash() {
    let flash = null;
    try { flash = JSON.parse(sessionStorage.getItem(RESEND_FLASH)); sessionStorage.removeItem(RESEND_FLASH); } catch (e) { /* no storage: nothing to show */ }
    if (flash && flash.text) notice(flash.text, !!flash.ok);
  }
  function resendInvite(slug, email, btn) {
    const again = () => { btn.disabled = false; btn.textContent = RESEND_LABEL; btn.style.opacity = ''; };
    btn.disabled = true; btn.textContent = 'Sending…'; btn.style.opacity = '.6';
    fetch('/org/api/invitations/resend?workspace=' + encodeURIComponent(slug), {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email }),
    })
      .then((r) => r.json().catch(() => ({})).then((d) => ({ ok: r.ok, status: r.status, d: d || {} })))
      .then(({ ok, status, d }) => {
        const text = ok ? (d.message || 'A new invitation was sent to ' + email + '.') : (d.error || 'The invitation to ' + email + ' was not sent again (HTTP ' + status + ').');
        // Reload whenever the list on this page is no longer what the server has.
        if (ok || d.error_code === 'INVITATION_WITHDRAWN_NOT_SENT' || d.error_code === 'INVITATION_NOT_FOUND') {
          try { sessionStorage.setItem(RESEND_FLASH, JSON.stringify({ text, ok })); } catch (e) { /* shown now instead */ notice(text, ok); }
          location.reload();
        } else { notice(text, false); again(); }
      })
      .catch(() => { notice('The invitation to ' + email + ' was not sent again: the server did not answer.', false); again(); });
  }
  let invitesFor = null;            // the workspace slug the list below was read for
  let invites = new Map();          // invited address -> {sent_at, expires_at, expired}
  let invitesAsked = new Set();     // addresses on screen when the list was last asked for
  let invitesLoading = false;
  function loadInvites(slug, emails) {
    if (invitesFor !== slug) { invites = new Map(); invitesAsked = new Set(); }
    invitesFor = slug; invitesLoading = true;
    emails.forEach((e) => invitesAsked.add(e));
    fetch('/org/api/invitations?workspace=' + encodeURIComponent(slug), { credentials: 'same-origin' })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => { if (d && invitesFor === slug) invites = new Map((d.invitations || []).map((i) => [String(i.email).toLowerCase(), i])); })
      .catch(() => { /* no expiry shown; the server still refuses an expired invitation */ })
      .then(() => { invitesLoading = false; if (invitesFor === slug) resendButtons(); });
  }
  function expiryText(inv) {
    const left = new Date(inv.expires_at).getTime() - Date.now();
    if (inv.expired || !(left > 0)) return 'Expired';
    const hours = Math.ceil(left / 3600000);
    if (hours <= 24) return 'Expires in ' + hours + (hours === 1 ? ' hour' : ' hours');
    return 'Expires in ' + Math.ceil(left / 86400000) + ' days';
  }
  const when = (iso) => new Date(iso).toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
  function resendButtons() {
    const page = MEMBERS_PAGE.exec(location.pathname);
    if (!page) return;
    const seen = [];
    for (const h of document.querySelectorAll('h4')) {
      if (h.closest('tr') || !EMAIL.test(h.textContent.trim())) continue;
      const left = h.parentElement && h.parentElement.parentElement;
      const row = left && left.parentElement;
      const group = row && row.lastElementChild;
      if (!group || group === left || !group.querySelector('[aria-haspopup="listbox"]')) continue;
      const email = h.textContent.trim().toLowerCase();
      seen.push(email);
      if (!group.querySelector('[' + RESEND + ']')) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.setAttribute(RESEND, '');
        btn.textContent = RESEND_LABEL;
        btn.title = RESEND_TITLE;
        btn.style.cssText = 'order:-1;font:inherit;white-space:nowrap;padding:2px 8px;border-radius:4px;cursor:pointer;color:inherit;background:transparent;'
          + 'border:1px solid color-mix(in srgb, currentColor 30%, transparent);';
        btn.addEventListener('click', (e) => {
          e.preventDefault(); e.stopPropagation();
          resendInvite(page[1], h.textContent.trim(), btn);    // the address the row shows now
        });
        group.appendChild(btn);
      }
      const inv = invitesFor === page[1] ? invites.get(email) : null;
      let label = group.querySelector('[' + EXPIRY + ']');
      if (!inv) { if (label) label.remove(); continue; }
      const text = expiryText(inv);
      if (!label) {
        label = document.createElement('span');
        label.setAttribute(EXPIRY, '');
        label.style.cssText = 'order:-2;white-space:nowrap;';
        group.appendChild(label);
      }
      if (label.textContent !== text) {                       // only when it changes: writing it is a DOM change too
        const over = text === 'Expired';
        label.textContent = text;
        label.setAttribute(EXPIRY, over ? 'expired' : 'valid');
        label.style.color = over ? '#d03b3b' : '';
        label.style.fontWeight = over ? '600' : '';
        label.style.opacity = over ? '' : '.7';
        label.title = 'Sent ' + when(inv.sent_at) + '. ' + (over ? 'Expired ' : 'Valid until ') + when(inv.expires_at)
          + (over ? '; it can no longer be accepted. Resend invite sends a new one.' : '.');
      }
    }
    if (seen.length && !invitesLoading && (invitesFor !== page[1] || seen.some((e) => !invites.has(e) && !invitesAsked.has(e)))) loadInvites(page[1], seen);
  }

  // ---- the page an invitation link opens (/workspace-invitations/?invitation_id=&slug=&token=) ----
  // For an expired invitation Plane's page only says "This invitation link is not active anymore."
  // (org-api answers its request with 410). Ask the same question and show the reason it gives.
  const INVITE_LINK = /^\/workspace-invitations\/?$/;
  let linkChecked = null;
  function expiredLink() {
    if (!INVITE_LINK.test(location.pathname) || linkChecked === location.search) return;
    linkChecked = location.search;
    const q = new URLSearchParams(location.search);
    const id = q.get('invitation_id'), slug = q.get('slug');
    if (!id || !slug) return;
    fetch('/api/workspaces/' + encodeURIComponent(slug) + '/invitations/' + encodeURIComponent(id) + '/join/', { credentials: 'same-origin' })
      .then((r) => (r.status === 410 ? r.json() : null))
      .then((d) => { if (d && d.error_code === 'INVITATION_EXPIRED' && d.error) notice(d.error, false, true); })
      .catch(() => { /* Plane's own message stays */ });
  }

  // ---- Plane's /create-workspace page: why there is no form ----------------------------------
  // Workspaces are created in God mode only, and an installation holds one (org/workspaces.py).
  // Plane's own pages take their "Create workspace" entries away and this page shows Plane's
  // "disabled" card, whose text names the instance admin: the right reason. At the limit, when God
  // mode creates none either, the notice adds that reason, from GET /org/api/workspaces/limit.
  // It goes again when the person leaves the page.
  const CREATE_WORKSPACE = /^\/create-workspace\/?$/;
  let limitNotice = null;           // the notice this page put up, or true while the answer is awaited
  function workspaceLimit() {
    if (!CREATE_WORKSPACE.test(location.pathname)) {
      if (limitNotice && limitNotice !== true && shown === limitNotice) { shown.remove(); shown = null; }
      limitNotice = null;
      return;
    }
    if (limitNotice) return;
    limitNotice = true;
    fetch('/org/api/workspaces/limit', { credentials: 'same-origin' })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (!d || !d.reached || !d.message || !CREATE_WORKSPACE.test(location.pathname)) return;
        notice(d.message, false, true);
        limitNotice = shown;
      })
      .catch(() => { /* Plane's own card stays */ });
  }

  // ---- Plane's sign-in and sign-up pages: why an address goes no further ---------------------
  // Once the installation has its workspace, an address gets past the email step only when it is
  // in a workspace or was invited to one (org/signup.py): otherwise POST /auth/email-check/ is
  // refused with Plane's "sign-up disabled" error code, so Plane's page stays on the email step
  // and shows its banner, "Sign up disabled. Please contact your administrator.". The reason (not
  // invited, the invitation expired, not a member, removed) is in the answer's `error`, which
  // Plane's page drops. This listens to that one request, changing nothing in it, and writes the
  // reason into Plane's banner in place of its sentence; until the banner is on the page, and if
  // it never is, the reason shows as a notice at the bottom right. The next answer to an email
  // step, or leaving the page, ends it.
  const EMAIL_CHECK = /\/auth\/email-check\/?(\?|$)/;
  const PLANE_BANNER = /^\s*Sign up disabled\. Please contact your administrator\.\s*$/;
  let signupReason = null;          // {text, path, notice}: the refusal on screen
  function endSignupReason() {
    if (signupReason && signupReason.notice && shown === signupReason.notice) { shown.remove(); shown = null; }
    signupReason = null;
  }
  function emailCheckAnswered(status, text) {
    let d = null;
    try { d = JSON.parse(text); } catch (e) { /* not JSON: Plane's page deals with it */ }
    endSignupReason();
    if (status !== 400 || !d || !d.reason_code || !d.error) return;
    notice(d.error, false, true);
    signupReason = { text: d.error, path: location.pathname, notice: shown };
    signupBanner();
  }
  function signupBanner() {
    if (!signupReason) return;
    if (location.pathname !== signupReason.path) { endSignupReason(); return; }
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!PLANE_BANNER.test(node.nodeValue)) continue;
      node.nodeValue = signupReason.text;          // the same text node, so React still owns and removes it
      if (signupReason.notice && shown === signupReason.notice) { shown.remove(); shown = null; }
      signupReason.notice = null;
      return;
    }
  }
  function watchEmailCheck() {
    const open = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (method, url) {
      if (EMAIL_CHECK.test(String(url))) {
        this.addEventListener('load', () => {
          let text = '';
          try { text = this.responseType === '' || this.responseType === 'text' ? this.responseText : JSON.stringify(this.response); } catch (e) { /* unreadable: no notice */ }
          emailCheckAnswered(this.status, text);
        });
      }
      return open.apply(this, arguments);
    };
  }

  function inject() {
    document.querySelectorAll('a[href$="/drafts/"]:not([' + MARK + '])').forEach(ensureFor);
    ensureLauncher();
    sync();
    lockRoles();
    resendButtons();
    expiredLink();
    workspaceLimit();
    signupBanner();
    if (shown && !shown.isConnected) document.body.appendChild(shown);
  }
  const observer = new MutationObserver(() => inject());
  const start = () => { showFlash(); watchEmailCheck(); inject(); observer.observe(document.body, { childList: true, subtree: true }); };
  if (document.body) start(); else document.addEventListener('DOMContentLoaded', start);
})();
