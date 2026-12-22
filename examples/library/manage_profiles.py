"""
Make, find, copy, reset and delete saved profiles without the app.

pip install antidetect
"""
from antidetect.profiles import Profiles

profiles = Profiles()

# Creates the profile or changes only the given fields of an old one.
profiles.save('shop-1', tags=['shop'], proxy='socks5://user:pass@203.0.113.10:1080')
if not profiles.find('shop-2'):
    profiles.clone('shop-1', 'shop-2')  # the same settings, another device, no cookies

for profile in profiles:
    if 'shop' in profile.tags:
        print(profile.name, profile.browser.value, profile.last_started_at or 'never opened')

profiles.renew_fingerprint('shop-2')  # another device, the cookies stay
print(profiles.reset('shop-2', new_fingerprint=True).text)  # no cookies, another IP and device
profiles.delete('shop-2')
