#!/usr/bin/env bash
# Containers of one volume: a new image next to a running container of an old one, which is killed with an open
# profile, then a container of the new image that is stopped with it. The next container opens the profile. The
# last one runs `antidetect start` and keeps the cookies that a page writes until `docker stop`.
# bash tests/upgrade_container.sh ghcr.io/maestroofautomation/antidetect-browser-solution:3.0.1 antidetect:dev
set -euo pipefail

old_image="$1"
new_image="$2"
volume="$(docker volume create)"

cleanup() {
    local id
    for id in $(docker ps --all --quiet --filter "volume=$volume"); do
        docker rm --force "$id" > /dev/null
    done
    docker volume rm "$volume" > /dev/null
}
trap cleanup EXIT

start_container() {
    local id
    id="$(docker run --detach --shm-size 1g --publish "127.0.0.1:$1:8188" --volume "$volume:/data" "$2")"
    curl --silent --fail --output /dev/null --retry 30 --retry-delay 1 --retry-all-errors \
        "http://127.0.0.1:$1/api/profiles" && echo "$id"
}

start_profile() {
    curl --silent --request POST "http://127.0.0.1:$1/api/profiles/Shop/start" | tee started.json
    echo
    grep --quiet "$2" started.json
}

cd "$(mktemp -d)"
first="$(start_container 8199 "$old_image")"
curl --silent --fail --output /dev/null --header 'Content-Type: application/json' --data '{"name": "Shop"}' \
    http://127.0.0.1:8199/api/profiles
start_profile 8199 '"status":"running"'
second="$(start_container 8198 "$new_image")"
start_profile 8198 "docker stop ${first:0:12}"
echo 'OK: a second container leaves an open profile alone'

docker kill "$first" > /dev/null
start_profile 8198 '"status":"running"'
echo 'OK: the profile of a killed container opens'

docker stop "$second" > /dev/null
[ "$(docker inspect --format '{{.State.ExitCode}}' "$second")" -eq 0 ]
docker cp "$second:/data/profiles" . > /dev/null
[ -z "$(find profiles -name SingletonLock)" ]
third="$(start_container 8199 "$new_image")"
start_profile 8199 '"status":"running"'
echo 'OK: docker stop closes the browsers'

curl --silent --fail --output /dev/null --request PUT --header 'Content-Type: application/json' \
    --data '{"start_urls": ["http://127.0.0.1:8000/"]}' http://127.0.0.1:8199/api/profiles/Shop
docker stop "$third" > /dev/null
mkdir site
cat > site/index.html <<'EOS'
<script>setInterval(() => { document.cookie = `last=${Date.now()}; max-age=864000`; }, 100)</script>
EOS
site="$(docker run --detach --volume "$volume:/data" --volume "$PWD/site:/site:ro" --entrypoint python "$new_image" \
    -m http.server 8000 --directory /site)"
shop="$(docker run --detach --shm-size 1g --network "container:$site" --volume "$volume:/data" "$new_image" start Shop)"
for _ in $(seq 90); do
    if docker logs "$site" 2>&1 | grep 'GET / ' > /dev/null; then break; fi
    sleep 1
done
sleep 3
stopped_s="$(date +%s)"
docker stop "$shop" > /dev/null
[ "$(docker inspect --format '{{.State.ExitCode}}' "$shop")" -eq 0 ]
# Chrome writes cookies to the disk every 30 seconds and when it quits.
saved_ms="$(docker run --rm --shm-size 1g --volume "$volume:/data" "$new_image" \
    cookies export Shop - --site 127.0.0.1 |
    sed -n 's/.*"value": "\([0-9]*\)".*/\1/p')"
[ "$((saved_ms / 1000))" -ge "$((stopped_s - 1))" ]
echo 'OK: docker stop of antidetect start keeps the cookie of the last second'
