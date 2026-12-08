// God mode (/god-mode/, Plane's instance admin app): where workspaces are created, one per installation.
// Workspaces are created in God mode only and an installation holds MAX_WORKSPACES of them
// (org/workspaces.py): the proxy refuses a create request over the limit, from God mode too. God mode
// knows nothing of that: it keeps its
// "Create workspace" buttons and answers a refusal with "Workspace could not be created. Please
// try again.". So, once the limit is reached (GET /org/api/workspaces/limit), this script takes
// the buttons away (they are links to .../workspace/create) and, on the create page itself, which
// can still be opened by its address, says why in a notice. Loaded by the one script tag added to
// God mode's index.html (web/update-index.sh) and served at /apps/god-mode.js.
(function () {
  'use strict';
  if (window.__workspaceLimit) return;
  window.__workspaceLimit = true;
  const SECTION = /^\/god-mode\/workspace(\/|$)/, CREATE = /^\/god-mode\/workspace\/create\/?$/;
  const HIDE = 'a[href$="/workspace/create"], a[href$="/workspace/create/"] { display: none !important; }';
  let limit = null;                 // the last answer of /org/api/workspaces/limit
  let askedAt = null;               // the address it was asked for: again on every visit to the workspace pages
  let style = null, box = null;

  function show() {
    const reached = !!(limit && limit.reached);
    if (reached && !style) {
      style = document.createElement('style');
      style.setAttribute('data-workspace-limit', '');
      style.textContent = HIDE;
      document.head.appendChild(style);
    } else if (!reached && style) { style.remove(); style = null; }
    const say = reached && CREATE.test(location.pathname) ? limit.message : null;
    if (!say) { if (box) { box.remove(); box = null; } return; }
    if (!box) {
      box = document.createElement('div');
      box.setAttribute('role', 'alert');
      box.setAttribute('data-custom-notice', 'error');
      box.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:1000;max-width:420px;padding:12px 14px;border-radius:8px;'
        + 'font:13px/1.45 inherit;color:#fff;background:#1b1f24;box-shadow:0 6px 24px rgba(0,0,0,.28);border-left:4px solid #d03b3b;';
    }
    if (box.textContent !== say) box.textContent = say;
    if (!box.isConnected) document.body.appendChild(box);
  }

  function check() {
    const here = location.pathname;
    if (askedAt !== here) {
      askedAt = here;
      if (SECTION.test(here) || limit === null) {
        fetch('/org/api/workspaces/limit', { credentials: 'same-origin' })
          .then((r) => (r.ok ? r.json() : null))
          .then((d) => { if (d) { limit = d; show(); } })
          .catch(() => { /* God mode stays as Plane has it; the proxy still refuses */ });
      }
    }
    show();
  }

  const start = () => { check(); new MutationObserver(check).observe(document.body, { childList: true, subtree: true }); };
  if (document.body) start(); else document.addEventListener('DOMContentLoaded', start);
})();
