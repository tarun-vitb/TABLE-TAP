from django.http import JsonResponse
from django.utils.cache import add_never_cache_headers


class ReplaceRedirectMiddleware:
    """For in-place form actions sent by static/js/site.js (header X-TT-Replace),
    turn the usual POST->redirect into JSON {"location": url}. The browser then
    calls location.replace(url), so each Add/Remove or status click updates the
    page without piling up Back-button history entries. Normal (no-JS) form
    posts are untouched and still get the plain redirect."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if (request.method == "POST" and request.headers.get("X-TT-Replace") == "1"
                and response.status_code in (301, 302, 303, 307, 308) and response.has_header("Location")):
            return JsonResponse({"location": response["Location"]})
        return response


class FreshPagesMiddleware:
    """Mark HTML pages as no-store. Pressing Back then always shows the page's
    current state (cart quantities, order status, bills) instead of a stale
    snapshot from the browser's back-forward cache, which could also come
    back half-faded from the page-leave animation."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if response.get("Content-Type", "").startswith("text/html") and not response.has_header("Cache-Control"):
            add_never_cache_headers(response)
        return response
