from decimal import Decimal
from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.contrib.auth.models import User
from django.utils.text import slugify
import secrets


def gst_for(amount):
    return (amount * Decimal(str(settings.GST_RATE))).quantize(Decimal("0.01"))

class Restaurant(models.Model):
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="restaurants")
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=100, unique=True, blank=True)
    address = models.CharField(max_length=200, blank=True)
    city = models.CharField(max_length=100, default="Bhimavaram")
    phone = models.CharField(max_length=20, blank=True)
    upi_id = models.CharField(max_length=100, blank=True, help_text="Restaurant's own UPI ID for UPI payments. We never hold customer money.")
    plan = models.CharField(max_length=20, default="Growth", choices=[("Starter","Starter"),("Growth","Growth"),("Scale","Scale")])
    created_at = models.DateTimeField(auto_now_add=True)
    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name) or "restaurant"
            slug, i = base, 2
            while Restaurant.objects.filter(slug=slug).exists():
                slug, i = f"{base}-{i}", i + 1
            self.slug = slug
        super().save(*args, **kwargs)
    def __str__(self): return self.name

class Table(models.Model):
    restaurant = models.ForeignKey(Restaurant, on_delete=models.CASCADE, related_name="tables")
    number = models.CharField(max_length=20)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["restaurant", "number"], name="unique_table_number_per_restaurant")]
    code = models.CharField(max_length=20, unique=True, blank=True)
    is_active = models.BooleanField(default=True)
    def save(self, *args, **kwargs):
        if not self.code: self.code = secrets.token_hex(4)
        super().save(*args, **kwargs)
    def __str__(self): return f"{self.restaurant.name} - Table {self.number}"

class Category(models.Model):
    restaurant = models.ForeignKey(Restaurant, on_delete=models.CASCADE, related_name="categories")
    name = models.CharField(max_length=100)
    sort_order = models.IntegerField(default=0)
    class Meta: ordering = ["sort_order", "name"]
    def __str__(self): return self.name

class MenuItem(models.Model):
    restaurant = models.ForeignKey(Restaurant, on_delete=models.CASCADE, related_name="items")
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="items")
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=300, blank=True)
    price = models.DecimalField(max_digits=8, decimal_places=2, validators=[MinValueValidator(Decimal("0"))])
    image = models.ImageField(upload_to="menu_items/", blank=True, null=True, help_text="Photo shown to customers on the menu. Optional.")
    is_veg = models.BooleanField(default=True)
    # Portions left. Customers can order an item only while stock > 0;
    # is_available is kept in sync with it on every save.
    stock = models.PositiveIntegerField(default=20, help_text="How many portions are left. 0 hides the item from customers.")
    is_available = models.BooleanField(default=True)
    def save(self, *args, **kwargs):
        self.is_available = self.stock > 0
        if kwargs.get("update_fields") is not None and "stock" in kwargs["update_fields"]:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"is_available"}
        super().save(*args, **kwargs)
    def __str__(self): return self.name

class Order(models.Model):
    STATUS = [("placed","Placed"),("accepted","Accepted"),("preparing","Preparing"),("ready","Ready"),("served","Served"),("billed","Billed"),("cancelled","Cancelled")]
    restaurant = models.ForeignKey(Restaurant, on_delete=models.CASCADE, related_name="orders")
    table = models.ForeignKey(Table, on_delete=models.SET_NULL, null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS, default="placed")
    note = models.CharField(max_length=300, blank=True)
    # Chosen by the customer at checkout (how they will pay at the table);
    # confirmed/changed by the owner when marking the bill paid.
    payment_mode = models.CharField(max_length=20, blank=True, choices=[("upi","UPI"),("card","Card"),("cash","Cash")])
    # e.g. "UPI · Google Pay", "Card · Debit card · RuPay". Never card numbers.
    payment_detail = models.CharField(max_length=80, blank=True)
    is_paid = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    # Kitchen flow is forward-only; "billed" is reached only by marking the
    # order paid, and billed/cancelled orders are final.
    FLOW = ["placed", "accepted", "preparing", "ready", "served"]
    FINAL = ("billed", "cancelled")
    PAYMENT_MODES = ("upi", "card", "cash")
    # Paid at checkout, so the order is marked paid as soon as it's placed.
    PREPAID_MODES = ("upi", "card")
    # UPI: (key, label, deep-link base). Links open the app with the
    # restaurant's UPI ID and amount pre-filled; money goes straight to the
    # restaurant. "upi://pay" lets the phone pick any installed UPI app.
    UPI_APPS = [("gpay", "Google Pay", "tez://upi/pay"), ("phonepe", "PhonePe", "phonepe://pay"),
                ("paytm", "Paytm", "paytmmp://pay"), ("other", "Other UPI app", "upi://pay")]
    UPI_OPTIONS = {k: label for k, label, _ in UPI_APPS} | {"qr": "QR code"}
    CARD_TYPES = {"credit": "Credit card", "debit": "Debit card"}
    CARD_NETWORKS = {"visa": "Visa", "mastercard": "Mastercard", "rupay": "RuPay", "amex": "American Express"}
    def can_move_to(self, new):
        if self.status in self.FINAL or new == self.status: return False
        # Prepaid (UPI/card) orders can still be cancelled before they're
        # billed, e.g. if the kitchen runs out; the owner refunds the customer.
        if new == "cancelled": return True
        if new in self.FLOW: return self.FLOW.index(new) > self.FLOW.index(self.status)
        return False
    def set_status(self, new):
        """Change status; cancelling puts the ordered portions back in stock."""
        from django.db import transaction
        with transaction.atomic():
            if new == "cancelled" and self.status != "cancelled":
                for oi in self.items.select_related("menu_item"):
                    if oi.menu_item_id:
                        item = MenuItem.objects.select_for_update().get(id=oi.menu_item_id)
                        item.stock += oi.quantity
                        item.save(update_fields=["stock"])
            # A prepaid order is complete once served: close the bill.
            if new == "served" and self.is_paid:
                new = "billed"
            self.status = new
            self.save(update_fields=["status"])
    @property
    def can_pay(self): return not self.is_paid and self.status != "cancelled"
    @property
    def subtotal(self):
        # items.all() uses the prefetch cache when views prefetch "items".
        return sum((i.line_total for i in self.items.all()), Decimal("0"))
    @property
    def gst(self): return gst_for(self.subtotal)
    @property
    def total(self):
        sub = self.subtotal
        return sub + gst_for(sub)
    def __str__(self): return f"Order #{self.id} - {self.restaurant.name}"

