# AntidetectBrowserSolution in a container: GUI and local API on :8188, browsers headful on a virtual display.
# docker compose up --build   →   http://127.0.0.1:8188
FROM python:3.15-slim-trixie
LABEL org.opencontainers.image.source="https://github.com/MaestroOfAutomation/AntidetectBrowserSolution" \
      org.opencontainers.image.title="AntidetectBrowserSolution" \
      org.opencontainers.image.description="Free antidetect browser with AI automation: a separate PC for every account"

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    ANTIDETECT_HOME=/data \
    ANTIDETECT_NO_SANDBOX=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tini xvfb ca-certificates curl xz-utils \
        fonts-cantarell fonts-crosextra-caladea fonts-crosextra-carlito fonts-dejavu fonts-liberation \
        fonts-noto-cjk fonts-noto-color-emoji fonts-noto-core fonts-opensymbol fonts-urw-base35 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# Dependencies first, sources last: a code change does not download the browsers again.
COPY pyproject.toml ./
RUN mkdir antidetect && echo "__version__ = '0'" > antidetect/__init__.py && touch readme.md \
    && pip install ".[dev]" \
    && pip uninstall -y antidetect && rm -rf antidetect readme.md build ./*.egg-info

# patchright installs no Google Chrome on Linux arm64, and Google has a package for it. The fonts that --with-deps adds
# are together only on servers with Playwright, and a page can look for them.
RUN patchright install --with-deps --no-shell chromium \
    && curl --fail --silent --show-error --output /tmp/chrome.deb \
        "https://dl.google.com/linux/direct/google-chrome-stable_current_$(dpkg --print-architecture).deb" \
    && apt-get install -y --no-install-recommends /tmp/chrome.deb \
    && apt-get purge -y fonts-freefont-ttf fonts-ipafont-gothic fonts-tlwg-loma-otf fonts-unifont fonts-wqy-zenhei \
    && rm -rf /tmp/chrome.deb /var/lib/apt/lists/*

# The other fonts of a desktop Ubuntu: Pixelscan looks for them in a Linux profile. fontconfig would take FreeSans and
# Lohit for the scripts that the font of a page lacks, the fonts from above stay before them.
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

RUN useradd --create-home --uid 1000 antidetect && mkdir -p /data && chown antidetect /data
USER antidetect

# abs has a build for amd64 only. Google does not let others share its Widevine: the link points into the Google Chrome
# of the image.
ARG ABS_VERSION=159.0.8154.113-6
ARG ABS_RELEASES=https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/download
RUN if [ "$(dpkg --print-architecture)" = amd64 ]; then \
        folder="$HOME/.antidetect-browser-solution/abs/$ABS_VERSION" \
        && archive="abs-$ABS_VERSION-linux-x64.tar.xz" \
        && mkdir -p "$folder" /tmp/abs && cd /tmp/abs \
        && curl --fail --silent --show-error --location --remote-name-all \
            "$ABS_RELEASES/abs-$ABS_VERSION/{$archive,SHA256SUMS}" \
        && grep --fixed-strings "$archive" SHA256SUMS | sha256sum --check --strict \
        && tar --extract --xz --file "$archive" --directory "$folder" --strip-components 1 \
        && ln -s /opt/google/chrome/WidevineCdm "$folder/WidevineCdm" \
        && rm -r /tmp/abs; \
    fi

COPY antidetect ./antidetect
COPY bench ./bench
COPY tests ./tests
COPY docs/openapi.json docs/agents.md docs/api.md docs/code.md ./docs/
COPY CHANGELOG.md readme.md server.json ./
COPY examples ./examples
ENV PYTHONDONTWRITEBYTECODE=1

VOLUME /data
EXPOSE 8188
# `docker stop` ends the app with 143, Ctrl+C with 130: these are no failures.
ENTRYPOINT ["tini", "-e", "143", "-e", "130", "--", "python", "-m", "antidetect"]
CMD ["gui", "--host", "0.0.0.0", "--no-show"]
