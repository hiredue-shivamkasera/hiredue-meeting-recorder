"""Which recordings a signed-in person may open, watch and share. Who the person is comes from the session (signin.py); this module only applies the rules."""
from __future__ import annotations

import re
from typing import Any, Protocol


def can_see(email: str, people_emails: list[str], admins: tuple[str, ...]) -> bool:
    """Admins see every meeting; everyone else only the ones they were invited to."""
    return email in admins or email in {p.lower() for p in people_emails}


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def default_viewers(state: dict[str, Any], admins: tuple[str, ...], email_domain: str) -> list[str]:
    """Founders plus every person at email_domain on the invite (organizer and invitees who did not decline, as the pipeline stored them). Outside guests are never default viewers."""
    out = list(admins)
    for p in (state.get("event") or {}).get("people", []):
        email = (p.get("email") or "").lower()
        if email.endswith("@" + email_domain) and email not in out:
            out.append(email)
    return out


def everyone_grant(email_domain: str) -> str:
    """The grant row that opens a recording to every @email_domain account: stored in recording_access like a person, so every list, count and page that already reads grants honours it."""
    return "*@" + email_domain


GROUP_PREFIX = "group:"


def group_grant(group_email: str) -> str:
    """The grant row that opens a recording to everyone in a Google group. The prefix keeps it apart from a person's grant in the same recording_access table, which stays one row per grant."""
    return GROUP_PREFIX + group_email.strip().lower()


def can_view_recording(user: str, state: dict[str, Any], explicit: set[str], admins: tuple[str, ...], email_domain: str, groups: frozenset[str] = frozenset()) -> bool:
    """groups are the Google groups the person belonged to at sign-in (the admin token's cognito:groups)."""
    if user in explicit or (everyone_grant(email_domain) in explicit and user.endswith("@" + email_domain)):
        return True
    if any(group_grant(g) in explicit for g in groups):
        return True
    return can_manage_recording(user, state, admins, email_domain, groups)


def invited_through_group(state: dict[str, Any], groups: frozenset[str]) -> bool:
    """The invite went to a Google group address (engineering@ and the like) the person belongs to."""
    return bool(groups) and bool(groups & {(p.get("email") or "").lower() for p in (state.get("event") or {}).get("people", [])})


def can_manage_recording(user: str, state: dict[str, Any], admins: tuple[str, ...], email_domain: str, groups: frozenset[str] = frozenset()) -> bool:
    """Founders (every recording), invitees and members of a group on the invite may add or remove extra viewers and run the sharing actions; people and groups added on the panel may only watch."""
    return user in default_viewers(state, admins, email_domain) or invited_through_group(state, groups)


def can_delete(user: str, admins: tuple[str, ...]) -> bool:
    """Only founders delete, restore and purge recordings."""
    return bool(user) and user in admins


class _Store(Protocol):
    def get(self, bot_id: str) -> dict[str, Any] | None: ...
    def viewers(self, bot_id: str) -> list[dict[str, str]]: ...
    def add_viewer(self, bot_id: str, email: str, added_by: str) -> None: ...
    def remove_viewer(self, bot_id: str, email: str) -> bool: ...


