import os

from django import template
from django.contrib.staticfiles import finders
from django.templatetags.static import static

register = template.Library()


@register.simple_tag
def vstatic(path):
    """{% static %} plus ?v=<file mtime>. The URL changes whenever the file
    changes, so browsers never keep running an old CSS/JS file after an
    update (static files are served without cache headers locally)."""
    url = static(path)
    found = finders.find(path)
    if found:
        try:
            return f"{url}?v={int(os.path.getmtime(found))}"
        except OSError:
            pass
    return url
