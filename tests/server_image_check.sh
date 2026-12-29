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
# Только на Linux: закрытая страница chrome:// лишней вкладкой вставала впереди, а кука без срока терялась с окном.
"${compose[@]}" exec --no-TTY browsers python <<'END'
from patchright.sync_api import Error, sync_playwright

with sync_playwright() as playwright:
    for expected_names in ([], ['login']):
        browser = playwright.chromium.connect_over_cdp('http://127.0.0.1:9222?os=windows&profile=shop-1&token=check')
        context = browser.contexts[0]
        [page] = context.pages
        assert page.evaluate('navigator.platform') == 'Win32'
        names = [cookie['name'] for cookie in context.cookies()]
        assert names == expected_names, names
        context.add_cookies([{'name': 'login', 'value': '1', 'url': 'https://example.com'}])
        page.set_content('<a href="#next">next</a>')
        page.click('a')
        try:
            page.goto('file:///etc/passwd')

        except Error as error:
            assert 'ERR_BLOCKED_BY_ADMINISTRATOR' in str(error), error

        else:
            raise SystemExit('A client reads the files of the server')

        browser.close()
END

docker build --tag antidetect-check-visit examples/docker
test "$(docker run --rm antidetect-check-visit)" = 'Example Domain Win32'
