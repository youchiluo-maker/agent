from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable
from uuid import uuid4


class OrderStatus(str, Enum):
    DRAFT = "draft"
    PENDING_PAYMENT = "pending_payment"
    PAID = "paid"
    CANCELLED = "cancelled"
    FULFILLED = "fulfilled"


class PaymentStatus(str, Enum):
    CREATED = "created"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REFUNDED = "refunded"


class DomainError(Exception):
    """Base exception for errors that are safe to show to an API client."""


class ProductNotFound(DomainError):
    pass


class InvalidOrder(DomainError):
    pass


class InsufficientStock(DomainError):
    pass


class PaymentError(DomainError):
    pass


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    unit_price: Decimal
    stock: int
    version: int = 0


@dataclass(frozen=True)
class OrderLine:
    sku: str
    name: str
    quantity: int
    unit_price: Decimal

    @property
    def line_total(self) -> Decimal:
        return self.unit_price * self.quantity


@dataclass
class Order:
    order_id: str
    customer_id: str
    lines: list[OrderLine]
    subtotal: Decimal
    discount: Decimal
    shipping_fee: Decimal
    total: Decimal
    status: OrderStatus = OrderStatus.DRAFT
    payment_id: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    version: int = 0

    def transition_to(self, status: OrderStatus) -> None:
        allowed = {
            OrderStatus.DRAFT: {OrderStatus.PENDING_PAYMENT, OrderStatus.CANCELLED},
            OrderStatus.PENDING_PAYMENT: {OrderStatus.PAID, OrderStatus.CANCELLED},
            OrderStatus.PAID: {OrderStatus.FULFILLED, OrderStatus.CANCELLED},
            OrderStatus.CANCELLED: set(),
            OrderStatus.FULFILLED: set(),
        }
        if status not in allowed[self.status]:
            raise InvalidOrder(f"cannot move order from {self.status} to {status}")
        self.status = status
        self.version += 1


class ProductRepository:
    def __init__(self, products: Iterable[Product] = ()):
        self._products = {product.sku: product for product in products}

    def get(self, sku: str) -> Product:
        try:
            return self._products[sku]
        except KeyError as exc:
            raise ProductNotFound(f"unknown product: {sku}") from exc

    def save(self, product: Product) -> Product:
        self._products[product.sku] = product
        return product

    def all(self) -> list[Product]:
        return list(self._products.values())

    def update_stock(self, sku: str, new_stock: int) -> Product:
        product = self.get(sku)
        if new_stock < 0:
            raise InvalidOrder("stock cannot be negative")
        return self.save(
            Product(
                sku=product.sku,
                name=product.name,
                unit_price=product.unit_price,
                stock=new_stock,
                version=product.version + 1,
            )
        )


class OrderRepository:
    def __init__(self):
        self._orders: dict[str, Order] = {}

    def save(self, order: Order) -> Order:
        self._orders[order.order_id] = order
        return order

    def get(self, order_id: str) -> Order:
        try:
            return self._orders[order_id]
        except KeyError as exc:
            raise InvalidOrder(f"unknown order: {order_id}") from exc

    def all(self) -> list[Order]:
        return list(self._orders.values())


class PricingPolicy:
    """Centralizes money calculations so API handlers do not duplicate them."""

    def __init__(self, free_shipping_threshold: Decimal = Decimal("99.00")):
        self.free_shipping_threshold = free_shipping_threshold

    @staticmethod
    def money(value: Decimal) -> Decimal:
        return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def subtotal(self, lines: Iterable[OrderLine]) -> Decimal:
        return self.money(sum((line.line_total for line in lines), Decimal("0")))

    def discount(self, customer_id: str, subtotal: Decimal) -> Decimal:
        if customer_id.startswith("vip_"):
            return self.money(subtotal * Decimal("0.10"))
        return Decimal("0.00")

    def shipping_fee(self, subtotal: Decimal, destination: str) -> Decimal:
        if subtotal >= self.free_shipping_threshold:
            return Decimal("0.00")
        if destination in {"CN", "US", "JP"}:
            return Decimal("8.00")
        return Decimal("20.00")

    def total(self, subtotal: Decimal, discount: Decimal, shipping: Decimal) -> Decimal:
        return self.money(subtotal - discount + shipping)


