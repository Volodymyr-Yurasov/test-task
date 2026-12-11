"""`manage.py seed [--orders 20000]`: demo data for two organizations.

Additive and idempotent: if the seed organizations exist it says so and exits 0; it never deletes or updates
anything else (the dev database also holds the `demo` organization). Orders are written with bulk_create in
batches (one transaction each) and keep the inventory consistent: every SOLD ticket has its EventSeat marked
SOLD with `order_item` set (seated) or counts in `EventSection.sold_count` (general admission)."""
import random
import secrets
import string
import time
from contextlib import contextmanager
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.authtoken.models import Token

from apps.boxoffice.models import CashierShift
from apps.catalog.models import Event, PriceTier, Section, Venue
from apps.catalog.services import create_section, transition_event
from apps.inventory.models import EventSeat, EventSection
from apps.payments.models import Payment
from apps.promos.models import PromoCode
from apps.refunds.models import Refund, RefundItem
from apps.sales.models import Order, OrderItem
from apps.sales.pricing import price_order
from apps.tenancy.models import Membership, Organization, Role

ORGS = {"seed-alpha": "Alpha Events", "seed-beta": "Beta Live"}
PASSWORD = "demo-pass-123"
ROWS, SEATS_PER_ROW, GA_CAPACITY = 50, 100, 2000
BATCH = 2000
# (status, weight): the rest of the order shape is derived from it
MIX = [("paid", 62), ("partially_refunded", 3), ("refunded", 4), ("pending_payment", 4), ("expired", 12),
       ("cancelled", 12), ("box_office", 3)]


@contextmanager
def _explicit_created_at(*models):
    """`auto_now_add` would overwrite the spread-out dates the seed sets; switch it off while seeding."""
    fields = [m._meta.get_field("created_at") for m in models]
    for f in fields:
        f.auto_now_add = False
    try:
        yield
    finally:
        for f in fields:
            f.auto_now_add = True


