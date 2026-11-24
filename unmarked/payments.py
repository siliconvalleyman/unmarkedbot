from datetime import UTC, datetime, timedelta
from uuid import uuid4

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import LabeledPrice, SuccessfulPayment
from sqlalchemy import func, select

from unmarked.errors import Code, Failure
from unmarked.i18n import tr
from unmarked.models import Audit, Invoice, Payment, Subscription, User
from unmarked.repository import Repository, now

PERIOD = 30 * 24 * 60 * 60
PREFIX = "premium_"


class Payments:
    def __init__(self, repo: Repository, bot: Bot):
        self.repo = repo
        self.bot = bot

    async def invoice(self, user_id: int, lang: str) -> str:
        invoice_id = uuid4().hex
        async with self.repo.sessions.begin() as db:
            user = await db.get_one(User, user_id)
            if user.banned:
                raise Failure(Code.BANNED)
            amount = int(await self.repo.get_setting("premium_stars", db))
            db.add(Invoice(id=invoice_id, user_id=user_id, amount=amount))
        return await self.bot.create_invoice_link(
            title="Unmarked Robot Premium",
            description=tr(lang, "buy"),
            payload=PREFIX + invoice_id,
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice(label="Premium", amount=amount)],
            subscription_period=PERIOD,
        )

    @staticmethod
    def payload_id(payload: str) -> str | None:
        if payload.startswith(PREFIX) and len(payload) == len(PREFIX) + 32:
            return payload[len(PREFIX) :]
        return None

    async def approve(self, user_id: int, payload: str, currency: str, amount: int, checkout_id: str) -> bool:
        invoice_id = self.payload_id(payload)
        if currency != "XTR" or not invoice_id:
            return False
        async with self.repo.sessions.begin() as db:
            user = await db.get(User, user_id, with_for_update=True)
            item = await db.get(Invoice, invoice_id, with_for_update=True)
            if not user or user.banned or not item or item.user_id != user_id or item.amount != amount:
                return False
            if item.approved_at is not None:
                return item.checkout_id == checkout_id
            if await db.scalar(
                select(Subscription.invoice_id)
                .where(Subscription.user_id == user_id, Subscription.expires_at > now())
                .limit(1)
            ):
                return False
            threshold = now() - timedelta(minutes=30)
            if item.created_at < threshold:
                return False
            active_invoice = await db.scalar(
                select(Invoice.id)
                .where(
                    Invoice.user_id == user_id,
                    Invoice.id != invoice_id,
                    Invoice.approved_at > threshold,
                )
                .limit(1)
            )
            if active_invoice:
                return False
            item.approved_at = now()
            item.checkout_id = checkout_id
            return True

    async def accept(self, user_id: int, data: SuccessfulPayment, paid_at: datetime) -> bool:
        invoice_id = self.payload_id(data.invoice_payload)
        if (
            not invoice_id
            or data.currency != "XTR"
            or not data.is_recurring
            or not data.subscription_expiration_date
            or not data.telegram_payment_charge_id
        ):
            raise Failure(Code.RESTRICTED)
        raw_expiration = data.subscription_expiration_date
        expiration = (
            raw_expiration
            if isinstance(raw_expiration, datetime)
            else datetime.fromtimestamp(raw_expiration, UTC)
        )
        if not paid_at < expiration <= paid_at + timedelta(seconds=PERIOD + 600):
            raise Failure(Code.RESTRICTED)
        async with self.repo.sessions.begin() as db:
            await db.get_one(User, user_id, with_for_update=True)
            invoice = await db.get(Invoice, invoice_id, with_for_update=True)
            if (
                not invoice
                or invoice.user_id != user_id
                or invoice.amount != data.total_amount
                or not invoice.approved_at
            ):
                raise Failure(Code.RESTRICTED)
            existing = await db.get(Payment, data.telegram_payment_charge_id)
            if existing:
                if existing.invoice_id != invoice_id:
                    raise Failure(Code.RESTRICTED)
                return False
            plan = await db.get(Subscription, invoice_id)
            if plan is None:
                if not data.is_first_recurring:
                    raise Failure(Code.RESTRICTED)
                plan = Subscription(
                    invoice_id=invoice_id,
                    user_id=user_id,
                    initial_charge=data.telegram_payment_charge_id,
                    expires_at=expiration,
                    auto_renew=True,
                )
                db.add(plan)
            else:
                if data.is_first_recurring:
                    raise Failure(Code.RESTRICTED)
                plan.expires_at = max(plan.expires_at, expiration)
            db.add(
                Payment(
                    charge_id=data.telegram_payment_charge_id,
                    invoice_id=invoice_id,
                    amount=data.total_amount,
                    recurring=not bool(data.is_first_recurring),
                    expires_at=expiration,
                    created_at=paid_at,
                )
            )
            return True

    async def subscriptions(self, user_id: int) -> list[Subscription]:
        async with self.repo.sessions() as db:
            return list(
                await db.scalars(
                    select(Subscription)
                    .where(
                        Subscription.user_id == user_id,
                        Subscription.expires_at > now(),
                    )
                    .order_by(Subscription.expires_at.desc())
                )
            )

    async def history(self, user_id: int) -> list[Payment]:
        async with self.repo.sessions() as db:
            return list(
                await db.scalars(
                    select(Payment)
                    .join(Invoice, Invoice.id == Payment.invoice_id)
                    .where(Invoice.user_id == user_id)
                    .order_by(Payment.created_at.desc())
                    .limit(8)
                )
            )

    async def renew(self, user_id: int, invoice_id: str, allow: bool) -> None:
        async with self.repo.sessions.begin() as db:
            await db.get_one(User, user_id, with_for_update=True)
            plan = await db.get(Subscription, invoice_id, with_for_update=True)
            if not plan or plan.user_id != user_id or plan.expires_at <= now():
                raise Failure(Code.EXPIRED)
            if plan.auto_renew != allow:
                await self.bot.edit_user_star_subscription(
                    user_id=user_id,
                    telegram_payment_charge_id=plan.initial_charge,
                    is_canceled=not allow,
                )
                plan.auto_renew = allow

    async def _mark_refund(self, db, payment: Payment, plan: Subscription) -> None:
        payment.refunded_at = now()
        await db.flush()
        end = await db.scalar(
            select(func.max(Payment.expires_at)).where(
                Payment.invoice_id == payment.invoice_id,
                Payment.refunded_at.is_(None),
            )
        )
        plan.expires_at = end or now()

    async def external_refund(self, user_id: int, charge_id: str, amount: int, payload: str | None) -> None:
        async with self.repo.sessions.begin() as db:
            await db.get_one(User, user_id, with_for_update=True)
            payment = await db.get(Payment, charge_id, with_for_update=True)
            if (
                not payment
                or payment.amount != amount
                or payment.refunded_at
                or (payload and self.payload_id(payload) != payment.invoice_id)
            ):
                return
            plan = await db.get_one(Subscription, payment.invoice_id, with_for_update=True)
            if plan.user_id == user_id:
                await self._mark_refund(db, payment, plan)

    async def refund(self, admin_id: int, charge_id: str) -> None:
        async with self.repo.sessions.begin() as db:
            user_id = await db.scalar(
                select(Invoice.user_id)
                .join(Payment, Payment.invoice_id == Invoice.id)
                .where(Payment.charge_id == charge_id)
            )
            if not user_id:
                raise Failure(Code.EXPIRED)
            await db.get_one(User, user_id, with_for_update=True)
            payment = await db.get_one(Payment, charge_id, with_for_update=True)
            if payment.refunded_at:
                return
            plan = await db.get_one(Subscription, payment.invoice_id, with_for_update=True)
            if plan.auto_renew and plan.expires_at > now():
                await self.bot.edit_user_star_subscription(
                    user_id=user_id,
                    telegram_payment_charge_id=plan.initial_charge,
                    is_canceled=True,
                )
                plan.auto_renew = False
            try:
                await self.bot.refund_star_payment(user_id=user_id, telegram_payment_charge_id=charge_id)
            except TelegramBadRequest as exc:
                if "CHARGE_ALREADY_REFUNDED" not in exc.message.upper():
                    raise
            await self._mark_refund(db, payment, plan)
            db.add(Audit(admin_id=admin_id, action="refund", target=str(user_id)))
