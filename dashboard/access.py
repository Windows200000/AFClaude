"""Who a signed-in user is and which projects they may see (phase 6a S5, docs/phase6a_plan.md §3.3;
D-149, D-172, D-196, D-298): the `roles` hook of dashboard.sessions and the `visible_projects` hook of
dashboard.routes, read from 5a's users and grants and decided by roles.py.

Read on every call, never cached, so a revoked user or a removed grant works at once. Fail closed: an
unknown or revoked user is nobody (no session), a machine user gets no role and no project (D-198: even
as an owner it has no dashboard login), and a user of an unknown kind, a grant row of an unknown shape
or a database error raises (500, 503), never "no grants" or "signed out" (D-235).

Principal.role is the user's highest on any project: it gates an endpoint, not a project. The role on
one project is in Visibility.levels, checked by routes.Call.require_project (for a write, declared on
the endpoint, so the dispatcher checks before anything is written). actions.perform's permission
matrix refuses as well (phase 5a A8: always); the dashboard's own check doesn't rely on it.
"""
from __future__ import annotations

from dataclasses import dataclass

from starlette.concurrency import run_in_threadpool

import colors
import roles
import store
from dashboard.routes import Principal, Visibility


@dataclass(frozen=True)
class Access:
    """The two hooks over one database (`db_path`, None = store.DB_PATH)."""
    db_path: str | None

    async def principal(self, user_id: int) -> Principal | None:
        """The session user's kind and highest role; None = may not be signed in (unknown, revoked)."""
        found = await run_in_threadpool(self._read, user_id)
        if found is None:
            return None
        kind, grants = found
        if kind != "person":
            return Principal(user_id, "machine")
        held = [roles.effective_role(grants, project) for project in {None, *(g.project_id for g in grants)}]
        best = max((r for r in held if r is not None), key=lambda r: roles.ROLE_RANK[r], default=None)
        return Principal(user_id, role=best)

    async def visible_projects(self, principal: Principal) -> Visibility:
        """Every project for an owner, else the ones with any grant (roles.visible_projects), each
        with the role held there."""
        found = await run_in_threadpool(self._read, principal.user_id)
        if found is None or found[0] != "person":
            return Visibility(all_projects=False)
        grants = found[1]
        own = await run_in_threadpool(self._own_colors, principal.user_id)
        if roles.is_owner(grants):
            return Visibility(all_projects=True, colors=own)
        ids = roles.visible_projects(grants, ())                          # the ids matter for owners only
        return Visibility(False, ids, {p: r for p in ids if (r := roles.effective_role(grants, p)) is not None}, own)

    def _own_colors(self, user_id: int) -> dict[int, str]:
        conn = store.connect(self.db_path)
        try:
            return colors.own_project_colors(conn, user_id)
        finally:
            conn.close()

    def _read(self, user_id: int) -> tuple[str, list[roles.GrantRow]] | None:
        conn = store.connect(self.db_path)
        try:
            user = store.get_user(conn, user_id)
            if user is None or user["revoked_at"] is not None:
                return None
            if user["kind"] not in roles.USER_KINDS:
                raise ValueError(f"user {user_id} has an unknown kind {user['kind']!r}")
            rows = store.list_grants(conn, user_id)
        finally:
            conn.close()
        for r in rows:
            roles.check_grant_shape(r["scope"], r["project_id"], r["level"], r["source"])
        return user["kind"], [roles.GrantRow(r["user_id"], r["scope"], r["project_id"], r["level"], r["source"])
                              for r in rows]
