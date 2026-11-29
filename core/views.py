import io
import logging
from decimal import Decimal
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login as auth_login
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone

from .forms import OwnerSignupForm, RestaurantForm, CategoryForm, MenuItemForm, TableForm
from .models import Restaurant, Table, MenuItem, Order, OrderItem, gst_for

log = logging.getLogger(__name__)

MAX_QTY_PER_ITEM = 20
MAX_CART_LINES = 50
ORDER_COOLDOWN_SECONDS = 20        # per customer session
ORDERS_PER_IP_PER_10_MIN = 15      # per client IP (best effort, per instance cache)


def _int(value):
    """Parse a positive int id from user input; None for anything else."""
    try:
        n = int(str(value))
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def home(request):
    demo = Restaurant.objects.order_by("id").first()
    preview_items = demo.items.filter(is_available=True)[:3] if demo else []
    return render(request, "core/home.html", {"demo": demo, "preview_items": preview_items})


def signup(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    if request.method == "POST":
        form = OwnerSignupForm(request.POST)
        if form.is_valid():
            user = form.save()
            auth_login(request, user)
            messages.success(request, "Welcome to TableTap. Create your first restaurant to get its QR menu.")
            return redirect("dashboard")
    else:
        form = OwnerSignupForm()
    return render(request, "core/signup.html", {"form": form})


# ---------------------------------------------------------------- customer

def _cart(request, restaurant):
    """Session cart {item_id_str: qty}, cleaned of anything malformed.

    Cleaning on every read means a tampered or stale session can never
    crash the menu/cart pages (previously a non-numeric id caused a 500 on
    every later visit)."""
    raw = request.session.get(f"cart_{restaurant.id}", {})
    clean = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            item_id, qty = _int(k), _int(v)
            if item_id and qty:
                clean[str(item_id)] = min(qty, MAX_QTY_PER_ITEM)
    return clean


def _save_cart(request, restaurant, cart):
    request.session[f"cart_{restaurant.id}"] = cart
    request.session.modified = True


def _cart_lines(restaurant, cart):
    """[(item, qty, line_total)] for available items of this restaurant, and subtotal."""
    ids = [int(k) for k in cart]
    items = MenuItem.objects.filter(id__in=ids, restaurant=restaurant, is_available=True) if ids else []
    lines, subtotal = [], Decimal("0")
    for item in items:
        qty = cart[str(item.id)]
        lines.append((item, qty, item.price * qty))
        subtotal += item.price * qty
    return lines, subtotal


def _apply_cart_action(request, restaurant, cart):
    """Handle an add/remove POST. Returns the item id string acted on, or None."""
    item_id = _int(request.POST.get("item_id"))
    action = request.POST.get("action")
    if not item_id or action not in ("add", "remove"):
        return None
    key = str(item_id)
    if action == "add":
        if not MenuItem.objects.filter(id=item_id, restaurant=restaurant, is_available=True).exists():
            messages.error(request, "Sorry, that item is not available right now.")
            return None
        if key not in cart and len(cart) >= MAX_CART_LINES:
            return None
        cart[key] = min(cart.get(key, 0) + 1, MAX_QTY_PER_ITEM)
    else:
        cart[key] = cart.get(key, 0) - 1
        if cart[key] <= 0:
            cart.pop(key, None)
    _save_cart(request, restaurant, cart)
    return key


def _table(restaurant, code):
    if not code:
        return None
    return Table.objects.filter(restaurant=restaurant, code=code, is_active=True).first()


def _qs(**params):
    """URL-encoded query string ('' if empty) — never splice raw user text into URLs."""
    params = {k: v for k, v in params.items() if v}
    return ("?" + urlencode(params)) if params else ""


def public_menu(request, slug):
    r = get_object_or_404(Restaurant, slug=slug)
    code = request.GET.get("table") or ""
    table = _table(r, code)
    if not table:
        code = ""
    # Search / Veg filter come from GET and are preserved across Add/Remove
    # POSTs, so adding an item never resets the customer's view.
    q = (request.GET.get("q") or "").strip()[:100]
    veg_only = request.GET.get("veg") == "1"
    if request.method == "POST":
        cart = _cart(request, r)
        action = request.POST.get("action")
        key = _apply_cart_action(request, r, cart)
        qs = _qs(table=code, q=q, veg="1" if veg_only else "", added=key if key and action == "add" else "")
        return redirect(f"/r/{r.slug}/{qs}" + (f"#item-{key}" if key else ""))
    cart = _cart(request, r)
    lines, subtotal = _cart_lines(r, cart)
    cart_qty = {item.id: qty for item, qty, _ in lines}
    categories_data = []
    for c in r.categories.prefetch_related("items").all():
        items = []
        for item in c.items.all():
            if not item.is_available: continue
            if veg_only and not item.is_veg: continue
            if q and q.lower() not in item.name.lower() and q.lower() not in (item.description or "").lower(): continue
            item.cart_qty = cart_qty.get(item.id, 0)
            items.append(item)
        if items: categories_data.append((c, items))
    added_name = None
    added_id = _int(request.GET.get("added"))
    if added_id:
        added_item = MenuItem.objects.filter(id=added_id, restaurant=r).first()
        if added_item: added_name = added_item.name
    return render(request, "core/public_menu.html", {
        "r": r, "table": table, "categories": categories_data,
        "cart_count": sum(cart_qty.values()), "cart_total": subtotal + gst_for(subtotal),
        "q": q, "veg_only": veg_only, "added_name": added_name, "table_code": code,
        "menu_qs": _qs(table=code, q=q, veg="1" if veg_only else ""),
        "table_qs": _qs(table=code),
    })


def _client_ip(request):
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return fwd.split(",")[0].strip() if fwd else request.META.get("REMOTE_ADDR", "")


def _order_rate_limited(request):
    now = timezone.now().timestamp()
    last = request.session.get("last_order_at", 0)
    if isinstance(last, (int, float)) and now - last < ORDER_COOLDOWN_SECONDS:
        return True
    key = f"orders_ip_{_client_ip(request)}"
    count = cache.get(key, 0)
    if count >= ORDERS_PER_IP_PER_10_MIN:
        return True
    cache.set(key, count + 1, 600)
    return False


def cart_view(request, slug):
    r = get_object_or_404(Restaurant, slug=slug)
    code = request.GET.get("table") or ""
    table = _table(r, code)
    if not table:
        code = ""
    back = f"/r/{r.slug}/cart/{_qs(table=code)}"
    cart = _cart(request, r)
    if request.method == "POST":
        if "remove_item" in request.POST:
            item_id = _int(request.POST.get("remove_item"))
            if item_id:
                cart.pop(str(item_id), None)
                _save_cart(request, r, cart)
            return redirect(back)
        if request.POST.get("action") in ("add", "remove"):
            _apply_cart_action(request, r, cart)
            return redirect(back)
        # Place order. Re-read lines now so unavailable items are dropped.
        lines, _ = _cart_lines(r, cart)
        if len(lines) < len(cart):
            # Something went unavailable since it was added: show the customer
            # the updated cart instead of silently ordering less.
            _save_cart(request, r, {str(i.id): q for i, q, _ in lines})
            messages.error(request, "Some items are no longer available and were removed. Please review your order.")
            return redirect(back)
        if not lines:
            return redirect(back)
        if _order_rate_limited(request):
            messages.error(request, "Please wait a few seconds before placing another order.")
            return redirect(back)
        with transaction.atomic():
            order = Order.objects.create(restaurant=r, table=table, note=request.POST.get("note", "")[:300])
            OrderItem.objects.bulk_create([
                OrderItem(order=order, menu_item=item, name=item.name, quantity=qty, unit_price=item.price)
                for item, qty, _ in lines
            ])
        _save_cart(request, r, {})
        request.session["last_order_at"] = timezone.now().timestamp()
        mine = [i for i in request.session.get("my_orders", []) if isinstance(i, int)][-49:]
        request.session["my_orders"] = mine + [order.id]
        return redirect(f"/r/{r.slug}/track/{order.id}/")
    lines, subtotal = _cart_lines(r, cart)
    gst = gst_for(subtotal)
    return render(request, "core/cart.html", {"r": r, "table": table, "table_qs": _qs(table=code), "items": lines,
                                              "subtotal": subtotal, "gst": gst, "total": subtotal + gst})


def track_order(request, slug, order_id):
    r = get_object_or_404(Restaurant, slug=slug)
    # Order ids are sequential, so only the customer who placed the order
    # (same browser session) or the restaurant's owner may view it.
    is_owner = request.user.is_authenticated and r.owner_id == request.user.id
    if not is_owner and order_id not in request.session.get("my_orders", []):
        raise Http404("Order not found")
    order = get_object_or_404(Order.objects.select_related("table").prefetch_related("items"), id=order_id, restaurant=r)
    return render(request, "core/track.html", {"r": r, "order": order})


# ------------------------------------------------------------------- owner

@login_required
def dashboard(request):
    return render(request, "core/dashboard.html", {"restaurants": request.user.restaurants.all()})


@login_required
def restaurant_new(request):
    if request.method == "POST":
        form = RestaurantForm(request.POST)
        if form.is_valid():
            obj = form.save(commit=False); obj.owner = request.user; obj.save()
            messages.success(request, "Restaurant created. Now add categories, items and tables.")
            return redirect("menu_manage", slug=obj.slug)
    else: form = RestaurantForm()
    return render(request, "core/form.html", {"form": form, "title": "New restaurant"})


def _owned(request, slug):
    return get_object_or_404(Restaurant, slug=slug, owner=request.user)


def _orders(qs):
    return qs.select_related("table").prefetch_related("items")


@login_required
def restaurant_dashboard(request, slug):
    r = _owned(request, slug)
    today = timezone.localdate()  # restaurant's local date, not UTC
    orders = list(_orders(r.orders.filter(created_at__date=today)).order_by("-created_at"))
    sales = sum((o.total for o in orders if o.is_paid), Decimal("0"))
    return render(request, "core/restaurant_dashboard.html", {"r": r, "orders": orders, "sales": sales, "count": len(orders)})


@login_required
def menu_manage(request, slug):
    r = _owned(request, slug)
    cat_form, item_form = CategoryForm(), MenuItemForm(restaurant=r)
    if request.method == "POST":
        # Branch on the hidden submit markers, not on "category" (MenuItemForm
        # has a field with that name).
        if "add_category" in request.POST:
            cat_form = CategoryForm(request.POST)
            if cat_form.is_valid():
                obj = cat_form.save(commit=False); obj.restaurant = r; obj.save(); return redirect("menu_manage", slug=slug)
            messages.error(request, "Category could not be added. Check the name and sort order.")
        elif "toggle" in request.POST:
            item = get_object_or_404(MenuItem, id=_int(request.POST.get("toggle")) or 0, restaurant=r)
            item.is_available = not item.is_available; item.save(); return redirect("menu_manage", slug=slug)
        elif "add_item" in request.POST:
            item_form = MenuItemForm(request.POST, request.FILES, restaurant=r)
            if item_form.is_valid():
                obj = item_form.save(commit=False); obj.restaurant = r
                if obj.image and not settings.MEDIA_STORAGE_READY:
                    messages.error(request, "Photo uploads are not set up on this server yet (no file storage configured). "
                                            "The item was not added — remove the photo and try again.")
                else:
                    try:
                        obj.save()
                        return redirect("menu_manage", slug=slug)
                    except OSError:
                        log.exception("Saving menu photo failed")
                        messages.error(request, "The photo could not be saved. Try again, or add the item without a photo.")
            else:
                messages.error(request, "Item could not be added. Check the category, name and price.")
    categories = r.categories.prefetch_related("items")
    return render(request, "core/menu_manage.html", {"r": r, "categories": categories, "cat_form": cat_form, "item_form": item_form})


@login_required
def tables_manage(request, slug):
    r = _owned(request, slug)
    form = TableForm(restaurant=r)
    if request.method == "POST":
        form = TableForm(request.POST, restaurant=r)
        if form.is_valid():
            obj = form.save(commit=False); obj.restaurant = r; obj.save(); return redirect("tables_manage", slug=slug)
    return render(request, "core/tables.html", {"r": r, "form": form})


@login_required
def kds(request, slug):
    r = _owned(request, slug)
    if request.method == "POST":
        order = get_object_or_404(Order, id=_int(request.POST.get("order_id")) or 0, restaurant=r)
        new = request.POST.get("status")
        if order.can_move_to(new):
            order.status = new; order.save(update_fields=["status"])
        else:
            messages.error(request, f"Order #{order.id} cannot go from {order.get_status_display()} to {new}.")
        return redirect("kds", slug=slug)
    active = _orders(r.orders.exclude(status__in=["served", "billed", "cancelled"])).order_by("created_at")
    done = _orders(r.orders.filter(status__in=["served", "billed"])).order_by("-created_at")[:10]
    return render(request, "core/kds.html", {"r": r, "active": active, "done": done})


@login_required
def order_detail(request, slug, order_id):
    r = _owned(request, slug)
    order = get_object_or_404(_orders(Order.objects), id=order_id, restaurant=r)
    if request.method == "POST":
        if "pay" in request.POST:
            mode = request.POST.get("payment_mode")
            if not order.can_pay:
                messages.error(request, "This order is already paid or was cancelled.")
            elif mode not in Order.PAYMENT_MODES:
                messages.error(request, "Choose Cash or UPI.")
            else:
                order.payment_mode = mode; order.is_paid = True; order.status = "billed"; order.save()
                messages.success(request, f"Order #{order.id} paid by {order.get_payment_mode_display()}.")
        elif "status" in request.POST:
            new = request.POST.get("status")
            if order.can_move_to(new):
                order.status = new; order.save(update_fields=["status"])
            else:
                messages.error(request, f"Order #{order.id} cannot go from {order.get_status_display()} to {new}.")
        return redirect("order_detail", slug=slug, order_id=order.id)
    return render(request, "core/order_detail.html", {"r": r, "order": order})


@login_required
def table_qr(request, slug, table_id):
    r = _owned(request, slug)
    table = get_object_or_404(Table, id=table_id, restaurant=r)
    url = request.build_absolute_uri(f"/r/{r.slug}/?table={table.code}")
    try:
        import qrcode
        img = qrcode.make(url)
        buf = io.BytesIO(); img.save(buf, format="PNG")
        return HttpResponse(buf.getvalue(), content_type="image/png")
    except Exception:
        log.exception("QR generation failed")
        return HttpResponse(f"QR URL: {url}", content_type="text/plain")
