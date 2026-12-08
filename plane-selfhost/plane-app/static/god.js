// God mode (/god-mode/, Plane's instance admin app): where workspaces are created, one per installation.
// Workspaces are created in God mode only and an installation holds MAX_WORKSPACES of them
// (org/workspaces.py): the proxy refuses a create request over the limit, from God mode too. God mode
// knows nothing of that: it keeps its
// "Create workspace" buttons and answers a refusal with "Workspace could not be created. Please
// try again.". So, once the limit is reached (GET /org/api/workspaces/limit), this script takes
// the buttons away (they are links to .../workspace/create) and, on the create page itself, which
// can still be opened by its address, says why in a notice. Loaded by the one script tag added to
// God mode's index.html (web/update-index.sh) and served at /apps/god-mode.js.
//
// It also takes care of the instance setup form (org/setup.py, invite first for the first account too).
// Until the link in the setup invitation was opened in this browser (GET /org/api/setup/state), Plane's
// form (names, company, password) is hidden and a form with the email alone stands in its place, which
// sends the invitation (POST /org/api/setup/invite); after the link, Plane's form is back, with the
// address filled in and locked. The form comes back to /god-mode/ with ?setup_invitation=<state> after
// org-api sent (or could not send) the invitation, or after the link was opened, and this script draws
// that notice above the form, with "Send it again" where that helps. Plane's own refusal of the form
// (?error_code=…&error_message=…, a password too weak for example) gets a notice too: God mode v1.5.0
// shows nothing for it and loses the company name, which it sends back as company_name.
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

  // ---- the instance setup form: what happened to the invitation -------------------------------
  const SETUP = /^\/god-mode\/?$/;
  const DAYS = 7;                   // org/invitations.py VALID_DAYS, what a setup invitation is valid for
  const day = (s) => { const d = s ? new Date(s) : null; return d && !isNaN(d) ? d.toLocaleDateString(undefined, { day: 'numeric', month: 'long', year: 'numeric' }) : 'the day it was sent plus ' + DAYS; };
  let setupBox = null, setupKey = null;

  /** Plane's own refusal of the setup form, by its error_message (God mode shows nothing for most of them). */
  function planeSaid(code) {
    switch (code) {
      case 'PASSWORD_TOO_WEAK': return 'Plane refused the password as too easy to guess. It scores passwords the way zxcvbn does: a word with a digit and a symbol, a name or a year scores low, whatever the checklist says. Use a longer phrase of several unrelated words, type it twice again and continue; the rest of the form is kept.';
      case 'ADMIN_USER_ALREADY_EXIST': return 'An account with this address exists already; sign in to God mode instead.';
      case 'ADMIN_ALREADY_EXIST': return 'Plane is set up already; sign in to God mode instead.';
      case 'INVALID_ADMIN_EMAIL': return 'Plane does not accept this as an email address.';
      case 'REQUIRED_ADMIN_EMAIL_PASSWORD_FIRST_NAME': return 'First name, email and password are required.';
      case 'INSTANCE_NOT_CONFIGURED': return 'Plane is not ready yet (its first start has not finished); try again in a minute.';
      default: return `Plane refused the form: ${code}.`;
    }
  }

  /** [sentence, offer "Send it again", kind] for the state in the address, or null. */
  function setupSaid(q) {
    const email = q.get('email') || 'that address', reason = q.get('reason');
    if (!q.get('setup_invitation') && q.get('error_message')) return [planeSaid(q.get('error_message')), false, 'error'];
    switch (q.get('setup_invitation')) {
      case 'sent': return [`We sent an invitation to ${email}. Open the link in it to continue setting up Plane: the setup goes on in the browser that opens it. The link is valid for ${DAYS} days, until ${day(q.get('valid_until'))}. Nothing has been saved yet.`, true, 'info'];
      case 'waiting': return [`An invitation was already sent to ${email} on ${day(q.get('sent_at'))}. Open the link in it to continue, in the browser that should finish the setup; it is valid until ${day(q.get('valid_until'))}. Not received? Look in the spam folder, or send it again.`, true, 'info'];
      case 'accepted': return [`${email} is confirmed. Finish setting up Plane below. Choose a long password, a phrase of several unrelated words: Plane refuses short ones built on a word, a name or a year, whatever the checklist says.`, false, 'ok'];
      case 'expired': return [`The invitation to ${email} expired on ${day(q.get('expired_at'))}. Send a new one and open its link within ${DAYS} days.`, true, 'error'];
      case 'unknown': return ['This invitation link is not valid any more. Type your email below to get a new one.', false, 'error'];
      case 'failed': return [
        reason === 'no_smtp' ? `The invitation to ${email} could not be sent: Plane has no email settings yet. Put EMAIL_HOST, EMAIL_PORT, EMAIL_HOST_USER, EMAIL_HOST_PASSWORD, EMAIL_FROM and EMAIL_USE_TLS (or EMAIL_USE_SSL) in plane-app/plane.env and start Plane again.`
          : reason === 'secret_key' ? `The invitation to ${email} could not be sent: org-api cannot read the mail password (its SECRET_KEY is not Plane's; see docker-compose.yaml).`
          : `The invitation to ${email} could not be sent: the mail server refused it (org-api's log has the reason). Check the email settings in plane-app/plane.env, then send it again.`,
        reason !== 'no_smtp' && reason !== 'secret_key', 'error'];
      default: return null;
    }
  }

  function setupNotice() {
    const q = new URLSearchParams(location.search);
    const said = SETUP.test(location.pathname) ? setupSaid(q) : null;
    if (!said) { if (setupBox) { setupBox.remove(); setupBox = null; setupKey = null; } return; }
    if (setupBox && setupKey === location.search) { if (!setupBox.isConnected) document.body.appendChild(setupBox); return; }
    const [text, again, kind] = said;
    setupKey = location.search;
    if (setupBox) setupBox.remove();
    setupBox = document.createElement('div');
    setupBox.setAttribute('role', 'status');
    setupBox.setAttribute('data-custom-notice', kind);
    setupBox.style.cssText = 'position:fixed;left:50%;top:16px;transform:translateX(-50%);z-index:1000;max-width:560px;padding:12px 14px;border-radius:8px;'
      + 'font:13px/1.45 inherit;color:#fff;background:#1b1f24;box-shadow:0 6px 24px rgba(0,0,0,.28);border-left:4px solid '
      + (kind === 'ok' ? '#2f9e5b' : kind === 'error' ? '#d03b3b' : '#3b7dd8') + ';';
    const line = document.createElement('div');
    line.textContent = text;
    setupBox.appendChild(line);
    if (again && q.get('email')) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = 'Send it again';
      button.style.cssText = 'margin-top:8px;padding:4px 10px;border-radius:6px;border:1px solid rgba(255,255,255,.5);background:transparent;color:#fff;font:inherit;cursor:pointer;';
      button.onclick = () => {
        button.disabled = true;
        const body = { email: q.get('email'), first_name: q.get('first_name'), last_name: q.get('last_name'), company: q.get('company') };
        fetch('/org/api/setup/invite', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
          .then((r) => r.json().then((d) => ({ ok: r.ok, d })))
          .then(({ ok, d }) => {
            line.textContent = ok ? `A new invitation went to ${d.email}. Open the link in it to continue; it is valid until ${day(d.valid_until)}.`
              : (d && d.error) || 'The invitation could not be sent.';
            button.disabled = false;
          })
          .catch(() => { line.textContent = 'org-api did not answer; try again in a moment.'; button.disabled = false; });
      };
      setupBox.appendChild(button);
    }
    document.body.appendChild(setupBox);
  }

  // ---- the instance setup form: the email alone until the link was opened in this browser ------
  const SETUP_FORM = 'form[action*="/api/instances/admins/sign-up"]';
  let setupState = null;            // the last answer of /org/api/setup/state; null until it came
  let setupAsked = false, mini = null, refilledFor = null;

  /** React owns Plane's inputs: a value set the plain way is not seen by it, this way it is. */
  function fill(input, value) {
    if (!input || !value || input.value === value) return;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }

  /** The email-only form, made of copies of Plane's own email field and button so that it looks like them. */
  function miniForm(form) {
    const q = new URLSearchParams(location.search);
    const block = form.querySelector('input[name="email"]').parentElement.parentElement.cloneNode(true);   // label + bordered field
    const label = block.querySelector('label'), input = block.querySelector('input');
    if (label) { label.setAttribute('for', 'setup-invite-email'); label.removeAttribute('id'); }
    input.id = 'setup-invite-email'; input.name = 'email'; input.required = true; input.autocomplete = 'email';
    input.value = q.get('email') || '';
    const hint = document.createElement('p');
    hint.style.cssText = 'margin:0;font-size:13px;line-height:1.45;opacity:.75;';
    hint.textContent = 'We email a link to this address. Your name, company and password come after, from that link, in the browser that opens it. Nothing is saved before.';
    const button = form.querySelector('button[type="submit"]').cloneNode(true);
    button.disabled = false; button.removeAttribute('aria-disabled'); button.removeAttribute('aria-busy');
    (button.querySelector('span') || button).textContent = 'Email me the setup link';
    const said = document.createElement('div');
    said.setAttribute('role', 'alert');
    said.style.cssText = 'display:none;font-size:13px;line-height:1.45;color:#d03b3b;';
    const f = document.createElement('form');
    f.className = form.className;                       // Plane's spacing between the parts
    f.setAttribute('data-setup-invite', '');
    f.append(block, hint, button, said);
    f.onsubmit = (e) => {
      e.preventDefault();
      const email = input.value.trim();
      if (!email) return;
      button.disabled = true; said.style.display = 'none';
      fetch('/org/api/setup/invite', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email }) })
        .then((r) => r.json().then((d) => ({ ok: r.ok, d })))
        .then(({ ok, d }) => {
          if (ok) { location.assign('/god-mode/?' + new URLSearchParams({ setup_invitation: 'sent', email: d.email, valid_until: d.valid_until })); return; }
          said.textContent = (d && d.error) || 'The invitation could not be sent.'; said.style.display = ''; button.disabled = false;
        })
        .catch(() => { said.textContent = 'org-api did not answer; try again in a moment.'; said.style.display = ''; button.disabled = false; });
    };
    return f;
  }

  function setupForm() {
    const form = SETUP.test(location.pathname) ? document.querySelector(SETUP_FORM) : null;
    if (!form) { if (mini) { mini.remove(); mini = null; } return; }
    if (!setupAsked) {
      setupAsked = true;
      fetch('/org/api/setup/state', { credentials: 'same-origin' })
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => { setupState = d || { link_opened: false }; setupForm(); })
        .catch(() => { setupState = { link_opened: false }; setupForm(); });   // org-api down: the form would get 502 anyway
    }
    if (!setupState) { form.style.visibility = 'hidden'; return; }            // not known yet: no password fields in the meantime
    if (setupState.setup_done || setupState.link_opened) {
      form.style.visibility = ''; form.style.display = '';
      if (mini) { mini.remove(); mini = null; }
      if (setupState.link_opened) {
        const email = form.querySelector('input[name="email"]');
        fill(email, setupState.email);
        if (email) email.readOnly = true;               // the link was for this address; another one needs its own link
        if (refilledFor !== location.search) {          // once per answer: Plane's refusal sends the company back as company_name, which God mode does not read
          refilledFor = location.search;
          fill(form.querySelector('input[name="company_name"]'), new URLSearchParams(location.search).get('company_name'));
        }
      }
      return;
    }
    form.style.visibility = ''; form.style.display = 'none';
    if (!mini) mini = miniForm(form);
    if (!mini.isConnected) form.parentElement.insertBefore(mini, form);
  }

  function check() {
    setupNotice();
    setupForm();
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
