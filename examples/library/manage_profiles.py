"""
Make, find, copy, reset and delete saved profiles without the app.

pip install antidetect
"""
from antidetect.profiles import Profiles

profiles = Profiles()

# Creates the profile or changes only the given fields of an old one.
profiles.save(
    'demo-1',
    os='windows',
    tags=['demo'],
    proxy='socks5://user:pass@203.0.113.10:1080',
)
if not profiles.find('demo-copy'):
    profiles.clone('demo-1', 'demo-copy')  # the same settings, another device, no cookies

for profile in profiles:
    if 'demo' in profile.tags:
        print(profile.name, profile.browser.value, profile.last_started_at or 'never opened')

profiles.renew_fingerprint('demo-copy')  # another device, the cookies stay
print(profiles.reset('demo-copy', new_fingerprint=True).text)  # no cookies, another IP and device
profiles.delete('demo-copy')
