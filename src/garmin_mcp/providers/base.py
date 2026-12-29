"""GarminProvider interface and semantic errors."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class GarminProviderError(Exception):
    """Short, actionable provider error safe to show to an AI client."""

    def __init__(self, message: str, *, code: str = "provider_error", account: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.account = account

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"error": self.message, "code": self.code}
        if self.account:
            payload["account"] = self.account
        return payload


class GarminProvider(ABC):
    """Strictly read-only data source for one Garmin account region."""

    account: str
    provider_type: str

    @abstractmethod
    async def get_daily_summaries(self, start_date: str, end_date: str) -> Any:
        raise NotImplementedError

    @abstractmethod
    async def get_sleep(self, calendar_date: str) -> Any:
        raise NotImplementedError

    @abstractmethod
    async def get_sleep_summaries(self, start_date: str, end_date: str) -> Any:
        raise NotImplementedError

    @abstractmethod
    async def get_hrv(self, calendar_date: str) -> Any:
        raise NotImplementedError

    @abstractmethod
    async def get_hrv_summaries(self, start_date: str, end_date: str) -> Any:
        raise NotImplementedError

    @abstractmethod
    async def get_stress(self, start_date: str, end_date: str) -> Any:
        raise NotImplementedError

    @abstractmethod
    async def get_body_battery(self, start_date: str, end_date: str) -> Any:
        raise NotImplementedError

    @abstractmethod
    async def get_heart_rate(self, calendar_date: str) -> Any:
        raise NotImplementedError

    @abstractmethod
    async def search_activities(
        self,
        start_date: str,
        end_date: str,
        activity_type: str | None = None,
        limit: int = 50,
    ) -> Any:
        raise NotImplementedError

    @abstractmethod
    async def get_activity(self, activity_id: str) -> Any:
        raise NotImplementedError

    @abstractmethod
    async def get_activity_splits(self, activity_id: str) -> Any:
        raise NotImplementedError

    async def download_activity_file(self, activity_id: str) -> bytes:
        """Official activity ZIP/FIT bytes. Default providers do not implement this."""
        raise GarminProviderError(
            "FIT download is available for the official Personal API (global account) only.",
            code="unsupported",
            account=getattr(self, "account", None),
        )

    @abstractmethod
    async def probe_auth(self) -> str:
        """Return a short auth health label without exposing secrets."""
        raise NotImplementedError

    async def aclose(self) -> None:
        return None
