"""One module per page of the dashboard (docs/phase6c_plan.md §3.4): its models, handlers and ENDPOINTS, so a
page is built without touching another's files. table.py joins them; routes.py appends that."""
# first: routes.py takes the joined table at its end, so a page module imported on its own works too
import dashboard.routes  # noqa: F401
