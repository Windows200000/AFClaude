"""Every page's endpoints in one tuple, for routes.ENDPOINTS."""
from __future__ import annotations

from dashboard.pages import (chats, colors, decisions, docs, files, history, home, hours, people,
                             pictures, postbox, priority, projects, prompts, server, settings, storage, talk, tidy, topbar)
from dashboard.routes import Endpoint

MODULES = (chats, colors, decisions, docs, files, history, home, hours, people,
           pictures, postbox, priority, projects, prompts, server, settings, storage, talk, tidy, topbar)
ENDPOINTS: tuple[Endpoint, ...] = tuple(endpoint for module in MODULES for endpoint in module.ENDPOINTS)