class RecordingAccess:
    """The access rules applied to one JobStore. A recording that does not exist is invisible to everyone, founders included, so routes can answer 404 for both cases."""

    def __init__(self, jobs: _Store, admins: tuple[str, ...], email_domain: str):
        self.jobs = jobs
        self.admins = admins
        self.email_domain = email_domain

    def _state(self, bot_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(bot_id)
        return job["state"] if job else None

    def can_view(self, user: str, bot_id: str, groups: frozenset[str] = frozenset()) -> bool:
        """A deleted recording is visible to founders only, and a purged one to nobody."""
        job = self.jobs.get(bot_id)
        if job is None or job.get("purged_at") or (job.get("deleted_at") and user not in self.admins):
            return False
        return can_view_recording(user, job["state"], {v["email"] for v in self.jobs.viewers(bot_id)}, self.admins, self.email_domain, groups)

    def can_manage(self, user: str, bot_id: str, groups: frozenset[str] = frozenset()) -> bool:
        job = self.jobs.get(bot_id)
        if job is None or job.get("purged_at") or (job.get("deleted_at") and user not in self.admins):
            return False
        return can_manage_recording(user, job["state"], self.admins, self.email_domain, groups)

    def panel(self, bot_id: str, group_names: dict[str, str] | None = None) -> list[dict[str, Any]]:
        """Everyone who can open the recording, each with source 'founder', 'invite', 'added' or 'group'. Only 'added' and 'group' rows can be removed. A group row's email is the group's address and its name comes from group_names (the Directory list), falling back to the address. The everyone grant is not a person, so it is left out here and shown by everyone()."""
        st = self._state(bot_id) or {}
        rows = [{"email": e, "source": "founder" if e in self.admins else "invite", "removable": False, "added_by": "", "added_at": ""} for e in default_viewers(st, self.admins, self.email_domain)]
        seen = {r["email"] for r in rows} | {everyone_grant(self.email_domain)}
        grants = self.jobs.viewers(bot_id)
        groups = [v for v in grants if v["email"].startswith(GROUP_PREFIX)]
        rows += [{"email": v["email"], "source": "added", "removable": True, "added_by": v["added_by"] or "", "added_at": v["added_at"]} for v in grants if v["email"] not in seen and not v["email"].startswith(GROUP_PREFIX)]
        for v in groups:
            email = v["email"][len(GROUP_PREFIX):]
            rows.append({"email": email, "name": (group_names or {}).get(email) or email, "source": "group", "removable": True, "added_by": v["added_by"] or "", "added_at": v["added_at"]})
        return rows

    def everyone(self, bot_id: str) -> dict[str, str] | None:
        """The everyone grant ({email, added_by, added_at}) when the recording is open to all of email_domain, else None."""
        grant = everyone_grant(self.email_domain)
        return next((v for v in self.jobs.viewers(bot_id) if v["email"] == grant), None)

    def set_everyone(self, bot_id: str, on: bool, by: str) -> None:
        """Opens the recording to every @email_domain account, or closes it again; people added by name keep their access either way."""
        if on:
            self.jobs.add_viewer(bot_id, everyone_grant(self.email_domain), by)
        else:
            self.jobs.remove_viewer(bot_id, everyone_grant(self.email_domain))

    def add(self, bot_id: str, email: str, by: str) -> None:
        email = (email or "").strip().lower()
        if email.startswith(GROUP_PREFIX):
            raise ValueError("Use 'Share with a group' to add a Google group")
        if email == everyone_grant(self.email_domain):
            raise ValueError(f"Use the 'Everyone at {self.email_domain}' switch to open a recording to everyone")
        if not EMAIL_RE.match(email):
            raise ValueError(f"'{email}' is not an email address")
        if not email.endswith("@" + self.email_domain):
            # The site only lets @email_domain accounts sign in, so anyone else could never open the recording.
            raise ValueError(f"Only @{self.email_domain} addresses can be added; {email} could not sign in to see it")
        self.jobs.add_viewer(bot_id, email, by)

    def add_group(self, bot_id: str, group_email: str, by: str) -> None:
        """Opens the recording to everyone in a Google group. Membership is read from each person's sign-in, so someone who joins the group later can open it from their next sign-in."""
        email = (group_email or "").strip().lower()
        if not EMAIL_RE.match(email) or not email.endswith("@" + self.email_domain):
            raise ValueError(f"'{email}' is not a @{self.email_domain} group")
        self.jobs.add_viewer(bot_id, group_grant(email), by)

    def remove_group(self, bot_id: str, group_email: str) -> None:
        self.jobs.remove_viewer(bot_id, group_grant(group_email or ""))

    def remove(self, bot_id: str, email: str) -> None:
        email = (email or "").strip().lower()
        if email in default_viewers(self._state(bot_id) or {}, self.admins, self.email_domain):
            raise ValueError(f"{email} has access from the invite and cannot be removed here")
        self.jobs.remove_viewer(bot_id, email)
