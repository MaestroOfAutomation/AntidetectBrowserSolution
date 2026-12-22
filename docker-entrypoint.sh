#!/bin/sh
# The app is the process that gets the SIGTERM of `docker stop` and closes its browsers. xvfb-run dies of the
# signal without it: Chrome was killed before it wrote the last cookies.

# `docker restart` keeps the files of the old display.
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99
# Ctrl+C of `docker run -it` stops the display before the browsers without setsid.
setsid Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp > /dev/null 2>&1 &
tries=0
until [ -S /tmp/.X11-unix/X99 ] || [ "$tries" -eq 100 ]; do
    sleep 0.05
    tries=$((tries + 1))
done
DISPLAY=:99 exec python -m antidetect "$@"
