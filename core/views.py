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
from django.db.models import F
from django.http import Http404, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone

from .forms import OwnerSignupForm, RestaurantForm, CategoryForm, MenuItemForm, TableForm
from .models import (Restaurant, Table, MenuItem, Order, OrderItem, gst_for, PLAN_DETAILS, TRIAL_DAYS,
                     Subscription, SupportMessage)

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
    # Logged-in owners land on their owner home; visitors see the landing page.
    if request.user.is_authenticated:
        return dashboard(request)
    demo = Restaurant.objects.order_by("id").first()
    preview_items = demo.items.filter(is_available=True)[:3] if demo else []
    return render(request, "core/home.html", {"demo": demo, "preview_items": preview_items})


def signup(request):
    if request.user.is_authenticated:
        return redirect("home")
    if request.method == "POST":
        form = OwnerSignupForm(request.POST)
        if form.is_valid():
            user = form.save()
            auth_login(request, user)
            Subscription.for_user(user)  # starts the free trial
            messages.success(request, f"Welcome to TableTap. Your {TRIAL_DAYS}-day free trial has started — create your first restaurant to get its QR menu.")
            return redirect("home")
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
        qty = min(cart[str(item.id)], item.stock)  # never more than portions left
        lines.append((item, qty, item.price * qty))
        subtotal += item.price * qty
    return lines, subtotal


def _prune_cart(request, restaurant, cart, lines):
    """Drop cart entries whose item is gone/unavailable, so the cart a customer
    sees is exactly what gets ordered. Returns True if anything was dropped."""
    cleaned = {str(i.id): q for i, q, _ in lines}
    if cleaned == cart:
        return False
    _save_cart(request, restaurant, cleaned)
    return True


def _apply_cart_action(request, restaurant, cart):
    """Handle an add/remove POST. Returns the item id string acted on, or None."""
    item_id = _int(request.POST.get("item_id"))
    action = request.POST.get("action")
    if not item_id or action not in ("add", "remove"):
        return None
    key = str(item_id)
    if action == "add":
        item = MenuItem.objects.filter(id=item_id, restaurant=restaurant, is_available=True).first()
        if not item:
            messages.error(request, "Sorry, that item is not available right now.")
            return None
        if key not in cart and len(cart) >= MAX_CART_LINES:
            return None
        if cart.get(key, 0) >= item.stock:
            messages.info(request, f"Only {item.stock} {item.name} left.")
            return key
        cart[key] = min(cart.get(key, 0) + 1, MAX_QTY_PER_ITEM, item.stock)
    else:
        cart[key] = cart.get(key, 0) - 1
        if cart[key] <= 0:
            cart.pop(key, None)
    _save_cart(request, restaurant, cart)
    return key


class _SoldOut(Exception):
    pass


def _upi_uri(r, amount, note, base="upi://pay"):
    """Standard UPI payment link (NPCI 'upi://pay' format) paying the
    restaurant's own UPI ID. Works as a phone deep link and as QR content."""
    return base + "?" + urlencode({"pa": r.upi_id, "pn": r.name[:50], "am": f"{amount:.2f}", "cu": "INR", "tn": note[:50]})


def _upi_apps(r, amount, note):
    return [(k, label, _upi_uri(r, amount, note, base)) for k, label, base in Order.UPI_APPS]


def _qr_svg(data):
    import qrcode
    import qrcode.image.svg
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    resp = HttpResponse(img.to_string(), content_type="image/svg+xml")
    resp["Cache-Control"] = "no-store"
    return resp


def _payment_choice(request, r):
    """Validate the checkout payment choice. Returns (mode, detail, error)."""
    mode = request.POST.get("payment_mode")
    if mode not in Order.PAYMENT_MODES:
        return None, "", "Choose how you'll pay — UPI, card or cash — before placing your order."
    if mode == "upi":
        if not r.upi_id:
            return None, "", "This restaurant doesn't accept UPI yet. Please choose card or cash."
        opt = request.POST.get("upi_option")
        if opt not in Order.UPI_OPTIONS:
            return None, "", "Choose a UPI app or the QR code to pay with UPI."
        return mode, f"UPI · {Order.UPI_OPTIONS[opt]}", None
    if mode == "card":
        ctype, network = request.POST.get("card_type"), request.POST.get("card_network")
        if ctype not in Order.CARD_TYPES or network not in Order.CARD_NETWORKS:
            return None, "", "Choose credit or debit card and the card network (Visa, Mastercard, RuPay…)."
        return mode, f"Card · {Order.CARD_TYPES[ctype]} · {Order.CARD_NETWORKS[network]}", None
    return mode, "Cash", None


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
    _prune_cart(request, r, cart, lines)
    cart_qty = {item.id: qty for item, qty, _ in lines}
    categories_data = _menu_sections(r, cart_qty, q, veg_only)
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
        "table_qs": _qs(table=code), "menu_base": f"/r/{r.slug}/",
    })


