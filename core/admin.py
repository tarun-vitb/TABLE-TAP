from django.contrib import admin
from .models import (Restaurant, Table, Category, MenuItem, Order, OrderItem,
                     Subscription, SubscriptionInvoice, SupportMessage)

admin.site.register([Restaurant, Table, Category, MenuItem, Order, OrderItem])


class InvoiceInline(admin.TabularInline):
    model = SubscriptionInvoice
    extra = 0


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ("user", "plan", "billing_cycle", "status", "trial_ends_at", "current_period_end")
    list_filter = ("plan", "status", "billing_cycle")
    search_fields = ("user__username", "user__email")
    inlines = [InvoiceInline]


@admin.register(SupportMessage)
class SupportMessageAdmin(admin.ModelAdmin):
    """Support team inbox: filter by user, reply by adding a message with
    'From support' ticked for that user."""
    list_display = ("user", "from_support", "created_at", "short")
    list_filter = ("from_support",)
    search_fields = ("user__username", "body")
    def short(self, obj): return obj.body[:80]
