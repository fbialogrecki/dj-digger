"""The vocabulary of a store cart batch: errors, items, results, plans, callbacks.

A leaf module: nothing here touches a browser, so the adapter and the batch
runner can both import it without a cycle.
"""

from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from dj_digger.automation_errors import AutomationError

from .models import Track


class ProductUnavailable(RuntimeError):
    """The linked release has no exact, individually purchasable track."""


class AlreadyPurchased(ProductUnavailable):
    """The store says the account bought this already; it is not put in the cart again."""


class UnsafeMatch(RuntimeError):
    """The candidates are too ambiguous to mutate a cart safely."""


class PriceConflict(UnsafeMatch):
    """An offer changed while the product identity still matched."""


class NotLoggedIn(ProductUnavailable, AutomationError):
    """The store shows the cart only to a signed-in account; Beatport falls back to the playlist."""


class StoreStructureError(AutomationError):
    """A store page no longer exposes the bounded identity/control contract."""


class AddIdentityConflict(StoreStructureError):
    """The final Add control no longer proves the approved product."""


class AddPriceConflict(StoreStructureError):
    """The final Add control no longer proves the approved price."""


class BrowserNavigationError(AutomationError):
    """A validated store page could not be loaded after the bounded retry."""


class CartUnverified(AutomationError):
    """A cart click may have happened and must never be repeated automatically."""


class UnsafeRedirect(AutomationError):
    """A store navigation escaped the canonical HTTPS boundary."""


class CartCancelled(AutomationError):
    """The user stopped a cart operation before its next mutation."""


class UserActionTimeout(AutomationError):
    """A manual login or challenge was not completed before its deadline."""


class SecurityChallengeBlocked(AutomationError):
    """A store security check that does not clear on its own and needs a person."""


@dataclass(frozen=True)
class StoreProduct:
    store: str
    url: str
    product_id: str
    title: str
    artist: str = ""
    price: Decimal | None = None
    currency: str = ""
    mix: str = ""
    release_member: bool = False
    own_track: bool = False

    def merged_over(self, earlier: "StoreProduct") -> "StoreProduct":
        """This product, with *earlier* filling in whatever it does not say itself."""

        return StoreProduct(
            self.store,
            self.url or earlier.url,
            self.product_id or earlier.product_id,
            self.title or earlier.title,
            self.artist or earlier.artist,
            self.price if self.price is not None else earlier.price,
            self.currency or earlier.currency,
            self.mix or earlier.mix,
            self.release_member or earlier.release_member,
            self.own_track or earlier.own_track,
        )


@dataclass(frozen=True)
class CartRequest:
    track: Track
    links: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class CartScope:
    """In-memory browser instance and store account/cart proof for reconciliation."""

    instance: str = field(repr=False)
    account: str = field(repr=False)


@dataclass(frozen=True)
class CartItem:
    track_key: str
    track_label: str
    store: str
    source_url: str
    product_url: str
    product_id: str
    product_title: str
    price: Decimal
    currency: str
    already_in_cart: bool = False
    minimum_price: Decimal | None = None
    price_step: Decimal | None = None
    price_editable: bool = False
    product_artist: str = ""
    product_mix: str = ""
    require_own_track: bool = False
    quoted_price: Decimal | None = None
    listed_price: Decimal | None = None
    scope: CartScope | None = field(default=None, repr=False)


CartStatus = Literal[
    "added",
    "already_in_cart",
    "playlist_ready",
    "skipped",
    "failed",
    "manual",
]


CartResultCode = Literal[
    "",
    "unavailable",
    "unsafe_match",
    "price_changed",
    "price_conflict",
    "store_structure",
    "user_action_timeout",
    "browser_failure",
    "cart_unverified",
    "cancelled",
    "unsafe_redirect",
    "cart_view_incomplete",
    "cart_view_failed",
    "not_selected",
    "not_started",
    "duplicate_product",
    "ledger_full",
    "pending_review",
    "playlist_ready",
    "manual_verified",
    "manual_unverified",
]