def _menu_sections(r, cart_qty, q, veg_only):
    """[(category, [items])] exactly as customers see them (available only)."""
    sections = []
    for c in r.categories.prefetch_related("items").all():
        items = []
        for item in c.items.all():
            if not item.is_available: continue
            if veg_only and not item.is_veg: continue
            if q and q.lower() not in item.name.lower() and q.lower() not in (item.description or "").lower(): continue
            item.cart_qty = cart_qty.get(item.id, 0)
            items.append(item)
        if items: sections.append((c, items))
    return sections


@login_required
def menu_preview(request, slug):
    """Owner's read-only view of the customer menu: same items, photos and
    filters, but no Add buttons, no cart and no way to place an order."""
    r = _owned(request, slug)
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    code = request.GET.get("table") or ""
    table = _table(r, code)
    if not table:
        code = ""
    q = (request.GET.get("q") or "").strip()[:100]
    veg_only = request.GET.get("veg") == "1"
    return render(request, "core/public_menu.html", {
        "r": r, "table": table, "categories": _menu_sections(r, {}, q, veg_only), "preview": True,
        "cart_count": 0, "q": q, "veg_only": veg_only, "table_code": code,
        "table_qs": _qs(table=code), "menu_base": f"/dashboard/{r.slug}/preview/",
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
        if _prune_cart(request, r, cart, lines):
            # Something sold out / ran low since it was added: show the
            # customer the updated cart instead of silently ordering less.
            messages.error(request, "Some items ran out or have fewer portions left. Your order was updated — please review it.")
            return redirect(back)
        if not lines:
            return redirect(back)
        payment, payment_detail, error = _payment_choice(request, r)
        if error:
            messages.error(request, error)
            return redirect(back)
        if _order_rate_limited(request):
            messages.error(request, "Please wait a few seconds before placing another order.")
            return redirect(back)
        try:
            with transaction.atomic():
                # Take the portions out of stock atomically; a conditional
                # UPDATE means two customers can't both get the last portion.
                for item, qty, _ in lines:
                    if not MenuItem.objects.filter(id=item.id, stock__gte=qty).update(stock=F("stock") - qty):
                        raise _SoldOut()
                MenuItem.objects.filter(id__in=[i.id for i, _, _ in lines], stock=0).update(is_available=False)
                order = Order.objects.create(restaurant=r, table=table, payment_mode=payment, payment_detail=payment_detail,
                                             is_paid=payment in Order.PREPAID_MODES,
                                             note=request.POST.get("note", "")[:300])
                OrderItem.objects.bulk_create([
                    OrderItem(order=order, menu_item=item, name=item.name, quantity=qty, unit_price=item.price)
                    for item, qty, _ in lines
                ])
        except _SoldOut:
            _prune_cart(request, r, cart, _cart_lines(r, cart)[0])
            messages.error(request, "Some items just ran out. Your order was updated — please review it.")
            return redirect(back)
        _save_cart(request, r, {})
        request.session["last_order_at"] = timezone.now().timestamp()
        mine = [i for i in request.session.get("my_orders", []) if isinstance(i, int)][-49:]
        request.session["my_orders"] = mine + [order.id]
        return redirect(f"/r/{r.slug}/track/{order.id}/")
    lines, subtotal = _cart_lines(r, cart)
    if _prune_cart(request, r, cart, lines):
        messages.info(request, "Some items in your order are no longer available and were removed.")
    gst = gst_for(subtotal)
    total = subtotal + gst
    return render(request, "core/cart.html", {
        "r": r, "table": table, "table_qs": _qs(table=code), "items": lines,
        "subtotal": subtotal, "gst": gst, "total": total,
        "upi_apps": _upi_apps(r, total, f"{r.name} order") if r.upi_id and lines else [],
        "card_types": Order.CARD_TYPES.items(), "card_networks": Order.CARD_NETWORKS.items(),
    })


def cart_upi_qr(request, slug):
    """QR for the current cart total. The amount comes from the server-side
    cart, never from the URL, so it can't be tampered with."""
    r = get_object_or_404(Restaurant, slug=slug)
    if not r.upi_id:
        raise Http404
    lines, subtotal = _cart_lines(r, _cart(request, r))
    if not lines:
        raise Http404
    return _qr_svg(_upi_uri(r, subtotal + gst_for(subtotal), f"{r.name} order"))


def _visible_order(request, slug, order_id):
    r = get_object_or_404(Restaurant, slug=slug)
    # Order ids are sequential, so only the customer who placed the order
    # (same browser session) or the restaurant's owner may view it.
    is_owner = request.user.is_authenticated and r.owner_id == request.user.id
    if not is_owner and order_id not in request.session.get("my_orders", []):
        raise Http404("Order not found")
    return r, get_object_or_404(Order.objects.select_related("table").prefetch_related("items"), id=order_id, restaurant=r)


def track_order(request, slug, order_id):
    r, order = _visible_order(request, slug, order_id)
    pay_link = None
    if order.payment_mode == "upi" and r.upi_id and not order.is_paid and order.status != "cancelled":
        apps = {k: (label, uri) for k, label, uri in _upi_apps(r, order.total, f"TableTap order #{order.id}")}
        chosen = next((k for k, label in Order.UPI_OPTIONS.items() if order.payment_detail.endswith(label)), "other")
        pay_link = apps.get(chosen, apps["other"])
    return render(request, "core/track.html", {"r": r, "order": order, "pay_link": pay_link})


def track_upi_qr(request, slug, order_id):
    r, order = _visible_order(request, slug, order_id)
    if not r.upi_id or order.is_paid or order.status == "cancelled":
        raise Http404
    return _qr_svg(_upi_uri(r, order.total, f"TableTap order #{order.id}"))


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
    sales = sum((o.total for o in orders if o.is_paid and o.status != "cancelled"), Decimal("0"))
    open_count = sum(1 for o in orders if o.status not in Order.FINAL)
    return render(request, "core/restaurant_dashboard.html", {"r": r, "orders": orders, "sales": sales, "count": len(orders),
                                                              "open_count": open_count, "today": today})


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
        elif "stock_item" in request.POST:
            # Availability count: + adds a portion, − removes one, None sets 0
            # (0 hides the item from the customer menu).
            item = get_object_or_404(MenuItem, id=_int(request.POST.get("stock_item")) or 0, restaurant=r)
            change = request.POST.get("stock_action")
            if change == "inc": item.stock += 1
            elif change == "dec": item.stock = max(item.stock - 1, 0)
            elif change == "none": item.stock = 0
            item.save(update_fields=["stock"])
            return redirect("menu_manage", slug=slug)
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
            order.set_status(new)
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
                order.set_status(new)
                if new == "cancelled" and order.is_paid:
                    messages.info(request, f"Order #{order.id} cancelled. It was prepaid by {order.payment_detail} — refund ₹{order.total} to the customer.")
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


# ------------------------------------------------------- product & account

INFO_PAGES = {
    "how-it-works": ("How it works", "core/partials/how.html"),
    "features": ("Features", "core/partials/features.html"),
    "pricing": ("Pricing", "core/partials/pricing.html"),
}


def info_page(request, page):
    title, partial = INFO_PAGES[page]
    return render(request, "core/info_page.html", {"title": title, "partial": partial, "page": page})


@login_required
def profile(request):
    sub = Subscription.for_user(request.user)
    restaurants = request.user.restaurants.all()
    return render(request, "core/profile.html", {
        "sub": sub, "plan": PLAN_DETAILS[sub.plan], "status": sub.effective_status,
        "invoices": sub.invoices.all(), "restaurants": restaurants, "trial_days": TRIAL_DAYS,
    })


def help_page(request):
    thread = []
    if request.user.is_authenticated:
        if request.method == "POST":
            body = (request.POST.get("body") or "").strip()[:2000]
            if body:
                SupportMessage.objects.create(user=request.user, body=body)
                messages.success(request, "Message sent. Our support team usually replies within a few hours.")
            else:
                messages.error(request, "Type a message first.")
            return redirect("help")
        thread = request.user.support_messages.all()
    elif request.method == "POST":
        return redirect(f"{settings.LOGIN_URL}?next=/help/")
    return render(request, "core/help.html", {
        "thread": thread, "toll_free": settings.SUPPORT_TOLL_FREE,
        "support_email": settings.SUPPORT_EMAIL, "support_hours": settings.SUPPORT_HOURS,
    })
