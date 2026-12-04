# The detection bench of AntidetectBrowserSolution next to other tools, each in its own venv, all on the same Linux:
#   docker build --platform linux/amd64 -f bench/compare.Dockerfile -t antidetect-bench .
#   for target in current camoufox seleniumbase playwright; do
#     docker run --rm --platform linux/amd64 --shm-size 2g --security-opt seccomp=unconfined -e TZ=Europe/Paris \
#       -v "$PWD/bench/out:/app/bench/out" antidetect-bench \
#       /venv/$target/bin/python -m bench --target $target --out bench/out/docker-$target
#   done
#   python -m bench.report docker-current docker-camoufox docker-seleniumbase docker-playwright
# seccomp=unconfined lets Chrome and Firefox keep their sandbox as a non-root user. TZ: the zone of your IP.
# camoufox fetch writes the fingerprint model of fpgen into site-packages, so the bench user owns that venv.
FROM python:3.13-slim-trixie

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ANTIDETECT_HOME=/tmp/antidetect

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tini xvfb xauth ca-certificates libgl1-mesa-dri libegl1 libglx-mesa0 \
        fonts-liberation fonts-dejavu-core fonts-noto-core fonts-noto-color-emoji fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 bench

WORKDIR /app
RUN chown bench /app
COPY pyproject.toml readme.md ./
COPY antidetect ./antidetect
RUN python -m venv /venv/current \
    && /venv/current/bin/pip install . \
    && /venv/current/bin/patchright install --with-deps --no-shell chrome \
    && rm -rf /var/lib/apt/lists/* build ./*.egg-info
RUN python -m venv /venv/playwright && /venv/playwright/bin/pip install playwright==1.65.3
# libtk8.6: SeleniumBase imports PyAutoGUI, whose MouseInfo exits the process when Tk is missing.
RUN apt-get update && apt-get install -y --no-install-recommends libtk8.6 && rm -rf /var/lib/apt/lists/* \
    && python -m venv /venv/seleniumbase \
    && /venv/seleniumbase/bin/pip install seleniumbase==4.59.2 playwright==1.65.3 \
    && chown -R bench /venv/seleniumbase
RUN python -m venv /venv/camoufox \
    && /venv/camoufox/bin/pip install camoufox==0.5.9 \
    && /venv/camoufox/bin/playwright install-deps firefox \
    && rm -rf /var/lib/apt/lists/* \
    && chown -R bench /venv/camoufox

USER bench
RUN /venv/camoufox/bin/python -m camoufox fetch
COPY bench ./bench

ENTRYPOINT ["tini", "--", "xvfb-run", "--auto-servernum", "--server-args=-screen 0 1920x1080x24 -nolisten tcp"]