class InventoryService:
    """Keeps reservations separate from committed stock changes."""

    def __init__(self, products: ProductRepository):
        self.products = products
        self._reserved: dict[str, int] = {}
        self._committed_orders: set[str] = set()

    def _reserved_for(self, sku: str) -> int:
        return self._reserved.get(sku, 0)

    def available(self, sku: str) -> int:
        product = self.products.get(sku)
        return product.stock - self._reserved_for(sku)

    def reserve(self, order_id: str, lines: Iterable[OrderLine]) -> None:
        requested = {line.sku: line.quantity for line in lines}
        for sku, quantity in requested.items():
            if quantity <= 0:
                raise InvalidOrder("quantity must be positive")
            if self.available(sku) < quantity:
                raise InsufficientStock(f"not enough stock for {sku}")
        for sku, quantity in requested.items():
            self._reserved[sku] = self._reserved_for(sku) + quantity

    def release(self, lines: Iterable[OrderLine]) -> None:
        for line in lines:
            remaining = self._reserved_for(line.sku) - line.quantity
            if remaining <= 0:
                self._reserved.pop(line.sku, None)
            else:
                self._reserved[line.sku] = remaining

    def commit(self, order_id: str, lines: Iterable[OrderLine]) -> None:
        if order_id in self._committed_orders:
            return
        line_list = list(lines)
        for line in line_list:
            if self._reserved_for(line.sku) < line.quantity:
                raise InvalidOrder("cannot commit an unreserved line")
            product = self.products.get(line.sku)
            self.products.update_stock(line.sku, product.stock - line.quantity)
        self.release(line_list)
        self._committed_orders.add(order_id)

    def reserved_snapshot(self) -> dict[str, int]:
        return dict(self._reserved)


@dataclass(frozen=True)
class PaymentResult:
    payment_id: str
    status: PaymentStatus
    amount: Decimal


class PaymentGateway:
    def create_payment(self, order_id: str, amount: Decimal) -> PaymentResult:
        raise NotImplementedError

    def get_payment(self, payment_id: str) -> PaymentResult:
        raise NotImplementedError


class FakePaymentGateway(PaymentGateway):
    def __init__(self):
        self._payments: dict[str, PaymentResult] = {}

    def create_payment(self, order_id: str, amount: Decimal) -> PaymentResult:
        payment_id = f"pay_{uuid4().hex[:12]}"
        result = PaymentResult(payment_id, PaymentStatus.CREATED, amount)
        self._payments[payment_id] = result
        return result

    def mark_succeeded(self, payment_id: str) -> PaymentResult:
        payment = self.get_payment(payment_id)
        result = PaymentResult(payment.payment_id, PaymentStatus.SUCCEEDED, payment.amount)
        self._payments[payment_id] = result
        return result

    def mark_failed(self, payment_id: str) -> PaymentResult:
        payment = self.get_payment(payment_id)
        result = PaymentResult(payment.payment_id, PaymentStatus.FAILED, payment.amount)
        self._payments[payment_id] = result
        return result

    def get_payment(self, payment_id: str) -> PaymentResult:
        try:
            return self._payments[payment_id]
        except KeyError as exc:
            raise PaymentError(f"unknown payment: {payment_id}") from exc


@dataclass(frozen=True)
class OrderEvent:
    event_type: str
    order_id: str
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: dict[str, str] = field(default_factory=dict)


class EventBus:
    def __init__(self):
        self.events: list[OrderEvent] = []

    def publish(self, event: OrderEvent) -> None:
        self.events.append(event)

    def for_order(self, order_id: str) -> list[OrderEvent]:
        return [event for event in self.events if event.order_id == order_id]


