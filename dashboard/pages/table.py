"""Every page's endpoints in one tuple, for routes.ENDPOINTS."""
from __future__ import annotations

from dashboard.pages import (chats, decisions, docs, files, history, home, hours, people,
                             pictures, postbox, priority, projects, prompts, server, settings, talk, tidy, topbar, storage)
from dashboard.routes import Endpoint

MODULES = (chats, decisions, docs, files, history, home, hours, people,
           pictures, postbox, priority, projects, prompts, server, settings, talk, tidy, topbar, storage)
ENDPOINTS: tuple[Endpoint, ...] = tuple(endpoint for module in MODULES for endpoint in module.ENDPOINTS)