class Command(BaseCommand):
    help = "Create demo data: 2 organizations, a 5000-seat venue + fan zone, 3 events, ~20k orders."

    def add_arguments(self, parser):
        parser.add_argument("--orders", type=int, default=20000)

    def handle(self, *args, orders: int, **opts):
        if Organization.objects.filter(slug__in=ORGS).exists():
            have = Order.objects.filter(organization__slug="seed-alpha").count()
            if have < orders:  # structure exists but the order load stopped early (crash / Ctrl-C)
                raise CommandError(
                    f"Incomplete earlier seed: {have} of {orders} orders exist for 'seed-alpha'. The seed never "
                    "deletes data: remove the seed-* organizations (and their seed-*/alpha-*/beta-* users) "
                    "yourself, then rerun, or pass a lower --orders.")
            self.stdout.write("Seed organizations already exist: nothing to do.")
            return
        names = [f"{org.split('-')[1]}-{role.value}" for org in ORGS for role in Role]
        clash = sorted(get_user_model().objects.filter(username__in=names).values_list("username", flat=True))
        if clash:
            raise CommandError(f"Cannot seed: these usernames already exist without the seed organizations: "
                               f"{', '.join(clash)}. Rename or delete those users first.")
        started = time.monotonic()
        rng = random.Random(42)
        now = timezone.now()
        with transaction.atomic():
            users, alpha_ctx = self._structure(now)
        self.stdout.write(f"structure ready in {time.monotonic() - started:.1f}s; creating {orders} orders")
        counts = self._orders(orders, rng, now, alpha_ctx)
        self.stdout.write(f"orders: {counts}")
        self.stdout.write(f"done in {time.monotonic() - started:.1f}s")
        self.stdout.write(f"Users (password {PASSWORD}):")
        for u in users:
            self.stdout.write(f"  {u['username']:<22} {u['org']:<11} {u['role']:<11} token {u['token']}")

    # structure ---------------------------------------------------------------------------------------------
    def _structure(self, now):
        User = get_user_model()
        pw = make_password(PASSWORD)
        users, ctx = [], {}
        for slug, name in ORGS.items():
            org = Organization.objects.create(slug=slug, name=name)
            short = slug.split("-")[1]
            for role in Role:
                user = User.objects.create(username=f"{short}-{role.value}", email=f"{short}-{role.value}@seed.test",
                                           password=pw)
                Membership.objects.create(user=user, organization=org, role=role)
                token = Token.objects.create(user=user)
                users.append({"username": user.username, "org": slug, "role": role.value, "token": token.key})
                ctx.setdefault(slug, {})[role.value] = user
            if slug == "seed-alpha":
                ctx[slug]["org"] = org
                self._alpha(org, now, ctx[slug])
            else:
                self._beta(org, now)
        return users, ctx["seed-alpha"]

    def _alpha(self, org, now, ctx):
        venue = Venue.objects.create(organization=org, name="Alpha Arena")
        main = create_section(venue, name="Main hall", kind=Section.Kind.SEATED, capacity=None,
                              rows=[{"row": f"R{r:02d}", "seats": SEATS_PER_ROW} for r in range(1, ROWS + 1)])
        fan = create_section(venue, name="Fan zone", kind=Section.Kind.GENERAL, capacity=GA_CAPACITY, rows=[])
        day = timedelta(days=1)
        specs = [  # name, starts_at, final status, [(section, price, from, until)]
            ("Alpha Rock Night", now + 30 * day, Event.Status.ON_SALE,
             [(main, 4500, now - 90 * day, None), (fan, 2000, now - 90 * day, None)]),
            ("Alpha Jazz Festival", now + 60 * day, Event.Status.ON_SALE,  # early-bird tier for the main hall
             [(main, 3500, now - 90 * day, now - 30 * day), (main, 5000, now - 30 * day, None),
              (fan, 2500, now - 90 * day, None)]),
            ("Alpha Classic Gala", now - 2 * day, Event.Status.FINISHED,
             [(main, 6000, now - 120 * day, None), (fan, 3000, now - 120 * day, None)]),
        ]
        events = []
        for name, starts, final, tiers in specs:
            ev = Event.objects.create(organization=org, venue=venue, name=name, starts_at=starts)
            PriceTier.objects.bulk_create([PriceTier(organization=org, event=ev, section=s, price_cents=p,
                                                     valid_from=f, valid_until=u) for s, p, f, u in tiers])
            for to in (Event.Status.PUBLISHED, Event.Status.ON_SALE, Event.Status.FINISHED):
                transition_event(ev, to, ctx["owner"])
                if ev.status == final:
                    break
            events.append(ev)
        PromoCode.objects.create(organization=org, code="WELCOME10", percent_off=10, usage_limit=1000,
                                 valid_from=now - 30 * day, valid_until=now + 90 * day)
        ctx.update(venue=venue, main=main, fan=fan, events=events, specs=specs)

    def _beta(self, org, now):
        venue = Venue.objects.create(organization=org, name="Beta Club")
        main = create_section(venue, name="Floor", kind=Section.Kind.SEATED, capacity=None,
                              rows=[{"row": f"R{r}", "seats": 10} for r in range(1, 6)])
        ev = Event.objects.create(organization=org, venue=venue, name="Beta Open Mic", starts_at=now + timedelta(days=14))
        PriceTier.objects.create(organization=org, event=ev, section=main, price_cents=1500,
                                 valid_from=now - timedelta(days=30))
        for to in (Event.Status.PUBLISHED, Event.Status.ON_SALE):
            transition_event(ev, to, None)

    # orders ------------------------------------------------------------------------------------------------
    def _orders(self, total, rng, now, ctx):
        org, main, fan, events = ctx["org"], ctx["main"], ctx["fan"], ctx["events"]
        prices = {}  # (event id, section id) -> [(from, until, price)]
        for ev in events:
            for t in PriceTier.objects.filter(event=ev):
                prices.setdefault((ev.id, t.section_id), []).append((t.valid_from, t.valid_until, t.price_cents))

        def price_at(ev, section, at):
            return next(p for f, u, p in prices[(ev.id, section.id)] if f <= at and (u is None or at < u))

        pools = {}  # event id -> free EventSeat ids of the main hall (shuffled), GA seats left
        for ev in events:
            ids = list(EventSeat.objects.filter(event=ev, section=main).values_list("id", flat=True))
            rng.shuffle(ids)
            pools[ev.id] = {"seats": ids, "ga": GA_CAPACITY}
        shift_user = ctx["box_office"]
        shift = CashierShift.objects.create(organization=org, cashier=shift_user, opened_at=now - timedelta(days=45),
                                            closed_at=now - timedelta(days=44))
        statuses = [s for s, w in MIX for _ in range(w)]
        used_numbers = set(Order.objects.values_list("number", flat=True))
        alphabet = string.ascii_uppercase + string.digits
        weights = [0.45, 0.35, 0.20]
        counts: dict[str, int] = {}
        n = 0
        while n < total:
            size = min(BATCH, total - n)
            specs = []
            for _ in range(size):
                specs.append(self._plan(rng, events, weights, statuses, pools, now, price_at, main, fan))
            self._write_batch(org, specs, used_numbers, alphabet, shift, shift_user, ctx, counts, now)
            n += size
            self.stdout.write(f"  {n}/{total}")
        return counts

    def _plan(self, rng, events, weights, statuses, pools, now, price_at, main, fan):
        ev = rng.choices(events, weights)[0]
        status = rng.choice(statuses)
        days_ago = rng.randrange(0, 60)
        created = now - timedelta(days=days_ago, minutes=rng.randrange(0, 1440))
        pool = pools[ev.id]
        qty = rng.choices([1, 2, 3, 4], [70, 25, 3, 2])[0]
        if status == "partially_refunded":
            qty = max(qty, 2)
        tickets = []  # (section, event_seat_id|None)
        if status in ("paid", "partially_refunded", "refunded", "box_office"):
            for _ in range(qty):
                if rng.random() < 0.75 and pool["seats"]:
                    tickets.append((main, pool["seats"].pop()))
                elif pool["ga"] > 0:
                    pool["ga"] -= 1
                    tickets.append((fan, None))
                elif pool["seats"]:
                    tickets.append((main, pool["seats"].pop()))
            if not tickets:
                status = "cancelled"  # sold out: nothing to sell, behaves like an abandoned order
        if status in ("pending_payment", "expired", "cancelled"):
            tickets = [(fan, None)] * qty
        return {"event": ev, "status": status, "created": created, "tickets": tickets,
                "prices": [price_at(ev, s, created) for s, _ in tickets]}

    def _write_batch(self, org, specs, used_numbers, alphabet, shift, cashier, ctx, counts, now):
        sold_seat_updates, ga_sold = [], {}
        with transaction.atomic(), _explicit_created_at(Order):
            orders = []
            for sp in specs:
                while True:
                    number = "TH-" + "".join(secrets.choice(alphabet) for _ in range(8))
                    if number not in used_numbers:
                        used_numbers.add(number)
                        break
                priced = price_order(sp["prices"], None)
                sp["priced"] = priced
                st = sp["status"]
                box = st == "box_office"
                offline_status = Order.Status.PAID if box else st
                orders.append(Order(
                    organization=org, event=sp["event"], number=number, buyer_email=f"buyer{secrets.randbelow(10**6)}@mail.test",
                    status=offline_status, channel=Order.Channel.BOX_OFFICE if box else Order.Channel.ONLINE,
                    payment_method=(rng_method(number) if box else Order.PaymentMethod.CARD),
                    cashier=cashier if box else None, shift=shift if box else None,
                    # a seeded pending order is old: already past its deadline, so the expiry sweep agrees with it
                    expires_at=min(sp["created"] + timedelta(minutes=10), now - timedelta(minutes=1))
                    if st == "pending_payment" else None,
                    paid_at=sp["created"] if st in ("paid", "partially_refunded", "refunded", "box_office") else None,
                    cancel_reason="abandoned" if st == "cancelled" else "",
                    created_at=sp["created"], gross_cents=priced.gross_cents, discount_cents=priced.discount_cents,
                    net_cents=priced.net_cents, fee_cents=priced.fee_cents, vat_ticket_cents=priced.vat_ticket_cents,
                    vat_fee_cents=priced.vat_fee_cents, total_cents=priced.total_cents))
                counts[st] = counts.get(st, 0) + 1
            Order.objects.bulk_create(orders, batch_size=BATCH)
            items, item_specs = [], []
            for order, sp in zip(orders, specs):
                st = sp["status"]
                sold = st in ("paid", "box_office")
                for k, ((section, es_id), line) in enumerate(zip(sp["tickets"], sp["priced"].lines)):
                    if st in ("paid", "box_office"):
                        item_status = OrderItem.Status.SOLD
                    elif st == "partially_refunded":
                        item_status = OrderItem.Status.REFUNDED if k == 0 else OrderItem.Status.SOLD
                    elif st == "refunded":
                        item_status = OrderItem.Status.REFUNDED
                    elif st == "pending_payment":
                        item_status = OrderItem.Status.PENDING
                    else:
                        item_status = OrderItem.Status.VOID
                    items.append(OrderItem(
                        organization=org, order=order, section=section, event_seat_id=es_id, status=item_status,
                        unit_price_cents=line.unit_price_cents, discount_cents=line.discount_cents,
                        net_cents=line.net_cents, fee_cents=line.fee_cents, vat_ticket_cents=line.vat_ticket_cents,
                        vat_fee_cents=line.vat_fee_cents, total_cents=line.total_cents))
                    item_specs.append((order, sp, item_status, es_id, section, line))
            OrderItem.objects.bulk_create(items, batch_size=BATCH)
            payments, refunds, refund_links = [], [], []
            for item, (order, sp, item_status, es_id, section, line) in zip(items, item_specs):
                if item_status == OrderItem.Status.SOLD:
                    if es_id:
                        sold_seat_updates.append((es_id, item.id))
                    if section.kind == Section.Kind.GENERAL or es_id:
                        key = (sp["event"].id, section.id)
                        ga_sold[key] = ga_sold.get(key, 0) + 1
            by_order = {}
            for item, (order, sp, item_status, es_id, section, line) in zip(items, item_specs):
                by_order.setdefault(order.id, (order, sp, []))[2].append((item, line))
            for order, sp, lines in by_order.values():
                if order.channel == Order.Channel.ONLINE and sp["status"] in ("paid", "partially_refunded", "refunded"):
                    payments.append(Payment(
                        organization=org, order=order, psp_session_id=f"cs_seed_{order.number}",
                        psp_payment_id=f"pay_seed_{order.number}", payment_url=f"http://localhost:18001/pay/cs_seed_{order.number}",
                        amount_cents=order.total_cents, currency="EUR", status=Payment.Status.SUCCEEDED,
                        last_event_at=order.created_at, created_at=order.created_at))
            Payment.objects.bulk_create(payments, batch_size=BATCH)
            pay_by_order = {p.order_id: p for p in Payment.objects.filter(order_id__in=[p.order_id for p in payments])}
            for order, sp, lines in by_order.values():
                if sp["status"] not in ("partially_refunded", "refunded"):
                    continue
                refunded = [(i, l) for i, l in lines if i.status == OrderItem.Status.REFUNDED]
                amount = sum(l.net_cents + l.vat_ticket_cents for _, l in refunded)
                if amount <= 0:
                    continue
                refunds.append((Refund(
                    organization=order.organization, order=order, payment=pay_by_order.get(order.id),
                    amount_cents=amount, net_cents=sum(l.net_cents for _, l in refunded),
                    vat_ticket_cents=sum(l.vat_ticket_cents for _, l in refunded), reason=Refund.Reason.CUSTOMER,
                    status=Refund.Status.SUCCEEDED, idempotency_key=f"seed:{order.number}",
                    psp_refund_id=f"re_seed_{order.number}"), [i for i, _ in refunded]))
            Refund.objects.bulk_create([r for r, _ in refunds], batch_size=BATCH)
            RefundItem.objects.bulk_create([RefundItem(organization=org, refund=r, order_item=i)
                                            for r, its in refunds for i in its], batch_size=BATCH)
            self._mark_sold(sold_seat_updates, ga_sold)

    @staticmethod
    def _mark_sold(seat_updates, ga_sold):
        if seat_updates:
            EventSeat.objects.bulk_update(
                [EventSeat(id=es, status=EventSeat.Status.SOLD, order_item_id=oi) for es, oi in seat_updates],
                ["status", "order_item"], batch_size=1000)
        for (event_id, section_id), n in ga_sold.items():
            EventSection.objects.filter(event_id=event_id, section_id=section_id).update(sold_count=F("sold_count") + n)


def rng_method(number: str) -> str:
    return Order.PaymentMethod.CASH if number[-1] in "ABCDEFGHIJKLM0123456" else Order.PaymentMethod.CARD_TERMINAL
