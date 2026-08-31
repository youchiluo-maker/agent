from decimal import Decimal

from order_system import (
    CustomerProfile,
    OrderStatus,
    build_demo_service,
)


def test_successful_payment_commits_inventory() -> None:
    service, products, gateway = build_demo_service()
    customer = CustomerProfile("customer_1", "CN", "customer@example.com")

    order = service.create_order(customer, [("keyboard", 2)])
    payment = service.start_payment(order.order_id, customer)
    gateway.mark_succeeded(payment.payment_id)

    paid_order = service.complete_payment(order.order_id, payment.payment_id)

    assert paid_order.status == OrderStatus.PAID
    assert products.get("keyboard").stock == 18


def test_pending_payment_reserves_inventory() -> None:
    service, products, gateway = build_demo_service()
    customer = CustomerProfile("customer_2", "CN", "customer@example.com")

    order = service.create_order(customer, [("mouse", 3)])
    service.start_payment(order.order_id, customer)

    assert products.get("mouse").stock == 40
    assert service.inventory.available("mouse") == 37
    assert gateway.get_payment(order.payment_id).amount == Decimal("97.70")


def test_cancelled_order_releases_reservation() -> None:
    service, products, _ = build_demo_service()
    customer = CustomerProfile("customer_3", "CN", "customer@example.com")

    order = service.create_order(customer, [("monitor", 1)])
    service.start_payment(order.order_id, customer)
    service.cancel_order(order.order_id)

    assert order.status == OrderStatus.CANCELLED
    assert service.inventory.available("monitor") == products.get("monitor").stock


def test_vip_discount_and_free_shipping() -> None:
    service, _, _ = build_demo_service()
    customer = CustomerProfile("vip_customer", "CN", "vip@example.com")

    order = service.create_order(customer, [("monitor", 1)])

    assert order.discount == Decimal("23.90")
    assert order.shipping_fee == Decimal("0.00")
    assert order.total == Decimal("215.10")
