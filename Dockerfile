# AntidetectBrowserSolution in a container: GUI and local API on :8188, browsers headful on a virtual display.
# docker compose up --build   →   http://127.0.0.1:8188
FROM python:3.15-slim-trixie
LABEL org.opencontainers.image.source="https://github.com/MaestroOfAutomation/AntidetectBrowserSolution"

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    ANTIDETECT_HOME=/data \
    ANTIDETECT_NO_SANDBOX=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tini xvfb xauth util-linux ca-certificates curl \
        fonts-liberation fonts-dejavu-core fonts-noto-core fonts-noto-color-emoji fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# Dependencies first, sources last: a code change does not download the browsers again.
COPY pyproject.toml ./
RUN mkdir antidetect && echo "__version__ = '0'" > antidetect/__init__.py && touch readme.md \
    && pip install ".[dev]" \
    && pip uninstall -y antidetect && rm -rf antidetect readme.md build ./*.egg-info

# patchright installs no Google Chrome on Linux arm64, and Google has a package for it.
RUN patchright install --with-deps --no-shell chromium \
    && curl --fail --silent --show-error --output /tmp/chrome.deb \
        "https://dl.google.com/linux/direct/google-chrome-stable_current_$(dpkg --print-architecture).deb" \
    && apt-get install -y --no-install-recommends /tmp/chrome.deb \
    && rm -rf /tmp/chrome.deb /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 antidetect && mkdir -p /data && chown antidetect /data
USER antidetect

COPY docker-entrypoint.sh ./
COPY antidetect ./antidetect
COPY bench ./bench
COPY tests ./tests
COPY docs/openapi.json docs/agents.md docs/api.md ./docs/
COPY examples ./examples
ENV PYTHONDONTWRITEBYTECODE=1

VOLUME /data
EXPOSE 8188
# `docker stop` ends the app with 143, Ctrl+C with 130: these are no failures.
ENTRYPOINT ["tini", "-e", "143", "-e", "130", "--", "sh", "/app/docker-entrypoint.sh"]
CMD ["gui", "--host", "0.0.0.0", "--no-show"]
