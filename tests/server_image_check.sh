#!/usr/bin/env bash
# Образ server.Dockerfile перед выпуском: лицензии, ничего от Google и от сборки, браузер, сервер, образ для скрипта.
# bash tests/server_image_check.sh <образ>. На Маке впереди DOCKER_DEFAULT_PLATFORM=linux/amd64.
set -euo pipefail

image="$1"
# Под этим именем образ выйдет, и его берёт examples/docker. Здесь имя получает проверяемый образ.
docker tag "$image" ghcr.io/maestroofautomation/antidetect-browser-solution:server

docker run --rm --interactive --user root --entrypoint bash "$image" -euo pipefail <<'END'
cd /usr/share/doc/antidetect
grep --quiet '^MIT License' LICENSE
grep --quiet '^ABS is free for any use' abs.txt
test "$(grep --count 'class="product"' chromium.html)" -gt 400

extra="$(find / -xdev \( -iname '*widevine*' -o -iname '*optimization_guide*' -o -iname 'google-chrome*' \
    -o -path '/opt/google*' -o -path '/var/lib/apt/lists/*' -o -name '*.deb' -o -path '/root/.cache/pip*' \
    -o -path '/root/.antidetect*' -o -path '/tmp/*' -o -path '/data/*' \))"
if [ -n "$extra" ]; then
    echo "The image has more than it needs:"
    echo "$extra"
    exit 1
fi
END

docker run --rm "$image" antidetect fetch
docker run --rm "$image" antidetect doctor --os windows

export ANTIDETECT_TOKEN=check
compose=(docker compose --project-name antidetect-check --file examples/docker/compose.yaml)
trap '"${compose[@]}" logs; "${compose[@]}" down --volumes' EXIT
"${compose[@]}" up --wait
"${compose[@]}" exec --no-TTY browsers python <<'END'
from patchright.sync_api import sync_playwright

with sync_playwright() as playwright:
    browser = playwright.chromium.connect_over_cdp('http://127.0.0.1:9222?os=windows&token=check')
    system = browser.contexts[0].new_page().evaluate('navigator.platform')
    assert system == 'Win32', system
    browser.close()
END

docker build --tag antidetect-check-visit examples/docker
test "$(docker run --rm antidetect-check-visit)" = 'Example Domain Win32'