class AuditLogger:
    def __init__(self):
        self.records: list[dict[str, str]] = []

    def record(self, action: str, order_id: str, actor: str) -> None:
        self.records.append(
            {
                "action": action,
                "order_id": order_id,
                "actor": actor,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )


class NotificationService:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    def send(self, customer_id: str, template: str) -> None:
        self.sent.append((customer_id, template))


@dataclass(frozen=True)
class CustomerProfile:
    customer_id: str
    country: str
    email: str
    risk_level: str = "normal"


class FraudDetector:
    def approve(self, customer: CustomerProfile, amount: Decimal) -> bool:
        if customer.risk_level == "blocked":
            return False
        if customer.risk_level == "review" and amount > Decimal("500.00"):
            return False
        return True


class OrderReadModel:
    def summary(self, order: Order) -> dict[str, object]:
        return {
            "order_id": order.order_id,
            "customer_id": order.customer_id,
            "status": order.status.value,
            "line_count": len(order.lines),
            "subtotal": str(order.subtotal),
            "discount": str(order.discount),
            "shipping_fee": str(order.shipping_fee),
            "total": str(order.total),
            "payment_id": order.payment_id,
        }


class OrderMetrics:
    def __init__(self, orders: OrderRepository):
        self.orders = orders

    def count_by_status(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for order in self.orders.all():
            key = order.status.value
            counts[key] = counts.get(key, 0) + 1
        return counts

    def paid_revenue(self) -> Decimal:
        return sum(
            (order.total for order in self.orders.all() if order.status == OrderStatus.PAID),
            Decimal("0.00"),
        )


class OrderValidator:
    def validate_lines(self, lines: Iterable[OrderLine]) -> list[OrderLine]:
        line_list = list(lines)
        if not line_list:
            raise InvalidOrder("an order needs at least one line")
        for line in line_list:
            if not line.sku or not line.name:
                raise InvalidOrder("every line needs a product identity")
            if line.quantity <= 0:
                raise InvalidOrder("quantity must be positive")
            if line.unit_price < 0:
                raise InvalidOrder("unit price cannot be negative")
        return line_list


class OrderService:
    """Application service coordinating inventory, payment and order state."""

    def __init__(
        self,
        products: ProductRepository,
        orders: OrderRepository,
        inventory: InventoryService,
        payments: PaymentGateway,
        pricing: PricingPolicy | None = None,
        events: EventBus | None = None,
        audit: AuditLogger | None = None,
        notifications: NotificationService | None = None,
        fraud: FraudDetector | None = None,
    ):
        self.products = products
        self.orders = orders
        self.inventory = inventory
        self.payments = payments
        self.pricing = pricing or PricingPolicy()
        self.events = events or EventBus()
        self.audit = audit or AuditLogger()
        self.notifications = notifications or NotificationService()
        self.fraud = fraud or FraudDetector()
        self.validator = OrderValidator()

    def create_order(
        self,
        customer: CustomerProfile,
        requested_lines: Iterable[tuple[str, int]],
        destination: str | None = None,
    ) -> Order:
        lines: list[OrderLine] = []
        for sku, quantity in requested_lines:
            product = self.products.get(sku)
            lines.append(OrderLine(sku, product.name, quantity, product.unit_price))
        lines = self.validator.validate_lines(lines)
        subtotal = self.pricing.subtotal(lines)
        discount = self.pricing.discount(customer.customer_id, subtotal)
        shipping = self.pricing.shipping_fee(subtotal, destination or customer.country)
        order = Order(
            order_id=f"ord_{uuid4().hex[:12]}",
            customer_id=customer.customer_id,
            lines=lines,
            subtotal=subtotal,
            discount=discount,
            shipping_fee=shipping,
            total=self.pricing.total(subtotal, discount, shipping),
        )
        self.orders.save(order)
        self.audit.record("order_created", order.order_id, customer.customer_id)
        self.events.publish(OrderEvent("order.created", order.order_id))
        return order

    def start_payment(self, order_id: str, customer: CustomerProfile) -> PaymentResult:
        order = self.orders.get(order_id)
        if order.status != OrderStatus.DRAFT:
            raise InvalidOrder("only draft orders can start payment")
        if not self.fraud.approve(customer, order.total):
            raise PaymentError("payment blocked by fraud policy")
        self.inventory.reserve(order.order_id, order.lines)
        order.transition_to(OrderStatus.PENDING_PAYMENT)
        payment = self.payments.create_payment(order.order_id, order.total)
        order.payment_id = payment.payment_id
        self.audit.record("payment_started", order.order_id, customer.customer_id)
        self.events.publish(OrderEvent("payment.created", order.order_id))
        return payment

    def complete_payment(self, order_id: str, payment_id: str) -> Order:
        order = self.orders.get(order_id)
        if order.payment_id != payment_id:
            raise PaymentError("payment does not belong to order")
        payment = self.payments.get_payment(payment_id)
        if payment.status != PaymentStatus.SUCCEEDED:
            raise PaymentError("payment has not succeeded")
        if order.status != OrderStatus.PENDING_PAYMENT:
            raise InvalidOrder("order is not waiting for payment")

        # The reservation must become a permanent stock deduction after payment.
        self.inventory.commit(order.order_id, order.lines)
        order.transition_to(OrderStatus.PAID)
        self.orders.save(order)
        self.audit.record("payment_completed", order.order_id, "payment_webhook")
        self.events.publish(OrderEvent("payment.succeeded", order.order_id))
        self.notifications.send(order.customer_id, "order_paid")
        return order

    def cancel_order(self, order_id: str, actor: str = "customer") -> Order:
        order = self.orders.get(order_id)
        if order.status == OrderStatus.PENDING_PAYMENT:
            self.inventory.release(order.lines)
        order.transition_to(OrderStatus.CANCELLED)
        self.orders.save(order)
        self.audit.record("order_cancelled", order.order_id, actor)
        self.events.publish(OrderEvent("order.cancelled", order.order_id))
        return order

    def fulfill_order(self, order_id: str) -> Order:
        order = self.orders.get(order_id)
        order.transition_to(OrderStatus.FULFILLED)
        self.orders.save(order)
        self.audit.record("order_fulfilled", order.order_id, "warehouse")
        self.events.publish(OrderEvent("order.fulfilled", order.order_id))
        return order

    def retry_payment(self, order_id: str) -> PaymentResult:
        order = self.orders.get(order_id)
        if order.status != OrderStatus.PENDING_PAYMENT:
            raise InvalidOrder("only pending orders can retry payment")
        return self.payments.create_payment(order.order_id, order.total)

    def get_order(self, order_id: str) -> Order:
        return self.orders.get(order_id)

    def get_customer_orders(self, customer_id: str) -> list[Order]:
        return [order for order in self.orders.all() if order.customer_id == customer_id]


def build_demo_service() -> tuple[OrderService, ProductRepository, FakePaymentGateway]:
    products = ProductRepository(
        [
            Product("keyboard", "Mechanical keyboard", Decimal("79.90"), 20),
            Product("mouse", "Wireless mouse", Decimal("29.90"), 40),
            Product("monitor", "27 inch monitor", Decimal("239.00"), 8),
        ]
    )
    orders = OrderRepository()
    gateway = FakePaymentGateway()
    service = OrderService( products=products, orders=orders, inventory=InventoryService(products), payments=gateway )
    return service, products, gateway
