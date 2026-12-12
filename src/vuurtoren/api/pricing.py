"""Price routes: a manually entered price, and the "Refresh prices" button."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from vuurtoren import domain, prices
from vuurtoren.api.deps import SessionDep, get_or_404, household_or_404, lock_for_write
from vuurtoren.api.schemas import ManualPriceIn, PricePointOut, RefreshOutcomeOut
from vuurtoren.prices import PriceUnavailable, record_manual_price
from vuurtoren.tables import AccountRow

router = APIRouter()


@router.post("/api/price-points/manual", response_model=PricePointOut, status_code=201)
def create_manual_price(body: ManualPriceIn, session: SessionDep) -> BaseModel:
    """Record a manually-entered per-unit price or direct EUR value for one account."""
    account = get_or_404(session, AccountRow, body.account_id)
    # Fetch the ECB feed outside the write lock, then read the account again inside it.
    ecb_xml = None
    if body.price is not None and account.units is not None and account.currency != "EUR":
        try:
            ecb_xml = prices.fetch_ecb_feed()
        except OSError as e:
            raise HTTPException(status_code=502, detail=f"ECB rate unavailable: {e}") from e
    session.rollback()
    lock_for_write(session)
    account = get_or_404(session, AccountRow, body.account_id)
    try:
        row = record_manual_price(
            session,
            account,
            body.date,
            price=body.price,
            value=body.value,
            fetch_ecb=None if ecb_xml is None else lambda: ecb_xml,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except (PriceUnavailable, OSError) as e:
        raise HTTPException(status_code=502, detail=f"ECB rate unavailable: {e}") from e
    session.commit()
    return PricePointOut.model_validate(row)


@router.post("/api/refresh-prices")
def refresh_prices(
    session: SessionDep, household_id: domain.Id | None = None
) -> list[RefreshOutcomeOut]:
    """Serve the "Refresh prices" button.

    A single account's failure is an entry in the result, never an error response: the
    last stored price stands.
    """
    household = household_or_404(session, household_id)

    def lock() -> None:
        # The fetches are done; end their read transaction and hold the lock for the write.
        session.rollback()
        lock_for_write(session)

    outcomes = prices.refresh_prices(session, household.id, before_write=lock)
    session.commit()
    return [
        RefreshOutcomeOut(
            account_id=o.account_id,
            account_name=o.account_name,
            ok=o.ok,
            value_eur=None if o.value_eur is None else str(o.value_eur),
            error=o.error,
        )
        for o in outcomes
    ]