# After this many unverified clicks in one store the batch stops clicking and
# hands the rest to the person at the browser window instead.
MANUAL_AFTER_UNVERIFIED = 2


# How many product pages the manual mode opens at once.
MANUAL_TABS_MAX = 8


# Verification runs in stages, each with its own budget, so a slow reload
# cannot eat the whole allowance: (name, seconds).
VERIFY_STAGES = (("count", 5.0), ("sidecart", 10.0), ("reload", 25.0))


VERIFY_BUDGET_SECONDS = 45.0


# Diagnostics saved when a click could not be verified or a page lost its
# shape: the last N folders under data_dir()/cart-diagnostics are kept.
CART_DIAGNOSTICS_KEEP = 10


def _display_text(value: str) -> str:
    return " ".join((value or "").split())


@dataclass(frozen=True)
class CartResult:
    track_key: str
    track_label: str
    store: str
    status: CartStatus
    reason: str = ""
    code: CartResultCode = ""
    url: str = ""
    add_attempted: bool = False
    duplicate_of: str = ""
    conflict: Literal["", "identity", "price"] = ""

    @property
    def retryable(self) -> bool:
        return not self.add_attempted and self.code in {
            "price_changed",
            "user_action_timeout",
            "browser_failure",
            "cancelled",
            "not_started",
        }


@dataclass(frozen=True)
class PriceQuote:
    currency: str
    minimum: Decimal
    selected: Decimal
    suggested: Decimal | None = None
    step: Decimal | None = None
    editable: bool = False


CartPhase = Literal["starting", "login", "preflight", "approval", "adding", "manual", "ready"]


@dataclass(frozen=True)
class CartProgress:
    phase: CartPhase
    completed: int
    total: int
    store: str = ""
    track_label: str = ""

    @property
    def stage(self) -> str:
        return f"cart_{self.phase}"


@dataclass(frozen=True)
class VerifyOutcome:
    verified: bool
    stage: str
    elapsed: float


@dataclass(frozen=True)
class CartBatchOutcome:
    results: tuple[CartResult, ...]
    cart_stores: tuple[str, ...] = ()
    cancelled: bool = False
    # Items whose click could not be verified and which the manual mode did
    # not settle; the result screen offers to finish them in the browser.
    manual_candidates: tuple[CartItem, ...] = ()
    browser_missing: bool = False

    @property
    def beatport_playlist_ready(self) -> bool:
        return any(
            result.store == "beatport"
            and result.code == "playlist_ready"
            for result in self.results
        )

    @property
    def retryable_targets(self) -> frozenset[tuple[str, str]]:
        return frozenset(
            (result.track_key, result.store)
            for result in self.results
            if result.retryable
        )


@dataclass(frozen=True)
class CartPlan:
    items: tuple[CartItem, ...] = ()
    results: tuple[CartResult, ...] = ()

    def summary(self) -> str:
        totals: dict[str, Decimal] = defaultdict(Decimal)
        lines = ["Purchase preflight", ""]
        for item in self.items:
            suffix = " — already in cart" if item.already_in_cart else ""
            lines.append(
                f"{_display_text(item.track_label)} — {item.store} — "
                f"{item.currency} {item.price:.2f}{suffix}"
            )
            if not item.already_in_cart:
                totals[item.currency] += item.price
        for result in self.results:
            lines.append(
                f"{_display_text(result.track_label)} — {result.store or 'no store'} — "
                f"{result.status}: {_display_text(result.reason)}"
            )
        if totals:
            lines.extend(["", "Selected estimate (taxes and checkout fees excluded):"])
            lines.extend(f"{currency} {amount:.2f}" for currency, amount in sorted(totals.items()))
        return "\n".join(lines)


ProgressCallback = Callable[[CartProgress], None]


ApprovalCallback = Callable[[CartPlan], Awaitable[CartPlan | None]]


# Asked to let the person finish the given items in the browser window; True
# once they say they are done, False to give up on them.
ManualCallback = Callable[[list[CartItem]], Awaitable[bool]]
