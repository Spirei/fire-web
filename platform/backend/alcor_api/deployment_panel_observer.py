"""Refresh GitHub's display-only release, source and history outside HTTP requests."""

import asyncio
import logging
from datetime import UTC, datetime
from time import monotonic

from fastapi import HTTPException

from . import deployment_observations as observations
from . import deployments
from . import deployment_watchtower as bridge
from .deployment_config import effective_settings


class DeploymentPanelObserver:
    def __init__(self, app):
        self.app = app
        self.scope = None
        self.task = None
        self.value = None
        self.refresh_at = 0
        self.valid_until = 0
        self.runner_scope = None
        self.runner_task = None
        self.runner_at = 0

    def schedule_runner(self, settings):
        scope = (self.app.state.db.pool, settings.deployment_updater_url,
                 settings.deployment_managed_updater, settings.deployment_runner_token)
        if scope != self.runner_scope:
            if self.runner_task is not None:
                self.runner_task.cancel()
            self.runner_task = None
            self.runner_scope = scope
        if self.runner_task is None or self.runner_task.done() and monotonic() - self.runner_at >= 10:
            self.runner_at = monotonic()
            self.runner_task = asyncio.create_task(asyncio.to_thread(bridge.probe, settings))
        return self.runner_task

    async def runner(self, settings):
        task = self.schedule_runner(settings)
        await asyncio.wait((task,), timeout=0.15)
        if task.done() and not task.cancelled():
            return task.result()
        return {"configured": bridge.configured(settings), "online": False, "observed_at": None,
                "kind": "fire-release-updater" if settings.deployment_managed_updater else "watchtower",
                "reason": "正在核对独立更新器"}

    async def close(self):
        for task in (self.task, self.runner_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.runner_scope = self.runner_task = None
        self.scope = self.task = self.value = None

    def schedule(self, settings):
        scope = (self.app.state.db.pool, *observations._scope_key(settings),
                 settings.deployment_checks_workflow)
        if scope != self.scope:
            if self.task is not None:
                self.task.cancel()
            self.scope = scope
            self.value = self.task = None
            self.refresh_at = self.valid_until = 0
        if self.task is None and monotonic() >= self.refresh_at:
            self.task = asyncio.create_task(self.collect(scope, settings))

    async def collect(self, scope, current):
        settings = current.model_copy()
        object.__setattr__(settings, "_deployment_panel_reads", {})
        try:
            release, observation, history, activity = await asyncio.gather(
                deployments.discover(settings), observations.observation(settings),
                observations.read_history(settings, self.app.state, page=1, per_page=20),
                observations.read_activity(settings), return_exceptions=True,
            )
            if scope != self.scope:
                return
            release_error = None
            if isinstance(release, BaseException):
                release_error = release.detail if isinstance(release, HTTPException) else "发布记录暂不可用"
                release = (None, None)
            if isinstance(observation, BaseException):
                observation = None
            error = "GitHub 状态暂不可用"
            denied = getattr(settings, "_deployment_panel_denied", False)
            if denied:
                error = release_error = "GitHub 拒绝读取当前仓库，请核对授权或请求限额"
                release, observation = (None, None), None
                history = activity = LookupError(error)
            self.value = {
                "access_denied": denied,
                "release": release, "release_error": release_error, "observation": observation,
                "history": history, "activity": activity, "error": error,
                "pending": False, "observed_at": datetime.now(UTC),
            }
            # Poll ongoing builds more often. Anonymous providers have a much
            # smaller hourly request allowance than configured credentials.
            active = observation and (observation.get("build") or {}).get("status") in ("in_progress", "queued")
            interval = (15 if active else 60) if settings.deployment_github_token else 900
            self.refresh_at = monotonic() + interval
            self.valid_until = self.refresh_at + 15
        finally:
            if self.task is asyncio.current_task():
                self.task = None

    async def read(self, settings):
        self.schedule(settings)
        scope = self.scope
        if self.value is None and self.task is not None:
            # Quick origins may finish immediately. Keep a slow fetch running
            # so the next poll can return its actual observations.
            await asyncio.wait((self.task,), timeout=0.15)
        if self.scope != scope:
            raise HTTPException(409, "发布配置已变化，请刷新")
        if self.value is not None and monotonic() <= self.valid_until:
            return self.value
        message = "正在读取 GitHub 发布状态"
        unavailable = LookupError(message)
        return {
            "access_denied": False, "release": (None, None), "release_error": message, "observation": None,
            "history": unavailable, "activity": unavailable, "error": message,
            "pending": True, "observed_at": None,
        }

    async def loop(self):
        while True:
            try:
                settings = await effective_settings(self.app)
                if deployments.configured(settings):
                    self.schedule(settings)
                    self.schedule_runner(settings)
                elif self.scope is not None:
                    await self.close()
            except Exception:  # The admin endpoint still verifies live configuration before serving.
                logging.getLogger("alcor.deployment").warning("deployment_observation_config_unavailable")
            await asyncio.sleep(15)
