"""
Work in a saved profile without the app: its cookies, logins and device stay between runs.

pip install antidetect
"""
from antidetect import Antidetect

# Also proxy='socks5://user:pass@203.0.113.10:1080', os='windows' and new_ip=True.
# headless=True hides the window, only for abs: Google Chrome tells sites that it has no window.
with Antidetect(profile='shop-1') as context:
    page = context.new_page()
    page.goto('https://example.com')
    visits = page.evaluate('() => localStorage.visits = Number(localStorage.visits ?? 0) + 1')
    print(page.title(), '- visits:', visits)
