"""
Spending control: what may be spent, by whom, and what was.

Three things cost money — the web search, the page reader and the model — and
every one of them is reached through this service before it is called:

* a search reserves its quoted ceiling when it starts (`start_search`) and the
  run settles the reservation at what it measured when it ends (`settle_search`);
* a paid model call outside a search — reading a brief, drafting or templating a
  message — is charged as it is made (`charge`).

Both check the caps in `core/config.py` inside the store's locked transaction,
so two requests cannot pass a check only one of them fits under.
"""

from app.core.auth import Principal
from app.core.config import Settings
from app.core.logging import get_logger
from app.db.repository import Repository
from app.models.search import Search
from app.models.spend import SpendCap, SpendKind, SpendPeriod, SpendPolicy, SpendScope

log = get_logger(__name__)


class SpendService:
    def __init__(self, repository: Repository, settings: Settings) -> None:
        self.repo = repository
        self.settings = settings

    def policy(self) -> SpendPolicy:
        s = self.settings
        return SpendPolicy(
            caps=[
                SpendCap(SpendScope.USER, SpendPeriod.DAY, s.spend_cap_user_daily_eur),
                SpendCap(SpendScope.USER, SpendPeriod.MONTH, s.spend_cap_user_monthly_eur),
                SpendCap(SpendScope.WORKSPACE, SpendPeriod.DAY, s.spend_cap_workspace_daily_eur),
                SpendCap(
                    SpendScope.WORKSPACE, SpendPeriod.MONTH, s.spend_cap_workspace_monthly_eur
                ),
                SpendCap(SpendScope.SYSTEM, SpendPeriod.DAY, s.spend_cap_system_daily_eur),
                SpendCap(SpendScope.SYSTEM, SpendPeriod.MONTH, s.spend_cap_system_monthly_eur),
            ],
            max_active_per_user=s.max_active_searches_per_user,
            max_active_per_workspace=s.max_active_searches_per_workspace,
            max_active_system=s.max_active_searches_system,
        )

    async def start_search(self, search: Search, reservation_eur: float) -> tuple[Search, bool]:
        return await self.repo.start_search(
            search, reservation_eur=reservation_eur, policy=self.policy()
        )

    async def charge(self, principal: Principal, kind: SpendKind, amount_eur: float) -> None:
        """Charge one paid call before it is made; `SpendLimitError` stops it."""
        if amount_eur <= 0:
            return
        await self.repo.charge(
            principal.user_id, principal.workspace_id, kind, amount_eur, self.policy()
        )

    async def settle_search(self, search_id: str, amount_eur: float | None) -> None:
        """
        Close a search's reservation. `amount_eur` is what the run measured; None
        means the run was cut off and its measurement may be short, so the whole
        reservation stays counted — the caps never undercount.
        """
        settled = await self.repo.settle_search_spend(search_id, amount_eur)
        if settled:
            log.info(
                "search_spend_settled",
                extra={
                    "search_id": search_id,
                    "amount_eur": amount_eur,
                    "at_reservation": amount_eur is None,
                },
            )
