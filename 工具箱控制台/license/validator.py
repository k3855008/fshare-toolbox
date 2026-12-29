# -*- coding: utf-8 -*-
"""授权校验（社区版占位实现）：始终返回已激活、不锁定。"""

from __future__ import annotations

from enum import Enum


class ActivationStatus(Enum):
    FREE = "free"
    TRIAL = "trial"
    ACTIVATED = "activated"
    EXPIRED = "expired"


class ActivationInfo:
    """与商业版 check_activation() 返回值保持相同字段。"""

    is_activated = True
    status = ActivationStatus.ACTIVATED
    message = "社区版，无功能限制"
    notice = ""
    trial_days_left = 0
    days_left = 0
    expire_date = ""
    plan_type = "permanent"

    def to_dict(self) -> dict:
        return {
            "status": self.status.value,
            "is_activated": True,
            "message": self.message,
            "notice": self.notice,
            "machine_code": "",
            "trial_days_left": 0,
            "days_left": 0,
            "expire_date": "",
            "plan_type": self.plan_type,
        }


class OnlineValidator:
    """社区版不做联网校验。"""

    is_validated = False
    offline_mode = True
    validation_result = {}

    def start_background_validation(self, *args, **kwargs) -> None:
        return None

    def revalidate(self, *args, **kwargs) -> None:
        return None

    def wait_for_validation(self, *args, **kwargs) -> None:
        return None


def check_activation() -> ActivationInfo:
    return ActivationInfo()


def activate(code: str) -> ActivationInfo:
    return ActivationInfo()


def _load_activation_data(machine_code: str) -> dict:
    return {}
