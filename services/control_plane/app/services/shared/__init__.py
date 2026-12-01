"""shared — theming, render helpers, project-health helpers.

Lives outside the routers so the f2dc / f2dq / dbt-project consoles all
look like the same native platform surface. We DO NOT embed the upstream
f2dq / dbdocs SPA shells — those would carry their own logos,
navigation, and analytics. Instead we render a clean fast2.dev themed
shell that summarises the project and lets the operator trigger a regen
from the SPA's tab.
"""