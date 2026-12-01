"""Airflow 3 plugin entry point for the package manager."""
from __future__ import annotations

import logging
import os

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from airflow.plugins_manager import AirflowPlugin

from package_manager.api import router as api_router

logger = logging.getLogger(__name__)

PLUGIN_NAME = "package_manager"
PLUGIN_DISPLAY_NAME = "Packages"
UI_DIST_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "dist")


def _build_app() -> FastAPI:
    app = FastAPI(title="Package Manager", version="3.0")
    app.include_router(api_router)
    if os.path.isdir(UI_DIST_DIR):
        # Serve the built bundle as the static root. Airflow's external_views
        # iframe loads this URL in a fresh browser context.
        app.mount("/", StaticFiles(directory=UI_DIST_DIR, html=True), name="package_manager_static")
        logger.info("Package manager UI bundle mounted from %s", UI_DIST_DIR)
    else:
        logger.warning("Package manager UI bundle not found at %s", UI_DIST_DIR)
    return app


app_with_metadata = {
    "app": _build_app(),
    "url_prefix": "/package-manager",
    "name": PLUGIN_DISPLAY_NAME,
}

external_view_with_metadata = {
    "name": PLUGIN_DISPLAY_NAME,
    "href": "/package-manager/",
    "destination": "nav",
    "url_route": "packages",
    "category": "admin",
    "nav_top_level": False,
    "icon": "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%2331822ce' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M16.5 9.4 7.55 4.24'/%3E%3Cpath d='M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z'/%3E%3Cpolyline points='3.27 6.96 12 12.01 20.73 6.96'/%3E%3Cline x1='12' y1='22.08' x2='12' y2='12'/%3E%3C/svg%3E",
    "icon_dark_mode": "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%2390cdf4' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M16.5 9.4 7.55 4.24'/%3E%3Cpath d='M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z'/%3E%3Cpolyline points='3.27 6.96 12 12.01 20.73 6.96'/%3E%3Cline x1='12' y1='22.08' x2='12' y2='12'/%3E%3C/svg%3E",
}


class PackageManagerPlugin(AirflowPlugin):
    name = PLUGIN_NAME
    fastapi_apps = [app_with_metadata]
    external_views = [external_view_with_metadata]
