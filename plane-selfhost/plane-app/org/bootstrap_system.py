"""Create (or repair) the system bot user of a workspace, in Plane's own models.

Runs inside the `api` container, fed to `python manage.py shell` on stdin by setup-system.sh (and
by the seed). org-api cannot do this itself: it has no Django. It only reads the result, the API
token, from the api_tokens table.

What it makes, all idempotent:
  * a bot user `system_bot_<workspace id>` with display name "System" and an unusable password
  * its notification-preference row with everything off (Plane's notification task looks this row
    up for every actor; without it, people stop being notified about tickets the bot touched)
  * workspace membership (role 15) and membership of the listed projects (role 20, so that it may
    add people to them)
  * one API token labelled "org-api", bound to the workspace

Input, from the environment: SYS_SLUG (workspace slug), SYS_PROJECTS (comma-separated identifiers).
After a Plane upgrade, run it again and read its output: it uses Plane's ORM, which may change.
"""
import os
from uuid import uuid4

from django.contrib.auth.hashers import make_password

from plane.db.models import APIToken, Project, ProjectMember, User, UserNotificationPreference, Workspace, WorkspaceMember

slug = os.environ["SYS_SLUG"]
identifiers = [p for p in os.environ.get("SYS_PROJECTS", "").split(",") if p]
ws = Workspace.objects.get(slug=slug)
bot, made = User.objects.get_or_create(
    username=f"system_bot_{ws.id}",
    defaults=dict(email=f"system-bot-{ws.id}@plane.invalid", display_name="System", first_name="System", last_name="",
                  is_bot=True, password=make_password(uuid4().hex), is_password_autoset=True))
if not bot.is_bot or not bot.is_active:
    bot.is_bot, bot.is_active = True, True
    bot.save(update_fields=["is_bot", "is_active"])
UserNotificationPreference.objects.get_or_create(
    user=bot, workspace=None, project=None,
    defaults=dict(property_change=False, state_change=False, comment=False, mention=False, issue_completed=False))
wm, _ = WorkspaceMember.objects.get_or_create(workspace=ws, member=bot, defaults={"role": 15})
if not wm.is_active:
    wm.is_active = True
    wm.save(update_fields=["is_active"])
joined = []
for project in Project.objects.filter(workspace=ws, identifier__in=identifiers):
    pm, _ = ProjectMember.objects.get_or_create(workspace=ws, project=project, member=bot, defaults={"role": 20})
    if not pm.is_active:
        pm.is_active = True
        pm.save(update_fields=["is_active"])
    joined.append(project.identifier)
token, token_made = APIToken.objects.get_or_create(user=bot, label="org-api", workspace=ws,
                                                   defaults=dict(user_type=1, description="Used by the org-api service"))
if not token.is_active:
    token.is_active = True
    token.save(update_fields=["is_active"])
print(f"  system user: {'created' if made else 'present'} in /{slug}; projects: {', '.join(sorted(joined)) or 'none'}; "
      f"API token {'created' if token_made else 'present'}")
