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
    is_available = models.BooleanField(default=True)
    def __str__(self): return self.name

class Order(models.Model):
    STATUS = [("placed","Placed"),("accepted","Accepted"),("preparing","Preparing"),("ready","Ready"),("served","Served"),("billed","Billed"),("cancelled","Cancelled")]
    restaurant = models.ForeignKey(Restaurant, on_delete=models.CASCADE, related_name="orders")
    table = models.ForeignKey(Table, on_delete=models.SET_NULL, null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS, default="placed")
    note = models.CharField(max_length=300, blank=True)
    payment_mode = models.CharField(max_length=20, blank=True, choices=[("cash","Cash"),("upi","UPI")])
    is_paid = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    # Kitchen flow is forward-only; "billed" is reached only by marking the
    # order paid, and billed/cancelled orders are final.
    FLOW = ["placed", "accepted", "preparing", "ready", "served"]
    FINAL = ("billed", "cancelled")
    PAYMENT_MODES = ("cash", "upi")
    def can_move_to(self, new):
        if self.status in self.FINAL or new == self.status: return False
        if new == "cancelled": return not self.is_paid
        if new in self.FLOW: return self.FLOW.index(new) > self.FLOW.index(self.status)
        return False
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
