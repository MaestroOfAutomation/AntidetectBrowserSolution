# ABS for scripts, without the window of the app, Google Chrome and Chromium: a browser server on :9222, or a base for
# an image with a script of your own (FROM). docs/code.md tells how to use both.
# docker build --platform linux/amd64 -f server.Dockerfile -t antidetect-server .
FROM python:3.15-slim-trixie
LABEL org.opencontainers.image.source="https://github.com/MaestroOfAutomation/AntidetectBrowserSolution" \
      org.opencontainers.image.title="AntidetectBrowserSolution" \
      org.opencontainers.image.description="ABS, a free antidetect browser, for Playwright and Puppeteer: a separate PC for every connection"

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ANTIDETECT_HOME=/data \
    ANTIDETECT_ABS_HOME=/opt/abs \
    ANTIDETECT_NO_SANDBOX=1

# 'FROM --platform=linux/amd64' would build on a Mac too, and mark the image as arm64: 'docker run' does not find it.
RUN if [ "$(dpkg --print-architecture)" != amd64 ]; then \
        echo 'ABS has no build for Linux arm64: add --platform linux/amd64, it runs in emulation' >&2; \
        exit 1; \
    fi

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tini xvfb ca-certificates curl xz-utils \
        libasound2t64 libatk-bridge2.0-0t64 libatk1.0-0t64 libatspi2.0-0t64 libcairo2 libcups2t64 libdbus-1-3 \
        libdrm2 libgbm1 libglib2.0-0t64 libnspr4 libnss3 libpango-1.0-0 libx11-6 libxcb1 libxcomposite1 \
        libxdamage1 libxext6 libxfixes3 libxkbcommon0 libxrandr2 \
        fonts-cantarell fonts-crosextra-caladea fonts-crosextra-carlito fonts-dejavu fonts-liberation \
        fonts-noto-cjk fonts-noto-color-emoji fonts-noto-core fonts-opensymbol fonts-urw-base35 \
    && rm -rf /var/lib/apt/lists/*

# The other fonts of a desktop Ubuntu, in the order of the image of the app: its Dockerfile tells why.
RUN { \
        echo '<fontconfig><alias><family>sans-serif</family><prefer>'; \
        fc-match --all --format '<family>%{family[0]}</family>\n' : | awk '!seen[$0]++'; \
        echo '</prefer></alias></fontconfig>'; \
    } > /etc/fonts/conf.d/64-first-fonts.conf \
    && sed --in-place 's/^Components: main$/Components: main non-free/' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        fonts-droid-fallback fonts-freefont-ttf fonts-indic fonts-kacst-one fonts-lao fonts-liberation-sans-narrow \
        fonts-lklug-sinhala fonts-sarai fonts-sil-abyssinica fonts-sil-padauk fonts-thai-tlwg-ttf \
        fonts-tibetan-machine fonts-ubuntu \
    && rm -rf /var/lib/apt/lists/*

ARG ABS_VERSION=159.0.8154.113-6
ARG ABS_RELEASES=https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/download
RUN folder="$ANTIDETECT_ABS_HOME/$ABS_VERSION" \
    && archive="abs-$ABS_VERSION-linux-x64.tar.xz" \
    && mkdir -p "$folder" /tmp/abs && cd /tmp/abs \
    && curl --fail --silent --show-error --location --remote-name-all \
        "$ABS_RELEASES/abs-$ABS_VERSION/{$archive,SHA256SUMS}" \
    && grep --fixed-strings "$archive" SHA256SUMS | sha256sum --check --strict \
    && tar --extract --xz --file "$archive" --directory "$folder" --strip-components 1 --no-same-owner \
    && rm -r /tmp/abs

WORKDIR /app
# Dependencies first, sources last: a code change does not install them again.
COPY pyproject.toml ./
RUN mkdir antidetect && echo "__version__ = '0'" > antidetect/__init__.py && touch readme.md \
    && pip install . \
    && pip uninstall -y antidetect && rm -rf antidetect readme.md build ./*.egg-info
COPY pyproject.toml readme.md LICENSE /tmp/source/
COPY antidetect /tmp/source/antidetect
RUN pip install --no-deps /tmp/source && rm -r /tmp/source pyproject.toml

# The terms of ABS are in readme.md. Chromium lists the licenses of its libraries only on a page of the browser.
COPY LICENSE readme.md /usr/share/doc/antidetect/
RUN cd /usr/share/doc/antidetect && sed '1,/^## License$/d' readme.md > abs.txt && rm readme.md
RUN --mount=type=tmpfs,target=/root --mount=type=tmpfs,target=/tmp python <<'END'
from pathlib import Path

from antidetect import Antidetect

with Antidetect(headless=True) as context:
    answer = context.pages[0].goto('chrome://credits')
    Path('/usr/share/doc/antidetect/chromium.html').write_bytes(answer.body())
END

RUN useradd --create-home --uid 1000 antidetect && mkdir -p /data && chown antidetect /data
USER antidetect

VOLUME /data
EXPOSE 9222
# `docker stop` ends the server with 143, Ctrl+C with 130: these are no failures.
ENTRYPOINT ["tini", "-e", "143", "-e", "130", "--"]
CMD ["antidetect", "serve"]
