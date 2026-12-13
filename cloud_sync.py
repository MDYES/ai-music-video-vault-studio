"""Thin facade for Kling AI & Google Flow Vault sync (re-exports public API & CLI entrypoint)."""
from __future__ import annotations

from typing import Any

import sync_common
import sync_flow
import sync_kling
from sync_common import (
    CHROME_CDP_JSON_URL,
    CHROME_CDP_PORT,
    CHROME_CDP_URL,
    HAS_PLAYWRIGHT,
    MAX_PLATFORM_LOGIN_WAIT_SEC,
    MAX_RECENT_CREATIONS_PER_PLATFORM,
    MAX_SCROLL_STEPS,
    MAX_STALE_SCROLL_ROUNDS,
    PLATFORM_ADAPTERS,
    PLATFORM_CONFIGS,
    SHARED_CHROME_PROFILE_NAME,
    cancel_chrome_login,
    connect_platform_interactive,
    detect_page_login_signals,
    find_system_chrome,
    finish_chrome_login,
    get_pending_chrome_login,
    get_platform_adapter,
    is_platform_connected,
    is_platform_page_authenticated,
    is_playwright_available,
    load_sync_state,
    login_and_sync_all,
    reconcile_cloud_items,
    register_platform_adapter,
    run_cli_main,
    save_sync_state,
    shared_chrome_profile_dir,
    start_chrome_login,
    sync_all_sources,
    sync_platform,
    validate_downloaded_media_file,
    wait_for_logged_in_sessions,
)
from sync_flow import (
    FLOW_PROJECTS_URL,
    extract_flow_assets_from_payloads,
    is_flow_landing_page_url,
    is_flow_personal_api_url,
    is_flow_personal_project_url,
    is_flow_public_showcase_url,
)
from sync_kling import (
    KLING_CDN_DOMAINS,
    KLING_USER_ASSETS_BASE_URL,
    KLING_USER_ASSETS_URL,
    extract_kling_assets_from_payloads,
    extract_kling_work_id_from_url,
    format_kling_sync_debug_summary,
    is_kling_cdn_media_url,
    is_kling_personal_api_url,
    is_kling_user_assets_page_url,
    summarize_intercepted_kling_endpoints,
)

__all__ = [
    "CHROME_CDP_JSON_URL", "CHROME_CDP_PORT", "CHROME_CDP_URL", "FLOW_PROJECTS_URL",
    "HAS_PLAYWRIGHT", "KLING_CDN_DOMAINS", "KLING_USER_ASSETS_BASE_URL", "KLING_USER_ASSETS_URL",
    "MAX_PLATFORM_LOGIN_WAIT_SEC", "MAX_RECENT_CREATIONS_PER_PLATFORM", "MAX_SCROLL_STEPS",
    "MAX_STALE_SCROLL_ROUNDS", "PLATFORM_ADAPTERS", "PLATFORM_CONFIGS", "SHARED_CHROME_PROFILE_NAME",
    "cancel_chrome_login", "connect_platform_interactive", "detect_page_login_signals",
    "extract_flow_assets_from_payloads", "extract_kling_assets_from_payloads",
    "extract_kling_work_id_from_url", "find_system_chrome", "finish_chrome_login",
    "format_kling_sync_debug_summary", "get_pending_chrome_login", "get_platform_adapter",
    "is_flow_landing_page_url", "is_flow_personal_api_url", "is_flow_personal_project_url",
    "is_flow_public_showcase_url", "is_kling_cdn_media_url", "is_kling_personal_api_url",
    "is_kling_user_assets_page_url", "is_platform_connected", "is_platform_page_authenticated",
    "is_playwright_available", "load_sync_state", "login_and_sync_all", "main",
    "reconcile_cloud_items", "register_platform_adapter", "save_sync_state",
    "shared_chrome_profile_dir", "start_chrome_login", "summarize_intercepted_kling_endpoints",
    "sync_all_sources", "sync_platform", "validate_downloaded_media_file",
    "wait_for_logged_in_sessions",
]


def __getattr__(name: str) -> Any:
    for mod in (sync_common, sync_kling, sync_flow):
        if hasattr(mod, name):
            return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def main(argv: list[str] | None = None) -> int:
    return run_cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