class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    # SET_NULL + a name snapshot: deleting a menu item must never rewrite
    # past bills or sales.
    menu_item = models.ForeignKey(MenuItem, on_delete=models.SET_NULL, null=True, blank=True)
    name = models.CharField(max_length=100, blank=True)
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=8, decimal_places=2)
    @property
    def line_total(self): return self.unit_price * self.quantity
    def save(self, *args, **kwargs):
        if not self.name and self.menu_item_id: self.name = self.menu_item.name
        super().save(*args, **kwargs)
    def __str__(self): return f"{self.quantity} x {self.name}"


# ------------------------------------------------------------ subscription
# TableTap's own subscription for restaurant owners (what the owner pays
# TableTap). Prices match the Pricing page. No payment gateway is wired in:
# invoices are recorded by staff in the admin.
PLAN_DETAILS = {
    "Starter": {"monthly": 499, "summary": "For small cafes getting started",
                "features": ["Up to 8 tables", "QR menu and ordering", "Basic billing"]},
    "Growth": {"monthly": 999, "summary": "Most popular",
               "features": ["Unlimited tables", "Kitchen display", "UPI billing + daily report"]},
    "Scale": {"monthly": 1999, "summary": "For busy or multi-outlet restaurants",
              "features": ["Everything in Growth", "Multi-outlet ready", "Priority support"]},
}
TRIAL_DAYS = 14
SUBSCRIPTION_GST = Decimal("0.18")


class Subscription(models.Model):
    CYCLES = [("monthly", "Monthly"), ("annual", "Annual (pay 10 months, get 12)")]
    STATUSES = [("trial", "Free trial"), ("active", "Active"), ("past_due", "Payment due"), ("cancelled", "Cancelled")]
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="subscription")
    plan = models.CharField(max_length=20, default="Growth", choices=[(p, p) for p in PLAN_DETAILS])
    billing_cycle = models.CharField(max_length=10, default="monthly", choices=CYCLES)
    status = models.CharField(max_length=10, default="trial", choices=STATUSES)
    started_at = models.DateTimeField()
    trial_ends_at = models.DateTimeField()
    current_period_end = models.DateTimeField(null=True, blank=True,
                                              help_text="End of the paid period (set when an invoice is paid).")

    @classmethod
    def for_user(cls, user):
        from datetime import timedelta
        sub, _ = cls.objects.get_or_create(user=user, defaults={
            "started_at": user.date_joined, "trial_ends_at": user.date_joined + timedelta(days=TRIAL_DAYS)})
        return sub

    @property
    def details(self): return PLAN_DETAILS[self.plan]
    @property
    def price(self):
        monthly = Decimal(self.details["monthly"])
        return monthly * 10 if self.billing_cycle == "annual" else monthly
    @property
    def price_gst(self): return (self.price * SUBSCRIPTION_GST).quantize(Decimal("0.01"))
    @property
    def price_total(self): return self.price + self.price_gst
    @property
    def next_billing_date(self):
        if self.status == "cancelled": return None
        return self.trial_ends_at if self.status == "trial" else self.current_period_end
    @property
    def valid_until(self):
        return self.trial_ends_at if self.status == "trial" else self.current_period_end
    @property
    def effective_status(self):
        """Status with expiry applied: a trial/period that ended unpaid is 'payment due'."""
        from django.utils import timezone
        end = self.valid_until
        if self.status in ("trial", "active") and end and end < timezone.now():
            return "past_due"
        return self.status
    @property
    def days_left(self):
        from django.utils import timezone
        end = self.valid_until
        return max((end - timezone.now()).days, 0) if end else None
    def __str__(self): return f"{self.user} · {self.plan} ({self.get_status_display()})"


class SubscriptionInvoice(models.Model):
    subscription = models.ForeignKey(Subscription, on_delete=models.CASCADE, related_name="invoices")
    number = models.CharField(max_length=30, unique=True)
    period_start = models.DateField()
    period_end = models.DateField()
    amount = models.DecimalField(max_digits=10, decimal_places=2, help_text="Before GST")
    gst = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=10, default="due", choices=[("paid", "Paid"), ("due", "Due"), ("void", "Void")])
    paid_at = models.DateTimeField(null=True, blank=True)
    method = models.CharField(max_length=40, blank=True)
    class Meta: ordering = ["-period_start"]
    @property
    def total(self): return self.amount + self.gst
    def __str__(self): return self.number


class SupportMessage(models.Model):
    """One message in an owner's support conversation. Owners write from the
    Help page; the support team replies from the admin (from_support=True)."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="support_messages")
    body = models.TextField(max_length=2000)
    from_support = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta: ordering = ["created_at"]
    def __str__(self): return f"{'Support' if self.from_support else self.user} · {self.created_at:%d %b %H:%M}"
