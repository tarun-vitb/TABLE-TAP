"""Vercel entrypoint for the TableTap Django app.

Vercel runs this file as a serverless function. On each cold start this
module runs migrate (idempotent) and seeds the demo restaurant ONLY if
no restaurant exists yet. With a shared Postgres DATABASE_URL / POSTGRES_URL
(see qrtap/settings.py) that seed runs exactly once, and every instance
shares the same data — so orders, table tokens and login sessions persist
across cold starts and instances. Without a database URL the fallback is
SQLite in /tmp, which is per-instance and NOT persistent (view-only mode).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "qrtap.settings")

import django

django.setup()

import logging

log = logging.getLogger("tabletap.startup")


def _seed_demo():
    from django.contrib.auth.models import User
    from django.db import IntegrityError, transaction
    from core.models import Restaurant, Category, MenuItem, Table

    if Restaurant.objects.exists():
        return
    try:
        # One transaction + the unique slug: if two cold starts race, the
        # second insert fails with IntegrityError and rolls back cleanly
        # instead of creating "sri-sai-cafe-2".
        with transaction.atomic():
            user, created = User.objects.get_or_create(username="owner", defaults={"email": "owner@example.com"})
            if created:
                # Never ship a well-known password to a public deployment.
                # Set DEMO_OWNER_PASSWORD in Vercel to be able to log in.
                pw = os.environ.get("DEMO_OWNER_PASSWORD")
                user.set_password(pw) if pw else user.set_unusable_password()
                user.save()
            r = Restaurant.objects.create(owner=user, name="Sri Sai Cafe", slug="sri-sai-cafe", city="Bhimavaram",
                                          address="Near College Road, Bhimavaram",
                                          upi_id="srisaicafe@upi", plan="Growth")
            cats = {name: Category.objects.create(restaurant=r, name=name, sort_order=i)
                    for i, name in enumerate(["Starters", "Main Course", "Breads & Rice", "Beverages"])}
            menu = [("Starters", "Veg Manchuria", 120, True), ("Starters", "Chicken 65", 180, False),
                    ("Main Course", "Paneer Butter Masala", 190, True), ("Main Course", "Chicken Biryani", 220, False),
                    ("Main Course", "Veg Fried Rice", 140, True), ("Breads & Rice", "Butter Naan", 40, True),
                    ("Breads & Rice", "Steamed Rice", 80, True), ("Beverages", "Filter Coffee", 30, True),
                    ("Beverages", "Sweet Lassi", 60, True)]
            for cat, name, price, veg in menu:
                MenuItem.objects.create(restaurant=r, category=cats[cat], name=name,
                                        price=price, is_veg=veg, description="Freshly prepared.")
            for n in ["1", "2", "3", "4"]:
                Table.objects.create(restaurant=r, number=n)
    except IntegrityError:
        log.info("Demo seed skipped: another instance seeded first.")


def _sync_demo_owner_password():
    """If DEMO_OWNER_PASSWORD is set, make the existing 'owner' demo account
    use it. Lets you regain access to the demo account on a database that was
    seeded earlier with an unknown password, by changing one Vercel env var.
    Only touches the 'owner' account, and only rewrites the password when it
    differs (so cold starts don't keep re-hashing it)."""
    pw = os.environ.get("DEMO_OWNER_PASSWORD")
    if not pw:
        return
    from django.contrib.auth.models import User
    user = User.objects.filter(username="owner").first()
    if user and not user.check_password(pw):
        user.set_password(pw)
        user.save(update_fields=["password"])
        log.warning("Demo 'owner' password updated from DEMO_OWNER_PASSWORD.")


if os.environ.get("VERCEL"):
    from django.core.management import call_command

    try:
        call_command("migrate", verbosity=0)
    except Exception:
        # Log loudly (visible in Vercel function logs) but keep serving: the
        # error page is more useful than a dead function.
        log.exception("Startup migrate FAILED - check DATABASE_URL / POSTGRES_URL")
    else:
        try:
            _seed_demo()
        except Exception:
            log.exception("Demo seeding failed")
        try:
            _sync_demo_owner_password()
        except Exception:
            log.exception("Updating the demo owner password failed")

from qrtap.wsgi import application

app = application
