# -*- coding: utf-8 -*-
"""
FShare 授权策略（社区版）。

社区版不做任何试用/激活限制，所有写操作直接放行。
接口与商业版（闭源的 fshare_license.py + license/ 在线激活模块）保持一致，
fshare.py 无需改动即可在两种版本间切换。
"""

from __future__ import annotations


def start_background_validation() -> None:
    return None


def snapshot(force_refresh: bool = False, wait: float = 5.0) -> dict:
    return {
        "available": True,
        "app_name": "FShare",
        "product_key": "fshare_community",
        "mode": "community",
        "write_allowed": True,
        "readonly": False,
        "status": "community",
        "is_activated": False,
        "machine_code": "",
        "message": "社区版：无试用限制",
        "notice": "",
        "trial_days": 0,
        "grace_days": 0,
        "trial_left": 0,
        "grace_left": 0,
        "days_left": 0,
        "expire_date": "",
        "plan_type": "",
        "purchase_url": "",
        "online_enabled": False,
        "server_online": False,
        "server_status": "",
    }


def activate(code: str):
    return False, "社区版无需激活", snapshot()


def refresh() -> dict:
    return snapshot()
